# -*- coding: utf-8 -*-
"""EPUB / TXT 四级结构解析器（书—章—节—段）与幂等落库。"""
import re
import warnings
from pathlib import Path
from typing import Any, Optional

import ebooklib
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
from charset_normalizer import from_bytes
from ebooklib import epub
from pydantic import BaseModel, Field
from sqlalchemy.engine import Engine

from core.db import (
    get_chapter_task,
    replace_chapter_paragraphs,
    upsert_book,
    upsert_book_chapters,
    upsert_chapter_task,
)
from core.hash_cache import compute_key_parse
from core.schemas import CopyrightPolicy, ParagraphNode

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
warnings.filterwarnings("ignore", category=UserWarning, module="ebooklib")

CHAPTER_RE = re.compile(
    r"^(?:"
    r"第[零一二三四五六七八九十百千万两0-9]+[章回部篇卷](?:[\s：:·\-].*|$)"
    r"|(?:CHAPTER|Chapter)\s+[0-9IVXLCDM]+\b.*"
    r"|(?:BOOK|Book)\s+[0-9IVXLCDM]+\b.*"
    r")$"
)

ROMAN_ONLY_RE = re.compile(r"^[IVXLCDM]{1,6}\.?$")

SECTION_RE = re.compile(
    r"^(?:"
    r"第[零一二三四五六七八九十百千万两0-9]+节(?:[\s：:·\-].*|$)"
    r"|[一二三四五六七八九十]+、\s*.+"
    r"|\d+\.\d+\s+.+"
    r"|(?:SECTION|Section|PART|Part)\s+[0-9IVXLCDM]+\b.*"
    r")$"
)

NOISE_TITLES = {
    "cover",
    "title page",
    "titlepage",
    "copyright",
    "contents",
    "table of contents",
    "toc",
    "illustrations",
    "list of illustrations",
    "colophon",
    "封面",
    "扉页",
    "版权",
    "版权页",
    "目录",
}

GUTENBERG_START_RE = re.compile(
    r"\*{3}\s*START OF (?:THE|THIS) PROJECT GUTENBERG EBOOK.*?\*{3}",
    re.IGNORECASE | re.DOTALL,
)
GUTENBERG_END_RE = re.compile(
    r"\*{3}\s*END OF (?:THE|THIS) PROJECT GUTENBERG EBOOK.*",
    re.IGNORECASE | re.DOTALL,
)


class ParsedChapter(BaseModel):
    chapter_no: int = Field(ge=1)
    chapter_title: str
    raw_text: str
    paragraphs: list[ParagraphNode] = Field(default_factory=list)


class ParsedBook(BaseModel):
    book_id: str
    title: str
    author: str = ""
    source_path: str
    chapters: list[ParsedChapter] = Field(default_factory=list)


def _slugify(value: str) -> str:
    ascii_part = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_")
    if ascii_part:
        return ascii_part[:16]
    return "BK"


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _is_boilerplate_text(text: str) -> bool:
    low = text.lower()
    if "project gutenberg" in low and (
        "license" in low
        or "ebook" in low
        or "gutenberg.org" in low
        or "distributed proofreading" in low
    ):
        return True
    if re.match(r"^(?:title|author|release date|language|credits|illustrator)\s*:", low):
        return True
    return False


def _strip_gutenberg_markers(text: str) -> str:
    m_start = GUTENBERG_START_RE.search(text)
    if m_start:
        text = text[m_start.end() :]
    m_end = GUTENBERG_END_RE.search(text)
    if m_end:
        text = text[: m_end.start()]
    return text


def _is_chapter_heading(line: str) -> bool:
    s = _clean_text(line)
    if not s or len(s) > 120:
        return False
    return bool(CHAPTER_RE.match(s))


def _is_roman_chapter_marker(line: str) -> bool:
    s = _clean_text(line)
    return bool(ROMAN_ONLY_RE.match(s))


_TXT_NUM_SECTION_RE = re.compile(r"^\d{1,2}\.\d{1,2}\s+([A-Z\u4e00-\u9fff].*)$")
_TXT_TOC_PAGE_RE = re.compile(r"(?:\.{2,}|…|\s{2,})\s*\d+$")


def _is_txt_section_heading(line: str, in_para: bool = False) -> bool:
    """TXT 专用小节标题检测：避免将折行小数正文（如 '3.5 percent...'）误判为小节标题。"""
    s = _clean_text(line)
    if not s or len(s) > 120:
        return False
    if re.match(r"^\d+\.\d+\s+", s):
        if in_para or len(s) > 80 or s.endswith((",", ";", "，", "；")):
            return False
        return bool(_TXT_NUM_SECTION_RE.match(s))
    return bool(SECTION_RE.match(s))


def _is_section_heading(line: str) -> bool:
    s = _clean_text(line)
    if not s or len(s) > 120:
        return False
    return bool(SECTION_RE.match(s))


def _build_para_id(slug: str, chapter_no: int, section_no: int, para_seq: int) -> str:
    return f"B{slug}_C{chapter_no:02d}_S{section_no:02d}_P{para_seq:04d}"


def _extract_html_blocks(html_bytes: bytes) -> tuple[bool, list[tuple[str, str]]]:
    """解析单个 XHTML/HTML 文档，返回 (是否疑似目录/噪音页, [(tag, text), ...])。"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
        soup = BeautifulSoup(html_bytes, "lxml")
    for tag in soup(["script", "style", "nav", "sup"]):
        tag.decompose()
    for el in soup.find_all(class_=re.compile(r"pg-boilerplate|pagenum|toc", re.I)):
        el.decompose()

    body = soup.body or soup
    all_text = _clean_text(body.get_text(" ", strip=True))
    if not all_text:
        return True, []

    link_len = sum(len(_clean_text(a.get_text(" ", strip=True))) for a in body.find_all("a"))
    first_heading = body.find(["h1", "h2", "h3"])
    first_title = _clean_text(first_heading.get_text(" ", strip=True)).lower() if first_heading else ""
    if first_title in NOISE_TITLES and len(all_text) < 1500:
        return True, []
    if len(all_text) > 80 and (link_len / max(len(all_text), 1)) > 0.72:
        return True, []
    if len(all_text) < 40 and any(k in all_text.lower() for k in ("cover", "copyright", "contents", "目录", "封面")):
        return True, []

    blocks: list[tuple[str, str]] = []
    target_tags = {"h1", "h2", "h3", "h4", "p", "blockquote", "li"}
    for el in body.find_all(target_tags):
        if el.name in {"p", "blockquote", "li"} and el.find(target_tags):
            continue
        txt = _clean_text(el.get_text(" ", strip=True))
        if not txt or _is_boilerplate_text(txt):
            continue
        if re.fullmatch(r"[\*\-_—\s\d\.]+", txt):
            continue
        blocks.append((el.name, txt))

    return False, blocks


def parse_epub(
    file_path: str | Path,
    book_id: Optional[str] = None,
    title: Optional[str] = None,
    author: Optional[str] = None,
) -> ParsedBook:
    path = Path(file_path)
    book = epub.read_epub(str(path))

    meta_title = book.get_metadata("DC", "title")
    meta_author = book.get_metadata("DC", "creator")
    dc_title = (
        str(meta_title[0][0]).strip()
        if (meta_title and meta_title[0] and meta_title[0][0] is not None)
        else ""
    )
    dc_author = (
        str(meta_author[0][0]).strip()
        if (meta_author and meta_author[0] and meta_author[0][0] is not None)
        else ""
    )
    resolved_title = (title or "").strip() or dc_title or path.stem
    resolved_author = (author or "").strip() or dc_author
    resolved_book_id = book_id or _slugify(path.stem).lower()
    slug = _slugify(resolved_book_id)

    doc_streams: list[list[tuple[str, str]]] = []
    seen_ids: set[str] = set()
    for idref, _linear in book.spine:
        item = book.get_item_with_id(idref)
        if item is None or item.get_type() != ebooklib.ITEM_DOCUMENT:
            continue
        seen_ids.add(item.get_id())
        is_noise, blocks = _extract_html_blocks(item.get_content())
        if not is_noise and blocks:
            doc_streams.append(blocks)

    if not doc_streams:
        for item in book.get_items_of_type(ebooklib.ITEM_DOCUMENT):
            if item.get_id() in seen_ids:
                continue
            is_noise, blocks = _extract_html_blocks(item.get_content())
            if not is_noise and blocks:
                doc_streams.append(blocks)

    # 合并相邻的罗马数字标题与其紧随的章节副标题（如 <h4>I</h4> + <h4>ANCESTRY...</h4>）
    merged_streams: list[list[tuple[str, str]]] = []
    for blocks in doc_streams:
        merged: list[tuple[str, str]] = []
        i = 0
        while i < len(blocks):
            tag, txt = blocks[i]
            if (
                tag in {"h1", "h2", "h3", "h4"}
                and _is_roman_chapter_marker(txt)
                and i + 1 < len(blocks)
                and blocks[i + 1][0] in {"h1", "h2", "h3", "h4"}
                and not _is_roman_chapter_marker(blocks[i + 1][1])
            ):
                merged.append(("chapter_marker", f"{txt}. {blocks[i + 1][1]}"))
                i += 2
                continue
            if tag in {"h1", "h2", "h3", "h4"} and _is_roman_chapter_marker(txt):
                merged.append(("chapter_marker", f"Chapter {txt}"))
                i += 1
                continue
            merged.append((tag, txt))
            i += 1
        merged_streams.append(merged)

    all_headings = [
        (tag, txt)
        for blocks in merged_streams
        for tag, txt in blocks
        if tag in {"h1", "h2", "h3", "chapter_marker"}
    ]
    has_explicit_chapter = any(
        tag == "chapter_marker" or _is_chapter_heading(txt) for tag, txt in all_headings
    )

    chapters: list[ParsedChapter] = []
    cur_title = ""
    cur_section = 1
    cur_paras: list[ParagraphNode] = []
    cur_raw_parts: list[str] = []
    chapter_no = 0
    in_gutenberg_footer = False
    in_toc_block = False

    def flush_chapter() -> None:
        nonlocal cur_title, cur_section, cur_paras, cur_raw_parts, chapter_no
        if cur_paras:
            chapter_no += 1
            fixed_paras: list[ParagraphNode] = []
            for idx, p in enumerate(cur_paras, start=1):
                fixed_paras.append(
                    ParagraphNode(
                        book_id=resolved_book_id,
                        chapter_no=chapter_no,
                        section_no=p.section_no,
                        para_id=_build_para_id(slug, chapter_no, p.section_no, idx),
                        text=p.text,
                        char_len=len(p.text),
                    )
                )
            chapters.append(
                ParsedChapter(
                    chapter_no=chapter_no,
                    chapter_title=cur_title or f"第 {chapter_no} 章",
                    raw_text="\n".join(cur_raw_parts),
                    paragraphs=fixed_paras,
                )
            )
        cur_title = ""
        cur_section = 1
        cur_paras = []
        cur_raw_parts = []

    for blocks in merged_streams:
        for tag, txt in blocks:
            up = txt.upper()
            if "END OF THE PROJECT GUTENBERG" in up or "END OF THIS PROJECT GUTENBERG" in up:
                in_gutenberg_footer = True
                break
            if in_gutenberg_footer:
                break
            if "START OF THE PROJECT GUTENBERG" in up or "START OF THIS PROJECT GUTENBERG" in up:
                continue

            is_heading_tag = tag in {"h1", "h2", "h3", "h4", "chapter_marker"}
            if is_heading_tag:
                low_t = txt.lower()
                if low_t in {"contents", "table of contents", "illustrations", "目录"}:
                    in_toc_block = True
                    continue
                if low_t == resolved_title.lower() and not cur_paras:
                    continue
                if low_t in NOISE_TITLES:
                    continue

                starts_new_chapter = False
                if tag == "chapter_marker" or _is_chapter_heading(txt):
                    starts_new_chapter = True
                    in_toc_block = False
                elif low_t in {"introduction", "appendix", "preface", "引言", "序言", "附录"}:
                    starts_new_chapter = True
                    in_toc_block = False
                elif not has_explicit_chapter and tag in {"h1", "h2"} and (cur_paras or not cur_title):
                    starts_new_chapter = True
                    in_toc_block = False

                if starts_new_chapter:
                    if cur_paras:
                        flush_chapter()
                    cur_title = txt
                    cur_section = 1
                    cur_raw_parts.append(txt)
                    continue

                if in_toc_block:
                    continue

                if _is_section_heading(txt) or tag in {"h2", "h3", "h4"}:
                    if cur_paras:
                        cur_section += 1
                    elif not cur_title:
                        cur_title = txt
                    cur_raw_parts.append(txt)
                    continue

            # 若处于内嵌目录块中，短链接/列表项跳过，直到出现真实正文长段
            if in_toc_block:
                if len(txt) < 120:
                    continue
                in_toc_block = False

            if len(txt) < 4:
                continue
            if not cur_title:
                cur_title = f"Chapter {chapter_no + 1}"
            cur_paras.append(
                ParagraphNode(
                    book_id=resolved_book_id,
                    chapter_no=chapter_no + 1,
                    section_no=cur_section,
                    para_id=_build_para_id(slug, chapter_no + 1, cur_section, len(cur_paras) + 1),
                    text=txt,
                    char_len=len(txt),
                )
            )
            cur_raw_parts.append(txt)
        if in_gutenberg_footer:
            break

    flush_chapter()

    return ParsedBook(
        book_id=resolved_book_id,
        title=resolved_title,
        author=resolved_author,
        source_path=str(path),
        chapters=chapters,
    )


def _decode_txt_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    best = from_bytes(raw).best()
    if best is not None:
        return str(best)
    return raw.decode("gb18030", errors="replace")


def _join_wrapped_lines(lines: list[str]) -> str:
    if not lines:
        return ""
    buf = lines[0]
    for nxt in lines[1:]:
        if not buf:
            buf = nxt
            continue
        if re.search(r"[\u4e00-\u9fff]$", buf) and re.match(r"^[\u4e00-\u9fff]", nxt):
            buf += nxt
        else:
            buf += " " + nxt
    return _clean_text(buf)


def parse_txt(
    file_path: str | Path,
    book_id: Optional[str] = None,
    title: Optional[str] = None,
    author: Optional[str] = None,
) -> ParsedBook:
    path = Path(file_path)
    text = _strip_gutenberg_markers(_decode_txt_bytes(path.read_bytes()))
    resolved_title = title or path.stem
    resolved_book_id = book_id or _slugify(path.stem).lower()
    slug = _slugify(resolved_book_id)

    # 先按行切出段落与显式标题，避免同一空行块把多行标题混成正文
    items: list[tuple[str, str]] = []
    para_lines: list[str] = []

    def flush_para_lines() -> None:
        nonlocal para_lines
        if para_lines:
            joined = _join_wrapped_lines(para_lines)
            if joined:
                items.append(("para", joined))
            para_lines = []

    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if not ln:
            flush_para_lines()
            continue
        if _is_chapter_heading(ln):
            flush_para_lines()
            items.append(("chapter", _clean_text(ln)))
            continue
        if _is_txt_section_heading(ln, in_para=bool(para_lines)):
            flush_para_lines()
            items.append(("section", _clean_text(ln)))
            continue
        if ln.lower() in {"contents", "table of contents", "目录", "introduction and plan of the work."}:
            flush_para_lines()
            kind = "toc" if ln.lower() in {"contents", "table of contents", "目录"} else "chapter"
            items.append((kind, _clean_text(ln)))
            continue
        para_lines.append(ln)
    flush_para_lines()

    chapters: list[ParsedChapter] = []
    cur_title = ""
    cur_section = 1
    cur_paras: list[ParagraphNode] = []
    cur_raw_parts: list[str] = []
    chapter_no = 0
    in_toc = False
    last_toc_chapter_title = ""
    seen_toc_chapters: set[str] = set()

    def flush_chapter() -> None:
        nonlocal cur_title, cur_section, cur_paras, cur_raw_parts, chapter_no
        if cur_paras:
            chapter_no += 1
            fixed: list[ParagraphNode] = []
            for idx, p in enumerate(cur_paras, start=1):
                fixed.append(
                    ParagraphNode(
                        book_id=resolved_book_id,
                        chapter_no=chapter_no,
                        section_no=p.section_no,
                        para_id=_build_para_id(slug, chapter_no, p.section_no, idx),
                        text=p.text,
                        char_len=len(p.text),
                    )
                )
            chapters.append(
                ParsedChapter(
                    chapter_no=chapter_no,
                    chapter_title=cur_title or f"第 {chapter_no} 章",
                    raw_text="\n".join(cur_raw_parts),
                    paragraphs=fixed,
                )
            )
        cur_title = ""
        cur_section = 1
        cur_paras = []
        cur_raw_parts = []

    for kind, content in items:
        if kind == "toc":
            in_toc = True
            last_toc_chapter_title = ""
            seen_toc_chapters.clear()
            continue

        if in_toc:
            if kind == "chapter":
                norm_chap = content.lower()
                if norm_chap in seen_toc_chapters:
                    # 目录中已出现过的章节标题再次出现，说明正式进入正文
                    in_toc = False
                    if cur_paras:
                        flush_chapter()
                    cur_title = content
                    cur_section = 1
                    cur_raw_parts.append(content)
                    continue
                seen_toc_chapters.add(norm_chap)
                last_toc_chapter_title = content
                continue
            # 遇到非全大写、非目录页码行的真实正文段落（含短章句子 >=20 字带句末标点）即脱离 TOC
            is_body_para = (
                kind == "para"
                and not content.isupper()
                and not _is_boilerplate_text(content)
                and not _TXT_TOC_PAGE_RE.search(content)
                and (
                    len(content) >= 180
                    or (len(content) >= 20 and bool(re.search(r"[。！？.!?]", content)))
                )
            )
            if is_body_para:
                in_toc = False
                if cur_paras:
                    flush_chapter()
                cur_title = last_toc_chapter_title or f"Chapter {chapter_no + 1}"
                cur_section = 1
                cur_raw_parts.append(cur_title)
            else:
                continue

        if kind == "chapter":
            if cur_paras:
                flush_chapter()
            cur_title = content
            cur_section = 1
            cur_raw_parts.append(content)
            continue

        if kind == "section":
            if cur_paras:
                cur_section += 1
            cur_raw_parts.append(content)
            continue

        if len(content) < 4 or _is_boilerplate_text(content):
            continue
        if re.fullmatch(r"[\*\-_—\s\d\.]+", content):
            continue
        if not cur_title:
            cur_title = f"Chapter {chapter_no + 1}"
        cur_paras.append(
            ParagraphNode(
                book_id=resolved_book_id,
                chapter_no=chapter_no + 1,
                section_no=cur_section,
                para_id=_build_para_id(slug, chapter_no + 1, cur_section, len(cur_paras) + 1),
                text=content,
                char_len=len(content),
            )
        )
        cur_raw_parts.append(content)

    flush_chapter()
    return ParsedBook(
        book_id=resolved_book_id,
        title=resolved_title,
        author=author or "",
        source_path=str(path),
        chapters=chapters,
    )


def parse_book(
    file_path: str | Path,
    book_id: Optional[str] = None,
    title: Optional[str] = None,
    author: Optional[str] = None,
) -> ParsedBook:
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"找不到电子书文件: {path}")
    suffix = path.suffix.lower()
    if suffix == ".epub":
        return parse_epub(path, book_id=book_id, title=title, author=author)
    if suffix == ".txt":
        return parse_txt(path, book_id=book_id, title=title, author=author)
    raise ValueError(f"暂不支持的格式 {suffix}，当前仅支持规范 EPUB / TXT")


def ingest_book_to_db(
    engine: Engine,
    parsed_book: ParsedBook,
    task_id: str,
    parser_version: str,
    copyright_policy: CopyrightPolicy = CopyrightPolicy.RESTRICTED_SANDBOX,
    chapters_filter: Optional[set[int]] = None,
    preserve_existing_metadata: bool = False,
) -> list[dict[str, Any]]:
    """幂等写入图书、段落与章节 Key_parse 缓存记录。"""
    upsert_book(
        engine=engine,
        book_id=parsed_book.book_id,
        title=parsed_book.title,
        author=parsed_book.author,
        copyright_policy=copyright_policy,
        source_path=parsed_book.source_path,
        total_chapters=len(parsed_book.chapters),
        preserve_existing_metadata=preserve_existing_metadata,
    )
    upsert_book_chapters(engine, parsed_book)

    results: list[dict[str, Any]] = []
    for ch in parsed_book.chapters:
        if chapters_filter is not None and ch.chapter_no not in chapters_filter:
            continue
        k_parse = compute_key_parse(ch.raw_text, parser_version)
        stored = get_chapter_task(engine, task_id, ch.chapter_no)
        if stored is not None and stored.get("key_parse") == k_parse:
            results.append(
                {
                    "chapter_no": ch.chapter_no,
                    "chapter_title": ch.chapter_title,
                    "para_count": len(ch.paragraphs),
                    "key_parse": k_parse,
                    "cache_hit": True,
                }
            )
            continue

        replace_chapter_paragraphs(
            engine, parsed_book.book_id, ch.chapter_no, ch.paragraphs
        )
        upsert_chapter_task(
            engine=engine,
            task_id=task_id,
            book_id=parsed_book.book_id,
            chapter_no=ch.chapter_no,
            status="PARSED",
            key_parse=k_parse,
        )
        results.append(
            {
                "chapter_no": ch.chapter_no,
                "chapter_title": ch.chapter_title,
                "para_count": len(ch.paragraphs),
                "key_parse": k_parse,
                "cache_hit": False,
            }
        )
    return results

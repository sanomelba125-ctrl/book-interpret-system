# -*- coding: utf-8 -*-
"""小节核心事实（Keyfacts）提取器，强制绑定真实 para_id 与 <=100 字原文短引文。"""
import re
from collections import defaultdict
from typing import Literal, Optional

from pydantic import BaseModel, Field

from core.llm_client import LLMClient
from core.schemas import KeyfactItem, ParagraphNode, TokenUsageRecord, truncate_quote
from pipeline.parser import ParsedChapter

INFO_SIGNAL_RE = re.compile(
    r"(?:\d{2,4}|%|percent|times|division|labour|labor|capital|value|price|market|"
    r"因为|因此|表明|提出|指出|增长|倍|年|万元|亿元|核心|关键|原则|导致)",
    re.IGNORECASE,
)


class _RawKeyfact(BaseModel):
    statement: str
    para_ids: list[str] = Field(default_factory=list)
    quote_snippet: str = ""


class _KeyfactsResponse(BaseModel):
    items: list[_RawKeyfact] = Field(default_factory=list)


def slice_section_paragraphs(
    paragraphs: list[ParagraphNode], max_chars: int = 3200
) -> list[list[ParagraphNode]]:
    """按小节内段落边界切分文本窗，避免截断完整段落。"""
    slices: list[list[ParagraphNode]] = []
    cur: list[ParagraphNode] = []
    cur_len = 0
    for p in paragraphs:
        p_len = len(p.text) + len(p.para_id) + 12
        if cur and cur_len + p_len > max_chars:
            slices.append(cur)
            cur = [p]
            cur_len = p_len
        else:
            cur.append(p)
            cur_len += p_len
    if cur:
        slices.append(cur)
    return slices


def _extract_slice_offline(
    chapter_no: int,
    section_no: int,
    slice_idx: int,
    paras: list[ParagraphNode],
    max_items: int = 3,
) -> list[KeyfactItem]:
    scored: list[tuple[int, ParagraphNode]] = []
    for p in paras:
        hits = len(INFO_SIGNAL_RE.findall(p.text))
        length_bonus = 2 if 40 <= len(p.text) <= 500 else 1
        scored.append((hits * 3 + length_bonus, p))

    scored.sort(key=lambda x: x[0], reverse=True)
    picked = [p for _, p in scored[:max_items]]
    # 恢复原阅读顺序
    order_map = {p.para_id: idx for idx, p in enumerate(paras)}
    picked.sort(key=lambda p: order_map[p.para_id])

    items: list[KeyfactItem] = []
    for idx, p in enumerate(picked, start=1):
        # 取首句或前 80 字作为要点陈述
        first_sent = re.split(r"(?<=[。！？\.\!\?])\s*", p.text.strip())[0]
        stmt = truncate_quote(first_sent or p.text, 95)
        items.append(
            KeyfactItem(
                fact_id=f"C{chapter_no:02d}_S{section_no:02d}_B{slice_idx}_K{idx:02d}",
                section_no=section_no,
                statement=stmt,
                para_ids=[p.para_id],
                quote_snippet=truncate_quote(p.text, 100),
            )
        )
    return items


def _ground_llm_items(
    raw_items: list[_RawKeyfact],
    slice_paras: list[ParagraphNode],
    chapter_no: int,
    section_no: int,
    slice_idx: int,
) -> list[KeyfactItem]:
    """Python 后置强校验：剔除模型虚构的 para_id，并从真实原文回填 <=100 字短引文。"""
    para_map = {p.para_id: p.text for p in slice_paras}
    fallback_para = slice_paras[0]
    grounded: list[KeyfactItem] = []

    for idx, raw in enumerate(raw_items, start=1):
        valid_pids = [pid for pid in raw.para_ids if pid in para_map]
        if not valid_pids:
            valid_pids = [fallback_para.para_id]

        primary_text = para_map[valid_pids[0]]
        quote = raw.quote_snippet.strip()
        # 若模型引文不在真实原段落内，直接回填原段落截断引文
        if not quote or quote not in primary_text:
            quote = truncate_quote(primary_text, 100)
        else:
            quote = truncate_quote(quote, 100)

        grounded.append(
            KeyfactItem(
                fact_id=f"C{chapter_no:02d}_S{section_no:02d}_B{slice_idx}_K{idx:02d}",
                section_no=section_no,
                statement=raw.statement.strip(),
                para_ids=valid_pids,
                quote_snippet=quote,
            )
        )
    return grounded


def extract_chapter_keyfacts(
    chapter: ParsedChapter,
    llm_client: Optional[LLMClient] = None,
    model: Optional[str] = None,
    mode: Literal["auto", "llm", "live", "offline"] = "auto",
    max_slice_chars: int = 3200,
    allow_fallback: bool = True,
    reasoning_effort: Optional[str] = None,
) -> tuple[list[KeyfactItem], list[TokenUsageRecord]]:
    """提取整章 Keyfacts，支持 LLM 强模型抽取与离线规则抽取双模式。"""
    use_llm = mode in ("llm", "live") or (
        mode == "auto" and llm_client is not None and llm_client.is_configured
    )

    by_section: dict[int, list[ParagraphNode]] = defaultdict(list)
    for p in chapter.paragraphs:
        by_section[p.section_no].append(p)

    all_items: list[KeyfactItem] = []
    usages: list[TokenUsageRecord] = []

    system_prompt = (
        "你是严谨的图书事实抽取助手。请根据提供的带坐标原文段落，提取 2～4 条核心事实（Keyfacts）。"
        "必须严格输出 JSON：{\"items\": [{\"statement\": \"...\", \"para_ids\": [\"...\"], \"quote_snippet\": \"...\"}]}。"
        "要求：para_ids 必须原样引用输入中的段落 ID，quote_snippet 必须摘自对应原文且不超过 100 字。"
    )

    for sec_no in sorted(by_section.keys()):
        sec_paras = by_section[sec_no]
        slices = slice_section_paragraphs(sec_paras, max_chars=max_slice_chars)
        for s_idx, sl in enumerate(slices, start=1):
            if not use_llm:
                all_items.extend(
                    _extract_slice_offline(chapter.chapter_no, sec_no, s_idx, sl)
                )
                continue

            assert llm_client is not None
            context = "\n".join(f"[{p.para_id}] {p.text}" for p in sl)
            user_prompt = (
                f"章节：{chapter.chapter_title}（第 {chapter.chapter_no} 章，第 {sec_no} 节，片段 {s_idx}）\n"
                f"原文段落如下：\n{context}"
            )
            parsed_resp, usage = llm_client.chat_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_model=_KeyfactsResponse,
                model=model,
                stage="keyfacts",
                allow_fallback=allow_fallback,
                reasoning_effort=reasoning_effort,
            )
            usages.append(usage)
            all_items.extend(
                _ground_llm_items(
                    parsed_resp.items, sl, chapter.chapter_no, sec_no, s_idx
                )
            )

    return all_items, usages

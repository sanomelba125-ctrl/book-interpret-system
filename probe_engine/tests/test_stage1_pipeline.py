# -*- coding: utf-8 -*-
"""阶段一（Day 2–Day 3）全链路测试：EPUB/TXT 解析、LLM 容错、Keyfacts 落地、ChromaDB 检索。"""
import sys
from pathlib import Path
from types import SimpleNamespace

from ebooklib import epub

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import BASE_DIR
from core.db import build_engine, init_db
from core.llm_client import LLMClient
from core.schemas import CopyrightPolicy, KeyfactItem
from pipeline.keyfacts import extract_chapter_keyfacts
from pipeline.parser import ingest_book_to_db, parse_book
from pipeline.retriever import BookVectorStore, LocalNgramEmbedder


def _build_synthetic_chinese_epub(path: Path) -> None:
    book = epub.EpubBook()
    book.set_identifier("cn_probe_001")
    book.set_title("测试中文社科书")
    book.set_language("zh")
    book.add_author("测试作者")

    cover = epub.EpubHtml(title="封面", file_name="cover.xhtml", lang="zh")
    cover.content = "<html><body><h1>封面</h1><p>测试中文社科书</p></body></html>"

    c1 = epub.EpubHtml(title="第一章", file_name="chap1.xhtml", lang="zh")
    c1.content = (
        "<html><body>"
        "<h1>第一章 分工与市场规模</h1>"
        "<h3>第一节 制针工场的效率</h3>"
        "<p>在制针工场中，将工序拆分为18道独立操作后<sup>[1]</sup>，人均日产量提升至4800枚。</p>"
        "<p>分工通过提升熟练度、减少工序切换时间以及催生专用机械来提高劳动生产率。</p>"
        "<h3>第二节 交换倾向</h3>"
        "<p>交换倾向促使人类形成社会合作，并受限于市场范围的大小。</p>"
        "</body></html>"
    )

    c2 = epub.EpubHtml(title="第二章", file_name="chap2.xhtml", lang="zh")
    c2.content = (
        "<html><body>"
        "<h1>第二章 资本积累与复利</h1>"
        "<p>1965年巴菲特接管伯克希尔哈撒韦时，公司仍是一家困境中的纺织企业。</p>"
        "<p>长期资本配置强调安全边际与护城河，避免盲目高频交易。</p>"
        "</body></html>"
    )

    for item in (cover, c1, c2):
        book.add_item(item)
    book.toc = (c1, c2)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", cover, c1, c2]
    epub.write_epub(str(path), book)


def test_parse_synthetic_chinese_epub_and_txt_encodings(tmp_path: Path) -> None:
    epub_path = tmp_path / "cn_book.epub"
    _build_synthetic_chinese_epub(epub_path)

    parsed_epub = parse_book(epub_path, book_id="cn_social")
    assert len(parsed_epub.chapters) == 2
    assert "分工" in parsed_epub.chapters[0].chapter_title
    # 第1章有2个小节
    sec_nos = {p.section_no for p in parsed_epub.chapters[0].paragraphs}
    assert sec_nos == {1, 2}
    # 确认脚注 [1] 被清理且 para_id 唯一
    all_pids = [p.para_id for ch in parsed_epub.chapters for p in ch.paragraphs]
    assert len(all_pids) == len(set(all_pids))
    assert "[1]" not in parsed_epub.chapters[0].paragraphs[0].text

    txt_content = (
        "第一章 价值的起源\n\n"
        "第一节 劳动价值\n"
        "商品的真实价格在于取得它所付出的辛苦与麻烦。\n"
        "即使在现代市场中这一观察仍具有参考意义。\n\n"
        "第二章 资本的作用\n\n"
        "资本积累是扩充生产性劳动雇佣规模的前提条件。\n"
    )
    utf8_txt = tmp_path / "book_utf8.txt"
    utf8_txt.write_text(txt_content, encoding="utf-8")
    gbk_txt = tmp_path / "book_gb18030.txt"
    gbk_txt.write_bytes(txt_content.encode("gb18030"))

    for txt_file in (utf8_txt, gbk_txt):
        parsed = parse_book(txt_file)
        assert len(parsed.chapters) == 2
        assert parsed.chapters[0].paragraphs[0].section_no == 1
        assert "辛苦与麻烦" in parsed.chapters[0].paragraphs[0].text


def test_parse_real_gutenberg_corpus_and_ingest_cache(tmp_path: Path) -> None:
    corpus_dir = BASE_DIR / "corpus"
    wn_epub = corpus_dir / "wealth_of_nations.epub"
    wn_txt = corpus_dir / "wealth_of_nations.txt"
    bf_epub = corpus_dir / "autobiography_benjamin_franklin.epub"
    assert wn_epub.exists() and wn_txt.exists() and bf_epub.exists()

    parsed_wn = parse_book(wn_epub, book_id="wealth_of_nations")
    assert len(parsed_wn.chapters) >= 25
    wn_pids = [p.para_id for ch in parsed_wn.chapters for p in ch.paragraphs]
    assert len(wn_pids) == len(set(wn_pids))
    assert any("division of labour" in ch.chapter_title.lower() for ch in parsed_wn.chapters[:5])

    parsed_wn_txt = parse_book(wn_txt, book_id="wealth_txt")
    assert len(parsed_wn_txt.chapters) >= 25

    parsed_bf = parse_book(bf_epub, book_id="franklin_bio")
    assert len(parsed_bf.chapters) >= 15

    # 验证首次入库 + 二刷 Key_parse 幂等缓存命中
    engine = build_engine(f"sqlite:///{(tmp_path / 'ingest.db').as_posix()}")
    init_db(engine)
    r1 = ingest_book_to_db(
        engine, parsed_wn, "task_wn", "parse-v1", CopyrightPolicy.PUBLIC_DOMAIN, chapters_filter={1, 2}
    )
    assert len(r1) == 2
    assert all(item["cache_hit"] is False for item in r1)

    r2 = ingest_book_to_db(
        engine, parsed_wn, "task_wn", "parse-v1", CopyrightPolicy.PUBLIC_DOMAIN, chapters_filter={1, 2}
    )
    assert len(r2) == 2
    assert all(item["cache_hit"] is True for item in r2)


def test_llm_client_json_repair_and_keyfacts_grounding(tmp_path: Path) -> None:
    # Mock 返回带 ```json 围栏且含尾逗号的残缺 JSON + DeepSeek 缓存命中统计
    malformed_content = (
        "```json\n"
        '{"items": ['
        '{"statement": "制针工场通过18道工序分工实现人均日产4800枚。", '
        '"para_ids": ["Bcn_C01_S01_P0001", "FAKE_PARA_999"], '
        '"quote_snippet": "不存在的编造引文内容",},'
        "]}\n"
        "```"
    )
    fake_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=malformed_content))],
        usage=SimpleNamespace(
            prompt_tokens=1000,
            completion_tokens=200,
            prompt_cache_hit_tokens=600,
        ),
    )
    fake_openai = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: fake_resp))
    )
    llm = LLMClient(api_key="dummy", client=fake_openai)

    epub_path = tmp_path / "cn_kf.epub"
    _build_synthetic_chinese_epub(epub_path)
    parsed = parse_book(epub_path, book_id="cn")
    ch1 = parsed.chapters[0]
    # 替换真实 para_id 以匹配 mock 输出第一项
    real_pid = ch1.paragraphs[0].para_id
    malformed_content_2 = malformed_content.replace("Bcn_C01_S01_P0001", real_pid)
    fake_resp.choices[0].message.content = malformed_content_2

    facts, usages = extract_chapter_keyfacts(ch1, llm_client=llm, model="deepseek-flash", mode="llm")
    assert len(facts) >= 1
    assert all(isinstance(f, KeyfactItem) for f in facts)
    # 虚构的 FAKE_PARA_999 必须被剔除，且虚假引文被原文真实短引文覆盖
    assert facts[0].para_ids == [real_pid]
    assert "4800" in facts[0].quote_snippet
    assert len(facts[0].quote_snippet) <= 100
    assert usages[0].cache_hit_tokens == 600
    assert usages[0].cost_cny > 0

    # 离线模式提取同样稳定
    off_facts, off_usages = extract_chapter_keyfacts(ch1, mode="offline")
    assert len(off_facts) >= 2
    assert off_usages == []


def test_chromadb_vector_store_upsert_and_filtered_search(tmp_path: Path) -> None:
    epub_path = tmp_path / "cn_vec.epub"
    _build_synthetic_chinese_epub(epub_path)
    parsed = parse_book(epub_path, book_id="cn_vec")
    all_paras = [p for ch in parsed.chapters for p in ch.paragraphs]

    store = BookVectorStore(
        persist_dir=tmp_path / "chroma",
        collection_name="test_paras",
        embedder=LocalNgramEmbedder(dim=384),
    )
    store.index_paragraphs(all_paras)
    first_count = store.count()
    # 重复写入同一批 para_id 必须幂等
    store.index_paragraphs(all_paras)
    assert store.count() == first_count

    hits_c1 = store.search("制针工场 18道工序 4800枚", top_k=3, book_id="cn_vec", chapter_no=1)
    assert len(hits_c1) >= 1
    assert all(h["chapter_no"] == 1 for h in hits_c1)
    assert "4800" in hits_c1[0]["text"]

    hits_c2 = store.search("1965年 巴菲特 伯克希尔 纺织", top_k=3, book_id="cn_vec", chapter_no=2)
    assert len(hits_c2) >= 1
    assert "巴菲特" in hits_c2[0]["text"]


def test_llm_client_streaming_think_strip_and_retry_fallback() -> None:
    import httpx
    from openai import RateLimitError
    from pydantic import BaseModel

    class _MiniOut(BaseModel):
        ok: bool

    def _make_chunk(reasoning: str = "", content: str = "", finish_reason=None, usage=None):
        delta = SimpleNamespace(reasoning=reasoning, content=content)
        choices = [SimpleNamespace(delta=delta, finish_reason=finish_reason)] if (reasoning or content or finish_reason) else []
        return SimpleNamespace(choices=choices, usage=usage)

    # 1) 验证 SSE 流式分片（含 reasoning + <think> + usage）与 max 思考参数透传
    seen_kwargs: list[dict] = []

    def _stream_ok(**kw):
        seen_kwargs.append(kw)
        usage_obj = SimpleNamespace(prompt_tokens=120, completion_tokens=45, prompt_cache_hit_tokens=60)
        return iter([
            _make_chunk(reasoning="先检查输入格式"),
            _make_chunk(content="<think>内部思考</think>```json\n"),
            _make_chunk(content='{"ok": true}\n```', finish_reason="stop"),
            _make_chunk(usage=usage_obj),
        ])

    fake_stream_client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_stream_ok))
    )
    llm_stream = LLMClient(
        api_key="dummy",
        default_model="deepseek-flash",
        reasoning_effort="max",
        use_stream=True,
        min_interval_sec=0.0,
        client=fake_stream_client,
    )
    res, rec = llm_stream.chat_json("sys", "usr", _MiniOut, stage="stream_test")
    assert res.ok is True
    assert seen_kwargs[0]["reasoning_effort"] == "max"
    assert seen_kwargs[0]["stream"] is True
    assert rec.reasoning_chars == len("先检查输入格式")
    assert rec.cache_hit_tokens == 60

    # 2) 验证空正文/429 重试直至成功 + 主模型耗尽后自动切换 fallback 模型
    req = httpx.Request("POST", "https://token.sensenova.cn/v1/chat/completions")
    resp_429 = httpx.Response(429, request=req, headers={"Retry-After": "0.01"})
    calls: list[str] = []

    def _flaky_create(**kw):
        m = kw["model"]
        calls.append(m)
        if m == "deepseek-flash":
            raise RateLimitError("rate limit", response=resp_429, body=None)
        # sensenova-6.8-flash 首次返回空正文，第二次成功
        if len([c for c in calls if c == "sensenova-6.8-flash"]) == 1:
            return iter([_make_chunk(reasoning="thinking only", content="", finish_reason="length")])
        return iter([
            _make_chunk(reasoning="ok", content='{"ok": true}', finish_reason="stop"),
            _make_chunk(usage=SimpleNamespace(prompt_tokens=50, completion_tokens=10)),
        ])

    fake_flaky = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_flaky_create))
    )
    llm_fb = LLMClient(
        api_key="dummy",
        default_model="deepseek-flash",
        max_retries=2,
        min_interval_sec=0.0,
        fallback_models=["sensenova-6.8-flash"],
        client=fake_flaky,
    )
    res_fb, rec_fb = llm_fb.chat_json("sys", "usr", _MiniOut, stage="fb_test")
    assert res_fb.ok is True
    assert rec_fb.model == "sensenova-6.8-flash"
    assert rec_fb.fallback_used is True
    assert rec_fb.attempts == 4


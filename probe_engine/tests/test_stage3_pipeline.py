# -*- coding: utf-8 -*-
"""阶段三全链路验收单元测试：Track 2 外部批判核验、URL 溯源与防误判护栏、四级 Key_agg 缓存、强杀断点续跑、均衡抽样与停用词清洗。"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import BASE_DIR, ProbeSettings
from core.db import (
    build_engine,
    count_table_rows,
    get_chapter_critique_cards,
    get_chapter_task,
    init_db,
    replace_chapter_critique_cards,
    upsert_book,
)
from core.llm_client import LLMClient
from core.schemas import (
    ArgumentSkeleton,
    BlockType,
    CopyrightPolicy,
    CritiqueCard,
    EvidenceItem,
    KeyfactItem,
    ParagraphNode,
    VerdictType,
)
from eval.fault_resume_test import run_fault_resume_suite
from eval.synth_perturb import run_perturbation_benchmark
from pipeline.critic_verify import (
    ExternalEvidenceRetriever,
    adjudicate_claim,
    audit_critique_cards,
    build_critique_benchmark_claims,
    compute_evidence_relevance,
    extract_chapter_claims,
    make_card_id,
    normalize_https_url,
    reconstruct_openalex_abstract,
    run_critique_benchmark,
    validate_https_url,
    verify_chapter_claims,
)
from pipeline.graph_book import run_book_compilation
from pipeline.graph_chapter import extract_chapter_gcemb, make_block_id
from pipeline.parser import ParsedBook, ParsedChapter
from run_stage3 import run_stage3_pipeline


def _make_stage3_sample_book(book_id: str = "stage3_test_bk") -> ParsedBook:
    ch1_paras = [
        ParagraphNode(
            book_id=book_id,
            chapter_no=1,
            section_no=1,
            para_id=f"{book_id[:10]}_c1_s1_p1",
            text=(
                "Adam Smith argued that the division of labour in pin-making splits the work "
                "into about eighteen distinct operations and vastly increases productivity."
            ),
            char_len=0,
        ),
        ParagraphNode(
            book_id=book_id,
            chapter_no=1,
            section_no=1,
            para_id=f"{book_id[:10]}_c1_s1_p2",
            text=(
                "The annual labour of every nation is the fund which originally supplies it "
                "with all the necessaries and conveniencies of life."
            ),
            char_len=0,
        ),
    ]
    ch2_paras = [
        ParagraphNode(
            book_id=book_id,
            chapter_no=2,
            section_no=1,
            para_id=f"{book_id[:10]}_c2_s1_p1",
            text=(
                "This division of labour is not originally the effect of any human wisdom, "
                "but is the consequence of the propensity to truck, barter, and exchange."
            ),
            char_len=0,
        ),
    ]
    return ParsedBook(
        book_id=book_id,
        title="Stage 3 Test Book",
        author="Adam Smith",
        source_path="synthetic://stage3_test_bk",
        chapters=[
            ParsedChapter(
                chapter_no=1,
                chapter_title="CHAPTER I. OF THE DIVISION OF LABOUR.",
                raw_text="\n".join(p.text for p in ch1_paras),
                paragraphs=ch1_paras,
            ),
            ParsedChapter(
                chapter_no=2,
                chapter_title="CHAPTER II. OF EXCHANGE.",
                raw_text="\n".join(p.text for p in ch2_paras),
                paragraphs=ch2_paras,
            ),
        ],
    )


def _fake_llm_resp(payload: dict[str, Any]) -> Any:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload, ensure_ascii=False)))],
        usage=SimpleNamespace(prompt_tokens=120, completion_tokens=60, prompt_cache_hit_tokens=30),
    )


def test_1_stage3_settings_and_db_critique_cards_roundtrip(tmp_path: Path) -> None:
    settings = ProbeSettings()
    assert settings.llm_claim_reasoning_effort == "low"
    assert settings.llm_critic_reasoning_effort == "high"
    assert settings.critic_max_claims_per_chapter == 4
    assert settings.critic_max_evidences_per_claim == 4
    assert settings.critic_min_relevance_score == pytest.approx(0.18)
    assert settings.critic_http_timeout_sec == pytest.approx(12.0)

    assert settings.resolve_reasoning_effort("claim") == "low"
    assert settings.resolve_reasoning_effort("claims") == "low"
    assert settings.resolve_reasoning_effort("claim_extract") == "low"
    assert settings.resolve_reasoning_effort("critic") == "high"
    assert settings.resolve_reasoning_effort("critic_verify") == "high"
    assert settings.resolve_reasoning_effort("track2_verdict") == "high"
    assert settings.resolve_reasoning_effort("agg") == "high"

    custom = settings.model_copy(
        update={
            "critic_search_sources": " OpenAlex , Wikipedia, openalex , Crossref ",
            "llm_claim_reasoning_effort": "   ",
        }
    )
    assert custom.parsed_search_sources() == ["openalex", "wikipedia", "crossref"]
    assert custom.resolve_reasoning_effort("claim") == custom.llm_reasoning_effort
    empty_src = settings.model_copy(update={"critic_search_sources": " , , "})
    assert empty_src.parsed_search_sources() == ["wikipedia", "openalex"]

    db_path = tmp_path / "cards_rt.db"
    engine = build_engine(f"sqlite:///{db_path.as_posix()}")
    init_db(engine)
    upsert_book(engine, book_id="bk1", title="Book 1", total_chapters=1)
    cards = [
        CritiqueCard(
            card_id="Cbk1_C01_V02",
            chapter_no=1,
            claim_text="Claim 2",
            argument_skeleton=ArgumentSkeleton(premise="P2", evidence_type="历史", conclusion="C2"),
            verdict=VerdictType.INSUFFICIENT,
            reasoning="不足",
            evidences=[],
        ),
        CritiqueCard(
            card_id="Cbk1_C01_V01",
            chapter_no=1,
            claim_text="Claim 1",
            argument_skeleton=ArgumentSkeleton(premise="P1", evidence_type="学术", conclusion="C1"),
            verdict=VerdictType.SUPPORTED,
            reasoning="支持",
            evidences=[
                EvidenceItem(
                    evidence_id="E1",
                    source="wikipedia",
                    title="Division of labour",
                    url="https://en.wikipedia.org/wiki/Division_of_labour",
                    snippet="Division of labour increases productivity.",
                    relevance_score=0.85,
                )
            ],
        ),
    ]
    replace_chapter_critique_cards(engine, "t_rt", "bk1", 1, cards)
    loaded = get_chapter_critique_cards(engine, "t_rt", 1)
    assert [c.card_id for c in loaded] == ["Cbk1_C01_V01", "Cbk1_C01_V02"]
    assert loaded[0].verdict == VerdictType.SUPPORTED
    assert loaded[0].evidences[0].url == "https://en.wikipedia.org/wiki/Division_of_labour"
    assert loaded[1].verdict == VerdictType.INSUFFICIENT
    engine.dispose()


def test_2_url_normalization_openalex_abstract_and_relevance() -> None:
    assert normalize_https_url("http://doi.org/10.1000/xyz") == "https://doi.org/10.1000/xyz"
    assert normalize_https_url("http://dx.doi.org/10.1000/abc") == "https://doi.org/10.1000/abc"
    assert validate_https_url("https://en.wikipedia.org/wiki/Adam_Smith") is True
    assert validate_https_url("https://doi.org/10.1000/xyz") is True
    assert validate_https_url("http://en.wikipedia.org/wiki/Adam_Smith") is False
    assert validate_https_url("https://example.com/fake") is False
    assert validate_https_url("https://placeholder.org/test") is False
    assert validate_https_url("https://bad url with spaces") is False
    assert validate_https_url("") is False

    abstract = reconstruct_openalex_abstract(
        {"Division": [0], "of": [1], "labour": [2], "improves": [3], "productivity.": [4]}
    )
    assert abstract == "Division of labour improves productivity."
    assert reconstruct_openalex_abstract(None) == ""
    assert reconstruct_openalex_abstract({}) == ""

    skel = ArgumentSkeleton(premise="分工拆分工序", evidence_type="经济学", conclusion="提升劳动生产率")
    rel_high = compute_evidence_relevance(
        claim_text="Adam Smith argued division of labour improves productivity.",
        skeleton=skel,
        query_en="Adam Smith division of labour productivity",
        query_zh="亚当斯密 分工 劳动生产率",
        title="Division of labour - Adam Smith",
        snippet="Adam Smith showed division of labour vastly improves productivity.",
        source="openalex",
        cited_by_count=500,
    )
    rel_zero = compute_evidence_relevance(
        claim_text="Adam Smith argued division of labour improves productivity.",
        skeleton=skel,
        query_en="Adam Smith division of labour",
        query_zh="分工",
        title="Quantum Chromodynamics",
        snippet="Quarks interact via gluons under SU(3) gauge symmetry.",
        source="wikipedia",
        cited_by_count=0,
    )
    assert 0.3 <= rel_high <= 1.0
    assert rel_zero <= 0.05


def test_3_mocked_http_get_wikipedia_openalex_and_crossref_429_fallback() -> None:
    calls: list[tuple[str, dict[str, Any], dict[str, str]]] = []

    def _mock_http_get(url: str, params: dict[str, Any], headers: dict[str, str], timeout: float) -> Any:
        calls.append((url, dict(params), dict(headers)))
        req = httpx.Request("GET", url)
        if "en.wikipedia.org" in url:
            return httpx.Response(
                200,
                request=req,
                json={
                    "query": {
                        "search": [
                            {
                                "title": "Division of labour",
                                "snippet": "<span class=\"searchmatch\">Division</span> of labour &amp; pin factory.",
                            }
                        ]
                    }
                },
            )
        if "zh.wikipedia.org" in url:
            return httpx.Response(
                200,
                request=req,
                json={
                    "query": {
                        "search": [
                            {
                                "title": "劳动分工",
                                "snippet": "亚当·斯密在《国富论》中提出劳动分工提升效率。",
                            }
                        ]
                    }
                },
            )
        if "api.openalex.org" in url:
            return httpx.Response(429, request=req, json={"error": "rate limited"})
        if "api.crossref.org" in url:
            return httpx.Response(
                200,
                request=req,
                json={
                    "message": {
                        "items": [
                            {
                                "DOI": "10.1093/oseo/instance.00043218",
                                "title": ["An Inquiry into the Nature and Causes of the Wealth of Nations"],
                                "abstract": "<jats:p>Adam Smith on division of labour and pin-making.</jats:p>",
                                "is-referenced-by-count": 1200,
                            }
                        ]
                    }
                },
            )
        return httpx.Response(404, request=req)

    retriever = ExternalEvidenceRetriever(
        timeout_sec=5.0,
        user_agent="BisheBookProbe-Test/1.0",
        openalex_api_key="dummy_openalex_secret_should_not_leak",
        http_get=_mock_http_get,
        max_retries=1,
    )

    ev_en, tel_en = retriever.search_wikipedia("division of labour", lang="en", limit=2)
    assert tel_en.ok is True
    assert ev_en[0].url == "https://en.wikipedia.org/wiki/Division_of_labour"
    assert "<span" not in ev_en[0].snippet and "&amp;" not in ev_en[0].snippet

    ev_zh, tel_zh = retriever.search_wikipedia("劳动分工", lang="zh", limit=2)
    assert tel_zh.ok is True
    assert ev_zh[0].url.startswith("https://zh.wikipedia.org/wiki/")

    # 验证 OpenAlex 429 自动降级至 Crossref
    from core.schemas import ClaimCandidate
    from pipeline.critic_verify import _AdjudicationResponse

    assert "url" not in _AdjudicationResponse.model_fields

    claim = ClaimCandidate(
        claim_id="CLM_1",
        chapter_no=1,
        claim_text="Adam Smith analyzed division of labour in Wealth of Nations.",
        cited_para_ids=["p1"],
        argument_skeleton=ArgumentSkeleton(premise="分工", evidence_type="经济学", conclusion="提升效率"),
        query_en="Adam Smith division of labour",
        query_zh="亚当斯密 劳动分工",
    )
    evidences, telemetry = retriever.retrieve_for_claim(
        claim,
        sources=("wikipedia", "openalex"),
        mode="live",
        max_evidences=4,
        min_relevance=0.05,
    )
    assert any(t.source == "openalex" and not t.ok and t.status_code == 429 for t in telemetry)
    assert any(t.source == "crossref" and t.ok for t in telemetry)
    assert any(e.source == "crossref" and e.url == "https://doi.org/10.1093/oseo/instance.00043218" for e in evidences)
    assert all("User-Agent" in h and h["User-Agent"] == "BisheBookProbe-Test/1.0" for _, _, h in calls)
    assert all(e.url.startswith("https://") for e in evidences)
    for t in telemetry:
        assert "dummy_openalex_secret_should_not_leak" not in t.error
        assert "dummy_openalex_secret_should_not_leak" not in t.query


def test_4_url_provenance_and_empty_evidence_downgrade_guardrails() -> None:
    from core.schemas import ClaimCandidate
    from pipeline.critic_verify import _AdjudicationResponse

    assert "url" not in _AdjudicationResponse.model_fields

    claim = ClaimCandidate(
        claim_id="CLM_G",
        chapter_no=1,
        claim_text="某虚构作者在1723年创立了秘密协会。",
        cited_para_ids=["p1"],
        argument_skeleton=ArgumentSkeleton(premise="P", evidence_type="历史", conclusion="C"),
        query_en="fictional secret society 1723",
        query_zh="秘密协会 1723",
    )
    real_ev = EvidenceItem(
        evidence_id="E1",
        source="wikipedia",
        title="Real Article",
        url="https://en.wikipedia.org/wiki/Real_Article",
        snippet="Real snippet from API.",
        relevance_score=0.75,
    )

    # 1) LLM 即使试图输出 url 字段并引用虚构 [E99]，最终 url 仍只能来自 Python 固化的 real_ev，且 E99 被剔除
    seen_prompts: list[str] = []

    def _create_provenance(**kw: Any) -> Any:
        seen_prompts.append(kw["messages"][0]["content"])
        return _fake_llm_resp(
            {
                "verdict": "SUPPORTED",
                "reasoning": "外部证据支持该论述。",
                "cited_evidence_ids": ["[E1]", "E99_FAKE"],
                "url": "https://evil-hallucinated.example.com/fake",
            }
        )

    llm_prov = LLMClient(
        api_key="dummy",
        min_interval_sec=0.0,
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create_provenance))),
    )
    card, _, was_downgraded = adjudicate_claim(
        claim=claim,
        candidate_evidences=[real_ev],
        book_id="bk_guard",
        seq_no=1,
        mode="llm",
        llm_client=llm_prov,
    )
    assert was_downgraded is False
    assert card.verdict == VerdictType.SUPPORTED
    assert len(card.evidences) == 1
    assert card.evidences[0].evidence_id == "E1"
    assert card.evidences[0].url == "https://en.wikipedia.org/wiki/Real_Article"

    # 2) 无候选证据时直接阻断 LLM 并判 INSUFFICIENT；有候选但 LLM 仅引用虚构 E999 时，REFUTED / SUPPORTED / DISPUTED 全部强制降级
    c_nocand, nocand_usages, _ = adjudicate_claim(
        claim=claim,
        candidate_evidences=[],
        book_id="bk_guard",
        seq_no=2,
        mode="llm",
        llm_client=llm_prov,
    )
    assert nocand_usages == []
    assert c_nocand.verdict == VerdictType.INSUFFICIENT
    assert c_nocand.evidences == []

    for attempted_verdict in ("REFUTED", "SUPPORTED", "DISPUTED"):
        llm_empty = LLMClient(
            api_key="dummy",
            min_interval_sec=0.0,
            client=SimpleNamespace(
                chat=SimpleNamespace(
                    completions=SimpleNamespace(
                        create=lambda v=attempted_verdict, **kw: _fake_llm_resp(
                            {
                                "verdict": v,
                                "reasoning": f"模型主观判断 {v}。",
                                "cited_evidence_ids": ["E999"],
                            }
                        )
                    )
                )
            ),
        )
        c_down, _, downgraded = adjudicate_claim(
            claim=claim,
            candidate_evidences=[real_ev],
            book_id="bk_guard",
            seq_no=2,
            mode="llm",
            llm_client=llm_empty,
        )
        assert downgraded is True
        assert c_down.verdict == VerdictType.INSUFFICIENT
        assert "自动降级" in c_down.reasoning
        assert c_down.evidences == []


def test_5_make_card_id_length_limit_for_long_book_id() -> None:
    long_book_id = "very_long_book_identifier_" + "a" * 34
    assert len(long_book_id) == 60
    cid = make_card_id(long_book_id, 12, 9)
    assert len(cid) <= 64
    assert cid.startswith("Cvery_long_book_identifier_")


def test_6_offline_extract_claims_ignores_external_extension_and_audit_passes() -> None:
    book = _make_stage3_sample_book("claim_iso")
    ch1 = book.chapters[0]
    p1 = ch1.paragraphs[0]
    kfs = [
        KeyfactItem(
            fact_id="KF1",
            section_no=1,
            statement="Adam Smith argued that the division of labour in pin-making splits work into eighteen operations.",
            para_ids=[p1.para_id],
            quote_snippet=p1.text[:80],
        )
    ]
    from core.schemas import InterpretationBlock

    blocks = [
        InterpretationBlock(
            block_id=make_block_id("claim_iso", 1, 1),
            chapter_no=1,
            seq_no=1,
            block_type=BlockType.BOOK_CONTENT,
            content="Adam Smith argued that the division of labour in pin-making splits work into eighteen operations.",
            cited_para_ids=[p1.para_id],
            short_quotes=[p1.text[:60]],
        ),
        InterpretationBlock(
            block_id=make_block_id("claim_iso", 1, 2),
            chapter_no=1,
            seq_no=2,
            block_type=BlockType.EXTERNAL_EXTENSION,
            content="ZEBRA_UNIQUE_EXT_MARKER: Quantum computing and Martian trade guilds will dominate 2099.",
            cited_para_ids=[],
            short_quotes=[],
        ),
    ]
    claims, usages = extract_chapter_claims(ch1, kfs, blocks=blocks, max_claims=4, mode="offline")
    assert usages == []
    assert 1 <= len(claims) <= 4
    valid_pids = {p.para_id for p in ch1.paragraphs}
    for c in claims:
        assert "ZEBRA_UNIQUE_EXT_MARKER" not in c.claim_text
        assert set(c.cited_para_ids).issubset(valid_pids)

    res = verify_chapter_claims(chapter=ch1, keyfacts=kfs, blocks=blocks, mode="offline")
    audit = res["audit"]
    assert audit.passed is True
    assert audit.refuted_without_evidence == 0
    assert audit.unverified_url_count == 0
    assert audit.non_https_url_count == 0
    assert audit.max_card_id_len <= 64
    assert len(res["cards"]) >= 1


def test_7_four_level_key_agg_caching_and_invalidation(tmp_path: Path) -> None:
    book = _make_stage3_sample_book("agg_cache_bk")
    db_path = tmp_path / "agg_cache.db"
    gcemb_path = tmp_path / "gcemb_agg.json"
    settings = ProbeSettings(database_url=f"sqlite:///{db_path.as_posix()}")
    engine = build_engine(settings.database_url)
    init_db(engine)

    llm_stages: list[str] = []
    http_calls = {"n": 0}

    def _mock_http_get(url: str, params: dict[str, Any], headers: dict[str, str], timeout: float) -> Any:
        http_calls["n"] += 1
        req = httpx.Request("GET", url)
        if "en.wikipedia.org" in url:
            return httpx.Response(
                200,
                request=req,
                json={
                    "query": {
                        "search": [
                            {
                                "title": "Division of labour",
                                "snippet": "Adam Smith division of labour pin-making eighteen operations.",
                            }
                        ]
                    }
                },
            )
        return httpx.Response(200, request=req, json={"results": []})

    retriever = ExternalEvidenceRetriever(http_get=_mock_http_get, max_retries=1)

    def _mock_llm_create(**kw: Any) -> Any:
        sys_txt = kw["messages"][0]["content"] + "\n" + kw["messages"][1]["content"]
        if "图书事实抽取助手" in sys_txt:
            llm_stages.append("keyfacts")
            is_c1 = "第 1 章" in sys_txt
            ch = book.chapters[0] if is_c1 else book.chapters[1]
            p = ch.paragraphs[0]
            return _fake_llm_resp(
                {
                    "items": [
                        {
                            "statement": "Adam Smith showed division of labour increases productivity." if is_c1 else "Division of labour arises from propensity to exchange.",
                            "para_ids": [p.para_id],
                            "quote_snippet": p.text[:60],
                        }
                    ]
                }
            )
        if "知识图谱概念抽取助手" in sys_txt:
            llm_stages.append("gcemb")
            is_c1 = "第 1 章" in sys_txt
            p = (book.chapters[0] if is_c1 else book.chapters[1]).paragraphs[0]
            return _fake_llm_resp(
                {
                    "items": [
                        {
                            "concept": "division of labour" if is_c1 else "exchange",
                            "aliases": ["分工"] if is_c1 else ["交换"],
                            "first_para_id": p.para_id,
                            "brief_def": "Core concept.",
                        }
                    ]
                }
            )
        if "图书解读质检员" in sys_txt:
            llm_stages.append("eval")
            ch_no = 1 if "C01_" in sys_txt or "第 1 章" in sys_txt else 2
            bid = make_block_id(book.book_id, ch_no, 1)
            fid = f"C0{ch_no}_S01_B1_K01"
            return _fake_llm_resp(
                {
                    "error_spans": [],
                    "fact_alignments": [{"fact_id": fid, "covered": True, "matched_block_ids": [bid]}],
                }
            )
        if "双源图书精读编译助手" in sys_txt:
            llm_stages.append("gen")
            is_c1 = "第 1 章" in sys_txt
            ch = book.chapters[0] if is_c1 else book.chapters[1]
            p = ch.paragraphs[0]
            return _fake_llm_resp(
                {
                    "blocks": [
                        {
                            "block_type": "BOOK_CONTENT",
                            "content": p.text,
                            "cited_para_ids": [p.para_id],
                            "short_quotes": [p.text[:60]],
                            "recall_links": [],
                        },
                        {
                            "block_type": "EXTERNAL_EXTENSION",
                            "content": "书外历史背景对照。",
                            "cited_para_ids": [],
                            "short_quotes": [],
                            "recall_links": [],
                        },
                    ]
                }
            )
        if "cited_evidence_ids" in sys_txt or "批判" in sys_txt or "verdict" in sys_txt:
            llm_stages.append("critic")
            return _fake_llm_resp(
                {
                    "verdict": "SUPPORTED",
                    "reasoning": "外部维基百科文献（Wikipedia）明确记载并支持该核心论断。",
                    "cited_evidence_ids": ["E1"],
                }
            )
        llm_stages.append("claim")
        is_c1 = "第 1 章" in sys_txt or book.chapters[0].paragraphs[0].para_id in sys_txt
        p = (book.chapters[0] if is_c1 else book.chapters[1]).paragraphs[0]
        return _fake_llm_resp(
            {
                "claims": [
                    {
                        "claim_text": "Adam Smith analyzed division of labour." if is_c1 else "Propensity to exchange drives division of labour.",
                        "cited_para_ids": [p.para_id],
                        "premise": "分工提升效率",
                        "evidence_type": "经济学",
                        "conclusion": "生产力增加",
                        "query_en": "Adam Smith division of labour",
                        "query_zh": "亚当斯密 劳动分工",
                    }
                ]
            }
        )

    mock_llm = LLMClient(
        api_key="dummy",
        min_interval_sec=0.0,
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_mock_llm_create))),
    )

    # Pass 1: full execution
    r1 = run_book_compilation(
        parsed_book=book,
        engine=engine,
        settings=settings,
        task_id="t_agg_cache",
        mode="llm",
        critic_mode="llm",
        llm_client=mock_llm,
        retriever=retriever,
        enable_track2=True,
        gcemb_path=gcemb_path,
    )
    assert all(ch["status"] == "COMPLETED" for ch in r1["chapters"])
    assert r1["critic_audit"].passed is True
    assert len(r1["all_critique_cards"]) >= 2
    t_ch1 = get_chapter_task(engine, "t_agg_cache", 1)
    assert t_ch1 is not None
    assert all(len(t_ch1[k]) == 64 for k in ("key_parse", "key_gen", "key_eval", "key_agg"))
    counts_p1 = count_table_rows(engine, "t_agg_cache")

    # Pass 2: SKIP_ALL -> 0 LLM calls, 0 HTTP calls, identical DB counts
    llm_stages.clear()
    http_calls["n"] = 0
    r2 = run_book_compilation(
        parsed_book=book,
        engine=engine,
        settings=settings,
        task_id="t_agg_cache",
        mode="llm",
        critic_mode="llm",
        llm_client=mock_llm,
        retriever=retriever,
        enable_track2=True,
        gcemb_path=gcemb_path,
    )
    assert llm_stages == []
    assert http_calls["n"] == 0
    for ch in r2["chapters"]:
        assert ch["status"] == "COMPLETED_CACHED"
        assert ch["cache_hits"] == {"parse": True, "gen": True, "eval": True, "agg": True}
    assert count_table_rows(engine, "t_agg_cache") == counts_p1

    # Pass 3: Bump agg_prompt_version -> RUN_AGG (skips parse/gen/eval, runs Track 2 only!)
    settings_agg_bump = settings.model_copy(update={"agg_prompt_version": "agg-v2"})
    llm_stages.clear()
    http_calls["n"] = 0
    r3 = run_book_compilation(
        parsed_book=book,
        engine=engine,
        settings=settings_agg_bump,
        task_id="t_agg_cache",
        mode="llm",
        critic_mode="llm",
        llm_client=mock_llm,
        retriever=retriever,
        enable_track2=True,
        gcemb_path=gcemb_path,
    )
    for ch in r3["chapters"]:
        assert ch["cache_hits"] == {"parse": True, "gen": True, "eval": True, "agg": False}
    assert "gen" not in llm_stages
    assert "eval" not in llm_stages
    assert "critic" in llm_stages
    assert http_calls["n"] > 0
    assert count_table_rows(engine, "t_agg_cache") == counts_p1

    # Pass 4: Bump eval_prompt_version -> RUN_EVAL (runs eval + agg, skips gen)
    settings_eval_bump = settings_agg_bump.model_copy(update={"eval_prompt_version": "eval-v2"})
    llm_stages.clear()
    r4 = run_book_compilation(
        parsed_book=book,
        engine=engine,
        settings=settings_eval_bump,
        task_id="t_agg_cache",
        mode="llm",
        critic_mode="llm",
        llm_client=mock_llm,
        retriever=retriever,
        enable_track2=True,
        gcemb_path=gcemb_path,
    )
    for ch in r4["chapters"]:
        assert ch["cache_hits"]["parse"] is True
        assert ch["cache_hits"]["gen"] is True
        assert ch["cache_hits"]["eval"] is False
        assert ch["cache_hits"]["agg"] is False
    assert "gen" not in llm_stages
    assert "eval" in llm_stages
    assert "critic" in llm_stages
    engine.dispose()


def test_8_balanced_live_limit_and_franklin_gcemb_stopwords() -> None:
    report = run_perturbation_benchmark(mode="offline", live_limit=8)
    assert report.total == 8
    assert report.positives == 4
    assert report.negatives == 4
    assert set(report.by_type.keys()) == {
        "NUMBER_MUTATION",
        "YEAR_MUTATION",
        "ATTRIBUTION_MUTATION",
        "UNSUPPORTED_EXTRAPOLATION",
        "CLEAN",
    }
    assert report.by_type["CLEAN"]["total"] == 4

    franklin_ch = ParsedChapter(
        chapter_no=1,
        chapter_title="I. ANCESTRY AND EARLY YOUTH IN BOSTON",
        raw_text="Franklin narrative.",
        paragraphs=[
            ParagraphNode(
                book_id="franklin_bio",
                chapter_no=1,
                section_no=1,
                para_id="fb_p1",
                text=(
                    "He said he took a well deserved rest after many years; he made his way "
                    "and came to Philadelphia where printing and apprentice work filled his time."
                ),
                char_len=0,
            ),
            ParagraphNode(
                book_id="franklin_bio",
                chapter_no=1,
                section_no=1,
                para_id="fb_p2",
                text=(
                    "He went and told his master they would make a fine printing shop; "
                    "he could never have thought a good apprentice would place his hand there."
                ),
                char_len=0,
            ),
        ],
    )
    entries, _ = extract_chapter_gcemb(franklin_ch, keyfacts=[], mode="offline", max_items=4)
    concepts_low = {e.concept.lower() for e in entries}
    forbidden = {"said", "took", "well", "years", "made", "came", "went", "time", "told", "good", "thought", "place", "hand"}
    assert concepts_low.isdisjoint(forbidden)


def test_9_offline_critique_benchmark_and_stratified_live_limit() -> None:
    raw_claims = build_critique_benchmark_claims()
    assert len(raw_claims) == 8
    tiers = [item["expected_verdict"] for item in raw_claims]
    assert tiers.count("SUPPORTED") == 2
    assert tiers.count("DISPUTED") == 2
    assert tiers.count("REFUTED") == 2
    assert tiers.count("INSUFFICIENT") == 2

    bench = run_critique_benchmark(mode="offline")
    assert bench["total"] == 8
    assert bench["false_refutation_on_insufficient"] == 0
    assert bench["audit"].passed is True
    assert bench["accuracy"] >= 0.75

    bench_4 = run_critique_benchmark(mode="offline", live_limit=4)
    assert bench_4["total"] == 4
    assert bench_4["false_refutation_on_insufficient"] == 0
    assert {it["expected_verdict"] for it in bench_4["items"]} == {
        "SUPPORTED",
        "DISPUTED",
        "REFUTED",
        "INSUFFICIENT",
    }


def test_10_track2_disabled_backwards_compatibility(tmp_path: Path) -> None:
    book = _make_stage3_sample_book("compat_bk")
    engine = build_engine(f"sqlite:///{(tmp_path / 'compat.db').as_posix()}")
    init_db(engine)
    settings = ProbeSettings(database_url=f"sqlite:///{(tmp_path / 'compat.db').as_posix()}")

    res = run_book_compilation(
        parsed_book=book,
        engine=engine,
        settings=settings,
        task_id="t_compat",
        mode="offline",
        enable_track2=False,
        gcemb_path=tmp_path / "gcemb_compat.json",
    )
    assert res["all_critique_cards"] == []
    for ch in res["chapters"]:
        assert set(ch["cache_hits"].keys()) == {"parse", "gen", "eval"}
    engine.dispose()


def test_11_subprocess_hard_kill_fault_resume_suite(tmp_path: Path) -> None:
    wn_epub = BASE_DIR / "corpus" / "wealth_of_nations.epub"
    assert wn_epub.exists()
    res = run_fault_resume_suite(
        epub_path=wn_epub,
        work_dir=tmp_path,
        chapters="1,2,3",
        timeout_sec=45.0,
    )
    assert res["all_passed"] is True
    assert len(res["scenarios"]) == 4
    assert all(s["passed"] for s in res["scenarios"])


def test_12_run_stage3_pipeline_offline_smoke_and_relative_db_normalization(tmp_path: Path) -> None:
    wn_epub = BASE_DIR / "corpus" / "wealth_of_nations.epub"
    db_file = tmp_path / "stage3_smoke.db"
    report_md = tmp_path / "stage3_smoke.md"
    res = run_stage3_pipeline(
        file_path=wn_epub,
        book_id="wealth_of_nations",
        chapters_arg="1,2",
        mode="offline",
        task_id="t_stage3_smoke",
        verify_resume=True,
        run_critic_bench=False,
        run_fault_test=False,
        db_url=f"sqlite:///{db_file.as_posix()}",
        gcemb_path=tmp_path / "gcemb_smoke.json",
        report_out=report_md,
    )
    assert res["critic_audit"]["passed"] is True
    assert res["resume_verification"]["pass2_llm_call_count"] == 0
    assert res["resume_verification"]["pass2_http_call_count"] == 0
    assert res["resume_verification"]["row_counts_identical"] is True
    md_txt = report_md.read_text(encoding="utf-8")
    for sec in ("## 1.", "## 2.", "## 3.", "## 4.", "## 5.", "## 6.", "## 7.", "## 8."):
        assert sec in md_txt


def test_13_audit_critique_cards_non_zh_reasoning_and_origin_year_compat() -> None:
    from core.schemas import ClaimCandidate, CritiqueAuditSummary
    import inspect
    import pipeline.critic_verify as cv_mod

    # 1. 确认检索模块无 ThreadPool / asyncio 并发调用
    src_text = inspect.getsource(cv_mod.ExternalEvidenceRetriever)
    assert "ThreadPool" not in src_text and "asyncio" not in src_text

    # 2. audit_critique_cards 非破坏性新增中文字数指标
    ev = EvidenceItem(
        evidence_id="E1",
        source="wikipedia_en",
        title="The Wealth of Nations",
        url="https://en.wikipedia.org/wiki/The_Wealth_of_Nations",
        snippet="Published in 1776 by Adam Smith.",
        relevance_score=0.9,
    )
    skel = ArgumentSkeleton(premise="p", evidence_type="e", conclusion="c")
    card_zh = CritiqueCard(
        card_id="C_ZH_01",
        chapter_no=1,
        claim_text="Smith published Wealth of Nations in 1776.",
        argument_skeleton=skel,
        verdict=VerdictType.SUPPORTED,
        reasoning="外部维基百科证据明确记载《国富论》于1776年出版，与论断一致。",
        evidences=[ev],
    )
    card_en = CritiqueCard(
        card_id="C_EN_02",
        chapter_no=1,
        claim_text="Smith published Wealth of Nations in 1776.",
        argument_skeleton=skel,
        verdict=VerdictType.SUPPORTED,
        reasoning="Wikipedia confirms Adam Smith published Wealth of Nations in 1776.",
        evidences=[ev],
    )
    audit = audit_critique_cards([card_zh, card_en], allowed_urls={ev.url})
    assert isinstance(audit, CritiqueAuditSummary)
    assert audit.passed is False
    assert audit.non_zh_reasoning_count == 1
    assert audit.non_zh_card_ids == ["C_EN_02"]
    audit_zh_only = audit_critique_cards([card_zh], allowed_urls={ev.url})
    assert audit_zh_only.passed is True
    assert audit_zh_only.non_zh_reasoning_count == 0

    # 3. 起始年份兼容性（Poor Richard's Almanac for 1736 vs starting in 1732 不得误判 REFUTED）
    retr = ExternalEvidenceRetriever()
    clm_1736 = ClaimCandidate(
        claim_id="CLM_1736",
        chapter_no=1,
        claim_text="Two pages from Poor Richard's Almanac for 1736.",
        cited_para_ids=["Bfranklin_bio_C01_S03_P0008"],
        argument_skeleton=skel,
        query_en="Poor Richard Almanac 1736 Benjamin Franklin",
    )
    evs_1736, _ = retr.retrieve_for_claim(clm_1736, mode="offline", max_evidences=4, min_relevance=0.18)
    card_1736, _, _ = adjudicate_claim(clm_1736, evs_1736, "franklin_bio", 4, mode="offline")
    assert card_1736.verdict != VerdictType.REFUTED

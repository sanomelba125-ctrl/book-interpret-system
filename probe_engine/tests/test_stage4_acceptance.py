# -*- coding: utf-8 -*-
"""阶段四全链路验收单元测试：消除 XML 解析警告、简体中文裁决约束、起始年份防误判伪、缓存历史遥测回填、Stage 4 总表生成。"""
import json
import subprocess
import sys
import warnings
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from bs4 import XMLParsedAsHTMLWarning

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import BASE_DIR
from core.db import (
    build_engine,
    init_db,
    patch_chapter_task,
    replace_chapter_blocks,
    replace_chapter_critique_cards,
    upsert_paragraphs,
)
from core.llm_client import LLMClient
from core.schemas import (
    ArgumentSkeleton,
    BlockType,
    ClaimCandidate,
    CritiqueCard,
    EvidenceItem,
    InterpretationBlock,
    ParagraphNode,
    RecallLink,
    VerdictType,
)
from pipeline.critic_verify import ExternalEvidenceRetriever, adjudicate_claim
from pipeline.parser import parse_book
from run_stage3 import run_stage3_pipeline
from run_stage4_summary import _audit_sqlite_db, generate_stage4_master_report


def test_1_parse_book_zero_xml_parsed_as_html_warning() -> None:
    wn_epub = BASE_DIR / "corpus" / "wealth_of_nations.epub"
    fb_epub = BASE_DIR / "corpus" / "autobiography_benjamin_franklin.epub"
    assert wn_epub.exists() and fb_epub.exists()

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        parse_book(wn_epub, book_id="wn_warn_chk")
        parse_book(fb_epub, book_id="fb_warn_chk")

    xml_warnings = [w for w in caught if issubclass(w.category, XMLParsedAsHTMLWarning)]
    assert xml_warnings == []


def test_2_adjudicate_claim_enforces_simplified_chinese_reasoning() -> None:
    captured_prompts: list[str] = []

    def _fake_create(**kw: Any) -> Any:
        captured_prompts.append(kw["messages"][0]["content"] + "\n" + kw["messages"][1]["content"])
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps(
                            {
                                "verdict": "SUPPORTED",
                                "reasoning": "根据外部检索文献《国富论》条目，亚当·斯密于1776年出版该书并阐述分工提升生产力。",
                                "cited_evidence_ids": ["E1"],
                            },
                            ensure_ascii=False,
                        )
                    )
                )
            ],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=40, prompt_cache_hit_tokens=0),
        )

    llm = LLMClient(
        api_key="dummy",
        min_interval_sec=0.0,
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_fake_create))),
    )
    claim = ClaimCandidate(
        claim_id="CLM_ZH",
        chapter_no=1,
        claim_text="Adam Smith published The Wealth of Nations in 1776.",
        cited_para_ids=["p1"],
        argument_skeleton=ArgumentSkeleton(premise="P", evidence_type="历史", conclusion="C"),
        query_en="Adam Smith Wealth of Nations 1776",
        query_zh="亚当斯密 国富论",
    )
    ev = EvidenceItem(
        evidence_id="E1",
        source="wikipedia_en",
        title="The Wealth of Nations",
        url="https://en.wikipedia.org/wiki/The_Wealth_of_Nations",
        snippet="Published in 1776 by Adam Smith.",
        relevance_score=0.9,
    )
    card, _, _ = adjudicate_claim(
        claim=claim,
        candidate_evidences=[ev],
        book_id="bk_zh",
        seq_no=1,
        mode="llm",
        llm_client=llm,
    )
    assert card.verdict == VerdictType.SUPPORTED
    assert len(captured_prompts) == 1
    assert "简体中文" in captured_prompts[0]


def test_3_offline_origin_year_vs_real_year_contradiction() -> None:
    retriever = ExternalEvidenceRetriever()

    # 1) "Poor Richard's Almanac for 1736" 对照 "starting in 1732" 起始年份不得误判 REFUTED
    almanac_claim = ClaimCandidate(
        claim_id="CLM_1736",
        chapter_no=1,
        claim_text="Two pages from Poor Richard's Almanac for 1736",
        cited_para_ids=["Bfranklin_bio_C01_S03_P0001"],
        argument_skeleton=ArgumentSkeleton(
            premise="Franklin published Poor Richard's Almanac",
            evidence_type="historical_biographical",
            conclusion="Two pages from Poor Richard's Almanac for 1736",
        ),
        query_en="Poor Richard's Almanack 1736 Benjamin Franklin Pennsylvania Gazette",
        query_zh="",
    )
    evs_alm, _ = retriever.retrieve_for_claim(almanac_claim, mode="offline", min_relevance=0.18)
    card_alm, _, _ = adjudicate_claim(
        claim=almanac_claim,
        candidate_evidences=evs_alm,
        book_id="franklin_bio",
        seq_no=4,
        mode="offline",
    )
    assert card_alm.verdict != VerdictType.REFUTED
    assert card_alm.verdict in (VerdictType.INSUFFICIENT, VerdictType.SUPPORTED)

    # 2) 真实年份冲突（published in 1815 vs 1776）仍必须判 REFUTED
    wrong_yr_claim = ClaimCandidate(
        claim_id="CLM_1815",
        chapter_no=1,
        claim_text="Adam Smith published The Wealth of Nations in 1815.",
        cited_para_ids=["Bwealth_of_nation_C01_S01_P0001"],
        argument_skeleton=ArgumentSkeleton(
            premise="Adam Smith authored The Wealth of Nations",
            evidence_type="historical_claim",
            conclusion="It was published in 1815",
        ),
        query_en="Adam Smith Wealth of Nations 1776",
        query_zh="",
    )
    evs_wn, _ = retriever.retrieve_for_claim(wrong_yr_claim, mode="offline", min_relevance=0.18)
    card_wn, _, _ = adjudicate_claim(
        claim=wrong_yr_claim,
        candidate_evidences=evs_wn,
        book_id="wealth_of_nations",
        seq_no=1,
        mode="offline",
    )
    assert card_wn.verdict == VerdictType.REFUTED


def test_4_run_stage3_persisted_initial_compile_telemetry_on_cached_run(tmp_path: Path) -> None:
    wn_epub = BASE_DIR / "corpus" / "wealth_of_nations.epub"
    db_file = tmp_path / "cached_tel.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    gcemb_file = tmp_path / "gcemb_tel.json"
    task_id = "t_stage4_cached_tel"

    # Pass 1: 建立缓存行
    run_stage3_pipeline(
        file_path=wn_epub,
        book_id="wealth_of_nations",
        chapters_arg="1",
        mode="offline",
        task_id=task_id,
        verify_resume=False,
        db_url=db_url,
        gcemb_path=gcemb_file,
        report_out=tmp_path / "pass1.md",
    )

    # 写入首刷历史 token_usage_json 以模拟 live 首刷落库后的缓存重跑场景
    engine = build_engine(db_url)
    try:
        patch_chapter_task(
            engine,
            task_id=task_id,
            book_id="wealth_of_nations",
            chapter_no=1,
            token_usage_json=[
                {
                    "stage": "gen",
                    "model": "sensenova-6.8-flash",
                    "prompt_tokens": 1200,
                    "cache_hit_tokens": 0,
                    "completion_tokens": 600,
                    "cost_cny": 0.0018,
                    "reasoning_chars": 400,
                    "attempts": 1,
                    "elapsed_ms": 4200.0,
                    "ttft_ms": 1100.0,
                    "fallback_used": True,
                }
            ],
            elapsed_ms=15000,
        )
    finally:
        engine.dispose()

    # Pass 2: 缓存命中 COMPLETED_CACHED，报告需自动回溯 persisted_initial_compile_telemetry
    rep2_md = tmp_path / "pass2_cached.md"
    res2 = run_stage3_pipeline(
        file_path=wn_epub,
        book_id="wealth_of_nations",
        chapters_arg="1",
        mode="offline",
        task_id=task_id,
        verify_resume=True,
        db_url=db_url,
        gcemb_path=gcemb_file,
        report_out=rep2_md,
    )
    assert res2["chapter_metrics"][0]["status"] == "COMPLETED_CACHED"
    persisted = res2.get("persisted_initial_compile_telemetry")
    assert persisted is not None
    assert persisted["detected_cached_pass1"] is True
    assert persisted["total_persisted_elapsed_ms"] == 15000
    assert persisted["usage_summary"]["total_calls"] == 1
    assert persisted["usage_summary"]["prompt_tokens"] == 1200
    assert persisted["usage_summary"]["completion_tokens"] == 600
    md_txt = rep2_md.read_text(encoding="utf-8")
    assert "已落库首刷编译历史遥测" in md_txt


def test_5_run_stage4_summary_builds_valid_json_and_md(tmp_path: Path) -> None:
    db_file = tmp_path / "s4_fixture.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    engine = build_engine(db_url)
    try:
        init_db(engine)
        patch_chapter_task(
            engine,
            task_id="stage3_live_wealth_of_nations",
            book_id="wealth_of_nations",
            chapter_no=1,
            status="COMPLETED",
            key_parse="a" * 64,
            key_gen="b" * 64,
            key_eval="c" * 64,
            key_agg="d" * 64,
            faithfulness_score=1.0,
            completeness_score=1.0,
            conciseness_ratio=0.12,
            rewrite_rounds=0,
            token_usage_json=[
                {
                    "stage": "keyfacts",
                    "model": "deepseek-flash",
                    "prompt_tokens": 800,
                    "cache_hit_tokens": 0,
                    "completion_tokens": 300,
                    "cost_cny": 0.001,
                    "reasoning_chars": 200,
                    "attempts": 1,
                    "elapsed_ms": 2000.0,
                    "ttft_ms": 500.0,
                    "fallback_used": False,
                }
            ],
            elapsed_ms=2500,
        )
    finally:
        engine.dispose()

    out_md = tmp_path / "MASTER.md"
    out_json = tmp_path / "MASTER.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(BASE_DIR / "run_stage4_summary.py"),
            "--db-url",
            db_url,
            "--out-md",
            str(out_md),
            "--out-json",
            str(out_json),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.returncode == 0, f"run_stage4_summary failed:\n{proc.stdout}\n{proc.stderr}"
    assert out_md.exists() and out_json.exists()
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert isinstance(payload, dict) and len(payload) >= 4
    md_text = out_md.read_text(encoding="utf-8")
    assert len(md_text) > 200


def _make_usage(stage: str, prompt_tokens: int = 100, completion_tokens: int = 50) -> dict[str, Any]:
    return {
        "stage": stage,
        "model": "deepseek-flash",
        "prompt_tokens": prompt_tokens,
        "cache_hit_tokens": 0,
        "completion_tokens": completion_tokens,
        "cost_cny": 0.0005,
        "reasoning_chars": 80,
        "attempts": 1,
        "elapsed_ms": 500.0,
        "ttft_ms": 120.0,
        "fallback_used": False,
    }


def test_6_stage4_summary_usage_breakdown_and_http_separation(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_file = data_dir / "probe.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    engine = build_engine(db_url)
    try:
        init_db(engine)
        patch_chapter_task(
            engine,
            task_id="stage3_live_wealth_of_nations",
            book_id="wealth_of_nations",
            chapter_no=1,
            status="COMPLETED",
            key_parse="a" * 64,
            key_gen="b" * 64,
            key_eval="c" * 64,
            key_agg="d" * 64,
            token_usage_json=[_make_usage("keyfacts"), _make_usage("gen")],
            elapsed_ms=1000,
        )
    finally:
        engine.dispose()

    # Stage 2 live: 2 compile + 2 benchmark + 3 diff_showcase = 7
    s2_compile = [_make_usage("keyfacts"), _make_usage("gen")]
    s2_bench = [_make_usage("track1_eval"), _make_usage("track1_eval")]
    s2_diffs = [_make_usage("targeted_rewrite"), _make_usage("track1_eval"), _make_usage("track1_eval")]
    (data_dir / "stage2_live_probe_report.json").write_text(
        json.dumps(
            {
                "task_id": "stage2_live_wealth_of_nations",
                "effective_mode": "live",
                "selected_chapters": 1,
                "pass1_chapters_detail": [{"chapter_no": 1, "token_usages": s2_compile}],
                "perturbation_benchmark": {
                    "mode": "live",
                    "total": 2,
                    "positives": 1,
                    "negatives": 1,
                    "tp": 1,
                    "fp": 0,
                    "tn": 1,
                    "fn": 0,
                    "precision": 1.0,
                    "recall": 1.0,
                    "f1": 1.0,
                    "false_positive_rate": 0.0,
                    "token_usages": s2_bench,
                },
                "rewrite_diff_showcase": [{"case_id": "c1", "token_usages": s2_diffs}],
                "token_usage_summary": {"records": s2_compile + s2_bench + s2_diffs},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # Stage 3 live: Pass 1 cached (0 compile HTTP), critic_benchmark has 3 LLM calls + 9 HTTP calls
    (data_dir / "stage3_live_probe_report.json").write_text(
        json.dumps(
            {
                "task_id": "stage3_live_wealth_of_nations",
                "copyright_policy": "PUBLIC_DOMAIN",
                "effective_mode": "live",
                "effective_critic_mode": "live",
                "selected_chapters": 2,
                "pass1_chapters_detail": [
                    {"chapter_no": 1, "status": "COMPLETED_CACHED", "critic_telemetry": []},
                    {"chapter_no": 2, "status": "COMPLETED_CACHED", "critic_telemetry": []},
                ],
                "critic_audit": {"total_cards": 6, "passed": True},
                "telemetry_summary": {"total_requests": 9, "ok_requests": 9},
                "critic_benchmark": {
                    "mode": "live",
                    "total": 4,
                    "correct": 3,
                    "accuracy": 0.75,
                    "false_refutation_on_insufficient": 0,
                    "token_usages": [_make_usage("track2_verdict") for _ in range(3)],
                    "telemetry": [
                        {"source": "wikipedia_en", "query": f"q{i}", "status_code": 200, "ok": True}
                        for i in range(9)
                    ],
                },
                "token_usage_summary": {
                    "records": [_make_usage("track2_verdict") for _ in range(3)]
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # Stage 4 balanced live perturb: 8 report + 11 diffs = 19 calls
    (data_dir / "stage4_live_perturb_balanced.json").write_text(
        json.dumps(
            {
                "report": {
                    "mode": "live",
                    "total": 8,
                    "positives": 4,
                    "negatives": 4,
                    "tp": 4,
                    "fp": 1,
                    "tn": 3,
                    "fn": 0,
                    "accuracy": 0.875,
                    "precision": 0.8,
                    "recall": 1.0,
                    "f1": 0.8889,
                    "false_positive_rate": 0.25,
                    "token_usages": [_make_usage("track1_eval") for _ in range(8)],
                },
                "diffs": [
                    {"case_id": "d1", "token_usages": [_make_usage("track1_eval") for _ in range(6)]},
                    {"case_id": "d2", "token_usages": [_make_usage("targeted_rewrite") for _ in range(5)]},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    master = generate_stage4_master_report(data_dir=data_dir, db_url=db_url)
    buckets = master["llm_telemetry_summary"]["buckets"]
    breakdown = master["llm_telemetry_summary"]["breakdown"]
    overall = master["llm_telemetry_summary"]["overall"]

    assert buckets["stage4_live_perturb_balanced"]["calls"] == 19
    assert buckets["stage3_live_pass1_db"]["calls"] == 2
    assert buckets["stage3_live_bench"]["calls"] == 3
    assert breakdown["compile"]["calls"] == 4  # 2 (s2) + 2 (s3 db)
    assert breakdown["benchmark"]["calls"] == 13  # 2 (s2) + 3 (s3) + 8 (s4)
    assert breakdown["diff_showcase"]["calls"] == 14  # 3 (s2) + 11 (s4)
    assert (
        breakdown["compile"]["calls"]
        + breakdown["benchmark"]["calls"]
        + breakdown["diff_showcase"]["calls"]
        == overall["calls"]
        == 31
    )

    # HTTP telemetry separation on stage3_wn_live
    t2_runs = {r["label"]: r for r in master["track2_critique_and_urls"]["runs"]}
    wn_run = t2_runs["stage3_wn_live"]
    assert wn_run["compile_http_requests"] == 0
    assert wn_run["compile_http_ok"] == 0
    assert wn_run["benchmark_http_requests"] == 9
    assert wn_run["benchmark_http_ok"] == 9

    # hypothesis_vs_empirical 无原始反引号
    for row in master["hypothesis_vs_empirical"]:
        assert "`" not in row["item"]
        assert "`" not in row["original_hypothesis"]
        assert "`" not in row["empirical_finding"]


def test_7_stage4_summary_hardened_db_invariants(tmp_path: Path) -> None:
    db_file = tmp_path / "hardened_inv.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    engine = build_engine(db_url)
    try:
        init_db(engine)
        upsert_paragraphs(
            engine,
            [
                ParagraphNode(
                    book_id="bk1",
                    chapter_no=1,
                    section_no=1,
                    para_id="Bbk1_C01_S01_P0001",
                    text="Chapter 1 real paragraph.",
                    char_len=25,
                ),
                ParagraphNode(
                    book_id="bk1",
                    chapter_no=2,
                    section_no=1,
                    para_id="Bbk1_C02_S01_P0001",
                    text="Chapter 2 real paragraph.",
                    char_len=25,
                ),
            ],
        )
        # 1) dangling cited_para_id + 3 kinds of bad recall_links (missing, forward, mismatched chapter)
        bad_block = InterpretationBlock(
            block_id="Bbk1_C02_B01",
            chapter_no=2,
            seq_no=1,
            block_type=BlockType.BOOK_CONTENT,
            content="解读内容",
            cited_para_ids=["Bbk1_C02_S01_P0001", "FAKE_PARA_404"],
            short_quotes=["Chapter 2 real paragraph."],
            recall_links=[
                RecallLink(anchor_text="ok", target_chapter_no=1, target_para_id="Bbk1_C01_S01_P0001"),
                RecallLink(anchor_text="missing", target_chapter_no=1, target_para_id="NO_SUCH_PARA"),
                RecallLink(anchor_text="forward", target_chapter_no=2, target_para_id="Bbk1_C02_S01_P0001"),
                RecallLink(anchor_text="mismatch", target_chapter_no=1, target_para_id="Bbk1_C02_S01_P0001"),
            ],
        )
        replace_chapter_blocks(engine, "stage4_live_bk1", "bk1", 2, [bad_block])

        # 2) non-INSUFFICIENT card without evidence + live card with English-only reasoning
        ev = EvidenceItem(
            evidence_id="E1",
            source="wikipedia_en",
            title="Test",
            url="https://en.wikipedia.org/wiki/Test",
            snippet="Snippet",
            relevance_score=0.8,
        )
        c_no_ev = CritiqueCard(
            card_id="Cbk1_C02_V01",
            chapter_no=2,
            claim_text="Some claim",
            argument_skeleton=ArgumentSkeleton(premise="P", evidence_type="E", conclusion="C"),
            verdict=VerdictType.SUPPORTED,
            reasoning="根据外部文献检索结果，该主张得到支持且论据充分。",
            evidences=[],
        )
        c_en_live = CritiqueCard(
            card_id="Cbk1_C02_V02",
            chapter_no=2,
            claim_text="Another claim",
            argument_skeleton=ArgumentSkeleton(premise="P", evidence_type="E", conclusion="C"),
            verdict=VerdictType.SUPPORTED,
            reasoning="E1 confirms this historical statement directly without Chinese explanation.",
            evidences=[ev],
        )
        c_zh_live = CritiqueCard(
            card_id="Cbk1_C02_V03",
            chapter_no=2,
            claim_text="Third claim",
            argument_skeleton=ArgumentSkeleton(premise="P", evidence_type="E", conclusion="C"),
            verdict=VerdictType.SUPPORTED,
            reasoning="根据外部检索条目（Wikipedia）可知，该历史事实陈述准确无误。",
            evidences=[ev],
        )
        replace_chapter_critique_cards(
            engine, "stage4_live_bk1", "bk1", 2, [c_no_ev, c_en_live, c_zh_live]
        )
        # 模拟绕过 Pydantic 护栏直接写入数据库的异常历史脏行（SUPPORTED 且无证据）
        from sqlalchemy import text as sa_text

        with engine.begin() as conn:
            conn.execute(
                sa_text(
                    "UPDATE critique_cards SET verdict = 'SUPPORTED' WHERE card_id = 'Cbk1_C02_V01'"
                )
            )
    finally:
        engine.dispose()

    audit = _audit_sqlite_db(db_file)
    inv = audit["invariants"]
    assert inv["dangling_cited_para_ids"] == 1
    assert inv["dangling_recall_target_para_ids"] == 3
    assert inv["non_insufficient_without_evidence"] == 1
    assert inv["non_zh_live_reasoning_count"] == 1
    assert inv["non_zh_card_ids"] == ["Cbk1_C02_V02"]
    assert inv["all_invariants_passed"] is False


def test_8_stage4_summary_merges_agg_v2_and_avoids_slang(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_file = data_dir / "probe.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    engine = build_engine(db_url)
    try:
        init_db(engine)
        patch_chapter_task(
            engine,
            task_id="stage3_live_wealth_of_nations",
            book_id="wealth_of_nations",
            chapter_no=1,
            status="COMPLETED",
            key_parse="a" * 64,
            key_gen="b" * 64,
            key_eval="c" * 64,
            key_agg="d" * 64,
            token_usage_json=[_make_usage("keyfacts"), _make_usage("track2_verdict")],
            elapsed_ms=2000,
        )
    finally:
        engine.dispose()

    # stage3_live_probe_report.json holds critic_benchmark (3 LLM calls, 9 HTTP calls) & legacy English card
    (data_dir / "stage3_live_probe_report.json").write_text(
        json.dumps(
            {
                "task_id": "stage3_live_wealth_of_nations",
                "copyright_policy": "PUBLIC_DOMAIN",
                "effective_mode": "live",
                "effective_critic_mode": "live",
                "selected_chapters": 2,
                "pass1_chapters_detail": [
                    {"chapter_no": 1, "status": "COMPLETED_CACHED", "critic_telemetry": []},
                ],
                "critique_cards": [
                    {
                        "card_id": "Clegacy_01",
                        "verdict": "SUPPORTED",
                        "claim_text": "Legacy claim",
                        "reasoning": "Pure English legacy reasoning.",
                        "evidences": [{"url": "https://en.wikipedia.org/wiki/Legacy"}],
                    }
                ],
                "critic_audit": {"total_cards": 1, "passed": True},
                "telemetry_summary": {"total_requests": 9, "ok_requests": 9},
                "critic_benchmark": {
                    "mode": "live",
                    "total": 4,
                    "correct": 3,
                    "accuracy": 0.75,
                    "false_refutation_on_insufficient": 0,
                    "token_usages": [_make_usage("track2_verdict") for _ in range(3)],
                    "telemetry": [
                        {"source": "wikipedia_en", "query": f"bq{i}", "status_code": 200, "ok": True}
                        for i in range(9)
                    ],
                },
                "token_usage_summary": {
                    "records": [_make_usage("track2_verdict") for _ in range(3)]
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # stage3_live_agg_v2_report.json holds refreshed all-Chinese cards (6 cards, 17 evidences, 15 URLs, 18 compile HTTP)
    (data_dir / "stage3_live_agg_v2_report.json").write_text(
        json.dumps(
            {
                "task_id": "stage3_live_wealth_of_nations",
                "copyright_policy": "PUBLIC_DOMAIN",
                "effective_mode": "live",
                "effective_critic_mode": "live",
                "selected_chapters": 2,
                "pass1_chapters_detail": [
                    {
                        "chapter_no": 1,
                        "status": "COMPLETED",
                        "critic_telemetry": [
                            {"source": "wikipedia_en", "query": f"cq1_{i}", "status_code": 200, "ok": True}
                            for i in range(9)
                        ],
                    },
                    {
                        "chapter_no": 2,
                        "status": "COMPLETED",
                        "critic_telemetry": [
                            {"source": "openalex", "query": f"cq2_{i}", "status_code": 200, "ok": True}
                            for i in range(9)
                        ],
                    },
                ],
                "critique_cards": [
                    {
                        "card_id": "Cwealth_of_nations_C02_V01",
                        "verdict": "SUPPORTED",
                        "claim_text": "Division of labour claim",
                        "reasoning": "根据外部检索条目，亚当·斯密在《国富论》中阐述了劳动分工理论。",
                        "evidences": [{"url": "https://en.wikipedia.org/wiki/Division_of_labour"}],
                    }
                ],
                "critic_audit": {
                    "total_cards": 6,
                    "verdict_counts": {"SUPPORTED": 2, "DISPUTED": 0, "REFUTED": 0, "INSUFFICIENT": 4},
                    "total_evidences": 17,
                    "unique_urls": 15,
                    "refuted_without_evidence": 0,
                    "unverified_url_count": 0,
                    "non_https_url_count": 0,
                    "passed": True,
                },
                "telemetry_summary": {"total_requests": 18, "ok_requests": 18},
                "token_usage_summary": {
                    "records": [_make_usage("track2_verdict") for _ in range(8)]
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    master = generate_stage4_master_report(data_dir=data_dir, db_url=db_url)

    # 1) LLM accounting must NOT double-count stage3_live_agg_v2_report.json (2 DB + 3 bench = 5)
    assert master["llm_telemetry_summary"]["buckets"]["stage3_live_pass1_db"]["calls"] == 2
    assert master["llm_telemetry_summary"]["buckets"]["stage3_live_bench"]["calls"] == 3
    assert master["llm_telemetry_summary"]["overall"]["calls"] == 5

    # 2) Track 2 run & sample_https_cards reflect refreshed agg_v2 + preserved benchmark HTTP
    t2_runs = {r["label"]: r for r in master["track2_critique_and_urls"]["runs"]}
    wn_run = t2_runs["stage3_wn_live"]
    assert wn_run["total_cards"] == 6
    assert wn_run["total_evidences"] == 17
    assert wn_run["unique_urls"] == 15
    assert wn_run["compile_http_requests"] == 18
    assert wn_run["compile_http_ok"] == 18
    assert wn_run["benchmark_http_requests"] == 9
    assert wn_run["benchmark_http_ok"] == 9
    assert wn_run["http_requests"] == 27

    sample_ids = [c["card_id"] for c in master["track2_critique_and_urls"]["sample_https_cards"]]
    assert sample_ids == ["Cwealth_of_nations_C02_V01"]
    assert "Clegacy_01" not in sample_ids

    # 3) No "二刷" slang in hypothesis_vs_empirical or markdown
    for row in master["hypothesis_vs_empirical"]:
        assert "二刷" not in row["original_hypothesis"]
        assert "二刷" not in row["empirical_finding"]
    md_text = Path(master["report_md"]).read_text(encoding="utf-8")
    assert "二刷" not in md_text

# -*- coding: utf-8 -*-
"""Full-Stack Audit Remediation focused unit tests covering P0-2..P0-5 & P1-6..P1-16."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import APIStatusError, BadRequestError
from pydantic import BaseModel, ValidationError
from sqlalchemy import inspect as sa_inspect, text as sa_text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api.app import create_app
from api.schemas import ChapterRefreshRequest, CompileBookRequest
from api.worker import CompileWorker, _sanitize_task_id, sanitize_error_message
from core.config import BASE_DIR, ProbeSettings
from core.db import (
    BlockRewriteDiffORM,
    CritiqueCardORM,
    InterpretationBlockORM,
    build_engine,
    count_completed_chapter_tasks,
    get_book,
    get_chapter_block_diffs,
    get_chapter_paragraphs,
    get_chapter_task,
    get_compile_job,
    init_db,
    list_book_concepts,
    patch_chapter_task,
    replace_book_concepts,
    upsert_book,
    upsert_chapter_task,
    upsert_compile_job,
)
from core.hash_cache import (
    build_chapter_hash_bundle,
    compute_key_agg,
    compute_key_eval,
    compute_key_gen,
)
from core.llm_client import EmptyLLMContentError, LLMClient, strip_json_fence
from core.schemas import (
    ArgumentSkeleton,
    BlockType,
    CopyrightPolicy,
    CritiqueCard,
    ErrorSpan,
    ErrorType,
    EvalReport,
    EvidenceItem,
    GCEMBEntry,
    InterpretationBlock,
    KeyfactItem,
    ParagraphNode,
    VerdictType,
)
from eval.benchmark_api_latency import compute_latency_stats
from eval.run_phase4_corpus_compile import (
    _compile_and_audit_book,
    _poll_task,
    check_reading_invariants,
)
from eval.run_phase4_master_report import audit_database_invariants, build_master_report
from pipeline.critic_verify import (
    ExternalEvidenceRetriever,
    audit_critique_cards,
    validate_https_url,
)
from pipeline.graph_book import run_book_compilation
from pipeline.graph_chapter import run_chapter_subgraph
from pipeline.parser import ParsedBook, ParsedChapter, ingest_book_to_db, parse_txt
from pipeline.retriever import BookVectorStore, LocalNgramEmbedder, OnlineAPIEmbedder
from pipeline.track1_eval import evaluate_chapter_blocks, rewrite_chapter_blocks


def test_p0_2_hash_cache_isolates_mode_policy_thresholds_and_track2_params() -> None:
    b_live_sb = build_chapter_hash_bundle(
        chapter_raw_text="raw text",
        parser_version="p1",
        gcemb_snapshot=[],
        gen_prompt_version="g1",
        gen_model="m1",
        eval_prompt_version="e1",
        eval_model="m2",
        agg_prompt_version="a1",
        mode="live",
        copyright_policy="RESTRICTED_SANDBOX",
    )
    b_off_sb = build_chapter_hash_bundle(
        chapter_raw_text="raw text",
        parser_version="p1",
        gcemb_snapshot=[],
        gen_prompt_version="g1",
        gen_model="m1",
        eval_prompt_version="e1",
        eval_model="m2",
        agg_prompt_version="a1",
        mode="offline",
        copyright_policy="RESTRICTED_SANDBOX",
    )
    b_live_pub = build_chapter_hash_bundle(
        chapter_raw_text="raw text",
        parser_version="p1",
        gcemb_snapshot=[],
        gen_prompt_version="g1",
        gen_model="m1",
        eval_prompt_version="e1",
        eval_model="m2",
        agg_prompt_version="a1",
        mode="live",
        copyright_policy="PUBLIC_DOMAIN",
    )
    # offline vs live and PUBLIC_DOMAIN vs RESTRICTED_SANDBOX must never collide
    assert b_live_sb.key_parse == b_off_sb.key_parse == b_live_pub.key_parse
    assert b_live_sb.key_gen != b_off_sb.key_gen
    assert b_live_sb.key_gen != b_live_pub.key_gen
    assert b_live_sb.key_eval != b_off_sb.key_eval

    # eval thresholds / max_rewrite_rounds change key_eval without altering key_gen
    k_gen = compute_key_gen("kp", [], "g1", "m1", mode="live", copyright_policy="PUBLIC_DOMAIN")
    k_eval_1 = compute_key_eval(k_gen, "e1", "m2", mode="live", faithfulness_threshold=0.85, max_rewrite_rounds=2)
    k_eval_2 = compute_key_eval(k_gen, "e1", "m2", mode="live", faithfulness_threshold=0.90, max_rewrite_rounds=2)
    k_eval_3 = compute_key_eval(k_gen, "e1", "m2", mode="live", faithfulness_threshold=0.85, max_rewrite_rounds=3)
    assert len({k_eval_1, k_eval_2, k_eval_3}) == 3

    # critic_mode / strong_model / max_claims change key_agg
    k_agg_1 = compute_key_agg(k_eval_1, "a1", ("wikipedia",), critic_mode="live", strong_model="mA", max_claims=4)
    k_agg_2 = compute_key_agg(k_eval_1, "a1", ("wikipedia",), critic_mode="offline", strong_model="mA", max_claims=4)
    k_agg_3 = compute_key_agg(k_eval_1, "a1", ("wikipedia",), critic_mode="live", strong_model="mB", max_claims=4)
    k_agg_4 = compute_key_agg(k_eval_1, "a1", ("wikipedia",), critic_mode="live", strong_model="mA", max_claims=2)
    assert len({k_agg_1, k_agg_2, k_agg_3, k_agg_4}) == 4


def test_p0_3_missing_gcemb_json_hydrates_from_db_on_chapter_refresh(tmp_path: Path) -> None:
    db_url = f"sqlite:///{(tmp_path / 'p03.db').as_posix()}"
    engine = build_engine(db_url)
    init_db(engine)
    gcemb_path = tmp_path / "gcemb_missing_test.json"
    settings = ProbeSettings(database_url=db_url)

    ch1 = ParsedChapter(
        chapter_no=1,
        chapter_title="Chapter 1",
        raw_text="Division of labour improves pin factory productivity.",
        paragraphs=[
            ParagraphNode(
                book_id="bk_p03",
                chapter_no=1,
                section_no=1,
                para_id="Bbk_p03_C01_S01_P0001",
                text="Division of labour improves pin factory productivity.",
                char_len=0,
            )
        ],
    )
    ch2 = ParsedChapter(
        chapter_no=2,
        chapter_title="Chapter 2",
        raw_text="Propensity to barter and exchange drives market expansion.",
        paragraphs=[
            ParagraphNode(
                book_id="bk_p03",
                chapter_no=2,
                section_no=1,
                para_id="Bbk_p03_C02_S01_P0001",
                text="Propensity to barter and exchange drives market expansion.",
                char_len=0,
            )
        ],
    )
    book = ParsedBook(
        book_id="bk_p03",
        title="P0-3 Book",
        author="Author",
        source_path="virtual://p03.txt",
        chapters=[ch1, ch2],
    )
    try:
        run_book_compilation(
            parsed_book=book,
            engine=engine,
            settings=settings,
            task_id="t_p03",
            copyright_policy=CopyrightPolicy.PUBLIC_DOMAIN,
            mode="offline",
            gcemb_path=gcemb_path,
            enable_track2=False,
        )
        # Seed a chapter-2 concept in DB, then delete the JSON sidecar file!
        existing = list_book_concepts(engine, "bk_p03", "t_p03")
        entries = [
            GCEMBEntry(
                concept=c["concept"],
                aliases=c["aliases"],
                first_chapter_no=c["first_chapter_no"],
                first_para_id=c["first_para_id"],
                brief_def=c["brief_def"],
            )
            for c in existing
        ] + [
            GCEMBEntry(
                concept="DB Hydrated Ch2 Sentinel",
                aliases=["数据库回填哨兵"],
                first_chapter_no=2,
                first_para_id="Bbk_p03_C02_S01_P0001",
                brief_def="JSON缺失时应从数据库恢复第2章概念",
            )
        ]
        replace_book_concepts(engine, "t_p03", "bk_p03", entries)
        if gcemb_path.exists():
            gcemb_path.unlink()
        assert not gcemb_path.exists()

        # Refresh chapter 1 ONLY with missing JSON file
        run_book_compilation(
            parsed_book=book,
            engine=engine,
            settings=settings,
            task_id="t_p03",
            copyright_policy=CopyrightPolicy.PUBLIC_DOMAIN,
            chapters_filter={1},
            mode="offline",
            force_recompute=True,
            gcemb_path=gcemb_path,
            enable_track2=False,
        )
        concepts_after = list_book_concepts(engine, "bk_p03", "t_p03")
        names_after = {c["concept"] for c in concepts_after}
        assert "DB Hydrated Ch2 Sentinel" in names_after
    finally:
        engine.dispose()


def test_p0_4_rewrite_sandbox_quote_grounding_and_100_char_cap() -> None:
    long_sent = (
        "The division of labour in a pin factory separates production into eighteen distinct specialized operations "
        "which vastly multiply daily output across ten artisans working together continuously."
    )
    assert len(long_sent) > 120
    p1 = ParagraphNode(
        book_id="bk_p04",
        chapter_no=1,
        section_no=1,
        para_id="p1",
        text=long_sent,
        char_len=len(long_sent),
    )
    bad_blk = InterpretationBlock(
        block_id="B1",
        chapter_no=1,
        seq_no=1,
        block_type=BlockType.BOOK_CONTENT,
        content="This mechanism is 100% guaranteed and never fails for all nations.",
        cited_para_ids=["p1"],
        short_quotes=[long_sent[:40]],
    )
    report = EvalReport(
        faithfulness_score=0.0,
        completeness_score=1.0,
        error_spans=[
            ErrorSpan(
                block_id="B1",
                sentence_idx=0,
                sentence_text=bad_blk.content,
                error_type=ErrorType.UNSUPPORTED_EXTRAPOLATION,
                evidence_para_id="p1",
                reason="extrapolation",
            )
        ],
        missing_fact_ids=[],
        need_rewrite=True,
    )

    # 1) Offline rewrite under RESTRICTED_SANDBOX must NOT emit >100-char verbatim sentence
    rw_off, _, _ = rewrite_chapter_blocks(
        blocks=[bad_blk],
        eval_report=report,
        keyfacts=[],
        paragraphs=[p1],
        round_no=1,
        mode="offline",
        copyright_policy=CopyrightPolicy.RESTRICTED_SANDBOX,
    )
    assert "原文短引文降级" in rw_off[0].content
    assert long_sent not in rw_off[0].content

    # 2) LLM rewrite must include sandbox constraint in prompt & drop ungrounded hallucinated short_quotes
    seen_prompts: list[str] = []

    def _fake_rw(**kw: Any) -> Any:
        seen_prompts.append(kw["messages"][0]["content"] + "\n" + kw["messages"][1]["content"])
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps(
                            {
                                "rewrites": [
                                    {
                                        "block_id": "B1",
                                        "content": "制针工场通过十八道工序分工显著提升了日产量。",
                                        "cited_para_ids": ["p1"],
                                        "short_quotes": [
                                            "FABRICATED UNGROUNDED QUOTE NOT IN SOURCE",
                                            "eighteen distinct specialized operations",
                                        ],
                                    }
                                ]
                            },
                            ensure_ascii=False,
                        )
                    )
                )
            ],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50),
        )

    mock_llm = LLMClient(
        api_key="dummy",
        min_interval_sec=0.0,
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_fake_rw))),
    )
    rw_llm, _, _ = rewrite_chapter_blocks(
        blocks=[bad_blk],
        eval_report=report,
        keyfacts=[],
        paragraphs=[p1],
        round_no=1,
        mode="llm",
        llm_client=mock_llm,
        copyright_policy=CopyrightPolicy.RESTRICTED_SANDBOX,
    )
    assert "RESTRICTED_SANDBOX" in seen_prompts[0]
    assert "<source_excerpt>" in seen_prompts[0]
    assert rw_llm[0].short_quotes == ["eighteen distinct specialized operations"]


def test_p0_5_master_report_gating_exit_code_and_concepts_per_task(tmp_path: Path) -> None:
    # Build complete valid sub-reports, then flip one failure at a time
    (tmp_path / "phase4_blackbox_report.json").write_text(
        json.dumps({"passed": 15, "total": 16, "failed": 1, "all_passed": False}),
        encoding="utf-8",
    )
    (tmp_path / "phase4_latency_benchmark.json").write_text(
        json.dumps({"all_sla_pass": True, "endpoints": []}),
        encoding="utf-8",
    )
    (tmp_path / "phase4_embedding_benchmark.json").write_text(
        json.dumps({"total_queries": 20, "providers": [{"provider": "bm25", "status": "ok"}]}),
        encoding="utf-8",
    )
    (tmp_path / "phase4_corpus_compile_report.json").write_text(
        json.dumps({"all_passed": True, "books": []}),
        encoding="utf-8",
    )
    rep_fail = build_master_report(tmp_path, skip_db=True)
    assert rep_fail["overall_status"] != "COMPLETE"

    # Fix blackbox -> COMPLETE
    (tmp_path / "phase4_blackbox_report.json").write_text(
        json.dumps({"passed": 16, "total": 16, "failed": 0, "all_passed": True}),
        encoding="utf-8",
    )
    rep_ok = build_master_report(tmp_path, skip_db=True)
    assert rep_ok["overall_status"] == "COMPLETE"

    # Error provider in embedding -> NOT COMPLETE
    (tmp_path / "phase4_embedding_benchmark.json").write_text(
        json.dumps(
            {
                "total_queries": 20,
                "providers": [
                    {"provider": "bm25", "status": "ok"},
                    {"provider": "api", "status": "error", "error": "boom"},
                ],
            }
        ),
        encoding="utf-8",
    )
    rep_emb_err = build_master_report(tmp_path, skip_db=True)
    assert rep_emb_err["overall_status"] != "COMPLETE"

    # CLI exit code check: PENDING exits 1 by default, exits 0 with --allow-pending
    empty_dir = tmp_path / "empty_reports"
    empty_dir.mkdir()
    script = str(BASE_DIR / "eval" / "run_phase4_master_report.py")
    p_strict = subprocess.run(
        [
            sys.executable,
            script,
            "--data-dir",
            str(empty_dir),
            "--skip-db",
            "--out-json",
            str(empty_dir / "out.json"),
            "--out-md",
            str(empty_dir / "out.md"),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert p_strict.returncode == 1
    p_allow = subprocess.run(
        [
            sys.executable,
            script,
            "--data-dir",
            str(empty_dir),
            "--skip-db",
            "--allow-pending",
            "--out-json",
            str(empty_dir / "out.json"),
            "--out-md",
            str(empty_dir / "out.md"),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert p_allow.returncode == 0

    # DB audit: per-(book_id, task_id) concept count > 80 fails all_invariants_passed
    db_url = f"sqlite:///{(tmp_path / 'p05_audit.db').as_posix()}"
    engine = build_engine(db_url)
    init_db(engine)
    try:
        upsert_book(engine, book_id="bk81", title="Over80", total_chapters=1)
        entries_81 = [
            GCEMBEntry(
                concept=f"C_{i:03d}",
                aliases=[],
                first_chapter_no=1,
                first_para_id="p1",
                brief_def="def",
            )
            for i in range(81)
        ]
        replace_book_concepts(engine, "task_over", "bk81", entries_81, max_entries=85)
    finally:
        engine.dispose()

    audit_res = audit_database_invariants(database_url=db_url)
    assert audit_res["concepts_by_book_task"]["bk81::task_over"] == 81
    assert len(audit_res["concepts_over_80"]) == 1
    assert audit_res["all_invariants_passed"] is False


def test_p1_6_openalex_api_key_never_leaks_in_telemetry_error() -> None:
    secret = "OPENALEX_SUPER_SECRET_KEY_99999"

    def _boom_get(url: str, params: dict[str, Any], headers: dict[str, str], timeout: float) -> Any:
        raise httpx.ReadTimeout(
            f"timed out requesting {url}?search=smith&api_key={secret}&token=tok_secret_123"
        )

    retr = ExternalEvidenceRetriever(
        openalex_api_key=secret,
        http_get=_boom_get,
        max_retries=1,
    )
    items, tel, _ = retr.search_openalex("adam smith", limit=2)
    assert items == []
    assert tel.ok is False
    assert secret not in tel.error
    assert "tok_secret_123" not in tel.error
    assert "api_key=***" in tel.error


def test_p1_7_degrade_diff_round_no_does_not_overwrite_final_rewrite_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pipeline.graph_chapter as gc_mod

    db_url = f"sqlite:///{(tmp_path / 'p17.db').as_posix()}"
    engine = build_engine(db_url)
    init_db(engine)
    settings = ProbeSettings(database_url=db_url)
    p1 = ParagraphNode(
        book_id="bk_p17",
        chapter_no=1,
        section_no=1,
        para_id="Bbk_p17_C01_S01_P0001",
        text="Division of labour improves productivity in pin manufacturing.",
        char_len=0,
    )
    ch1 = ParsedChapter(
        chapter_no=1,
        chapter_title="Ch 1",
        raw_text=p1.text,
        paragraphs=[p1],
    )

    def _always_fail(blocks, keyfacts, paragraphs, **kwargs):
        b0 = next(b for b in blocks if b.block_type == BlockType.BOOK_CONTENT)
        return (
            EvalReport(
                faithfulness_score=0.0,
                completeness_score=1.0,
                error_spans=[
                    ErrorSpan(
                        block_id=b0.block_id,
                        sentence_idx=0,
                        sentence_text=b0.content,
                        error_type=ErrorType.FACT_ERROR,
                        evidence_para_id=p1.para_id,
                        reason="persistent failure",
                    )
                ],
                missing_fact_ids=[],
                need_rewrite=True,
            ),
            [],
        )

    monkeypatch.setattr(gc_mod, "evaluate_chapter_blocks", _always_fail)
    try:
        res = run_chapter_subgraph(
            chapter=ch1,
            engine=engine,
            settings=settings,
            task_id="t_p17",
            copyright_policy=CopyrightPolicy.RESTRICTED_SANDBOX,
            mode="offline",
            max_rewrite_rounds=2,
        )
        diffs = get_chapter_block_diffs(engine, "t_p17", 1)
        # Round 1 rewrite, round 2 rewrite, round 3 degradation -> ALL 3 preserved!
        round_nos = [d["round_no"] for d in diffs]
        assert round_nos == [1, 2, 3]
        assert diffs[0]["degraded_to_quote"] is False
        assert diffs[1]["degraded_to_quote"] is False
        assert diffs[2]["degraded_to_quote"] is True
        assert res["degraded_count"] >= 1
    finally:
        engine.dispose()


def test_p1_8_and_p1_9_worker_app_db_and_schemas_hardening(tmp_path: Path) -> None:
    # 1) Blank/invalid book_id rejected by Pydantic schemas
    with pytest.raises(ValidationError):
        CompileBookRequest(book_id="   ", source_path="wealth_of_nations.epub")
    with pytest.raises(ValidationError):
        ChapterRefreshRequest(
            task_id="t1", book_id="bad id!", source_path="wealth_of_nations.epub", chapter_no=1
        )

    # 2) _sanitize_task_id produces distinct hash-suffixed names for colliding symbols
    s1 = _sanitize_task_id("task/a")
    s2 = _sanitize_task_id("task:a")
    assert s1 != s2

    # 3) POSIX paths & DB URIs redacted in sanitize_error_message
    msg = sanitize_error_message(
        "Failed reading /app/secrets/key.pem and /home/user/book.epub on mysql+pymysql://u:p@127.0.0.1:3306/db"
    )
    assert "/app/secrets/key.pem" not in msg
    assert "/home/user/book.epub" not in msg
    assert "mysql+pymysql://" not in msg

    # 4) DB indexes, SQLite WAL + busy_timeout, NFKD concept dedup, EVALUATED_% count, title truncation
    db_file = tmp_path / "p18_p19.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    engine = build_engine(db_url)
    init_db(engine)
    try:
        with engine.connect() as conn:
            jm = str(conn.execute(sa_text("PRAGMA journal_mode")).scalar() or "").lower()
            bt = int(conn.execute(sa_text("PRAGMA busy_timeout")).scalar() or 0)
        assert jm == "wal"
        assert bt == 5000

        insp = sa_inspect(engine)
        blk_idxs = {ix["name"] for ix in insp.get_indexes("interpretation_blocks")}
        card_idxs = {ix["name"] for ix in insp.get_indexes("critique_cards")}
        diff_idxs = {ix["name"] for ix in insp.get_indexes("block_rewrite_diffs")}
        assert "idx_blocks_book_id" in blk_idxs
        assert "idx_cards_book_id" in card_idxs
        assert "idx_diffs_book_id" in diff_idxs

        # NFKD dedup: café == cafe
        n_saved = replace_book_concepts(
            engine,
            "t_nfkd",
            "bk_nfkd",
            [
                GCEMBEntry(concept="Café", aliases=[], first_chapter_no=1, first_para_id="p1", brief_def="a"),
                GCEMBEntry(concept="cafe", aliases=[], first_chapter_no=2, first_para_id="p2", brief_def="b"),
            ],
        )
        assert n_saved == 1

        # count_completed_chapter_tasks matches COMPLETED* and EVALUATED_*
        upsert_chapter_task(engine, "t_cnt", "bk_c", 1, status="COMPLETED")
        upsert_chapter_task(engine, "t_cnt", "bk_c", 2, status="EVALUATED_PASS")
        upsert_chapter_task(engine, "t_cnt", "bk_c", 3, status="EVALUATED_DEGRADED")
        upsert_chapter_task(engine, "t_cnt", "bk_c", 4, status="PARSED")
        assert count_completed_chapter_tasks(engine, "t_cnt") == 3

        # upsert_book slices oversized title/author/source_path safely
        upsert_book(
            engine,
            book_id="bk_slice",
            title="T" * 400,
            author="A" * 200,
            source_path="S" * 700,
        )
        bk = get_book(engine, "bk_slice")
        assert bk is not None
        assert len(bk["title"]) == 255
        assert len(bk["author"]) == 128
        assert len(bk["source_path"]) == 512

        # patch_chapter_task atomic upsert preserves untouched columns
        patch_chapter_task(engine, "t_atom", "bk_a", 1, status="PARSED", key_parse="kp_keep")
        patch_chapter_task(engine, "t_atom", "bk_a", 1, status="GENERATED", key_gen="kg_new")
        row = get_chapter_task(engine, "t_atom", 1)
        assert row is not None
        assert row["key_parse"] == "kp_keep"
        assert row["key_gen"] == "kg_new"
        assert row["status"] == "GENERATED"

        # FastAPI docs disabled when token auth is active; enabled when allow_insecure_no_token=True
        sec_settings = ProbeSettings(
            database_url=db_url,
            internal_api_token="secret-tok",
            allow_insecure_no_token=False,
        )
        app_sec = create_app(engine=engine, settings=sec_settings, gcemb_dir=tmp_path)
        assert app_sec.docs_url is None
        assert app_sec.openapi_url is None

        with TestClient(app_sec) as client:
            assert client.get("/internal/docs").status_code == 404
            assert client.get("/internal/openapi.json").status_code == 404

            # Shutdown worker -> POST compile returns HTTP 503
            app_sec.state.worker.shutdown(wait=False)
            r_503 = client.post(
                "/internal/v1/compile/book",
                headers={"X-Internal-Token": "secret-tok"},
                json={
                    "book_id": "bk_down",
                    "source_path": str(BASE_DIR / "corpus" / "wealth_of_nations.epub"),
                },
            )
            assert r_503.status_code == 503

        # Subset chapter check + CHAPTER_REFRESH aggregates degraded across ALL chapters
        wn_epub = BASE_DIR / "corpus" / "wealth_of_nations.epub"
        app_ref = create_app(engine=engine, settings=sec_settings, gcemb_dir=tmp_path)
        with TestClient(app_ref) as client:
            hdrs = {"X-Internal-Token": "secret-tok"}
            r_init = client.post(
                "/internal/v1/compile/book",
                headers=hdrs,
                json={
                    "task_id": "t_ref_deg",
                    "book_id": "wn_ref_deg",
                    "source_path": str(wn_epub),
                    "chapters": [1, 2],
                    "mode": "offline",
                    "enable_track2": True,
                },
            )
            assert r_init.status_code == 202
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                st = client.get("/internal/v1/tasks/t_ref_deg", headers=hdrs).json()
                if st["status"] in ("COMPLETED", "COMPLETED_DEGRADED", "FAILED"):
                    break
                time.sleep(0.05)
            assert st["status"] == "COMPLETED"

            # Bogus chapter mixed with valid chapter [1, 999] must be rejected with 400!
            r_mix = client.post(
                "/internal/v1/compile/book",
                headers=hdrs,
                json={
                    "task_id": "t_mix_bad",
                    "book_id": "wn_ref_deg",
                    "source_path": str(wn_epub),
                    "chapters": [1, 999],
                    "mode": "offline",
                },
            )
            assert r_mix.status_code == 400

            # Mark chapter 1 as COMPLETED_DEGRADED, then refresh chapter 2 (clean):
            # overall job status MUST remain COMPLETED_DEGRADED!
            patch_chapter_task(engine, "t_ref_deg", "wn_ref_deg", 1, status="COMPLETED_DEGRADED")
            r_ch2 = client.post(
                "/internal/v1/compile/chapter/refresh",
                headers=hdrs,
                json={
                    "task_id": "t_ref_deg",
                    "book_id": "wn_ref_deg",
                    "source_path": str(wn_epub),
                    "chapter_no": 2,
                    "mode": "offline",
                    "enable_track2": True,
                    "agg_prompt_version": "agg-v2",
                },
            )
            assert r_ch2.status_code == 202
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                st2 = client.get("/internal/v1/tasks/t_ref_deg", headers=hdrs).json()
                if st2["status"] in ("COMPLETED", "COMPLETED_DEGRADED", "FAILED") and st2["agg_prompt_version"] == "agg-v2":
                    break
                time.sleep(0.05)
            assert st2["status"] == "COMPLETED_DEGRADED"
            assert st2["completed_chapters"] <= st2["total_chapters"]
    finally:
        engine.dispose()


def test_p1_10_llm_client_hardening() -> None:
    # 1) strip_json_fence handles unclosed <think> and balanced JSON extraction
    assert strip_json_fence('<think>unclosed thinking {"draft": 1}') == ""
    assert strip_json_fence('preamble {"a": "brace } inside"} trailing {"other": 2}') == '{"a": "brace } inside"}'
    assert strip_json_fence('<think>thought</think>\n```json\n{"ok": true}\n```') == '{"ok": true}'

    class _Out(BaseModel):
        ok: bool

    # 2) Empty choices raises EmptyLLMContentError
    empty_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **kw: SimpleNamespace(choices=[], usage=None))
        )
    )
    llm_empty = LLMClient(api_key="dummy", max_retries=1, min_interval_sec=0.0, client=empty_client)
    with pytest.raises(EmptyLLMContentError):
        llm_empty.chat_json("sys", "usr", _Out, stage="empty_choices")

    # 3) BadRequestError param-strip does NOT consume retry budget
    req = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    resp_400 = httpx.Response(400, request=req)
    calls = {"n": 0}

    def _strip_then_ok(**kw: Any) -> Any:
        calls["n"] += 1
        if "reasoning_effort" in kw:
            raise BadRequestError("unsupported parameter: reasoning_effort", response=resp_400, body=None)
        if "temperature" in kw:
            raise BadRequestError("unsupported parameter: temperature", response=resp_400, body=None)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        )

    llm_strip = LLMClient(
        api_key="dummy",
        max_retries=1,  # Only 1 retry allowed; param strips must NOT exhaust it!
        min_interval_sec=0.0,
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_strip_then_ok))),
    )
    parsed, _ = llm_strip.chat_json("sys", "usr", _Out, stage="strip_test")
    assert parsed.ok is True
    assert calls["n"] == 3

    # 4) OpenAI client uses separate connect/read Timeout compatible with openai==3.61.0 & close() works cleanly
    llm_real = LLMClient(api_key="sk-test-1234", connect_timeout_sec=7.5, read_timeout_sec=42.0)
    oa = llm_real._get_client()
    assert oa.timeout.connect == 7.5
    assert oa.timeout.read == 42.0
    llm_real.close()
    assert llm_real._client is None


def test_p1_11_rejects_covered_true_when_matched_blocks_empty_or_all_errored() -> None:
    p1 = ParagraphNode(book_id="bk", chapter_no=1, section_no=1, para_id="p1", text="Adam Smith published in 1776.", char_len=0)
    kf1 = KeyfactItem(fact_id="K1", section_no=1, statement="Fact 1", para_ids=["p1"], quote_snippet="Adam Smith")
    kf2 = KeyfactItem(fact_id="K2", section_no=1, statement="Fact 2", para_ids=["p1"], quote_snippet="1776")
    blk = InterpretationBlock(
        block_id="B1",
        chapter_no=1,
        seq_no=1,
        block_type=BlockType.BOOK_CONTENT,
        content="Adam Smith published in 1999.",
        cited_para_ids=["p1"],
    )

    def _mock_eval(**kw: Any) -> Any:
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps(
                            {
                                "error_spans": [
                                    {
                                        "block_id": "B1",
                                        "sentence_idx": 0,
                                        "error_type": "NUMBER_DATE_ERROR",
                                        "evidence_para_id": "p1",
                                        "reason": "1999 != 1776",
                                    }
                                ],
                                "fact_alignments": [
                                    # Empty matched_block_ids -> must be rejected as covered=False
                                    {"fact_id": "K1", "covered": True, "matched_block_ids": []},
                                    # Only matched sentence is in seen_err_keys -> must be rejected as covered=False
                                    {"fact_id": "K2", "covered": True, "matched_block_ids": ["B1"], "matched_sentence_idxs": [0]},
                                ],
                            }
                        )
                    )
                )
            ],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=10),
        )

    llm = LLMClient(
        api_key="dummy",
        min_interval_sec=0.0,
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_mock_eval))),
    )
    rep, _ = evaluate_chapter_blocks([blk], [kf1, kf2], [p1], mode="llm", llm_client=llm)
    assert rep.completeness_score == 0.0
    assert set(rep.missing_fact_ids) == {"K1", "K2"}


def test_p1_13_retriever_namespacing_book_prefix_transient_retry_and_close(tmp_path: Path) -> None:
    emb1 = LocalNgramEmbedder(dim=128)
    emb2 = LocalNgramEmbedder(dim=256)
    s1 = BookVectorStore(persist_dir=tmp_path / "chroma_ns", collection_name="paras", embedder=emb1)
    s2 = BookVectorStore(persist_dir=tmp_path / "chroma_ns", collection_name="paras", embedder=emb2)
    assert s1.collection_name != s2.collection_name
    assert "128" in s1.collection_name and "256" in s2.collection_name

    # Two books sharing the same para_id must NOT overwrite each other!
    p_a = ParagraphNode(book_id="book_a", chapter_no=1, section_no=1, para_id="P0001", text="alpha pin factory", char_len=0)
    p_b = ParagraphNode(book_id="book_b", chapter_no=1, section_no=1, para_id="P0001", text="beta franklin printing", char_len=0)
    s1.index_paragraphs([p_a, p_b])
    assert s1.count() == 2
    hits_a = s1.search("pin factory", top_k=2, book_id="book_a")
    assert len(hits_a) == 1
    assert hits_a[0]["para_id"] == "P0001"
    assert hits_a[0]["vector_id"] == "book_a:P0001"
    s1.close()
    s2.close()
    assert s1.count() == 0

    # OnlineAPIEmbedder must NOT retry on HTTP 401
    req = httpx.Request("POST", "https://example.invalid/v1/embeddings")
    resp_401 = httpx.Response(401, request=req)
    attempts = {"n": 0}

    def _fail_401(**kw: Any) -> Any:
        attempts["n"] += 1
        raise APIStatusError("unauthorized", response=resp_401, body=None)

    emb_api = OnlineAPIEmbedder(
        api_key="sk-fake",
        base_url="https://example.invalid/v1",
        client=SimpleNamespace(embeddings=SimpleNamespace(create=_fail_401)),
    )
    with pytest.raises(APIStatusError):
        emb_api.embed_texts(["hello"])
    assert attempts["n"] == 1


def test_p1_14_url_validation_all_verdict_guardrail_and_audit_non_zh() -> None:
    # Private/loopback/link-local/userinfo blocked; Wikipedia /Placeholder_name allowed!
    assert validate_https_url("https://en.wikipedia.org/wiki/Placeholder_name") is True
    assert validate_https_url("https://127.0.0.1/admin") is False
    assert validate_https_url("https://10.0.0.5/internal") is False
    assert validate_https_url("https://169.254.169.254/latest/meta-data/") is False
    assert validate_https_url("https://[::1]/secret") is False
    assert validate_https_url("https://user:pass@en.wikipedia.org/wiki/Test") is False
    assert validate_https_url("https://placeholder.org/test") is False
    assert validate_https_url("https://sub.example.com/page") is False

    # All non-INSUFFICIENT verdicts downgrade to INSUFFICIENT when evidences == []
    skel = ArgumentSkeleton(premise="P", evidence_type="E", conclusion="C")
    for vt in (VerdictType.SUPPORTED, VerdictType.DISPUTED, VerdictType.REFUTED):
        c = CritiqueCard(
            card_id=f"C_{vt.value}",
            chapter_no=1,
            claim_text="claim",
            argument_skeleton=skel,
            verdict=vt,
            reasoning="根据外部文献检索分析结果说明。",
            evidences=[],
        )
        assert c.verdict == VerdictType.INSUFFICIENT
        assert "自动降级" in c.reasoning

    # audit.passed requires non_zh_reasoning_count == 0
    ev = EvidenceItem(
        evidence_id="E1",
        source="wikipedia_en",
        title="Test",
        url="https://en.wikipedia.org/wiki/Test",
        snippet="Snippet",
        relevance_score=0.9,
    )
    c_en = CritiqueCard(
        card_id="C_EN",
        chapter_no=1,
        claim_text="claim",
        argument_skeleton=skel,
        verdict=VerdictType.SUPPORTED,
        reasoning="Pure English reasoning should fail Chinese audit gate.",
        evidences=[ev],
    )
    audit = audit_critique_cards([c_en], allowed_urls={ev.url})
    assert audit.non_zh_reasoning_count == 1
    assert audit.passed is False


def test_p1_15_parse_txt_decimal_prose_short_chapter_and_stale_para_cleanup(tmp_path: Path) -> None:
    txt_file = tmp_path / "sample_p15.txt"
    txt_file.write_text(
        "Contents\n"
        "Chapter 1: Short Intro\n"
        "Chapter 2: Decimal Growth\n\n"
        "Chapter 1: Short Intro\n"
        "This short chapter has only one concise sentence.\n\n"
        "Chapter 2: Decimal Growth\n"
        "Output expanded by\n"
        "3.5 percent annually across all regions.\n",
        encoding="utf-8",
    )
    parsed = parse_txt(txt_file, book_id="bk_txt_p15")
    assert len(parsed.chapters) == 2
    assert "concise sentence" in parsed.chapters[0].paragraphs[0].text
    assert "3.5 percent annually" in parsed.chapters[1].paragraphs[0].text

    # Shrinking chapter deletes stale tail paragraphs in DB
    db_url = f"sqlite:///{(tmp_path / 'p15_db.db').as_posix()}"
    engine = build_engine(db_url)
    init_db(engine)
    try:
        ch_big = ParsedChapter(
            chapter_no=1,
            chapter_title="Ch 1",
            raw_text="para 1\npara 2",
            paragraphs=[
                ParagraphNode(book_id="bk_shrink", chapter_no=1, section_no=1, para_id="P1", text="para 1", char_len=6),
                ParagraphNode(book_id="bk_shrink", chapter_no=1, section_no=1, para_id="P2", text="para 2", char_len=6),
            ],
        )
        ingest_book_to_db(
            engine,
            ParsedBook(book_id="bk_shrink", title="Shrink", source_path="v://1", chapters=[ch_big]),
            task_id="t1",
            parser_version="v1",
        )
        assert len(get_chapter_paragraphs(engine, "bk_shrink", 1)) == 2

        ch_small = ParsedChapter(
            chapter_no=1,
            chapter_title="Ch 1",
            raw_text="para 1 only",
            paragraphs=[
                ParagraphNode(book_id="bk_shrink", chapter_no=1, section_no=1, para_id="P1", text="para 1 only", char_len=11),
            ],
        )
        ingest_book_to_db(
            engine,
            ParsedBook(book_id="bk_shrink", title="Shrink", source_path="v://1", chapters=[ch_small]),
            task_id="t1",
            parser_version="v1",
        )
        paras_after = get_chapter_paragraphs(engine, "bk_shrink", 1)
        assert [p.para_id for p in paras_after] == ["P1"]
    finally:
        engine.dispose()


def test_p1_16_eval_scripts_hardening() -> None:
    # 1) benchmark_api_latency: rps strictly computed on n_ok
    st = compute_latency_stats([10.0, 20.0], total_elapsed_s=2.0, error_count=8)
    assert st["rps"] == 1.0  # 2 ok / 2.0s (NOT 10 total / 2.0s)

    # 2) corpus_compile: recallLinks on EXTERNAL_EXTENSION flagged as ext_leaks
    inv = check_reading_invariants(
        {
            "blocks": [
                {
                    "blockId": "B_ext",
                    "blockType": "EXTERNAL_EXTENSION",
                    "citedParaIds": [],
                    "shortQuotes": [],
                    "recallLinks": [{"targetParaId": "P1"}],
                }
            ],
            "critiqueCards": [],
        }
    )
    assert inv["ext_leaks"] == 1
    assert inv["all_passed"] is False

    # 3) corpus_compile: empty chapters is NOT vacuously all_passed=True; transient poll errors retry up to 3x
    poll_calls = {"n": 0}

    def _flaky_poll_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"code": 202, "data": {"taskId": "t_empty"}})
        if request.url.path.endswith("/tasks/t_empty"):
            poll_calls["n"] += 1
            if poll_calls["n"] <= 2:
                return httpx.Response(503, json={"code": 503, "message": "transient"})
            return httpx.Response(
                200,
                json={"code": 200, "data": {"taskId": "t_empty", "status": "COMPLETED", "chapters": [], "metrics": {}}},
            )
        if request.url.path.endswith("/concepts"):
            return httpx.Response(200, json={"code": 200, "data": {"totalCount": 0, "concepts": []}})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(_flaky_poll_handler)) as client:
        res = _compile_and_audit_book(
            client=client,
            backend_url="http://127.0.0.1:8080",
            book_id="bk_empty",
            chapters=None,
            requested_mode="offline",
            enable_track2=True,
            force_recompute=False,
            poll_timeout_sec=10,
            fallback_offline=False,
        )
    assert poll_calls["n"] == 3
    assert res["all_invariants_passed"] is False

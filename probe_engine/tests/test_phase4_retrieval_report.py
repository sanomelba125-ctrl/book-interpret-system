# -*- coding: utf-8 -*-
"""Phase 4 检索评测、查询集与主报告渲染纯离线单元测试（零网络、零数据库）。"""
import sys
from pathlib import Path

import pytest

ENGINE_DIR = Path(__file__).resolve().parent.parent
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from core.schemas import ParagraphNode
from eval.benchmark_embedding import (
    BM25Retriever,
    PHASE4_CATEGORIES,
    PHASE4_QUERY_SUITE,
    compute_ir_metrics,
)
from eval.run_phase4_corpus_compile import (
    _compile_and_audit_book,
    _render_corpus_compile_md,
    _snapshot_book,
    check_reading_invariants,
)
from eval.run_phase4_master_report import build_master_report, render_master_markdown


def _make_para(para_id: str, text: str, book_id: str = "demo", ch: int = 1) -> ParagraphNode:
    return ParagraphNode(
        book_id=book_id,
        chapter_no=ch,
        section_no=1,
        para_id=para_id,
        text=text,
        char_len=len(text),
    )


def test_bm25_english_and_chinese_bigram_matching() -> None:
    paras = [
        _make_para("P1", "The trade of a pin-maker demonstrates the division of labour."),
        _make_para("P2", "Water-carriage opens the whole world for a market around the Mediterranean."),
        _make_para("P3", "制针作坊通过精细分工显著提高了劳动生产率。"),
        _make_para("P4", "富兰克林在波士顿早年曾学习蜡烛制造与算术。"),
    ]
    retriever = BM25Retriever(k1=1.5, b=0.75)
    assert retriever.index_paragraphs(paras) == 4

    en_hits = retriever.search("pin-maker division labour", top_k=3)
    assert en_hits
    assert en_hits[0]["para_id"] == "P1"
    assert {"para_id", "text", "score"}.issubset(en_hits[0].keys())
    assert en_hits[0]["score"] > 0

    zh_hits = retriever.search("精细分工 劳动生产率", top_k=3)
    assert zh_hits
    assert zh_hits[0]["para_id"] == "P3"

    # 中英跨语言在 BM25 下应诚实返回空列表，避免随机命中污染指标
    cross_hits = retriever.search("水路运输扩大地中海市场", top_k=3)
    assert all(h["para_id"] in {"P3", "P4"} for h in cross_hits) or cross_hits == []

    no_match = retriever.search("zzzznonexistenttoken999", top_k=3)
    assert no_match == []


def test_compute_ir_metrics_mrr_top1_top3_p95() -> None:
    results = [
        {"hit_rank": 1},  # RR = 1.0
        {"hit_rank": 2},  # RR = 0.5
        {"hit_rank": 3},  # RR = 0.3333...
        {"hit_rank": None},  # RR = 0.0
    ]
    latencies = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 100.0]
    metrics = compute_ir_metrics(results, latencies)

    assert metrics["total_queries"] == 4
    assert metrics["top1_hits"] == 1
    assert metrics["top3_hits"] == 3
    assert metrics["top1_hit_rate"] == pytest.approx(0.25)
    assert metrics["top3_hit_rate"] == pytest.approx(0.75)
    assert metrics["mrr_at_3"] == pytest.approx((1.0 + 0.5 + 1.0 / 3.0) / 4.0, abs=1e-4)
    assert metrics["avg_query_ms"] == pytest.approx(14.5)
    assert metrics["p95_query_ms"] == pytest.approx(100.0)

    # 兼容布尔字段回退与空列表
    fallback = compute_ir_metrics([{"top1_matched": True}, {"top3_matched": False}], [])
    assert fallback["top1_hits"] == 1
    assert fallback["avg_query_ms"] == 0.0
    assert fallback["p95_query_ms"] == 0.0


def test_phase4_query_suite_structure_and_counts() -> None:
    assert len(PHASE4_QUERY_SUITE) == 20
    wn = [q for q in PHASE4_QUERY_SUITE if q["book"] == "wealth_of_nations.epub"]
    fr = [q for q in PHASE4_QUERY_SUITE if q["book"] == "autobiography_benjamin_franklin.epub"]
    assert len(wn) == 12
    assert len(fr) == 8

    categories_seen = {q["category"] for q in PHASE4_QUERY_SUITE}
    assert categories_seen == set(PHASE4_CATEGORIES)

    for q in PHASE4_QUERY_SUITE:
        assert isinstance(q["query"], str) and q["query"].strip()
        assert isinstance(q["expected_keywords"], list) and len(q["expected_keywords"]) >= 1
        assert all(isinstance(k, str) and k.strip() for k in q["expected_keywords"])


def test_render_master_markdown_complete_and_pending() -> None:
    pending_report = {
        "generated_at": "2026-12-20T07:00:00+00:00",
        "overall_status": "PENDING",
        "sections": {
            "blackbox": {"status": "PENDING"},
            "latency": {"status": "PENDING"},
            "embedding": {"status": "PENDING"},
            "corpus_compile": {"status": "PENDING"},
        },
        "db_audit": {"status": "SKIPPED"},
    }
    md_pending = render_master_markdown(pending_report)
    assert "PENDING" in md_pending
    assert "SKIPPED" in md_pending
    assert "blackbox" in md_pending

    complete_report = {
        "generated_at": "2026-12-20T08:00:00+00:00",
        "overall_status": "COMPLETE",
        "sections": {
            "blackbox": {
                "status": "READY",
                "passed": 12,
                "total": 12,
                "failed": 0,
                "all_passed": True,
            },
            "latency": {
                "status": "READY",
                "endpoint_count": 1,
                "sla_passed": True,
                "endpoints": [
                    {
                        "name": "GET /books/{id}/chapters/1/reading",
                        "p50_ms": 8.4,
                        "p95_ms": 16.2,
                        "max_ms": 28.0,
                        "sla_passed": True,
                    }
                ],
            },
            "embedding": {
                "status": "READY",
                "total_queries": 20,
                "providers": [
                    {
                        "provider": "bm25",
                        "status": "ok",
                        "top1_hit_rate": 0.5,
                        "top3_hit_rate": 0.65,
                        "mrr_at_3": 0.5667,
                        "avg_query_ms": 0.4,
                        "p95_query_ms": 0.8,
                    },
                    {
                        "provider": "api",
                        "status": "skipped",
                        "reason": "EMBEDDING_API_KEY not configured",
                    },
                ],
            },
            "corpus_compile": {
                "status": "READY",
                "all_passed": True,
                "books": [
                    {
                        "bookId": "e2e_wn",
                        "requested_mode": "live",
                        "effective_mode": "live",
                        "status": "COMPLETED",
                        "concepts_total_count": 18,
                        "all_invariants_passed": True,
                    }
                ],
            },
        },
        "db_audit": {
            "status": "READY",
            "dialect": "mysql",
            "all_invariants_passed": True,
            "row_counts": {
                "books": 2,
                "book_paragraphs": 110,
                "chapter_compile_tasks": 3,
                "interpretation_blocks": 18,
                "critique_cards": 6,
                "book_concepts": 25,
            },
            "duplicate_rows": {
                "books": 0,
                "book_paragraphs": 0,
                "chapter_compile_tasks": 0,
                "interpretation_blocks": 0,
                "critique_cards": 0,
                "book_concepts": 0,
            },
            "concepts_by_book": {"e2e_wn": 18, "e2e_franklin": 7},
            "ext_citation_leaks": 0,
            "quotes_over_100": 0,
            "dangling_cited_para_ids": 0,
            "dangling_recall_target_para_ids": 0,
            "non_https_urls": 0,
        },
    }
    md_complete = render_master_markdown(complete_report)
    assert "COMPLETE" in md_complete
    assert "GET /books/{id}/chapters/1/reading" in md_complete
    assert "EMBEDDING_API_KEY not configured" in md_complete
    assert "e2e_wn" in md_complete
    assert "ext_citation_leaks" in md_complete
    assert "non_https_urls" in md_complete


def test_check_reading_invariants_detects_violations() -> None:
    bad_reading = {
        "degradedBlockCount": 1,
        "blocks": [
            {
                "blockId": "B1",
                "blockType": "EXTERNAL_EXTENSION",
                "citedParaIds": ["P001"],
                "shortQuotes": [],
            },
            {
                "blockId": "B2",
                "blockType": "BOOK_CONTENT",
                "citedParaIds": ["P002"],
                "shortQuotes": ["x" * 101],
            },
        ],
        "critiqueCards": [
            {
                "cardId": "C1",
                "evidences": [
                    {"url": "http://insecure.example.com/paper"},
                    {"url": ""},
                ],
            }
        ],
    }
    inv = check_reading_invariants(bad_reading)
    assert inv["ext_leaks"] == 1
    assert inv["quotes_over_100"] == 1
    assert inv["non_https_urls"] == 2
    assert inv["all_passed"] is False


def test_master_report_nested_latency_schema_and_fallback_table(tmp_path: Path) -> None:
    import json

    latency_payload = {
        "benchmark": "phase4_api_latency",
        "all_sla_pass": True,
        "concurrencies": [1, 20],
        "endpoints": [
            {
                "key": "reading",
                "label": "GET /reading",
                "path": "/api/v1/books/e2e_wn/chapters/1/reading",
                "warm": {"p50_ms": 4.2, "p95_ms": 7.8, "max_ms": 11.0, "sla_pass": True},
                "concurrency": {
                    "1": {"p50_ms": 4.5, "p95_ms": 8.0, "max_ms": 12.1, "sla_pass": True},
                    "20": {"p50_ms": 14.3, "p95_ms": 31.6, "max_ms": 48.2, "sla_pass": True},
                },
            }
        ],
    }
    (tmp_path / "phase4_latency_benchmark.json").write_text(
        json.dumps(latency_payload, ensure_ascii=False), encoding="utf-8"
    )
    report = build_master_report(data_dir=tmp_path, skip_db=True)
    lat_sec = report["sections"]["latency"]
    assert lat_sec["status"] == "READY"
    assert lat_sec["sla_passed"] is True
    md = render_master_markdown(report)
    assert "`GET /reading`" in md
    assert "`C=20`" in md
    assert "4.2 / 7.8" in md
    assert "14.3" in md
    assert "31.6" in md
    assert "48.2" in md
    assert "| `True` |" in md

    # fallback_reason bullets must appear after the entire table, not split rows
    cc_md = _render_corpus_compile_md(
        {
            "generated_at": "2026-12-20T07:00:00+00:00",
            "preset": "phase4-live-demo",
            "backend_url": "http://127.0.0.1:8080",
            "all_passed": True,
            "books": [
                {
                    "bookId": "e2e_wn",
                    "taskId": "t1",
                    "requested_mode": "live",
                    "effective_mode": "offline_fallback",
                    "fallback_reason": "live_timeout",
                    "status": "COMPLETED",
                    "concepts_total_count": 10,
                    "telemetry": {},
                    "invariants_summary": {"ext_leaks": 0, "quotes_over_100": 0, "non_https_urls": 0},
                },
                {
                    "bookId": "e2e_franklin",
                    "taskId": "t2",
                    "requested_mode": "live",
                    "effective_mode": "live",
                    "fallback_reason": None,
                    "status": "COMPLETED",
                    "concepts_total_count": 8,
                    "telemetry": {},
                    "invariants_summary": {"ext_leaks": 0, "quotes_over_100": 0, "non_https_urls": 0},
                },
            ],
        }
    )
    lines = cc_md.splitlines()
    idx_wn = next(i for i, ln in enumerate(lines) if "`e2e_wn`" in ln and ln.startswith("|"))
    idx_fr = next(i for i, ln in enumerate(lines) if "`e2e_franklin`" in ln and ln.startswith("|"))
    idx_fb = next(i for i, ln in enumerate(lines) if "live_timeout" in ln)
    assert idx_wn + 1 == idx_fr
    assert idx_fb > idx_fr


def test_corpus_compile_timeout_no_fallback_and_snapshot_book() -> None:
    import httpx

    calls: list[tuple[str, str]] = []

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path.endswith("/compile"):
            return httpx.Response(202, json={"code": 202, "data": {"taskId": "task_live_1"}})
        if request.method == "GET" and request.url.path.endswith("/tasks/task_live_1"):
            return httpx.Response(
                200,
                json={"code": 200, "data": {"taskId": "task_live_1", "status": "RUNNING", "metrics": {}}},
            )
        raise AssertionError(f"Unexpected call: {request.method} {request.url}")

    with httpx.Client(transport=httpx.MockTransport(timeout_handler)) as client:
        res = _compile_and_audit_book(
            client=client,
            backend_url="http://127.0.0.1:8080",
            book_id="e2e_wn",
            chapters=[1, 2],
            requested_mode="live",
            enable_track2=True,
            force_recompute=True,
            poll_timeout_sec=0,
            fallback_offline=True,
        )
    assert res["status"] == "timeout_still_running"
    assert res["effective_mode"] == "live"
    assert res["all_invariants_passed"] is False
    # 必须只发送 1 次 POST /compile，绝不触发 offline 回退导致 409
    assert sum(1 for m, _ in calls if m == "POST") == 1

    # snapshot-current 只读快照测试：跳过 RUNNING/FAILED，选最新已完成任务
    snap_calls: list[tuple[str, str]] = []

    def snapshot_handler(request: httpx.Request) -> httpx.Response:
        snap_calls.append((request.method, request.url.path))
        assert request.method == "GET"
        path = request.url.path
        if path == "/api/v1/books/e2e_wn":
            return httpx.Response(200, json={"code": 200, "data": {"bookId": "e2e_wn"}})
        if path == "/api/v1/books/e2e_wn/tasks":
            return httpx.Response(
                200,
                json={
                    "code": 200,
                    "data": [
                        {"taskId": "t_run", "status": "RUNNING"},
                        {"taskId": "t_fail", "status": "FAILED"},
                        {"taskId": "t_ok", "status": "COMPLETED"},
                    ],
                },
            )
        if path == "/api/v1/tasks/t_ok":
            return httpx.Response(
                200,
                json={
                    "code": 200,
                    "data": {
                        "taskId": "t_ok",
                        "mode": "live",
                        "status": "COMPLETED",
                        "metrics": {
                            "totalLlmCalls": 12,
                            "fallbackCalls": 1,
                            "totalTokens": 15000,
                            "estimatedCostCny": 0.03,
                            "totalElapsedMs": 42000,
                        },
                    },
                },
            )
        if path == "/api/v1/books/e2e_wn/concepts":
            return httpx.Response(200, json={"code": 200, "data": {"totalCount": 14, "concepts": []}})
        if path == "/api/v1/books/e2e_wn/chapters/1/reading":
            return httpx.Response(
                200,
                json={
                    "code": 200,
                    "data": {
                        "status": "COMPLETED",
                        "faithfulnessScore": 0.92,
                        "completenessScore": 0.88,
                        "degradedBlockCount": 0,
                        "blocks": [
                            {
                                "blockId": "b1",
                                "blockType": "EXTERNAL_EXTENSION",
                                "citedParaIds": [],
                                "shortQuotes": [],
                            }
                        ],
                        "critiqueCards": [
                            {
                                "cardId": "c1",
                                "evidences": [{"url": "https://en.wikipedia.org/wiki/Adam_Smith"}],
                            }
                        ],
                    },
                },
            )
        raise AssertionError(f"Unexpected snapshot call: {request.method} {request.url}")

    with httpx.Client(transport=httpx.MockTransport(snapshot_handler)) as client:
        snap = _snapshot_book(
            client=client,
            backend_url="http://127.0.0.1:8080",
            book_id="e2e_wn",
            chapters=[1],
        )
    assert snap["taskId"] == "t_ok"
    assert snap["effective_mode"] == "live"
    assert snap["concepts_total_count"] == 14
    assert snap["telemetry"]["totalLlmCalls"] == 12
    assert snap["all_invariants_passed"] is True
    assert all(m == "GET" for m, _ in snap_calls)

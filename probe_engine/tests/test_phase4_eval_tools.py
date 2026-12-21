# -*- coding: utf-8 -*-
"""Phase 4 黑盒测试报告与 API 延迟压测工具纯离线单元测试（零网络/数据库依赖）。"""
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

PROBE_DIR = Path(__file__).resolve().parent.parent
if str(PROBE_DIR) not in sys.path:
    sys.path.insert(0, str(PROBE_DIR))

from eval.benchmark_api_latency import (
    compute_latency_stats,
    render_latency_markdown,
    render_latency_svg,
)
from eval.phase4_blackbox_suite import (
    extract_first_para_id,
    find_secret_leaks,
    render_blackbox_markdown,
)


def _sample_latency_report(all_pass: bool = True) -> dict:
    return {
        "benchmark": "phase4_api_latency",
        "started_at": "2026-12-20T07:00:00+00:00",
        "backend_url": "http://127.0.0.1:8080",
        "book_id": "e2e_wn & demo",
        "first_para_id": "Be2e_wn_C01_S01_P0001",
        "sla_target_ms": 200.0,
        "warm_requests": 50,
        "concurrencies": [1, 5, 10, 20],
        "requests_per_level": 120,
        "total_sweep_requests": 960,
        "all_sla_pass": all_pass,
        "endpoints": [
            {
                "key": "books_list",
                "label": "GET /books",
                "path": "/api/v1/books",
                "cold": {"latency_ms": 14.2, "http_status": 200, "ok": True},
                "warm": compute_latency_stats([1.2, 2.0, 2.8, 3.1], 0.5, 0),
                "concurrency": {
                    "1": compute_latency_stats([1.1, 2.0, 3.0], 0.3, 0),
                    "5": compute_latency_stats([2.2, 4.1, 6.2], 0.25, 0),
                    "10": compute_latency_stats([3.3, 7.0, 12.0], 0.2, 0),
                    "20": compute_latency_stats(
                        [5.0, 11.0, 18.0] if all_pass else [10.0, 150.0, 250.0],
                        0.15,
                        0 if all_pass else 1,
                    ),
                },
            },
            {
                "key": "chapter_reading",
                "label": "GET /reading <ch=1>",
                "path": "/api/v1/books/e2e_wn/chapters/1/reading",
                "cold": {"latency_ms": 28.5, "http_status": 200, "ok": True},
                "warm": compute_latency_stats([2.0, 3.0, 4.0], 0.6, 0),
                "concurrency": {
                    "1": compute_latency_stats([2.0, 3.1, 4.5], 0.35, 0),
                    "5": compute_latency_stats([3.0, 5.2, 8.8], 0.28, 0),
                    "10": compute_latency_stats([4.5, 8.0, 15.0], 0.22, 0),
                    "20": compute_latency_stats([6.5, 14.0, 26.0], 0.18, 0),
                },
            },
        ],
    }


def test_compute_latency_stats_percentiles_and_pass():
    samples = [float(i) for i in range(1, 101)]
    stats = compute_latency_stats(samples, total_elapsed_s=2.0, error_count=0)
    assert stats["count"] == 100
    assert stats["min_ms"] == 1.0
    assert stats["max_ms"] == 100.0
    assert stats["avg_ms"] == 50.5
    assert abs(stats["p50_ms"] - 50.5) < 1e-6
    assert abs(stats["p95_ms"] - 95.05) < 1e-6
    assert abs(stats["p99_ms"] - 99.01) < 1e-6
    assert stats["rps"] == 50.0
    assert stats["error_count"] == 0
    assert stats["error_rate"] == 0.0
    assert stats["sla_pass"] is True


def test_compute_latency_stats_sla_fail_conditions():
    # P95 > 200 ms even though avg <= 200 ms
    samples_tail = [10.0] * 18 + [260.0] * 2
    tail_stats = compute_latency_stats(samples_tail, total_elapsed_s=1.0, error_count=0)
    assert tail_stats["avg_ms"] < 200.0
    assert tail_stats["p95_ms"] > 200.0
    assert tail_stats["sla_pass"] is False

    # avg > 200 ms
    avg_fail = compute_latency_stats([210.0, 220.0, 230.0], total_elapsed_s=1.0, error_count=0)
    assert avg_fail["sla_pass"] is False

    # Non-zero error_count
    err_fail = compute_latency_stats([5.0, 6.0, 7.0], total_elapsed_s=1.0, error_count=1)
    assert err_fail["error_count"] == 1
    assert err_fail["error_rate"] == 0.25
    assert err_fail["sla_pass"] is False

    # Empty samples
    empty_stats = compute_latency_stats([], total_elapsed_s=0.0, error_count=2)
    assert empty_stats["count"] == 0
    assert empty_stats["error_rate"] == 1.0
    assert empty_stats["sla_pass"] is False


def test_compute_latency_stats_single_sample():
    stats = compute_latency_stats([12.3456], total_elapsed_s=0.5, error_count=0)
    assert stats["min_ms"] == 12.346
    assert stats["p50_ms"] == 12.346
    assert stats["p95_ms"] == 12.346
    assert stats["p99_ms"] == 12.346
    assert stats["max_ms"] == 12.346
    assert stats["rps"] == 2.0
    assert stats["sla_pass"] is True


def test_render_latency_svg_valid_xml_and_escaped_labels():
    report = _sample_latency_report(all_pass=True)
    svg = render_latency_svg(report)
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    assert "200 ms SLA" in svg
    assert "GET /books" in svg
    assert "GET /reading &lt;ch=1&gt;" in svg
    assert "e2e_wn &amp; demo" in svg


def test_render_latency_markdown_pass_and_fail():
    md_pass = render_latency_markdown(_sample_latency_report(all_pass=True))
    assert "Overall SLA Status**: `PASS`" in md_pass
    assert "Cold Pass & Warm Single-Thread Baseline" in md_pass
    assert "Multi-Concurrency Sweep" in md_pass
    assert "`GET /books`" in md_pass

    md_fail = render_latency_markdown(_sample_latency_report(all_pass=False))
    assert "Overall SLA Status**: `FAIL`" in md_fail
    assert "`FAIL`" in md_fail


def test_render_blackbox_markdown_and_helpers():
    report = {
        "suite": "phase4_blackbox_suite",
        "started_at": "2026-12-20T07:05:00+00:00",
        "backend_url": "http://127.0.0.1:8080",
        "ai_url": "http://127.0.0.1:8000",
        "tmp_book_id": "bb_smoke_tmp",
        "finally_cleanup": "already_absent",
        "total": 2,
        "passed": 1,
        "failed": 1,
        "all_passed": False,
        "total_elapsed_ms": 123.45,
        "cases": [
            {
                "id": "BB-01",
                "name": "AI Health & Secret Redaction",
                "status": "PASS",
                "http_status": 200,
                "elapsed_ms": 12.34,
                "detail": "status=ok, leaks=0",
            },
            {
                "id": "BB-07",
                "name": "Sandbox Full-Text Hard Block (403)",
                "status": "FAIL",
                "http_status": 200,
                "elapsed_ms": 111.11,
                "detail": "AssertionError: expected 403 | got 200",
            },
        ],
    }
    md = render_blackbox_markdown(report)
    assert "**Overall Result**: `FAIL` (1/2 passed)" in md
    assert "| BB-01 | AI Health & Secret Redaction | `PASS` | 200 | 12.34 |" in md
    assert "| BB-07 | Sandbox Full-Text Hard Block (403) | `FAIL` | 200 | 111.11 |" in md
    assert "## Failed Cases" in md
    assert "expected 403 \\| got 200" in md

    assert find_secret_leaks({"status": "ok", "dbOk": True, "embeddingProvider": "local_hash"}) == []
    assert len(find_secret_leaks({"apiKey": "dummy"})) >= 1
    assert extract_first_para_id(
        reading_data={"blocks": [{"citedParaIds": ["Btmp_C01_S01_P0001"]}]}
    ) == "Btmp_C01_S01_P0001"
    assert extract_first_para_id(
        reading_data={"blocks": []},
        concepts_data={"concepts": [{"firstParaId": "Btmp_C01_S01_P0002"}]},
    ) == "Btmp_C01_S01_P0002"

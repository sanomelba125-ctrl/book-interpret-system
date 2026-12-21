# -*- coding: utf-8 -*-
"""Phase 4 只读分发 API 延迟与多并发压测脚本（含 SVG 分组柱状图导出）。"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from xml.sax.saxutils import escape as xml_escape

import httpx

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_BACKEND_URL = "http://127.0.0.1:8080"
DEFAULT_BOOK_ID = "e2e_wn"
DEFAULT_OUT_JSON = BASE_DIR / "data" / "phase4_latency_benchmark.json"
DEFAULT_OUT_MD = BASE_DIR / "data" / "phase4_latency_benchmark.md"
DEFAULT_OUT_SVG = BASE_DIR / "data" / "phase4_latency_chart.svg"
SLA_TARGET_MS = 200.0


def _percentile(sorted_vals: list[float], p: float) -> float:
    """线性插值百分位数计算（兼容单样本与任意长度列表）。"""
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * (p / 100.0)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def compute_latency_stats(
    samples_ms: list[float],
    total_elapsed_s: float,
    error_count: int,
) -> dict[str, Any]:
    """计算延迟分位统计、吞吐量与 200 ms SLA 判定结果。"""
    sorted_vals = sorted(float(x) for x in samples_ms)
    n_ok = len(sorted_vals)
    n_err = max(0, int(error_count))
    total_reqs = n_ok + n_err
    error_rate = (n_err / total_reqs) if total_reqs > 0 else 0.0
    elapsed = max(0.0, float(total_elapsed_s))
    rps = (n_ok / elapsed) if elapsed > 0.0 else 0.0

    if n_ok == 0:
        return {
            "count": 0,
            "avg_ms": 0.0,
            "p50_ms": 0.0,
            "p95_ms": 0.0,
            "p99_ms": 0.0,
            "max_ms": 0.0,
            "min_ms": 0.0,
            "rps": round(rps, 2),
            "total_elapsed_s": round(elapsed, 4),
            "error_count": n_err,
            "error_rate": round(error_rate, 6),
            "sla_pass": False,
        }

    avg_ms = sum(sorted_vals) / n_ok
    p50_ms = _percentile(sorted_vals, 50.0)
    p95_ms = _percentile(sorted_vals, 95.0)
    p99_ms = _percentile(sorted_vals, 99.0)
    sla_pass = avg_ms <= SLA_TARGET_MS and p95_ms <= SLA_TARGET_MS and n_err == 0
    return {
        "count": n_ok,
        "avg_ms": round(avg_ms, 3),
        "p50_ms": round(p50_ms, 3),
        "p95_ms": round(p95_ms, 3),
        "p99_ms": round(p99_ms, 3),
        "max_ms": round(sorted_vals[-1], 3),
        "min_ms": round(sorted_vals[0], 3),
        "rps": round(rps, 2),
        "total_elapsed_s": round(elapsed, 4),
        "error_count": n_err,
        "error_rate": round(error_rate, 6),
        "sla_pass": bool(sla_pass),
    }


def _extract_first_para_id(payload: Any) -> Optional[str]:
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    for block in data.get("blocks") or []:
        if not isinstance(block, dict):
            continue
        for pid in block.get("citedParaIds") or []:
            if isinstance(pid, str) and pid.strip():
                return pid.strip()
        for link in block.get("recallLinks") or []:
            if isinstance(link, dict):
                pid = link.get("targetParaId")
                if isinstance(pid, str) and pid.strip():
                    return pid.strip()
    for item in data.get("concepts") or []:
        if isinstance(item, dict):
            pid = item.get("firstParaId")
            if isinstance(pid, str) and pid.strip():
                return pid.strip()
    return None


def _timed_get(client: httpx.Client, url: str) -> tuple[float, bool, int, Optional[dict[str, Any]]]:
    t0 = time.perf_counter()
    try:
        resp = client.get(url)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        ok = resp.status_code == 200
        body = None
        if ok:
            try:
                parsed = resp.json()
                body = parsed if isinstance(parsed, dict) else None
            except Exception:
                body = None
        return elapsed_ms, ok, resp.status_code, body
    except Exception:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return elapsed_ms, False, 0, None


def _run_concurrent_level(
    url: str,
    concurrency: int,
    total_requests: int,
    timeout_s: float,
) -> dict[str, Any]:
    """使用每线程独立 httpx.Client（Keep-Alive 连接池）执行多并发压测。"""
    workers = max(1, min(int(concurrency), int(total_requests)))
    base_share, remainder = divmod(int(total_requests), workers)
    shares = [base_share + (1 if idx < remainder else 0) for idx in range(workers)]
    t_start_holder = [0.0]

    def _on_barrier_release() -> None:
        t_start_holder[0] = time.perf_counter()

    barrier = threading.Barrier(workers, action=_on_barrier_release)

    def _worker(count: int) -> tuple[list[float], int, float]:
        samples: list[float] = []
        errors = 0
        limits = httpx.Limits(max_connections=4, max_keepalive_connections=4)
        with httpx.Client(timeout=timeout_s, trust_env=False, limits=limits) as client:
            try:
                barrier.wait(timeout=10.0)
            except threading.BrokenBarrierError:
                pass
            for _ in range(count):
                ms, ok, _code, _body = _timed_get(client, url)
                if ok:
                    samples.append(ms)
                else:
                    errors += 1
            worker_end = time.perf_counter()
        return samples, errors, worker_end

    all_samples: list[float] = []
    total_errors = 0
    worker_ends: list[float] = []
    t_fallback = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_worker, n) for n in shares]
        for fut in concurrent.futures.as_completed(futures):
            s_part, e_part, end_ts = fut.result()
            all_samples.extend(s_part)
            total_errors += e_part
            worker_ends.append(end_ts)
    t_effective_start = t_start_holder[0] if t_start_holder[0] > 0.0 else t_fallback
    t_effective_end = max(worker_ends) if worker_ends else time.perf_counter()
    total_elapsed_s = max(0.0, t_effective_end - t_effective_start)
    return compute_latency_stats(all_samples, total_elapsed_s, total_errors)


def run_latency_benchmark(
    backend_url: str = DEFAULT_BACKEND_URL,
    book_id: str = DEFAULT_BOOK_ID,
    warm_requests: int = 50,
    concurrencies: Optional[list[int]] = None,
    requests_per_level: int = 120,
    timeout_s: float = 20.0,
) -> dict[str, Any]:
    """执行 Cold Pass + Warm 单线程基线 + 多并发扫描。"""
    backend = backend_url.rstrip("/")
    levels = list(concurrencies) if concurrencies else [1, 5, 10, 20]
    started_at = datetime.now(timezone.utc).isoformat()

    cold_results: dict[str, dict[str, Any]] = {}
    first_para_id: Optional[str] = None

    # Cold Pass：每个端点在预热前仅执行一次真实计时请求
    with httpx.Client(timeout=timeout_s, trust_env=False) as client:
        books_url = f"{backend}/api/v1/books"
        ms, ok, code, _ = _timed_get(client, books_url)
        cold_results["books_list"] = {"latency_ms": round(ms, 3), "http_status": code, "ok": ok}

        chapters_url = f"{backend}/api/v1/books/{book_id}/chapters"
        ms, ok, code, _ = _timed_get(client, chapters_url)
        cold_results["chapters_list"] = {"latency_ms": round(ms, 3), "http_status": code, "ok": ok}

        reading_url = f"{backend}/api/v1/books/{book_id}/chapters/1/reading"
        ms, ok, code, reading_body = _timed_get(client, reading_url)
        cold_results["chapter_reading"] = {"latency_ms": round(ms, 3), "http_status": code, "ok": ok}
        first_para_id = _extract_first_para_id(reading_body)

        concepts_url = f"{backend}/api/v1/books/{book_id}/concepts"
        if not first_para_id:
            ms, ok, code, concepts_body = _timed_get(client, concepts_url)
            cold_results["book_concepts"] = {"latency_ms": round(ms, 3), "http_status": code, "ok": ok}
            first_para_id = _extract_first_para_id(concepts_body)

        if not first_para_id:
            raise RuntimeError(f"Could not discover firstParaId for book '{book_id}' chapter 1")

        preview_url = f"{backend}/api/v1/books/{book_id}/paragraphs/{first_para_id}/preview"
        ms, ok, code, _ = _timed_get(client, preview_url)
        cold_results["paragraph_preview"] = {"latency_ms": round(ms, 3), "http_status": code, "ok": ok}

        if "book_concepts" not in cold_results:
            ms, ok, code, _ = _timed_get(client, concepts_url)
            cold_results["book_concepts"] = {"latency_ms": round(ms, 3), "http_status": code, "ok": ok}

        overview_url = f"{backend}/api/v1/dashboard/overview"
        ms, ok, code, _ = _timed_get(client, overview_url)
        cold_results["dashboard_overview"] = {"latency_ms": round(ms, 3), "http_status": code, "ok": ok}

    endpoints = [
        {"key": "books_list", "label": "GET /books", "path": "/api/v1/books"},
        {"key": "chapters_list", "label": "GET /chapters", "path": f"/api/v1/books/{book_id}/chapters"},
        {
            "key": "chapter_reading",
            "label": "GET /reading",
            "path": f"/api/v1/books/{book_id}/chapters/1/reading",
        },
        {
            "key": "paragraph_preview",
            "label": "GET /preview",
            "path": f"/api/v1/books/{book_id}/paragraphs/{first_para_id}/preview",
        },
        {"key": "book_concepts", "label": "GET /concepts", "path": f"/api/v1/books/{book_id}/concepts"},
        {"key": "dashboard_overview", "label": "GET /overview", "path": "/api/v1/dashboard/overview"},
    ]

    endpoint_reports: list[dict[str, Any]] = []
    all_sla_pass = True

    with httpx.Client(timeout=timeout_s, trust_env=False) as client:
        for ep in endpoints:
            full_url = f"{backend}{ep['path']}"
            cold_entry = cold_results[ep["key"]]
            if not cold_entry["ok"]:
                all_sla_pass = False

            # Warm 单线程基线
            warm_samples: list[float] = []
            warm_errors = 0
            t0 = time.perf_counter()
            for _ in range(warm_requests):
                ms, ok, _code, _ = _timed_get(client, full_url)
                if ok:
                    warm_samples.append(ms)
                else:
                    warm_errors += 1
            warm_elapsed = time.perf_counter() - t0
            warm_stats = compute_latency_stats(warm_samples, warm_elapsed, warm_errors)
            if not warm_stats["sla_pass"]:
                all_sla_pass = False

            # 多并发扫描
            concurrency_stats: dict[str, dict[str, Any]] = {}
            for conc in levels:
                c_stats = _run_concurrent_level(full_url, conc, requests_per_level, timeout_s)
                concurrency_stats[str(conc)] = c_stats
                if not c_stats["sla_pass"]:
                    all_sla_pass = False

            endpoint_reports.append(
                {
                    "key": ep["key"],
                    "label": ep["label"],
                    "path": ep["path"],
                    "cold": cold_entry,
                    "warm": warm_stats,
                    "concurrency": concurrency_stats,
                }
            )

    total_sweep_requests = len(endpoints) * len(levels) * requests_per_level
    return {
        "benchmark": "phase4_api_latency",
        "started_at": started_at,
        "backend_url": backend,
        "book_id": book_id,
        "first_para_id": first_para_id,
        "sla_target_ms": SLA_TARGET_MS,
        "warm_requests": warm_requests,
        "concurrencies": levels,
        "requests_per_level": requests_per_level,
        "total_sweep_requests": total_sweep_requests,
        "all_sla_pass": bool(all_sla_pass),
        "endpoints": endpoint_reports,
    }


def render_latency_svg(report: dict[str, Any]) -> str:
    """生成纯 Python 出版级 SVG 分组柱状图（P50 / P95 + 200 ms SLA 红色虚线）。"""
    endpoints = list(report.get("endpoints") or [])
    levels = [str(c) for c in (report.get("concurrencies") or [1, 5, 10, 20])]
    sla_ms = float(report.get("sla_target_ms") or SLA_TARGET_MS)
    palette = ["#93C5FD", "#3B82F6", "#1D4ED8", "#0F172A", "#6366F1", "#475569"]

    max_val = sla_ms
    for ep in endpoints:
        conc_map = ep.get("concurrency") or {}
        for c in levels:
            st = conc_map.get(c) or {}
            max_val = max(max_val, float(st.get("p50_ms") or 0.0), float(st.get("p95_ms") or 0.0))
    y_max = max(240.0, math.ceil((max_val * 1.15) / 50.0) * 50.0)

    width = 1040
    height = 700
    margin_l = 78
    margin_r = 36
    plot_w = width - margin_l - margin_r
    panel_h = 215
    panel_tops = [110, 415]

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect x="0" y="0" width="1040" height="700" fill="#FFFFFF"/>',
        '<style>',
        'text { font-family: "Segoe UI", "Microsoft YaHei", "PingFang SC", sans-serif; fill: #1E293B; }',
        '.title { font-size: 20px; font-weight: 700; }',
        '.subtitle { font-size: 12px; fill: #64748B; }',
        '.panel-title { font-size: 14px; font-weight: 600; fill: #0F172A; }',
        '.axis-label { font-size: 11px; fill: #475569; }',
        '.bar-val { font-size: 9px; fill: #334155; }',
        '.sla-label { font-size: 11px; font-weight: 600; fill: #DC2626; }',
        '</style>',
    ]

    book_id_raw = str(report.get("book_id") or "")
    overall = "PASS" if report.get("all_sla_pass") else "FAIL"
    sweep_n = int(report.get("total_sweep_requests") or 0)
    parts.append('<text x="40" y="38" class="title">Read-Only API Latency Benchmark (Multi-Concurrency)</text>')
    parts.append(
        f'<text x="40" y="59" class="subtitle">'
        f'{xml_escape(f"Book: {book_id_raw} | Requests/level: {report.get("requests_per_level", 0)} | Total sweep: {sweep_n} | SLA target: {sla_ms:.0f} ms | Overall: {overall}")}'
        f'</text>'
    )

    # Legend
    lx = 40
    ly = 82
    for idx, c in enumerate(levels):
        color = palette[idx % len(palette)]
        parts.append(f'<rect x="{lx}" y="{ly - 9}" width="12" height="12" rx="2" fill="{color}"/>')
        parts.append(f'<text x="{lx + 17}" y="{ly + 1}" class="axis-label">{xml_escape(f"C={c}")}</text>')
        lx += 70
    parts.append(
        f'<line x1="{lx + 10}" y1="{ly - 3}" x2="{lx + 38}" y2="{ly - 3}" stroke="#DC2626" stroke-width="2" stroke-dasharray="5,4"/>'
    )
    parts.append(f'<text x="{lx + 44}" y="{ly + 1}" class="sla-label">{xml_escape(f"{sla_ms:.0f} ms SLA")}</text>')

    panels = [
        ("p50_ms", "Panel A: P50 Median Latency (ms)", panel_tops[0]),
        ("p95_ms", "Panel B: P95 Tail Latency (ms)", panel_tops[1]),
    ]

    for metric_key, panel_title, top_y in panels:
        base_y = top_y + panel_h
        parts.append(f'<text x="{margin_l}" y="{top_y - 12}" class="panel-title">{xml_escape(panel_title)}</text>')
        parts.append(f'<rect x="{margin_l}" y="{top_y}" width="{plot_w}" height="{panel_h}" fill="#F8FAFC" stroke="#CBD5E1" stroke-width="1"/>')

        # Y gridlines (5 ticks)
        for step in range(5):
            frac = step / 4.0
            tick_val = y_max * frac
            gy = base_y - panel_h * frac
            parts.append(f'<line x1="{margin_l}" y1="{gy:.1f}" x2="{margin_l + plot_w}" y2="{gy:.1f}" stroke="#E2E8F0" stroke-width="1"/>')
            parts.append(
                f'<text x="{margin_l - 10}" y="{gy + 4:.1f}" text-anchor="end" class="axis-label">{tick_val:.0f}</text>'
            )

        # Grouped bars
        if endpoints:
            group_w = plot_w / len(endpoints)
            n_bars = max(1, len(levels))
            inner_w = group_w * 0.72
            bar_gap = 3.0
            bar_w = max(8.0, (inner_w - bar_gap * (n_bars - 1)) / n_bars)
            for ep_idx, ep in enumerate(endpoints):
                group_cx = margin_l + group_w * (ep_idx + 0.5)
                start_x = group_cx - (bar_w * n_bars + bar_gap * (n_bars - 1)) / 2.0
                conc_map = ep.get("concurrency") or {}
                for c_idx, c in enumerate(levels):
                    st = conc_map.get(c) or {}
                    val = max(0.0, float(st.get(metric_key) or 0.0))
                    bar_h = min(panel_h, (val / y_max) * panel_h)
                    bx = start_x + c_idx * (bar_w + bar_gap)
                    draw_h = max(1.0, bar_h) if val > 0 else 0.0
                    draw_y = base_y - draw_h
                    color = palette[c_idx % len(palette)]
                    parts.append(
                        f'<rect x="{bx:.1f}" y="{draw_y:.1f}" width="{bar_w:.1f}" height="{draw_h:.1f}" rx="2" fill="{color}"/>'
                    )
                    parts.append(
                        f'<text x="{bx + bar_w / 2.0:.1f}" y="{max(top_y + 10, draw_y - 4):.1f}" '
                        f'text-anchor="middle" class="bar-val">{val:.1f}</text>'
                    )
                label = xml_escape(str(ep.get("label") or ep.get("key") or ""))
                parts.append(
                    f'<text x="{group_cx:.1f}" y="{base_y + 20:.1f}" text-anchor="middle" class="axis-label">{label}</text>'
                )
        else:
            parts.append(
                f'<text x="{margin_l + plot_w / 2.0:.1f}" y="{top_y + panel_h / 2.0:.1f}" '
                f'text-anchor="middle" class="axis-label">No endpoint data</text>'
            )

        # Red dashed 200 ms SLA line
        sla_y = base_y - (sla_ms / y_max) * panel_h
        parts.append(
            f'<line x1="{margin_l}" y1="{sla_y:.1f}" x2="{margin_l + plot_w}" y2="{sla_y:.1f}" '
            f'stroke="#DC2626" stroke-width="1.8" stroke-dasharray="6,4"/>'
        )
        parts.append(
            f'<text x="{margin_l + plot_w - 6}" y="{sla_y - 6:.1f}" text-anchor="end" class="sla-label">'
            f'{xml_escape(f"{sla_ms:.0f} ms SLA")}</text>'
        )

    parts.append(
        f'<text x="40" y="{height - 20}" class="subtitle">'
        f'{xml_escape(f"Generated at {report.get("started_at", "")} | Loopback keep-alive pool per thread")}'
        f'</text>'
    )
    parts.append("</svg>")
    return "\n".join(parts)


def render_latency_markdown(report: dict[str, Any]) -> str:
    """将延迟压测 JSON 报告渲染为 Markdown 表格报告。"""
    sla_status = "PASS" if report.get("all_sla_pass") else "FAIL"
    sla_ms = float(report.get("sla_target_ms") or SLA_TARGET_MS)
    lines = [
        "# Phase 4 Read-Only API Latency Benchmark Report",
        "",
        f"- **Overall SLA Status**: `{sla_status}` (target: avg <= {sla_ms:.0f} ms, P95 <= {sla_ms:.0f} ms, 0 errors)",
        f"- **Started At (UTC)**: `{report.get('started_at', '')}`",
        f"- **Backend URL**: `{report.get('backend_url', '')}`",
        f"- **Book ID**: `{report.get('book_id', '')}` (`firstParaId`: `{report.get('first_para_id', '')}`)",
        f"- **Warm Baseline Requests/Endpoint**: `{report.get('warm_requests', 0)}`",
        f"- **Concurrency Levels**: `{report.get('concurrencies', [])}` (`{report.get('requests_per_level', 0)}` req/endpoint/level, total `{report.get('total_sweep_requests', 0)}`)",
        "- **Chart**: `phase4_latency_chart.svg`",
        "",
        "## Cold Pass & Warm Single-Thread Baseline",
        "",
        "| Endpoint | Cold (ms) | Warm Avg (ms) | Warm P50 | Warm P95 | Warm P99 | Warm Max | Errors | SLA |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for ep in report.get("endpoints") or []:
        label = str(ep.get("label") or ep.get("key") or "")
        cold_ms = float((ep.get("cold") or {}).get("latency_ms") or 0.0)
        warm = ep.get("warm") or {}
        st = "PASS" if warm.get("sla_pass") else "FAIL"
        lines.append(
            f"| `{label}` | {cold_ms:.3f} | {float(warm.get('avg_ms') or 0.0):.3f} | "
            f"{float(warm.get('p50_ms') or 0.0):.3f} | {float(warm.get('p95_ms') or 0.0):.3f} | "
            f"{float(warm.get('p99_ms') or 0.0):.3f} | {float(warm.get('max_ms') or 0.0):.3f} | "
            f"{int(warm.get('error_count') or 0)} | `{st}` |"
        )

    lines.extend(
        [
            "",
            "## Multi-Concurrency Sweep",
            "",
            "| Endpoint | C | Avg (ms) | P50 (ms) | P95 (ms) | P99 (ms) | Max (ms) | RPS | Errors | Error Rate | SLA |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    levels = [str(c) for c in (report.get("concurrencies") or [])]
    for ep in report.get("endpoints") or []:
        label = str(ep.get("label") or ep.get("key") or "")
        conc_map = ep.get("concurrency") or {}
        for c in levels:
            st_map = conc_map.get(c) or {}
            st = "PASS" if st_map.get("sla_pass") else "FAIL"
            lines.append(
                f"| `{label}` | {c} | {float(st_map.get('avg_ms') or 0.0):.3f} | "
                f"{float(st_map.get('p50_ms') or 0.0):.3f} | {float(st_map.get('p95_ms') or 0.0):.3f} | "
                f"{float(st_map.get('p99_ms') or 0.0):.3f} | {float(st_map.get('max_ms') or 0.0):.3f} | "
                f"{float(st_map.get('rps') or 0.0):.2f} | {int(st_map.get('error_count') or 0)} | "
                f"{float(st_map.get('error_rate') or 0.0):.4f} | `{st}` |"
            )
    lines.append("")
    return "\n".join(lines)


def _parse_concurrencies(raw: str) -> list[int]:
    values = [int(x.strip()) for x in raw.split(",") if x.strip()]
    if not values or any(v < 1 for v in values):
        raise ValueError(f"Invalid --concurrencies value: {raw!r}")
    return values


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark Phase 4 read-only API latency.")
    parser.add_argument("--backend-url", default=DEFAULT_BACKEND_URL)
    parser.add_argument("--book-id", default=DEFAULT_BOOK_ID)
    parser.add_argument("--warm-requests", type=int, default=50)
    parser.add_argument("--concurrencies", default="1,5,10,20")
    parser.add_argument("--requests-per-level", type=int, default=120)
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--out-json", type=Path, default=DEFAULT_OUT_JSON)
    parser.add_argument("--out-md", type=Path, default=DEFAULT_OUT_MD)
    parser.add_argument("--out-svg", type=Path, default=DEFAULT_OUT_SVG)
    args = parser.parse_args(argv)

    levels = _parse_concurrencies(args.concurrencies)
    report = run_latency_benchmark(
        backend_url=args.backend_url,
        book_id=args.book_id,
        warm_requests=args.warm_requests,
        concurrencies=levels,
        requests_per_level=args.requests_per_level,
        timeout_s=args.timeout,
    )

    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_md.parent.mkdir(parents=True, exist_ok=True)
    args.out_svg.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    args.out_md.write_text(render_latency_markdown(report), encoding="utf-8")
    args.out_svg.write_text(render_latency_svg(report), encoding="utf-8")

    print(
        f"[latency] all_sla_pass={report['all_sla_pass']} "
        f"endpoints={len(report['endpoints'])} sweep_requests={report['total_sweep_requests']}"
    )
    return 0 if report["all_sla_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())

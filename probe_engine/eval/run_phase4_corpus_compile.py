# -*- coding: utf-8 -*-
"""Phase 4 语料编译编排脚本（严格通过 Spring Boot REST API 触发、轮询与合规核验）。"""
import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import BASE_DIR

TERMINAL_STATUSES = frozenset(
    {
        "COMPLETED",
        "COMPLETED_CACHED",
        "COMPLETED_DEGRADED",
        "EVALUATED_PASS",
        "EVALUATED_DEGRADED",
        "FAILED",
    }
)

COMPLETED_STATUSES = TERMINAL_STATUSES - {"FAILED"}

PHASE4_LIVE_DEMO_TARGETS: list[dict[str, Any]] = [
    {
        "bookId": "e2e_wn",
        "chapters": [1, 2],
        "mode": "live",
        "enableTrack2": True,
        "forceRecompute": True,
    },
    {
        "bookId": "e2e_franklin",
        "chapters": [1],
        "mode": "live",
        "enableTrack2": True,
        "forceRecompute": True,
    },
]


def _unwrap_api_data(resp: httpx.Response) -> Any:
    resp.raise_for_status()
    payload = resp.json()
    if isinstance(payload, dict) and "data" in payload:
        return payload["data"]
    return payload


def check_reading_invariants(reading_data: dict[str, Any]) -> dict[str, Any]:
    """核验单章双源阅读资产的版权与引用硬不变量。"""
    ext_leaks = 0
    quotes_over_100 = 0
    non_https_urls = 0
    leak_blocks: list[str] = []
    long_quote_blocks: list[str] = []
    bad_url_cards: list[str] = []

    for block in reading_data.get("blocks") or []:
        btype = str(block.get("blockType") or "")
        bid = str(block.get("blockId") or "")
        cited = block.get("citedParaIds") or []
        quotes = block.get("shortQuotes") or []
        recall_links = block.get("recallLinks") or []
        if btype == "EXTERNAL_EXTENSION" and (cited or quotes or recall_links):
            ext_leaks += 1
            leak_blocks.append(bid)
        for q in quotes:
            if isinstance(q, str) and len(q) > 100:
                quotes_over_100 += 1
                long_quote_blocks.append(bid)

    for card in reading_data.get("critiqueCards") or []:
        cid = str(card.get("cardId") or "")
        for ev in card.get("evidences") or []:
            url = str(ev.get("url") or "").strip()
            if not url.startswith("https://"):
                non_https_urls += 1
                bad_url_cards.append(cid)

    return {
        "ext_leaks": ext_leaks,
        "quotes_over_100": quotes_over_100,
        "non_https_urls": non_https_urls,
        "leak_blocks": leak_blocks,
        "long_quote_blocks": long_quote_blocks,
        "bad_url_cards": bad_url_cards,
        "block_count": len(reading_data.get("blocks") or []),
        "critique_card_count": len(reading_data.get("critiqueCards") or []),
        "degraded_block_count": int(reading_data.get("degradedBlockCount") or 0),
        "all_passed": (ext_leaks == 0 and quotes_over_100 == 0 and non_https_urls == 0),
    }


def _trigger_compile(
    client: httpx.Client,
    backend_url: str,
    book_id: str,
    chapters: Optional[list[int]],
    mode: str,
    enable_track2: bool,
    force_recompute: bool,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "mode": mode,
        "enableTrack2": enable_track2,
        "forceRecompute": force_recompute,
    }
    if chapters:
        body["chapters"] = chapters
    resp = client.post(
        f"{backend_url.rstrip('/')}/api/v1/books/{book_id}/compile",
        json=body,
        timeout=30.0,
    )
    return _unwrap_api_data(resp)


def _poll_task(
    client: httpx.Client,
    backend_url: str,
    task_id: str,
    poll_timeout_sec: int,
    poll_interval_sec: float = 2.0,
) -> tuple[dict[str, Any], bool]:
    """轮询任务直到进入终态；返回 (task_data, timed_out)。"""
    deadline = time.monotonic() + float(poll_timeout_sec)
    last_data: dict[str, Any] = {"taskId": task_id, "status": "PENDING"}
    url = f"{backend_url.rstrip('/')}/api/v1/tasks/{task_id}"

    consecutive_errors = 0
    while True:
        try:
            resp = client.get(url, timeout=30.0)
            data = _unwrap_api_data(resp)
            consecutive_errors = 0
        except (httpx.TransportError, httpx.TimeoutException, httpx.HTTPStatusError) as exc:
            is_transient = not isinstance(exc, httpx.HTTPStatusError) or (
                exc.response.status_code == 429 or exc.response.status_code >= 500
            )
            consecutive_errors += 1
            if not is_transient or consecutive_errors > 3:
                raise
            if time.monotonic() >= deadline:
                return last_data, True
            time.sleep(poll_interval_sec)
            continue
        if isinstance(data, dict):
            last_data = data
        status = str(last_data.get("status") or "").upper()
        if status in TERMINAL_STATUSES:
            return last_data, False
        if time.monotonic() >= deadline:
            return last_data, True
        time.sleep(poll_interval_sec)


def _fetch_concepts(
    client: httpx.Client,
    backend_url: str,
    book_id: str,
    task_id: Optional[str] = None,
) -> dict[str, Any]:
    params = {"taskId": task_id} if task_id else None
    resp = client.get(
        f"{backend_url.rstrip('/')}/api/v1/books/{book_id}/concepts",
        params=params,
        timeout=30.0,
    )
    data = _unwrap_api_data(resp)
    return data if isinstance(data, dict) else {"totalCount": 0, "concepts": []}


def _fetch_reading(
    client: httpx.Client,
    backend_url: str,
    book_id: str,
    chapter_no: int,
    task_id: Optional[str] = None,
) -> dict[str, Any]:
    params = {"taskId": task_id} if task_id else None
    resp = client.get(
        f"{backend_url.rstrip('/')}/api/v1/books/{book_id}/chapters/{chapter_no}/reading",
        params=params,
        timeout=30.0,
    )
    data = _unwrap_api_data(resp)
    return data if isinstance(data, dict) else {}


def _extract_telemetry(task_data: dict[str, Any]) -> dict[str, Any]:
    metrics = task_data.get("metrics") or {}
    return {
        "totalLlmCalls": int(metrics.get("totalLlmCalls") or 0),
        "fallbackCalls": int(metrics.get("fallbackCalls") or 0),
        "totalTokens": int(metrics.get("totalTokens") or 0),
        "estimatedCostCny": float(metrics.get("estimatedCostCny") or 0.0),
        "totalElapsedMs": int(metrics.get("totalElapsedMs") or 0),
    }


def _audit_chapters(
    client: httpx.Client,
    backend_url: str,
    book_id: str,
    target_chapters: list[int],
    task_id: Optional[str] = None,
) -> tuple[list[dict[str, Any]], int, int, int]:
    chapter_audits: list[dict[str, Any]] = []
    agg_ext_leaks = 0
    agg_quotes_over_100 = 0
    agg_non_https_urls = 0
    for ch_no in target_chapters:
        try:
            reading = _fetch_reading(client, backend_url, book_id, ch_no, task_id=task_id)
            inv = check_reading_invariants(reading)
            agg_ext_leaks += inv["ext_leaks"]
            agg_quotes_over_100 += inv["quotes_over_100"]
            agg_non_https_urls += inv["non_https_urls"]
            chapter_audits.append(
                {
                    "chapterNo": ch_no,
                    "status": reading.get("status"),
                    "faithfulnessScore": reading.get("faithfulnessScore"),
                    "completenessScore": reading.get("completenessScore"),
                    "invariants": inv,
                }
            )
        except Exception as exc:
            chapter_audits.append(
                {
                    "chapterNo": ch_no,
                    "status": "READ_ERROR",
                    "error": str(exc),
                    "invariants": {
                        "ext_leaks": 0,
                        "quotes_over_100": 0,
                        "non_https_urls": 0,
                        "all_passed": False,
                    },
                }
            )
    return chapter_audits, agg_ext_leaks, agg_quotes_over_100, agg_non_https_urls


def _compile_and_audit_book(
    client: httpx.Client,
    backend_url: str,
    book_id: str,
    chapters: Optional[list[int]],
    requested_mode: str,
    enable_track2: bool,
    force_recompute: bool,
    poll_timeout_sec: int,
    fallback_offline: bool,
) -> dict[str, Any]:
    effective_mode = requested_mode
    fallback_reason: Optional[str] = None
    live_attempt_summary: Optional[dict[str, Any]] = None

    def _run_once(run_mode: str) -> dict[str, Any]:
        accepted = _trigger_compile(
            client=client,
            backend_url=backend_url,
            book_id=book_id,
            chapters=chapters,
            mode=run_mode,
            enable_track2=enable_track2,
            force_recompute=force_recompute,
        )
        task_id = str(accepted.get("taskId") or "")
        if not task_id:
            raise RuntimeError(f"编译接口未返回 taskId: {accepted}")
        task_data, timed_out = _poll_task(
            client=client,
            backend_url=backend_url,
            task_id=task_id,
            poll_timeout_sec=poll_timeout_sec,
        )
        concepts_data: dict[str, Any] = {"totalCount": 0, "concepts": []}
        if not timed_out:
            try:
                concepts_data = _fetch_concepts(client, backend_url, book_id, task_id=task_id)
            except Exception as exc:
                concepts_data = {"totalCount": 0, "concepts": [], "error": str(exc)}
        return {
            "taskId": task_id,
            "task_data": task_data,
            "timed_out": timed_out,
            "concepts_data": concepts_data,
        }

    run_res: Optional[dict[str, Any]] = None
    first_error: Optional[str] = None
    first_is_conflict = False
    try:
        run_res = _run_once(requested_mode)
    except httpx.HTTPStatusError as exc:
        first_error = str(exc)
        first_is_conflict = exc.response.status_code == 409
    except Exception as exc:
        first_error = str(exc)

    # 若轮询超时且任务仍在运行，绝不触发二次编译/offline 回退（避免 409 BOOK_COMPILE_IN_PROGRESS）
    if run_res is not None and run_res["timed_out"]:
        task_data = run_res["task_data"]
        return {
            "bookId": book_id,
            "taskId": run_res["taskId"],
            "requested_mode": requested_mode,
            "effective_mode": effective_mode,
            "fallback_reason": None,
            "live_attempt": None,
            "status": "timeout_still_running",
            "last_polled_status": task_data.get("status"),
            "errorMessage": task_data.get("errorMessage"),
            "chapters_requested": chapters or [],
            "concepts_total_count": 0,
            "telemetry": _extract_telemetry(task_data),
            "invariants_summary": {
                "ext_leaks": 0,
                "quotes_over_100": 0,
                "non_https_urls": 0,
            },
            "chapters": [],
            "all_invariants_passed": False,
        }

    if fallback_offline and requested_mode == "live" and not first_is_conflict:
        need_fallback = False
        if first_error is not None:
            need_fallback = True
            fallback_reason = f"live_exception: {first_error}"
        elif run_res is not None:
            st = str(run_res["task_data"].get("status") or "").upper()
            c_cnt = int(run_res["concepts_data"].get("totalCount") or 0)
            if st in TERMINAL_STATUSES:
                if st == "FAILED":
                    need_fallback = True
                    err_msg = run_res["task_data"].get("errorMessage") or "unknown"
                    fallback_reason = f"live_failed: {err_msg}"
                elif c_cnt == 0:
                    need_fallback = True
                    fallback_reason = "live_concepts_total_count_0"

        if need_fallback:
            if run_res is not None:
                live_attempt_summary = {
                    "taskId": run_res["taskId"],
                    "status": run_res["task_data"].get("status"),
                    "timed_out": run_res["timed_out"],
                    "concept_count": int(run_res["concepts_data"].get("totalCount") or 0),
                    "telemetry": _extract_telemetry(run_res["task_data"]),
                }
            effective_mode = "offline_fallback"
            run_res = _run_once("offline")
    elif first_error is not None:
        return {
            "bookId": book_id,
            "requested_mode": requested_mode,
            "effective_mode": effective_mode,
            "fallback_reason": None,
            "status": "CONFLICT" if first_is_conflict else "ERROR",
            "error": first_error,
            "all_invariants_passed": False,
        }

    assert run_res is not None
    task_id = run_res["taskId"]
    task_data = run_res["task_data"]
    timed_out = run_res["timed_out"]
    concepts_data = run_res["concepts_data"]

    target_chapters = chapters or [
        int(c["chapterNo"]) for c in (task_data.get("chapters") or []) if "chapterNo" in c
    ]
    chapter_audits, agg_ext_leaks, agg_quotes_over_100, agg_non_https_urls = _audit_chapters(
        client=client,
        backend_url=backend_url,
        book_id=book_id,
        target_chapters=target_chapters,
        task_id=task_id,
    )

    all_passed = (
        not timed_out
        and str(task_data.get("status") or "").upper() != "FAILED"
        and bool(chapter_audits)
        and agg_ext_leaks == 0
        and agg_quotes_over_100 == 0
        and agg_non_https_urls == 0
        and all(c["invariants"].get("all_passed", False) for c in chapter_audits)
    )

    return {
        "bookId": book_id,
        "taskId": task_id,
        "requested_mode": requested_mode,
        "effective_mode": effective_mode,
        "fallback_reason": fallback_reason,
        "live_attempt": live_attempt_summary,
        "status": "timeout_still_running" if timed_out else task_data.get("status"),
        "errorMessage": task_data.get("errorMessage"),
        "chapters_requested": target_chapters,
        "concepts_total_count": int(concepts_data.get("totalCount") or 0),
        "telemetry": _extract_telemetry(task_data),
        "invariants_summary": {
            "ext_leaks": agg_ext_leaks,
            "quotes_over_100": agg_quotes_over_100,
            "non_https_urls": agg_non_https_urls,
        },
        "chapters": chapter_audits,
        "all_invariants_passed": all_passed,
    }


def _snapshot_book(
    client: httpx.Client,
    backend_url: str,
    book_id: str,
    chapters: list[int],
) -> dict[str, Any]:
    """只读快照模式：不触发编译，直接读取最近已完成任务的遥测、概念与双源不变量。"""
    base = backend_url.rstrip("/")
    _unwrap_api_data(client.get(f"{base}/api/v1/books/{book_id}", timeout=30.0))
    tasks = _unwrap_api_data(
        client.get(f"{base}/api/v1/books/{book_id}/tasks", params={"limit": 10}, timeout=30.0)
    )
    task_list = tasks if isinstance(tasks, list) else []
    selected_task_id: Optional[str] = None
    for t in task_list:
        if not isinstance(t, dict):
            continue
        st = str(t.get("status") or "").upper()
        if st in COMPLETED_STATUSES and t.get("taskId"):
            selected_task_id = str(t["taskId"])
            break
    if not selected_task_id and task_list and isinstance(task_list[0], dict):
        selected_task_id = str(task_list[0].get("taskId") or "") or None

    if not selected_task_id:
        return {
            "bookId": book_id,
            "taskId": None,
            "requested_mode": "snapshot",
            "effective_mode": "snapshot",
            "fallback_reason": None,
            "status": "NO_TASK",
            "chapters_requested": chapters,
            "concepts_total_count": 0,
            "telemetry": _extract_telemetry({}),
            "invariants_summary": {
                "ext_leaks": 0,
                "quotes_over_100": 0,
                "non_https_urls": 0,
            },
            "chapters": [],
            "all_invariants_passed": False,
        }

    task_data = _unwrap_api_data(client.get(f"{base}/api/v1/tasks/{selected_task_id}", timeout=30.0))
    if not isinstance(task_data, dict):
        task_data = {}
    concepts_data = _fetch_concepts(client, backend_url, book_id, task_id=selected_task_id)
    chapter_audits, agg_ext_leaks, agg_quotes_over_100, agg_non_https_urls = _audit_chapters(
        client=client,
        backend_url=backend_url,
        book_id=book_id,
        target_chapters=chapters,
        task_id=selected_task_id,
    )
    mode_val = str(task_data.get("mode") or "unknown")
    status_val = str(task_data.get("status") or "UNKNOWN")
    all_passed = (
        status_val.upper() in COMPLETED_STATUSES
        and bool(chapter_audits)
        and agg_ext_leaks == 0
        and agg_quotes_over_100 == 0
        and agg_non_https_urls == 0
        and all(c["invariants"].get("all_passed", False) for c in chapter_audits)
    )
    return {
        "bookId": book_id,
        "taskId": selected_task_id,
        "requested_mode": mode_val,
        "effective_mode": mode_val,
        "fallback_reason": None,
        "live_attempt": None,
        "status": status_val,
        "errorMessage": task_data.get("errorMessage"),
        "chapters_requested": chapters,
        "concepts_total_count": int(concepts_data.get("totalCount") or 0),
        "telemetry": _extract_telemetry(task_data),
        "invariants_summary": {
            "ext_leaks": agg_ext_leaks,
            "quotes_over_100": agg_quotes_over_100,
            "non_https_urls": agg_non_https_urls,
        },
        "chapters": chapter_audits,
        "all_invariants_passed": all_passed,
    }


def _render_corpus_compile_md(report: dict[str, Any]) -> str:
    lines: list[str] = [
        "# Phase 4 语料编译与版权不变量报告",
        "",
        f"- 生成时间 (UTC): `{report['generated_at']}`",
        f"- Preset: `{report['preset']}`",
        f"- 后端地址: `{report['backend_url']}`",
        f"- 全量不变量通过: `{report['all_passed']}`",
        "",
        "## 书目编译汇总",
        "",
        "| Book | Task ID | 请求模式 | 生效模式 | 状态 | 概念数 | LLM调用 | Fallback | Tokens | 耗时(ms) | ext_leaks | >100字 | non-HTTPS |",
        "| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    fallback_notes: list[str] = []
    for b in report.get("books", []):
        tel = b.get("telemetry") or {}
        inv = b.get("invariants_summary") or {}
        lines.append(
            f"| `{b.get('bookId')}` | `{b.get('taskId', '-')}` | `{b.get('requested_mode')}` | `{b.get('effective_mode')}` | `{b.get('status')}` | {b.get('concepts_total_count', 0)} | {tel.get('totalLlmCalls', 0)} | {tel.get('fallbackCalls', 0)} | {tel.get('totalTokens', 0)} | {tel.get('totalElapsedMs', 0)} | {inv.get('ext_leaks', 0)} | {inv.get('quotes_over_100', 0)} | {inv.get('non_https_urls', 0)} |"
        )
        if b.get("fallback_reason"):
            fallback_notes.append(
                f"- 回退说明 (`{b.get('bookId')}`): `{b.get('fallback_reason')}`"
            )
    if fallback_notes:
        lines.extend(["", "### 回退记录", "", *fallback_notes])
    lines.append("")
    return "\n".join(lines)


def _upload_book(
    client: httpx.Client,
    backend_url: str,
    file_path: Path,
    book_id: str,
    title: str,
    author: str,
    policy: str,
    overwrite: bool,
) -> dict[str, Any]:
    with file_path.open("rb") as fh:
        files = {"file": (file_path.name, fh, "application/octet-stream")}
        data = {
            "bookId": book_id,
            "title": title,
            "author": author,
            "copyrightPolicy": policy,
            "overwrite": "true" if overwrite else "false",
        }
        resp = client.post(
            f"{backend_url.rstrip('/')}/api/v1/books/upload",
            files=files,
            data=data,
            timeout=60.0,
        )
    return _unwrap_api_data(resp)


def _parse_chapters_arg(raw: Optional[str]) -> Optional[list[int]]:
    if not raw or not raw.strip():
        return None
    return [int(x.strip()) for x in raw.split(",") if x.strip()]


def main() -> None:
    ap = argparse.ArgumentParser(description="Phase 4 Spring Boot 语料编译与入库编排工具")
    ap.add_argument(
        "--preset",
        required=True,
        choices=["phase4-live-demo", "snapshot-current", "onboard-book"],
    )
    ap.add_argument("--backend-url", default="http://127.0.0.1:8080")
    ap.add_argument("--poll-timeout", type=int, default=900)
    ap.add_argument("--fallback-offline", action="store_true")
    ap.add_argument(
        "--out-json",
        default=str(BASE_DIR / "data" / "phase4_corpus_compile_report.json"),
    )
    ap.add_argument(
        "--out-md",
        default=str(BASE_DIR / "data" / "phase4_corpus_compile_report.md"),
    )
    # onboard-book 专属参数
    ap.add_argument("--file", default=None)
    ap.add_argument("--book-id", default=None)
    ap.add_argument("--title", default=None)
    ap.add_argument("--author", default="")
    ap.add_argument(
        "--policy",
        default="RESTRICTED_SANDBOX",
        choices=["PUBLIC_DOMAIN", "RESTRICTED_SANDBOX"],
    )
    ap.add_argument("--mode", default="live", choices=["live", "offline"])
    ap.add_argument("--chapters", default=None)
    ap.add_argument("--overwrite", action="store_true")
    args = ap.parse_args()

    with httpx.Client(trust_env=False) as client:
        if args.preset in ("phase4-live-demo", "snapshot-current"):
            results: list[dict[str, Any]] = []
            for target in PHASE4_LIVE_DEMO_TARGETS:
                if args.preset == "snapshot-current":
                    res = _snapshot_book(
                        client=client,
                        backend_url=args.backend_url,
                        book_id=target["bookId"],
                        chapters=target["chapters"],
                    )
                else:
                    res = _compile_and_audit_book(
                        client=client,
                        backend_url=args.backend_url,
                        book_id=target["bookId"],
                        chapters=target["chapters"],
                        requested_mode=target["mode"],
                        enable_track2=target["enableTrack2"],
                        force_recompute=target["forceRecompute"],
                        poll_timeout_sec=args.poll_timeout,
                        fallback_offline=args.fallback_offline,
                    )
                results.append(res)

            report = {
                "preset": args.preset,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "backend_url": args.backend_url,
                "all_passed": all(r.get("all_invariants_passed", False) for r in results),
                "books": results,
            }
            out_json = Path(args.out_json)
            out_md = Path(args.out_md)
            out_json.parent.mkdir(parents=True, exist_ok=True)
            out_json.write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            out_md.parent.mkdir(parents=True, exist_ok=True)
            out_md.write_text(_render_corpus_compile_md(report), encoding="utf-8")
            print(json.dumps(report, ensure_ascii=False, indent=2))
            if not report["all_passed"]:
                sys.exit(1)
            return

        # onboard-book
        if not args.file or not args.book_id or not args.title:
            ap.error("onboard-book 需要 --file、--book-id 与 --title 参数。")
        file_path = Path(args.file).expanduser().resolve()
        if not file_path.is_file():
            raise FileNotFoundError(f"图书文件不存在: {file_path}")

        uploaded = _upload_book(
            client=client,
            backend_url=args.backend_url,
            file_path=file_path,
            book_id=args.book_id,
            title=args.title,
            author=args.author,
            policy=args.policy,
            overwrite=args.overwrite,
        )
        chapters = _parse_chapters_arg(args.chapters)
        compile_res = _compile_and_audit_book(
            client=client,
            backend_url=args.backend_url,
            book_id=args.book_id,
            chapters=chapters,
            requested_mode=args.mode,
            enable_track2=True,
            force_recompute=True,
            poll_timeout_sec=args.poll_timeout,
            fallback_offline=args.fallback_offline,
        )
        summary = {
            "preset": args.preset,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "backend_url": args.backend_url,
            "uploaded": uploaded,
            "compile": compile_res,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        if not compile_res.get("all_invariants_passed", False):
            sys.exit(1)


if __name__ == "__main__":
    main()

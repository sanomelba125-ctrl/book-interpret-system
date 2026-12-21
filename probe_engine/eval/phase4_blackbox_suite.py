# -*- coding: utf-8 -*-
"""Phase 4 端到端黑盒验收套件（BB-01 ~ BB-16，全 offline 模式，零 LLM 费用）。"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_BACKEND_URL = "http://127.0.0.1:8080"
DEFAULT_AI_URL = "http://127.0.0.1:8000"
DEFAULT_OUT_JSON = BASE_DIR / "data" / "phase4_blackbox_report.json"
DEFAULT_OUT_MD = BASE_DIR / "data" / "phase4_blackbox_report.md"

TMP_BOOK_ID = "bb_smoke_tmp"
TMP_TITLE = "BlackBox Smoke Book"
TMP_AUTHOR = "QA Suite"
TMP_TITLE_UPDATED = "BlackBox Smoke Book Updated"
TMP_AUTHOR_UPDATED = "QA Suite v2"
MISSING_PARA_ID = "Bbb_smoke_tmp_C99_S99_P9999"

TERMINAL_STATUSES = {
    "COMPLETED",
    "COMPLETED_CACHED",
    "COMPLETED_DEGRADED",
    "EVALUATED_PASS",
    "EVALUATED_DEGRADED",
    "FAILED",
    "CANCELLED",
}

FORBIDDEN_SECRET_PATTERNS = (
    "token",
    "apikey",
    "api_key",
    "password",
    "passwd",
    "secret",
    "sk-",
    "authorization",
    "mysql://",
    "-----begin",
)

SMOKE_BOOK_TEXT = (
    "Chapter 1: Division of Labor and Specialization\n"
    "\n"
    "Section 1.1: Productivity Gains in the Pin Factory\n"
    "\n"
    "Division of labor drives the greatest improvement in the productive powers of labor. "
    "In a classic pin factory observed by Adam Smith in The Wealth of Nations, a single worker "
    "performing every step alone might struggle to produce twenty pins in a day. "
    "When production is divided into eighteen distinct operations—drawing wire, straightening, "
    "cutting, pointing, grinding, and attaching the head—ten workers can collectively produce "
    "forty-eight thousand pins per day.\n"
    "\n"
    "Three mechanisms explain these productivity gains from specialization. "
    "First, dexterity rises when each artisan repeats one focused task. "
    "Second, switching costs disappear because workers stay at a single station without changing tools. "
    "Third, concentrated attention encourages the invention of labor-saving machinery.\n"
    "\n"
    "Section 1.2: Market Extent and Economic Exchange\n"
    "\n"
    "Specialization is strictly limited by the extent of the market. "
    "In an isolated village, economic exchange is too small to sustain a full-time nail maker "
    "or a dedicated carpenter, so households must produce many goods themselves. "
    "Water carriage and open trade networks widen the market, enabling towns and ports to support "
    "deeper division of labor, steady capital accumulation, and mutual prosperity through voluntary trade.\n"
)

SMOKE_BOOK_OVERWRITE_TEXT = (
    SMOKE_BOOK_TEXT
    + "\n"
    + "Overwritten revision note: this updated manuscript resets stale parsed metadata and concepts.\n"
)


def find_secret_leaks(payload: Any, path: str = "$") -> list[str]:
    """递归检查 JSON 键名与字符串值中是否包含敏感字段名或密钥特征。"""
    leaks: list[str] = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            key_str = str(key)
            key_low = key_str.lower()
            for pat in FORBIDDEN_SECRET_PATTERNS:
                if pat in key_low:
                    leaks.append(f"key {path}.{key_str} matched '{pat}'")
            leaks.extend(find_secret_leaks(value, f"{path}.{key_str}"))
    elif isinstance(payload, list):
        for idx, item in enumerate(payload):
            leaks.extend(find_secret_leaks(item, f"{path}[{idx}]"))
    elif isinstance(payload, str):
        val_low = payload.lower()
        for pat in FORBIDDEN_SECRET_PATTERNS:
            if pat in val_low:
                leaks.append(f"value {path} matched '{pat}'")
    return leaks


def extract_first_para_id(
    reading_data: Optional[dict[str, Any]] = None,
    concepts_data: Optional[dict[str, Any]] = None,
) -> Optional[str]:
    """从章节阅读资产或概念表中提取首个合法段落坐标 ID。"""
    if isinstance(reading_data, dict):
        for block in reading_data.get("blocks") or []:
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
    if isinstance(concepts_data, dict):
        for item in concepts_data.get("concepts") or []:
            if isinstance(item, dict):
                pid = item.get("firstParaId")
                if isinstance(pid, str) and pid.strip():
                    return pid.strip()
    return None


def _safe_json(resp: httpx.Response) -> dict[str, Any]:
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {"raw": data}
    except Exception:
        return {"raw_text": resp.text[:300]}


def _poll_task(
    client: httpx.Client,
    backend_url: str,
    task_id: str,
    *,
    timeout_s: float = 90.0,
    interval_s: float = 0.5,
    expected_agg_version: Optional[str] = None,
) -> tuple[int, dict[str, Any]]:
    """轮询 GET /api/v1/tasks/{taskId} 直至任务进入终态（Refresh 时校验 aggPromptVersion 避免读到旧状态）。"""
    deadline = time.monotonic() + timeout_s
    last_status_code = 0
    last_data: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.get(f"{backend_url}/api/v1/tasks/{task_id}")
        last_status_code = resp.status_code
        body = _safe_json(resp)
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        last_data = data
        status = str(data.get("status") or "")
        agg_ver = str(data.get("aggPromptVersion") or "")
        version_ok = (expected_agg_version is None) or (agg_ver == expected_agg_version)
        if resp.status_code == 200 and version_ok and status in TERMINAL_STATUSES:
            return last_status_code, last_data
        time.sleep(interval_s)
    raise AssertionError(
        f"Polling task '{task_id}' timed out after {timeout_s:.1f}s; "
        f"last HTTP={last_status_code}, status={last_data.get('status')}, "
        f"aggPromptVersion={last_data.get('aggPromptVersion')}"
    )


def _find_chapter_row(task_data: dict[str, Any], chapter_no: int = 1) -> Optional[dict[str, Any]]:
    for row in task_data.get("chapters") or []:
        if isinstance(row, dict) and int(row.get("chapterNo") or 0) == chapter_no:
            return row
    return None


def _is_nonempty_sha256(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    s = value.strip().lower()
    return len(s) == 64 and all(ch in "0123456789abcdef" for ch in s)


def _best_effort_delete_tmp(client: httpx.Client, backend_url: str) -> str:
    """清理临时测试书 bb_smoke_tmp（404 视为已清理）。"""
    try:
        resp = client.delete(f"{backend_url}/api/v1/books/{TMP_BOOK_ID}")
        if resp.status_code == 200:
            return "deleted"
        if resp.status_code == 404:
            return "already_absent"
        return f"unexpected_http_{resp.status_code}"
    except Exception as exc:
        return f"cleanup_error:{type(exc).__name__}"


def run_blackbox_suite(
    backend_url: str = DEFAULT_BACKEND_URL,
    ai_url: str = DEFAULT_AI_URL,
    timeout_s: float = 20.0,
) -> dict[str, Any]:
    """执行 BB-01..BB-16 黑盒验收套件并在 finally 中确保清理临时测试书。"""
    backend = backend_url.rstrip("/")
    ai = ai_url.rstrip("/")
    started_at = datetime.now(timezone.utc).isoformat()
    suite_t0 = time.perf_counter()

    cases: list[dict[str, Any]] = []
    ctx: dict[str, Any] = {
        "bb_task_id": None,
        "initial_hashes": {},
        "first_para_id": None,
        "last_http_status": None,
    }

    def run_case(case_id: str, name: str, fn: Callable[[], str]) -> None:
        t0 = time.perf_counter()
        ctx["last_http_status"] = None
        try:
            detail = fn()
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            cases.append(
                {
                    "id": case_id,
                    "name": name,
                    "status": "PASS",
                    "http_status": ctx["last_http_status"],
                    "elapsed_ms": elapsed_ms,
                    "detail": detail,
                }
            )
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            cases.append(
                {
                    "id": case_id,
                    "name": name,
                    "status": "FAIL",
                    "http_status": ctx["last_http_status"],
                    "elapsed_ms": elapsed_ms,
                    "detail": f"{type(exc).__name__}: {exc}",
                }
            )

    cleanup_status = "not_run"
    with httpx.Client(timeout=timeout_s, trust_env=False) as client:
        # 避免历史中断残留干扰 BB-04（服务未启动或连不通时不提前崩溃，交由用例记录并正常落盘报告）
        try:
            pre_check = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}")
            if pre_check.status_code == 200:
                _best_effort_delete_tmp(client, backend)
        except Exception:
            pass

        try:
            def bb01() -> str:
                resp = client.get(f"{backend}/api/v1/system/ai-health")
                ctx["last_http_status"] = resp.status_code
                assert resp.status_code == 200, f"expected 200, got {resp.status_code}"
                body = _safe_json(resp)
                data = body.get("data") or {}
                assert data.get("status") == "ok", f"status={data.get('status')!r}"
                assert data.get("dbOk") is True, f"dbOk={data.get('dbOk')!r}"
                leaks = find_secret_leaks(data)
                assert not leaks, f"secret leaks detected: {leaks}"
                return (
                    f"status=ok, dbOk=True, dbDialect={data.get('dbDialect')}, "
                    f"embeddingProvider={data.get('embeddingProvider')}, leaks=0"
                )

            def bb02() -> str:
                r_task = client.get(f"{ai}/internal/v1/tasks/job_auth_probe")
                assert r_task.status_code in (401, 403), (
                    f"GET /internal/v1/tasks/job_auth_probe expected 401/403 without X-Internal-Token, got {r_task.status_code}"
                )
                r_compile = client.post(
                    f"{ai}/internal/v1/compile/book",
                    json={
                        "book_id": TMP_BOOK_ID,
                        "source_path": "auth_probe.txt",
                        "mode": "offline",
                    },
                )
                ctx["last_http_status"] = r_compile.status_code
                assert r_compile.status_code in (401, 403), (
                    f"POST /internal/v1/compile/book expected 401/403 without X-Internal-Token, got {r_compile.status_code}"
                )
                r_health = client.get(f"{ai}/internal/v1/health")
                assert r_health.status_code == 200, (
                    f"GET /internal/v1/health expected 200 loopback liveness probe, got {r_health.status_code}"
                )
                leaks = find_secret_leaks(_safe_json(r_health))
                assert not leaks, f"secret leaks in /internal/v1/health: {leaks}"
                return (
                    f"tasks->{r_task.status_code}, compile->{r_compile.status_code} (auth enforced); "
                    f"health->{r_health.status_code} (leaks=0)"
                )

            def bb03() -> str:
                r_pdf = client.post(
                    f"{backend}/api/v1/books/upload",
                    files={"file": ("invalid.pdf", b"%PDF-1.4\nfake", "application/pdf")},
                    data={"bookId": "bb_invalid_pdf"},
                )
                b_pdf = _safe_json(r_pdf)
                assert r_pdf.status_code == 400 and b_pdf.get("errorCode") == "UNSUPPORTED_FILE_TYPE", (
                    f"pdf got HTTP {r_pdf.status_code}, errorCode={b_pdf.get('errorCode')!r}"
                )
                r_empty = client.post(
                    f"{backend}/api/v1/books/upload",
                    files={"file": ("empty.txt", b"", "text/plain")},
                    data={"bookId": "bb_empty_txt"},
                )
                b_empty = _safe_json(r_empty)
                ctx["last_http_status"] = r_empty.status_code
                assert r_empty.status_code == 400 and b_empty.get("errorCode") == "EMPTY_FILE", (
                    f"empty txt got HTTP {r_empty.status_code}, errorCode={b_empty.get('errorCode')!r}"
                )
                return "pdf->400 UNSUPPORTED_FILE_TYPE; empty.txt->400 EMPTY_FILE"

            def bb04() -> str:
                resp = client.post(
                    f"{backend}/api/v1/books/upload",
                    files={
                        "file": (
                            f"{TMP_BOOK_ID}.txt",
                            SMOKE_BOOK_TEXT.encode("utf-8"),
                            "text/plain; charset=utf-8",
                        )
                    },
                    data={
                        "bookId": TMP_BOOK_ID,
                        "title": TMP_TITLE,
                        "author": TMP_AUTHOR,
                    },
                )
                ctx["last_http_status"] = resp.status_code
                assert resp.status_code in (200, 201), (
                    f"upload expected 200/201, got {resp.status_code}: {resp.text[:200]}"
                )
                data = _safe_json(resp).get("data") or {}
                assert data.get("bookId") == TMP_BOOK_ID, f"bookId={data.get('bookId')!r}"
                assert data.get("copyrightPolicy") == "RESTRICTED_SANDBOX", (
                    f"default policy={data.get('copyrightPolicy')!r}"
                )

                dup = client.post(
                    f"{backend}/api/v1/books/upload",
                    files={
                        "file": (
                            f"{TMP_BOOK_ID}.txt",
                            SMOKE_BOOK_TEXT.encode("utf-8"),
                            "text/plain; charset=utf-8",
                        )
                    },
                    data={
                        "bookId": TMP_BOOK_ID,
                        "title": TMP_TITLE,
                        "author": TMP_AUTHOR,
                    },
                )
                dup_body = _safe_json(dup)
                assert dup.status_code == 409 and dup_body.get("errorCode") == "BOOK_ALREADY_EXISTS", (
                    f"duplicate got HTTP {dup.status_code}, errorCode={dup_body.get('errorCode')!r}"
                )
                return "created RESTRICTED_SANDBOX; duplicate without overwrite->409 BOOK_ALREADY_EXISTS"

            def bb05() -> str:
                patch = client.patch(
                    f"{backend}/api/v1/books/{TMP_BOOK_ID}",
                    json={"title": TMP_TITLE_UPDATED, "author": TMP_AUTHOR_UPDATED},
                )
                ctx["last_http_status"] = patch.status_code
                assert patch.status_code == 200, f"PATCH expected 200, got {patch.status_code}"
                get_resp = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}")
                assert get_resp.status_code == 200, f"GET expected 200, got {get_resp.status_code}"
                detail = _safe_json(get_resp).get("data") or {}
                assert detail.get("title") == TMP_TITLE_UPDATED, f"title={detail.get('title')!r}"
                assert detail.get("author") == TMP_AUTHOR_UPDATED, f"author={detail.get('author')!r}"
                return f"persisted title='{TMP_TITLE_UPDATED}', author='{TMP_AUTHOR_UPDATED}'"

            def bb06() -> str:
                resp = client.post(
                    f"{backend}/api/v1/books/{TMP_BOOK_ID}/compile",
                    json={"chapters": [1], "mode": "offline", "enableTrack2": True},
                )
                ctx["last_http_status"] = resp.status_code
                assert resp.status_code == 202, (
                    f"compile expected 202, got {resp.status_code}: {resp.text[:200]}"
                )
                accepted = _safe_json(resp).get("data") or {}
                task_id = str(accepted.get("taskId") or "")
                assert task_id, "missing taskId in 202 response"
                ctx["bb_task_id"] = task_id

                _, task_data = _poll_task(client, backend, task_id, timeout_s=90.0)
                status = str(task_data.get("status") or "")
                assert status == "COMPLETED", f"expected terminal COMPLETED, got {status!r} ({task_data.get('errorMessage')})"

                ch1 = _find_chapter_row(task_data, 1)
                assert ch1 is not None, "missing chapter 1 row in task status"
                hashes = {
                    k: str(ch1.get(k) or "")
                    for k in ("keyParse", "keyGen", "keyEval", "keyAgg")
                }
                for key_name, val in hashes.items():
                    assert _is_nonempty_sha256(val), f"{key_name} is not valid SHA-256: {val!r}"
                ctx["initial_hashes"] = hashes

                concepts_resp = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}/concepts")
                assert concepts_resp.status_code == 200, f"concepts HTTP {concepts_resp.status_code}"
                concepts_data = _safe_json(concepts_resp).get("data") or {}
                total_concepts = int(concepts_data.get("totalCount") or 0)
                assert total_concepts > 0, f"expected totalCount > 0, got {total_concepts}"
                ctx["first_para_id"] = extract_first_para_id(concepts_data=concepts_data)
                return f"taskId={task_id}, status={status}, 4-level SHA-256 OK, concepts={total_concepts}"

            def bb07() -> str:
                resp = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}/chapters/1/paragraphs")
                ctx["last_http_status"] = resp.status_code
                body = _safe_json(resp)
                assert resp.status_code == 403, f"expected 403, got {resp.status_code}"
                assert body.get("errorCode") == "COPYRIGHT_SANDBOX_RESTRICTED", (
                    f"expected COPYRIGHT_SANDBOX_RESTRICTED, got {body.get('errorCode')!r}"
                )
                return "blocked with 403 COPYRIGHT_SANDBOX_RESTRICTED"

            def bb08() -> str:
                pid = ctx.get("first_para_id")
                if not pid:
                    reading_resp = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}/chapters/1/reading")
                    concepts_resp = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}/concepts")
                    pid = extract_first_para_id(
                        _safe_json(reading_resp).get("data") if reading_resp.status_code == 200 else None,
                        _safe_json(concepts_resp).get("data") if concepts_resp.status_code == 200 else None,
                    )
                    ctx["first_para_id"] = pid
                assert pid, "could not resolve firstParaId from /reading or /concepts"

                resp = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}/paragraphs/{pid}/preview")
                ctx["last_http_status"] = resp.status_code
                assert resp.status_code == 200, f"expected 200, got {resp.status_code}"
                data = _safe_json(resp).get("data") or {}
                assert data.get("restricted") is True, f"restricted={data.get('restricted')!r}"
                assert data.get("fullText") is None, "fullText must be None under RESTRICTED_SANDBOX"
                quote = data.get("shortQuote")
                assert isinstance(quote, str) and len(quote) <= 100, (
                    f"invalid shortQuote len={len(quote) if isinstance(quote, str) else 'N/A'}"
                )
                return f"paraId={pid}, restricted=True, fullText=None, shortQuoteLen={len(quote)}"

            def bb09() -> str:
                pid = ctx.get("first_para_id")
                assert pid, "missing first_para_id from BB-08"

                p_pub = client.patch(
                    f"{backend}/api/v1/books/{TMP_BOOK_ID}/policy",
                    json={"copyrightPolicy": "PUBLIC_DOMAIN"},
                )
                assert p_pub.status_code == 200, f"switch PUBLIC_DOMAIN HTTP {p_pub.status_code}"

                r_para_pub = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}/chapters/1/paragraphs")
                assert r_para_pub.status_code == 200, f"PUBLIC_DOMAIN paragraphs HTTP {r_para_pub.status_code}"
                r_prev_pub = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}/paragraphs/{pid}/preview")
                prev_pub = _safe_json(r_prev_pub).get("data") or {}
                assert r_prev_pub.status_code == 200 and prev_pub.get("fullText") is not None, (
                    f"expected non-null fullText after PUBLIC_DOMAIN switch, got {prev_pub.get('fullText')!r}"
                )

                p_res = client.patch(
                    f"{backend}/api/v1/books/{TMP_BOOK_ID}/policy",
                    json={"copyrightPolicy": "RESTRICTED_SANDBOX"},
                )
                assert p_res.status_code == 200, f"switch RESTRICTED_SANDBOX HTTP {p_res.status_code}"

                r_para_res = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}/chapters/1/paragraphs")
                ctx["last_http_status"] = r_para_res.status_code
                assert r_para_res.status_code == 403, f"expected 403 after re-restrict, got {r_para_res.status_code}"
                r_prev_res = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}/paragraphs/{pid}/preview")
                prev_res = _safe_json(r_prev_res).get("data") or {}
                assert r_prev_res.status_code == 200 and prev_res.get("fullText") is None, (
                    "expected fullText=None immediately after re-restrict"
                )
                return "PUBLIC_DOMAIN->200+fullText; RESTRICTED_SANDBOX->403+fullText=None (cache evicted)"

            def bb10() -> str:
                resp = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}/chapters/1/reading")
                ctx["last_http_status"] = resp.status_code
                assert resp.status_code == 200, f"expected 200, got {resp.status_code}"
                data = _safe_json(resp).get("data") or {}
                blocks = data.get("blocks") or []
                assert blocks, "expected non-empty reading blocks"
                ext_count = 0
                for blk in blocks:
                    for q in blk.get("shortQuotes") or []:
                        assert isinstance(q, str) and len(q) <= 100, f"quote exceeds 100 chars: {len(q)}"
                    if blk.get("blockType") == "EXTERNAL_EXTENSION":
                        ext_count += 1
                        assert (blk.get("citedParaIds") or []) == [], (
                            f"EXTERNAL_EXTENSION block {blk.get('blockId')} leaked citedParaIds"
                        )
                        assert (blk.get("shortQuotes") or []) == [], (
                            f"EXTERNAL_EXTENSION block {blk.get('blockId')} leaked shortQuotes"
                        )
                        assert (blk.get("recallLinks") or []) == [], (
                            f"EXTERNAL_EXTENSION block {blk.get('blockId')} leaked recallLinks"
                        )
                evidence_count = 0
                cards = data.get("critiqueCards") or []
                for card in cards:
                    for ev in card.get("evidences") or []:
                        evidence_count += 1
                        url = str(ev.get("url") or "")
                        assert url.startswith("https://"), f"non-HTTPS evidence URL: {url!r}"
                return (
                    f"blocks={len(blocks)}, extBlocks={ext_count} (0 leaks), "
                    f"critiqueCards={len(cards)}, evidences={evidence_count} (all https://)"
                )

            def bb11() -> str:
                task_id = ctx.get("bb_task_id")
                assert task_id, "missing bb_task_id from BB-06"
                resp = client.get(f"{backend}/api/v1/books/e2e_wn/concepts", params={"taskId": task_id})
                ctx["last_http_status"] = resp.status_code
                body = _safe_json(resp)
                assert resp.status_code == 409, f"expected 409, got {resp.status_code}"
                assert body.get("errorCode") == "TASK_OWNERSHIP_CONFLICT", (
                    f"expected TASK_OWNERSHIP_CONFLICT, got {body.get('errorCode')!r}"
                )
                return f"e2e_wn with taskId={task_id} -> 409 TASK_OWNERSHIP_CONFLICT"

            def bb12() -> str:
                r1 = client.get(f"{backend}/api/v1/books/bad%20id!/chapters")
                b1 = _safe_json(r1)
                assert r1.status_code == 400 and b1.get("errorCode") == "INVALID_BOOK_ID", (
                    f"bad id got HTTP {r1.status_code}, errorCode={b1.get('errorCode')!r}"
                )
                r2 = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}/chapters/0/reading")
                b2 = _safe_json(r2)
                assert r2.status_code == 400 and b2.get("errorCode") == "INVALID_CHAPTER_NO", (
                    f"chapter 0 got HTTP {r2.status_code}, errorCode={b2.get('errorCode')!r}"
                )
                r3 = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}/paragraphs/{MISSING_PARA_ID}/preview")
                b3 = _safe_json(r3)
                ctx["last_http_status"] = r3.status_code
                assert r3.status_code == 404 and b3.get("errorCode") == "PARAGRAPH_NOT_FOUND", (
                    f"missing para got HTTP {r3.status_code}, errorCode={b3.get('errorCode')!r}"
                )
                return "bad_id->400 INVALID_BOOK_ID; ch0->400 INVALID_CHAPTER_NO; missing_para->404 PARAGRAPH_NOT_FOUND"

            def bb13() -> str:
                task_id = ctx.get("bb_task_id")
                old_hashes = ctx.get("initial_hashes") or {}
                assert task_id and old_hashes, "missing bb_task_id or initial_hashes from BB-06"
                resp = client.post(
                    f"{backend}/api/v1/books/{TMP_BOOK_ID}/chapters/1/refresh",
                    json={
                        "taskId": task_id,
                        "mode": "offline",
                        "aggPromptVersion": "agg-v2",
                        "enableTrack2": True,
                    },
                )
                ctx["last_http_status"] = resp.status_code
                assert resp.status_code == 202, (
                    f"refresh expected 202, got {resp.status_code}: {resp.text[:200]}"
                )
                _, task_data = _poll_task(
                    client,
                    backend,
                    task_id,
                    timeout_s=90.0,
                    expected_agg_version="agg-v2",
                )
                status = str(task_data.get("status") or "")
                assert status in ("COMPLETED", "COMPLETED_DEGRADED"), (
                    f"unexpected refresh terminal status={status!r}"
                )
                ch1 = _find_chapter_row(task_data, 1)
                assert ch1 is not None, "missing chapter 1 row after refresh"
                for k in ("keyParse", "keyGen", "keyEval"):
                    assert ch1.get(k) == old_hashes.get(k), (
                        f"{k} changed unexpectedly during agg refresh"
                    )
                assert ch1.get("keyAgg") and ch1.get("keyAgg") != old_hashes.get("keyAgg"), (
                    "keyAgg did not change after aggPromptVersion=agg-v2"
                )
                concepts_resp = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}/concepts")
                total_concepts = int((_safe_json(concepts_resp).get("data") or {}).get("totalCount") or 0)
                assert concepts_resp.status_code == 200 and total_concepts > 0, (
                    f"expected concepts > 0 after refresh, got {total_concepts}"
                )
                return f"status={status}, keyParse/Gen/Eval preserved, keyAgg updated, concepts={total_concepts}"

            def bb14() -> str:
                resp = client.post(
                    f"{backend}/api/v1/books/upload",
                    files={
                        "file": (
                            f"{TMP_BOOK_ID}.txt",
                            SMOKE_BOOK_OVERWRITE_TEXT.encode("utf-8"),
                            "text/plain; charset=utf-8",
                        )
                    },
                    data={
                        "bookId": TMP_BOOK_ID,
                        "title": TMP_TITLE_UPDATED,
                        "author": TMP_AUTHOR_UPDATED,
                        "overwrite": "true",
                    },
                )
                ctx["last_http_status"] = resp.status_code
                assert resp.status_code in (200, 201), f"overwrite HTTP {resp.status_code}"
                concepts_resp = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}/concepts")
                assert concepts_resp.status_code == 200, f"concepts HTTP {concepts_resp.status_code}"
                total_concepts = int((_safe_json(concepts_resp).get("data") or {}).get("totalCount") or 0)
                assert total_concepts == 0, f"expected stale concepts cleared to 0, got {total_concepts}"

                old_task_id = ctx.get("bb_task_id")
                assert old_task_id, "missing bb_task_id from BB-06"
                r_old_task = client.get(f"{backend}/api/v1/tasks/{old_task_id}")
                b_old_task = _safe_json(r_old_task)
                ctx["last_http_status"] = r_old_task.status_code
                assert r_old_task.status_code == 404 and b_old_task.get("errorCode") == "TASK_NOT_FOUND", (
                    f"expected old task {old_task_id} cascade-deleted (404 TASK_NOT_FOUND), "
                    f"got HTTP {r_old_task.status_code}, errorCode={b_old_task.get('errorCode')!r}"
                )
                return f"overwrite=true -> concepts=0 & old task {old_task_id}->404 TASK_NOT_FOUND"

            def bb15() -> str:
                r_ov = client.get(f"{backend}/api/v1/dashboard/overview")
                assert r_ov.status_code == 200, f"overview HTTP {r_ov.status_code}"
                r_metrics = client.get(f"{backend}/api/v1/dashboard/books/e2e_wn/metrics")
                assert r_metrics.status_code == 200, f"e2e_wn metrics HTTP {r_metrics.status_code}"
                metrics_data = _safe_json(r_metrics).get("data") or {}
                wn_task_id = metrics_data.get("latestTaskId") or metrics_data.get("taskId")
                if not wn_task_id:
                    r_wn = client.get(f"{backend}/api/v1/books/e2e_wn")
                    assert r_wn.status_code == 200, f"e2e_wn detail HTTP {r_wn.status_code}"
                    wn_task_id = (_safe_json(r_wn).get("data") or {}).get("latestTaskId")
                assert wn_task_id, "missing real latestTaskId/taskId for e2e_wn"
                r_diffs = client.get(f"{backend}/api/v1/tasks/{wn_task_id}/chapters/1/diffs")
                ctx["last_http_status"] = r_diffs.status_code
                assert r_diffs.status_code == 200, f"diffs HTTP {r_diffs.status_code} for e2e_wn taskId={wn_task_id}"
                diffs = _safe_json(r_diffs).get("data")
                assert isinstance(diffs, list), f"expected diffs list, got {type(diffs).__name__}"
                return f"overview=200, e2e_wn metrics=200, diffs({wn_task_id})=200 (rows={len(diffs)})"

            def bb16() -> str:
                r_del = client.delete(f"{backend}/api/v1/books/{TMP_BOOK_ID}")
                ctx["last_http_status"] = r_del.status_code
                assert r_del.status_code == 200, f"DELETE expected 200, got {r_del.status_code}"
                del_data = _safe_json(r_del).get("data") or {}
                assert del_data.get("deleted") is True, f"deleted={del_data.get('deleted')!r}"

                r_get = client.get(f"{backend}/api/v1/books/{TMP_BOOK_ID}")
                b_get = _safe_json(r_get)
                assert r_get.status_code == 404 and b_get.get("errorCode") == "BOOK_NOT_FOUND", (
                    f"post-delete GET got HTTP {r_get.status_code}, errorCode={b_get.get('errorCode')!r}"
                )

                r_list = client.get(f"{backend}/api/v1/books")
                assert r_list.status_code == 200, f"GET /books HTTP {r_list.status_code}"
                book_ids = {
                    str(item.get("bookId"))
                    for item in (_safe_json(r_list).get("data") or [])
                    if isinstance(item, dict)
                }
                assert "e2e_wn" in book_ids and "e2e_franklin" in book_ids, (
                    f"baseline books missing after delete: {sorted(book_ids)}"
                )
                return f"deleted {TMP_BOOK_ID} -> 404 BOOK_NOT_FOUND; e2e_wn & e2e_franklin intact"

            run_case("BB-01", "AI Health & Secret Redaction", bb01)
            run_case("BB-02", "Internal AI Auth Guard & Health Redaction", bb02)
            run_case("BB-03", "Upload File Validation (.pdf / empty .txt)", bb03)
            run_case("BB-04", "Valid Upload & Duplicate Conflict", bb04)
            run_case("BB-05", "Update Book Metadata Persistence", bb05)
            run_case("BB-06", "Offline Compile, 4-Level SHA-256 & Concepts", bb06)
            run_case("BB-07", "Sandbox Full-Text Hard Block (403)", bb07)
            run_case("BB-08", "Restricted Quote Preview Invariant (<=100)", bb08)
            run_case("BB-09", "Dynamic Policy Switch & Cache Eviction", bb09)
            run_case("BB-10", "Dual-Source Isolation & Track-2 HTTPS", bb10)
            run_case("BB-11", "Cross-Book Task Ownership Conflict (409)", bb11)
            run_case("BB-12", "Path & Parameter Validation (400/404)", bb12)
            run_case("BB-13", "Single-Chapter Incremental Refresh (agg-v2)", bb13)
            run_case("BB-14", "Overwrite Upload Stale Concepts Cleanup", bb14)
            run_case("BB-15", "Dashboard & Diff Read Consistency", bb15)
            run_case("BB-16", "Cascade Delete Cleanup & Baseline Guard", bb16)
        finally:
            cleanup_status = _best_effort_delete_tmp(client, backend)

    passed = sum(1 for c in cases if c["status"] == "PASS")
    failed = len(cases) - passed
    total_ms = round((time.perf_counter() - suite_t0) * 1000.0, 2)
    return {
        "suite": "phase4_blackbox_suite",
        "started_at": started_at,
        "backend_url": backend,
        "ai_url": ai,
        "tmp_book_id": TMP_BOOK_ID,
        "total": len(cases),
        "passed": passed,
        "failed": failed,
        "all_passed": passed == len(cases) and len(cases) == 16,
        "total_elapsed_ms": total_ms,
        "finally_cleanup": cleanup_status,
        "cases": cases,
    }


def render_blackbox_markdown(report: dict[str, Any]) -> str:
    """将黑盒测试 JSON 报告渲染为 Markdown 汇总表格。"""
    status_label = "PASS" if report.get("all_passed") else "FAIL"
    lines = [
        "# Phase 4 End-to-End Black-Box Verification Report",
        "",
        f"- **Overall Result**: `{status_label}` ({report.get('passed', 0)}/{report.get('total', 0)} passed)",
        f"- **Started At (UTC)**: `{report.get('started_at', '')}`",
        f"- **Backend URL**: `{report.get('backend_url', '')}`",
        f"- **AI Engine URL**: `{report.get('ai_url', '')}`",
        f"- **Temporary Book**: `{report.get('tmp_book_id', TMP_BOOK_ID)}` (finally cleanup: `{report.get('finally_cleanup', 'unknown')}`)",
        f"- **Total Elapsed**: `{report.get('total_elapsed_ms', 0.0):.2f} ms`",
        "",
        "| ID | Test Case | Status | HTTP | Latency (ms) | Detail |",
        "| --- | --- | --- | --- | ---: | --- |",
    ]
    for case in report.get("cases") or []:
        cid = str(case.get("id") or "")
        name = str(case.get("name") or "").replace("|", "\\|")
        st = str(case.get("status") or "UNKNOWN")
        http_code = case.get("http_status")
        http_str = "-" if http_code is None else str(http_code)
        elapsed = float(case.get("elapsed_ms") or 0.0)
        detail = str(case.get("detail") or "").replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {cid} | {name} | `{st}` | {http_str} | {elapsed:.2f} | {detail} |")
    lines.append("")
    failed_cases = [c for c in (report.get("cases") or []) if c.get("status") != "PASS"]
    if failed_cases:
        lines.append("## Failed Cases")
        lines.append("")
        for c in failed_cases:
            lines.append(f"- **{c.get('id')}** ({c.get('name')}): {c.get('detail')}")
        lines.append("")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run Phase 4 BB-01..BB-16 black-box suite.")
    parser.add_argument("--backend-url", default=DEFAULT_BACKEND_URL)
    parser.add_argument("--ai-url", default=DEFAULT_AI_URL)
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--out-json", type=Path, default=DEFAULT_OUT_JSON)
    parser.add_argument("--out-md", type=Path, default=DEFAULT_OUT_MD)
    args = parser.parse_args(argv)

    report = run_blackbox_suite(
        backend_url=args.backend_url,
        ai_url=args.ai_url,
        timeout_s=args.timeout,
    )
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_md.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    args.out_md.write_text(render_blackbox_markdown(report), encoding="utf-8")

    print(
        f"[blackbox] {report['passed']}/{report['total']} passed "
        f"(elapsed={report['total_elapsed_ms']:.1f} ms, cleanup={report['finally_cleanup']})"
    )
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())

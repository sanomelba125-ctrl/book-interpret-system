# -*- coding: utf-8 -*-
"""Phase 4 综合评测与 MySQL 全库不变量汇总报告生成器。"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import text as sa_text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import BASE_DIR, get_service_settings
from core.db import build_engine

SOURCE_FILES: dict[str, str] = {
    "blackbox": "phase4_blackbox_report.json",
    "latency": "phase4_latency_benchmark.json",
    "embedding": "phase4_embedding_benchmark.json",
    "corpus_compile": "phase4_corpus_compile_report.json",
}

AUDIT_TABLES: tuple[str, ...] = (
    "books",
    "book_paragraphs",
    "chapter_compile_tasks",
    "interpretation_blocks",
    "critique_cards",
    "book_concepts",
)

NATURAL_UNIQUE_KEYS: dict[str, tuple[str, ...]] = {
    "books": ("book_id",),
    "book_paragraphs": ("book_id", "para_id"),
    "chapter_compile_tasks": ("task_id", "chapter_no"),
    "interpretation_blocks": ("task_id", "block_id"),
    "critique_cards": ("task_id", "card_id"),
    "book_concepts": ("task_id", "concept"),
}


def _parse_json_list(val: Any) -> list[Any]:
    if val is None:
        return []
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        raw = val.strip()
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []
    return []


def _load_source_json(data_dir: Path, filename: str) -> dict[str, Any]:
    path = data_dir / filename
    if not path.is_file():
        return {"status": "PENDING", "path": str(path), "data": None}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return {"status": "READY", "path": str(path), "data": payload}
    except Exception as exc:
        return {"status": "ERROR", "path": str(path), "error": str(exc), "data": None}


def audit_database_invariants(database_url: Optional[str] = None) -> dict[str, Any]:
    """查询数据库（默认 MySQL）并核验 6 张核心表的行数与不变量。"""
    db_url = database_url or get_service_settings().database_url
    engine = build_engine(db_url)
    try:
        with engine.connect() as conn:
            row_counts: dict[str, int] = {}
            duplicate_rows: dict[str, int] = {}
            for table in AUDIT_TABLES:
                row_counts[table] = int(
                    conn.execute(sa_text(f"SELECT COUNT(*) FROM {table}")).scalar() or 0
                )
                key_cols = ", ".join(NATURAL_UNIQUE_KEYS[table])
                dup_sql = (
                    f"SELECT COALESCE(SUM(cnt - 1), 0) FROM ("
                    f"SELECT COUNT(*) AS cnt FROM {table} GROUP BY {key_cols} HAVING COUNT(*) > 1"
                    f") AS dup_sub"
                )
                duplicate_rows[table] = int(conn.execute(sa_text(dup_sql)).scalar() or 0)

            concepts_by_book: dict[str, int] = {}
            for row in conn.execute(
                sa_text(
                    "SELECT book_id, COUNT(*) AS cnt FROM book_concepts "
                    "GROUP BY book_id ORDER BY book_id"
                )
            ):
                concepts_by_book[str(row[0])] = int(row[1])

            concepts_by_book_task: dict[str, int] = {}
            concepts_over_80: list[dict[str, Any]] = []
            for row in conn.execute(
                sa_text(
                    "SELECT book_id, task_id, COUNT(*) AS cnt FROM book_concepts "
                    "GROUP BY book_id, task_id ORDER BY book_id, task_id"
                )
            ):
                bid, tid, cnt = str(row[0]), str(row[1]), int(row[2])
                concepts_by_book_task[f"{bid}::{tid}"] = cnt
                if cnt > 80:
                    concepts_over_80.append(
                        {"book_id": bid, "task_id": tid, "count": cnt}
                    )

            para_set: set[tuple[str, str]] = {
                (str(r[0]), str(r[1]))
                for r in conn.execute(sa_text("SELECT book_id, para_id FROM book_paragraphs"))
            }

            ext_citation_leaks = 0
            quotes_over_100 = 0
            dangling_cited_para_ids = 0
            dangling_recall_target_para_ids = 0

            block_rows = conn.execute(
                sa_text(
                    "SELECT book_id, block_id, block_type, cited_para_ids_json, "
                    "short_quotes_json, recall_links_json FROM interpretation_blocks"
                )
            )
            for row in block_rows:
                book_id = str(row[0])
                block_type = str(row[2] or "")
                cited_ids = _parse_json_list(row[3])
                short_quotes = _parse_json_list(row[4])
                recall_links = _parse_json_list(row[5])

                if block_type == "EXTERNAL_EXTENSION" and (
                    cited_ids or short_quotes or recall_links
                ):
                    ext_citation_leaks += 1

                for q in short_quotes:
                    if isinstance(q, str) and len(q) > 100:
                        quotes_over_100 += 1

                for pid in cited_ids:
                    if isinstance(pid, str) and (book_id, pid) not in para_set:
                        dangling_cited_para_ids += 1

                for rl in recall_links:
                    if not isinstance(rl, dict):
                        continue
                    target_pid = rl.get("target_para_id") or rl.get("targetParaId")
                    if isinstance(target_pid, str) and target_pid.strip():
                        if (book_id, target_pid) not in para_set:
                            dangling_recall_target_para_ids += 1

            non_https_urls = 0
            for row in conn.execute(sa_text("SELECT evidences_json FROM critique_cards")):
                for ev in _parse_json_list(row[0]):
                    if not isinstance(ev, dict):
                        continue
                    url = str(ev.get("url") or "").strip()
                    if not url.startswith("https://"):
                        non_https_urls += 1

            total_duplicates = sum(duplicate_rows.values())
            all_passed = (
                total_duplicates == 0
                and ext_citation_leaks == 0
                and quotes_over_100 == 0
                and dangling_cited_para_ids == 0
                and dangling_recall_target_para_ids == 0
                and non_https_urls == 0
                and len(concepts_over_80) == 0
            )
            return {
                "status": "READY",
                "dialect": engine.dialect.name,
                "row_counts": row_counts,
                "concepts_by_book": concepts_by_book,
                "concepts_by_book_task": concepts_by_book_task,
                "concepts_over_80": concepts_over_80,
                "duplicate_rows": duplicate_rows,
                "total_duplicates": total_duplicates,
                "ext_citation_leaks": ext_citation_leaks,
                "quotes_over_100": quotes_over_100,
                "dangling_cited_para_ids": dangling_cited_para_ids,
                "dangling_recall_target_para_ids": dangling_recall_target_para_ids,
                "non_https_urls": non_https_urls,
                "all_invariants_passed": all_passed,
            }
    finally:
        engine.dispose()


def _summarize_blackbox(entry: dict[str, Any]) -> dict[str, Any]:
    if entry["status"] != "READY":
        return {"status": entry["status"]}
    data = entry["data"] or {}
    cases = data.get("cases") or data.get("results") or []
    passed = data.get("passed")
    total = data.get("total")
    if passed is None and isinstance(cases, list) and cases:
        passed = sum(1 for c in cases if c.get("passed") or c.get("status") == "PASS")
        total = len(cases)
    return {
        "status": "READY",
        "passed": passed,
        "total": total,
        "failed": data.get("failed"),
        "all_passed": data.get("all_passed"),
    }


def _summarize_latency(entry: dict[str, Any]) -> dict[str, Any]:
    if entry["status"] != "READY":
        return {"status": entry["status"]}
    data = entry["data"] or {}
    endpoints = data.get("endpoints") or data.get("results") or []
    sla_passed = data.get("all_sla_pass")
    if sla_passed is None:
        sla_passed = data.get("sla_passed", data.get("all_passed"))
    return {
        "status": "READY",
        "endpoint_count": len(endpoints) if isinstance(endpoints, list) else 0,
        "sla_passed": sla_passed,
        "concurrencies": data.get("concurrencies") or [],
        "endpoints": endpoints if isinstance(endpoints, list) else [],
    }


def _extract_endpoint_latency_row(ep: dict[str, Any]) -> dict[str, Any]:
    name = ep.get("label") or ep.get("name") or ep.get("path") or ep.get("endpoint") or "-"
    warm = ep.get("warm") if isinstance(ep.get("warm"), dict) else None
    conc_map = ep.get("concurrency") if isinstance(ep.get("concurrency"), dict) else None

    max_conc_key: Optional[str] = None
    max_conc_stats: Optional[dict[str, Any]] = None
    if conc_map:
        numeric_keys = []
        for k, v in conc_map.items():
            if not isinstance(v, dict):
                continue
            try:
                numeric_keys.append((int(str(k)), str(k)))
            except ValueError:
                numeric_keys.append((-1, str(k)))
        if numeric_keys:
            _, max_conc_key = max(numeric_keys, key=lambda pair: pair[0])
            max_conc_stats = conc_map[max_conc_key]

    if warm is not None or max_conc_stats is not None:
        src = max_conc_stats or warm or {}
        all_ok_flags = [
            bool(d["sla_pass"])
            for d in [warm, *(conc_map.values() if conc_map else [])]
            if isinstance(d, dict) and "sla_pass" in d
        ]
        ok = all(all_ok_flags) if all_ok_flags else src.get("sla_pass", ep.get("sla_passed"))
        return {
            "name": name,
            "warm_p50": warm.get("p50_ms") if warm else None,
            "warm_p95": warm.get("p95_ms") if warm else None,
            "conc_label": f"C={max_conc_key}" if max_conc_key is not None else "-",
            "p50_ms": src.get("p50_ms"),
            "p95_ms": src.get("p95_ms"),
            "max_ms": src.get("max_ms"),
            "ok": ok,
        }

    return {
        "name": name,
        "warm_p50": None,
        "warm_p95": None,
        "conc_label": "flat",
        "p50_ms": ep.get("p50_ms"),
        "p95_ms": ep.get("p95_ms"),
        "max_ms": ep.get("max_ms"),
        "ok": ep.get("sla_pass", ep.get("sla_passed", ep.get("passed"))),
    }


def _summarize_embedding(entry: dict[str, Any]) -> dict[str, Any]:
    if entry["status"] != "READY":
        return {"status": entry["status"]}
    data = entry["data"] or {}
    providers = data.get("providers") or []
    return {
        "status": "READY",
        "total_queries": data.get("total_queries"),
        "providers": providers if isinstance(providers, list) else [],
    }


def _summarize_corpus_compile(entry: dict[str, Any]) -> dict[str, Any]:
    if entry["status"] != "READY":
        return {"status": entry["status"]}
    data = entry["data"] or {}
    books = data.get("books") or []
    return {
        "status": "READY",
        "all_passed": data.get("all_passed"),
        "books": books if isinstance(books, list) else [],
    }


def render_master_markdown(report: dict[str, Any]) -> str:
    """将 Phase 4 主评测报告 dict 渲染为可读 Markdown（纯函数，便于单测）。"""
    sections = report.get("sections") or {}
    db = report.get("db_audit") or {"status": "SKIPPED"}

    lines: list[str] = [
        "# Phase 4 系统综合评测与不变量核验主报告",
        "",
        f"- 生成时间 (UTC): `{report.get('generated_at', '')}`",
        f"- 整体状态: `{report.get('overall_status', 'PENDING')}`",
        "",
        "## 1. 模块报告就绪总览",
        "",
        "| 模块 | 源文件 | 状态 |",
        "| --- | --- | --- |",
    ]
    for key, fname in SOURCE_FILES.items():
        st = (sections.get(key) or {}).get("status", "PENDING")
        lines.append(f"| `{key}` | `{fname}` | `{st}` |")
    lines.append(f"| `db_audit` | MySQL 实时审计 | `{db.get('status', 'SKIPPED')}` |")

    # Blackbox
    bb = sections.get("blackbox") or {"status": "PENDING"}
    lines.extend(["", "## 2. 端到端黑盒回归 (`blackbox`)", ""])
    if bb.get("status") != "READY":
        lines.append(f"- 状态: `{bb.get('status', 'PENDING')}`")
    else:
        lines.append(
            f"- 用例统计: passed=`{bb.get('passed')}` / total=`{bb.get('total')}` | failed=`{bb.get('failed')}` | all_passed=`{bb.get('all_passed')}`"
        )

    # Latency
    lat = sections.get("latency") or {"status": "PENDING"}
    lines.extend(["", "## 3. 只读接口延迟基准 (`latency`)", ""])
    if lat.get("status") != "READY":
        lines.append(f"- 状态: `{lat.get('status', 'PENDING')}`")
    else:
        lines.append(
            f"- 端点数: `{lat.get('endpoint_count')}` | SLA 达标 (`<=200ms`): `{lat.get('sla_passed')}`"
        )
        eps = lat.get("endpoints") or []
        if eps:
            lines.extend(
                [
                    "",
                    "| 接口 | 档位 | Warm P50/P95(ms) | P50(ms) | P95(ms) | Max(ms) | 达标 |",
                    "| --- | --- | ---: | ---: | ---: | ---: | --- |",
                ]
            )
            for ep in eps:
                row = _extract_endpoint_latency_row(ep)
                warm_str = (
                    f"{row['warm_p50']} / {row['warm_p95']}"
                    if row["warm_p50"] is not None or row["warm_p95"] is not None
                    else "-"
                )
                lines.append(
                    f"| `{row['name']}` | `{row['conc_label']}` | {warm_str} | {row['p50_ms']} | {row['p95_ms']} | {row['max_ms']} | `{row['ok']}` |"
                )

    # Embedding
    emb = sections.get("embedding") or {"status": "PENDING"}
    lines.extend(["", "## 4. 检索与嵌入基准 (`embedding`)", ""])
    if emb.get("status") != "READY":
        lines.append(f"- 状态: `{emb.get('status', 'PENDING')}`")
    else:
        lines.append(f"- 查询总数: `{emb.get('total_queries')}`")
        provs = emb.get("providers") or []
        if provs:
            lines.extend(
                [
                    "",
                    "| Provider | 状态 | Top-1 | Top-3 | MRR@3 | Avg(ms) | P95(ms) |",
                    "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for p in provs:
                if p.get("status") != "ok":
                    lines.append(
                        f"| `{p.get('provider')}` | `{p.get('status')}` ({p.get('reason') or p.get('error', '')}) | - | - | - | - | - |"
                    )
                else:
                    lines.append(
                        f"| `{p.get('provider')}` | `ok` | {p.get('top1_hit_rate', 0.0):.2%} | {p.get('top3_hit_rate', 0.0):.2%} | {p.get('mrr_at_3', 0.0):.4f} | {p.get('avg_query_ms', 0.0):.2f} | {p.get('p95_query_ms', 0.0):.2f} |"
                    )

    # Corpus compile
    cc = sections.get("corpus_compile") or {"status": "PENDING"}
    lines.extend(["", "## 5. 语料编译编排 (`corpus_compile`)", ""])
    if cc.get("status") != "READY":
        lines.append(f"- 状态: `{cc.get('status', 'PENDING')}`")
    else:
        lines.append(f"- 全量通过: `{cc.get('all_passed')}`")
        books = cc.get("books") or []
        if books:
            lines.extend(
                [
                    "",
                    "| Book | 请求模式 | 生效模式 | 状态 | 概念数 | 不变量通过 |",
                    "| --- | --- | --- | --- | ---: | --- |",
                ]
            )
            for b in books:
                lines.append(
                    f"| `{b.get('bookId')}` | `{b.get('requested_mode')}` | `{b.get('effective_mode')}` | `{b.get('status')}` | {b.get('concepts_total_count', 0)} | `{b.get('all_invariants_passed')}` |"
                )

    # DB Audit
    lines.extend(["", "## 6. 数据库全库不变量审计 (`db_audit`)", ""])
    if db.get("status") != "READY":
        lines.append(f"- 状态: `{db.get('status', 'SKIPPED')}`")
        if db.get("error"):
            lines.append(f"- 备注: `{db.get('error')}`")
    else:
        lines.append(
            f"- 方言: `{db.get('dialect')}` | 全库不变量通过: `{db.get('all_invariants_passed')}`"
        )
        lines.extend(
            [
                "",
                "| 表名 | 行数 | 重复行 (`natural key`) |",
                "| --- | ---: | ---: |",
            ]
        )
        rc = db.get("row_counts") or {}
        dr = db.get("duplicate_rows") or {}
        for t in AUDIT_TABLES:
            lines.append(f"| `{t}` | {rc.get(t, 0)} | {dr.get(t, 0)} |")

        lines.extend(
            [
                "",
                "### 版权与引用不变量",
                "",
                f"- `ext_citation_leaks`: `{db.get('ext_citation_leaks', 0)}`",
                f"- `quotes_over_100`: `{db.get('quotes_over_100', 0)}`",
                f"- `dangling_cited_para_ids`: `{db.get('dangling_cited_para_ids', 0)}`",
                f"- `dangling_recall_target_para_ids`: `{db.get('dangling_recall_target_para_ids', 0)}`",
                f"- `non_https_urls`: `{db.get('non_https_urls', 0)}`",
            ]
        )
        cb = db.get("concepts_by_book") or {}
        if cb:
            lines.extend(["", "### `book_concepts` 按书统计", ""])
            for bid, cnt in sorted(cb.items()):
                lines.append(f"- `{bid}`: `{cnt}`")
        cbt = db.get("concepts_by_book_task") or {}
        if cbt:
            lines.extend(["", "### `book_concepts` 按 `(book_id, task_id)` 统计（上限 `<=80`）", ""])
            for key, cnt in sorted(cbt.items()):
                flag = " (EXCEEDS 80!)" if int(cnt) > 80 else ""
                lines.append(f"- `{key}`: `{cnt}`{flag}")

    lines.append("")
    return "\n".join(lines)


def build_master_report(
    data_dir: Path,
    skip_db: bool = False,
    database_url: Optional[str] = None,
) -> dict[str, Any]:
    raw_sources = {
        key: _load_source_json(data_dir, fname)
        for key, fname in SOURCE_FILES.items()
    }
    sections = {
        "blackbox": _summarize_blackbox(raw_sources["blackbox"]),
        "latency": _summarize_latency(raw_sources["latency"]),
        "embedding": _summarize_embedding(raw_sources["embedding"]),
        "corpus_compile": _summarize_corpus_compile(raw_sources["corpus_compile"]),
    }

    if skip_db:
        db_audit: dict[str, Any] = {"status": "SKIPPED"}
    else:
        try:
            db_audit = audit_database_invariants(database_url=database_url)
        except Exception as exc:
            # 严禁回显可能含连接口令的异常原文
            db_audit = {
                "status": "ERROR",
                "error": f"{type(exc).__name__}",
                "all_invariants_passed": False,
            }

    all_ready = all(v.get("status") == "READY" for v in sections.values()) and (
        skip_db or db_audit.get("status") == "READY"
    )
    emb_providers = (sections["embedding"].get("providers") or []) if sections["embedding"].get("status") == "READY" else []
    emb_passed = (
        sections["embedding"].get("status") == "READY"
        and len(emb_providers) > 0
        and any(p.get("status") == "ok" for p in emb_providers if isinstance(p, dict))
        and not any(p.get("status") == "error" for p in emb_providers if isinstance(p, dict))
    )
    all_checks_passed = (
        bool(sections["blackbox"].get("all_passed"))
        and bool(sections["latency"].get("sla_passed"))
        and bool(sections["corpus_compile"].get("all_passed"))
        and emb_passed
        and (skip_db or bool(db_audit.get("all_invariants_passed")))
    )

    if any(v.get("status") == "ERROR" for v in sections.values()) or db_audit.get("status") == "ERROR":
        overall_status = "PARTIAL_WITH_ERRORS"
    elif db_audit.get("status") == "READY" and not db_audit.get("all_invariants_passed", False):
        overall_status = "INVARIANT_VIOLATION"
    elif not all_ready:
        overall_status = "PENDING"
    elif all_checks_passed:
        overall_status = "COMPLETE"
    else:
        overall_status = "FAILED"

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "overall_status": overall_status,
        "sections": sections,
        "db_audit": db_audit,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="生成 Phase 4 综合评测与不变量核验主报告")
    ap.add_argument("--data-dir", default=str(BASE_DIR / "data"))
    ap.add_argument("--skip-db", action="store_true")
    ap.add_argument(
        "--allow-pending",
        action="store_true",
        help="允许开发期部分报告缺失（overall_status == PENDING）时返回退出码 0",
    )
    ap.add_argument(
        "--out-json",
        default=str(BASE_DIR / "data" / "PHASE4_MASTER_EVAL_REPORT.json"),
    )
    ap.add_argument(
        "--out-md",
        default=str(BASE_DIR / "data" / "PHASE4_MASTER_EVAL_REPORT.md"),
    )
    args = ap.parse_args()

    report = build_master_report(
        data_dir=Path(args.data_dir),
        skip_db=args.skip_db,
    )
    md = render_master_markdown(report)

    out_json = Path(args.out_json)
    out_md = Path(args.out_md)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(md, encoding="utf-8")

    print(
        json.dumps(
            {
                "overall_status": report["overall_status"],
                "out_json": str(out_json),
                "out_md": str(out_md),
                "sections_status": {k: v["status"] for k, v in report["sections"].items()},
                "db_status": report["db_audit"]["status"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    if report["overall_status"] != "COMPLETE":
        if not (args.allow_pending and report["overall_status"] == "PENDING"):
            sys.exit(1)


if __name__ == "__main__":
    main()

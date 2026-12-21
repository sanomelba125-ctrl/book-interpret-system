# -*- coding: utf-8 -*-
"""阶段三（Day 8–Day 10）全链路探针入口：双源生成 → Track 1 闭环 → Track 2 外部批判核验 → 断点续跑与容错实测。"""
from __future__ import annotations

import argparse
import json
import sys
import time
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.config import BASE_DIR, ProbeSettings, estimate_token_cost_cny, get_settings
from core.db import build_engine, count_table_rows, get_task_summary, init_db
from core.llm_client import LLMClient
from core.schemas import BlockType, CopyrightPolicy
from pipeline.critic_verify import run_critique_benchmark
from pipeline.graph_book import run_book_compilation
from pipeline.parser import parse_book


def _parse_chapter_filter(raw: str) -> Optional[set[int]]:
    if not raw or not raw.strip():
        return None
    return {int(x.strip()) for x in raw.split(",") if x.strip()}


def _parse_sources(raw: Optional[str], settings: ProbeSettings) -> list[str]:
    if not raw or not raw.strip():
        return settings.parsed_search_sources()
    seen: list[str] = []
    for part in raw.split(","):
        item = part.strip().lower()
        if item and item not in seen:
            seen.append(item)
    return seen or settings.parsed_search_sources()


def _normalize_settings_db_url(raw_url: str) -> str:
    """将相对 sqlite:///./... 路径统一锚定至 BASE_DIR，避免受调用工作目录影响。"""
    if raw_url.startswith("sqlite:///") and not raw_url.endswith(":memory:"):
        db_part = raw_url.removeprefix("sqlite:///")
        p = Path(db_part)
        if not p.is_absolute():
            resolved = (BASE_DIR / p).resolve()
            return f"sqlite:///{resolved.as_posix()}"
    return raw_url


def _to_jsonable(obj: Any) -> Any:
    if isinstance(obj, BaseModel):
        return _to_jsonable(obj.model_dump())
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dict):
        return {str(k): _to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_jsonable(x) for x in obj]
    return obj


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _enum_val(v: Any) -> str:
    return v.value if isinstance(v, Enum) else str(v)


def _summarize_usages(usages: list[Any]) -> dict[str, Any]:
    records = [_to_jsonable(u) for u in usages]
    total_calls = len(records)
    fallback_count = sum(1 for r in records if r.get("fallback_used"))
    prompt_tokens = sum(int(r.get("prompt_tokens", 0) or 0) for r in records)
    cache_hit_tokens = sum(int(r.get("cache_hit_tokens", 0) or 0) for r in records)
    completion_tokens = sum(int(r.get("completion_tokens", 0) or 0) for r in records)
    reasoning_chars = sum(int(r.get("reasoning_chars", 0) or 0) for r in records)
    total_elapsed_ms = round(sum(float(r.get("elapsed_ms", 0.0) or 0.0) for r in records), 2)
    ttfts = [
        float(r.get("ttft_ms", 0.0) or 0.0)
        for r in records
        if float(r.get("ttft_ms", 0.0) or 0.0) > 0
    ]
    avg_ttft_ms = round(sum(ttfts) / len(ttfts), 2) if ttfts else 0.0
    total_cost_cny = round(
        sum(
            float(r.get("cost_cny") or 0.0)
            or estimate_token_cost_cny(
                model=str(r.get("model") or "deepseek-flash"),
                prompt_tokens=int(r.get("prompt_tokens", 0) or 0),
                completion_tokens=int(r.get("completion_tokens", 0) or 0),
                cache_hit_tokens=int(r.get("cache_hit_tokens", 0) or 0),
            )
            for r in records
        ),
        6,
    )

    by_stage: dict[str, dict[str, Any]] = {}
    for r in records:
        st = str(r.get("stage") or "unknown")
        b = by_stage.setdefault(
            st,
            {
                "calls": 0,
                "fallback_count": 0,
                "prompt_tokens": 0,
                "cache_hit_tokens": 0,
                "completion_tokens": 0,
                "reasoning_chars": 0,
                "elapsed_ms": 0.0,
                "ttft_ms_sum": 0.0,
                "ttft_n": 0,
                "cost_cny": 0.0,
            },
        )
        b["calls"] += 1
        if r.get("fallback_used"):
            b["fallback_count"] += 1
        b["prompt_tokens"] += int(r.get("prompt_tokens", 0) or 0)
        b["cache_hit_tokens"] += int(r.get("cache_hit_tokens", 0) or 0)
        b["completion_tokens"] += int(r.get("completion_tokens", 0) or 0)
        b["reasoning_chars"] += int(r.get("reasoning_chars", 0) or 0)
        b["elapsed_ms"] = round(b["elapsed_ms"] + float(r.get("elapsed_ms", 0.0) or 0.0), 2)
        ttft = float(r.get("ttft_ms", 0.0) or 0.0)
        if ttft > 0:
            b["ttft_ms_sum"] += ttft
            b["ttft_n"] += 1
        b["cost_cny"] = round(b["cost_cny"] + float(r.get("cost_cny", 0.0) or 0.0), 6)

    for b in by_stage.values():
        b["avg_ttft_ms"] = round(b["ttft_ms_sum"] / b["ttft_n"], 2) if b["ttft_n"] else 0.0
        b.pop("ttft_ms_sum", None)
        b.pop("ttft_n", None)

    return {
        "total_calls": total_calls,
        "fallback_count": fallback_count,
        "fallback_rate": round(fallback_count / total_calls, 4) if total_calls else 0.0,
        "prompt_tokens": prompt_tokens,
        "cache_hit_tokens": cache_hit_tokens,
        "cache_hit_ratio": round(cache_hit_tokens / prompt_tokens, 4) if prompt_tokens else 0.0,
        "completion_tokens": completion_tokens,
        "reasoning_chars": reasoning_chars,
        "total_elapsed_ms": total_elapsed_ms,
        "avg_ttft_ms": avg_ttft_ms,
        "total_cost_cny": total_cost_cny,
        "by_stage": by_stage,
        "records": records,
    }


def _summarize_telemetry(telemetry_list: list[Any]) -> dict[str, Any]:
    rows = [_to_jsonable(t) for t in telemetry_list]
    by_source: dict[str, dict[str, Any]] = {}
    for t in rows:
        src = str(t.get("source") or "unknown")
        b = by_source.setdefault(
            src,
            {
                "requests": 0,
                "ok_count": 0,
                "hit_total": 0,
                "elapsed_ms_sum": 0.0,
                "status_codes": [],
            },
        )
        b["requests"] += 1
        if t.get("ok"):
            b["ok_count"] += 1
        b["hit_total"] += int(t.get("hit_count", 0) or 0)
        b["elapsed_ms_sum"] += float(t.get("elapsed_ms", 0.0) or 0.0)
        sc = int(t.get("status_code", 0) or 0)
        if sc not in b["status_codes"]:
            b["status_codes"].append(sc)

    for b in by_source.values():
        reqs = max(1, b["requests"])
        b["success_rate"] = round(b["ok_count"] / reqs, 4)
        b["avg_hits"] = round(b["hit_total"] / reqs, 2)
        b["avg_elapsed_ms"] = round(b["elapsed_ms_sum"] / reqs, 2)
        b.pop("elapsed_ms_sum", None)

    return {
        "total_requests": len(rows),
        "ok_requests": sum(1 for r in rows if r.get("ok")),
        "by_source": by_source,
        "records": rows,
    }


def _extract_chapter_metrics(ch_res: dict[str, Any]) -> dict[str, Any]:
    blocks = _field(ch_res, "blocks", []) or []
    eval_rep = _field(ch_res, "eval_report", {}) or {}
    diffs = _field(ch_res, "diffs", []) or []
    cards = _field(ch_res, "critique_cards", []) or []
    hashes = _field(ch_res, "hashes", {}) or {}

    book_blocks = [
        b for b in blocks if _enum_val(_field(b, "block_type")) == BlockType.BOOK_CONTENT.value
    ]
    ext_blocks = [
        b for b in blocks if _enum_val(_field(b, "block_type")) == BlockType.EXTERNAL_EXTENSION.value
    ]
    recall_links_count = sum(len(_field(b, "recall_links", []) or []) for b in blocks)
    degraded_count = sum(1 for b in blocks if bool(_field(b, "degraded_to_quote", False)))
    max_quote_len = max(
        [len(str(q)) for b in blocks for q in (_field(b, "short_quotes", []) or [])],
        default=0,
    )
    rewrite_rounds = max(
        [int(_field(d, "round_no", 0) or 0) for d in diffs]
        + [int(_field(b, "rewrite_round", 0) or 0) for b in blocks],
        default=0,
    )

    return {
        "chapter_no": _field(ch_res, "chapter_no"),
        "chapter_title": _field(ch_res, "chapter_title", ""),
        "status": _field(ch_res, "status", ""),
        "cache_hits": _to_jsonable(_field(ch_res, "cache_hits", {})),
        "book_content_count": len(book_blocks),
        "external_extension_count": len(ext_blocks),
        "recall_links_count": recall_links_count,
        "faithfulness_score": _field(eval_rep, "faithfulness_score"),
        "completeness_score": _field(eval_rep, "completeness_score"),
        "conciseness_ratio": _field(eval_rep, "conciseness_ratio"),
        "rewrite_rounds": rewrite_rounds,
        "degraded_count": degraded_count,
        "max_short_quote_len": max_quote_len,
        "critique_cards_count": len(cards),
        "critic_downgraded_count": int(_field(ch_res, "critic_downgraded_count", 0) or 0),
        "hashes": _to_jsonable(hashes),
        "elapsed_ms": _field(ch_res, "elapsed_ms", 0),
    }


def _render_stage3_markdown(summary: dict[str, Any]) -> str:
    env = summary["environment"]
    eff = env["reasoning_effort_stages"]
    ch_metrics = summary.get("chapter_metrics", [])
    cards = summary.get("critique_cards", [])
    audit = summary.get("critic_audit") or {}
    bench = summary.get("critic_benchmark")
    fault_res = summary.get("fault_resume_suite")
    resume_info = summary.get("resume_verification")
    usage_sum = summary.get("token_usage_summary", {})
    tel_sum = summary.get("telemetry_summary", {})

    lines: list[str] = [
        f"# 阶段三探针实测报告：{summary['title']} (`{summary['book_id']}`)",
        "",
        "## 1. 运行环境、分阶段 reasoning_effort 与外部检索源配置",
        f"- **任务 ID**：`{summary['task_id']}` | **版权策略**：`{summary['copyright_policy']}`",
        f"- **源文件**：`{summary['source_path']}`（全书 {summary['total_chapters_in_book']} 章，本次编译 {summary['selected_chapters']} 章）",
        f"- **生成/内审模式**：`{summary['effective_mode']}` | **Track 2 核验模式**：`{summary['effective_critic_mode']}` | **允许降级**：`{env['allow_fallback']}`",
        f"- **外部检索源**：`{env['search_sources']}` | **单章最大论断数**：`{env['max_claims']}` | **单论断最大证据数**：`{env['critic_max_evidences_per_claim']}` | **最低相关性阈值**：`{env['critic_min_relevance_score']}`",
        f"- **OpenAlex API Key 配置**：`{env['openalex_api_key_configured']}` | **HTTP 超时**：`{env['critic_http_timeout_sec']}s`",
        f"- **提示词版本**：`parser={env['parser_version']}`, `gen={env['gen_prompt_version']}`, `eval={env['eval_prompt_version']}`, `agg={env['agg_prompt_version']}`",
        "",
        "| 环节 (Stage) | `reasoning_effort` |",
        "| :--- | :--- |",
        f"| `keyfacts` | `{eff['keyfacts']}` |",
        f"| `gcemb` | `{eff['gcemb']}` |",
        f"| `gen` | `{eff['gen']}` |",
        f"| `eval` | `{eff['eval']}` |",
        f"| `rewrite` | `{eff['rewrite']}` |",
        f"| `claim` | `{eff['claim']}` |",
        f"| `critic` | `{eff['critic']}` |",
        "",
        "## 2. 全链路四级编译指标汇总表",
        "| 章号 | 状态 | `BOOK_CONTENT` | `EXTERNAL_EXTENSION` | `recall_links` | `faithfulness` | `completeness` | `rewrite_rounds` | `critique_cards` | `critic_downgraded` | 耗时 (ms) |",
        "| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for cm in ch_metrics:
        f_val = f"{cm['faithfulness_score']:.4f}" if cm["faithfulness_score"] is not None else "-"
        c_val = f"{cm['completeness_score']:.4f}" if cm["completeness_score"] is not None else "-"
        lines.append(
            f"| {cm['chapter_no']} | `{cm['status']}` | {cm['book_content_count']} | "
            f"{cm['external_extension_count']} | {cm['recall_links_count']} | {f_val} | {c_val} | "
            f"{cm['rewrite_rounds']} | {cm['critique_cards_count']} | {cm['critic_downgraded_count']} | {cm['elapsed_ms']} |"
        )

    lines.extend(["", "## 3. 外部批判核验卡片明细"])
    if cards:
        for c in cards:
            sk = c.get("argument_skeleton") or {}
            evs = c.get("evidences") or []
            lines.extend(
                [
                    f"### `{c.get('card_id')}`（第 {c.get('chapter_no')} 章 | 裁决：**`{c.get('verdict')}`** | 证据数：{len(evs)}）",
                    f"- **待核验论断**：{c.get('claim_text')}",
                    f"- **扁平论证骨架 (`ArgumentSkeleton`)**：`premise={sk.get('premise', '')}` | `evidence_type={sk.get('evidence_type', '')}` | `conclusion={sk.get('conclusion', '')}`",
                    f"- **核验理由**：{c.get('reasoning')}",
                ]
            )
            if evs:
                for ev in evs:
                    lines.append(
                        f"  - `[{ev.get('evidence_id')}]` ({ev.get('source')}, score={ev.get('relevance_score')}) **{ev.get('title')}** — {ev.get('url')}"
                    )
                    lines.append(f"    > 摘要快照：{str(ev.get('snippet', ''))[:200]}")
            else:
                lines.append("  - （无可用外部权威证据）")
    else:
        lines.append("- （未生成外部批判核验卡片）")

    lines.extend(
        [
            "",
            "## 4. 防误判与 URL 溯源护栏审计表",
            "| 审计项 | 实测值 | 合规要求 |",
            "| :--- | ---: | :--- |",
            f"| 核验卡片总数 (`total_cards`) | {audit.get('total_cards', 0)} | >= 1 |",
            f"| 四档裁决分布 (`verdict_counts`) | `{audit.get('verdict_counts', {})}` | SUPPORTED / DISPUTED / REFUTED / INSUFFICIENT |",
            f"| 外部证据总数 / 唯一 URL 数 | {audit.get('total_evidences', 0)} / {audit.get('unique_urls', 0)} | 均由 Python 从 API 固化 |",
            f"| 无证据判伪数量 (`refuted_without_evidence`) | {audit.get('refuted_without_evidence', 0)} | **必须为 0** |",
            f"| 未验证/幻觉 URL 数量 (`unverified_url_count`) | {audit.get('unverified_url_count', 0)} | **必须为 0** |",
            f"| 非 HTTPS URL 数量 (`non_https_url_count`) | {audit.get('non_https_url_count', 0)} | **必须为 0** |",
            f"| 空证据自动降级次数 (`downgraded_count`) | {audit.get('downgraded_count', 0)} | 缺证据非 INSUFFICIENT 强制降级 |",
            f"| 最大 `card_id` 长度 (`max_card_id_len`) | {audit.get('max_card_id_len', 0)} | **<= 64 字符** |",
            f"| 总体审计结论 (`passed`) | **`{audit.get('passed', False)}`** | **必须为 True** |",
        ]
    )

    lines.extend(["", "## 5. 四档核验基准评测"])
    if bench:
        acc_val = bench.get("accuracy", bench.get("exact_match_rate"))
        lines.extend(
            [
                f"- **评测模式**：`{bench.get('mode')}` | **样本总数**：`{bench.get('total')}` | **准确率 (`accuracy`)**：`{acc_val}` | **无证据误判伪 (`false_refutation_on_insufficient`)**：**`{bench.get('false_refutation_on_insufficient')}`**",
                "",
                "| 用例标签 (`label`) | 预期裁决 | 实际裁决 | 是否匹配 | 证据数 | 是否触发自动降级 |",
                "| :--- | :--- | :--- | :---: | ---: | :---: |",
            ]
        )
        for item in bench.get("items", []):
            lbl = item.get("label") or item.get("case_id") or "-"
            pred_v = item.get("predicted_verdict") or item.get("actual_verdict") or "-"
            corr = item.get("correct") if "correct" in item else item.get("matched")
            lines.append(
                f"| `{lbl}` | `{item.get('expected_verdict')}` | `{pred_v}` | "
                f"{corr} | {item.get('evidence_count')} | {item.get('was_downgraded')} |"
            )
    else:
        lines.append("- 未启用 `--run-critic-bench`，本次跳过四档基准评测。")

    lines.extend(["", "## 6. 进程强杀 (TerminateProcess) 断点续跑与 agg_prompt_version 增量重算实测矩阵"])
    if fault_res:
        lines.extend(
            [
                f"- **全部场景通过 (`all_passed`)**：**`{fault_res.get('all_passed')}`** | **总耗时**：`{fault_res.get('total_elapsed_ms')} ms`",
                "",
                "| 场景 ID | 注入故障点 / 操作 | 通过 | 关键核验说明 | 耗时 (ms) |",
                "| :--- | :--- | :---: | :--- | ---: |",
            ]
        )
        for sc in fault_res.get("scenarios", []):
            lines.append(
                f"| `{sc.get('scenario_id')}` | {sc.get('description', '')} | {sc.get('passed')} | {sc.get('summary', '')} | {sc.get('elapsed_ms', 0)} |"
            )
    else:
        lines.append("- 未启用 `--run-fault-test`，本次跳过进程强杀断点续跑套件。")

    lines.extend(["", "## 7. 二刷 SKIP_ALL 缓存命中与 SQLite 三表幂等校验"])
    if resume_info:
        r1 = resume_info["rows_after_pass1"]
        r2 = resume_info["rows_after_pass2"]
        lines.extend(
            [
                f"- **二刷 LLM 调用次数**：`{resume_info['pass2_llm_call_count']}` | **二刷外部 HTTP 调用次数**：`{resume_info['pass2_http_call_count']}` | **全章四级命中 (`pass2_all_cache_hit`)**：`{resume_info['pass2_all_cache_hit']}`",
                f"- **SQLite 三表行数幂等 (`identical={resume_info['row_counts_identical']}`)**：首刷 `tasks={r1['tasks']}, blocks={r1['blocks']}, critique_cards={r1['critique_cards']}` vs 二刷 `tasks={r2['tasks']}, blocks={r2['blocks']}, critique_cards={r2['critique_cards']}`",
                f"- **首刷耗时**：`{resume_info['pass1_elapsed_ms']} ms` -> **二刷缓存命中耗时**：`{resume_info['pass2_elapsed_ms']} ms`",
                "",
                "| 章号 | 首刷缓存 (`parse/gen/eval/agg`) | 二刷缓存 (`parse/gen/eval/agg`) | 二刷状态 |",
                "| ---: | :--- | :--- | :--- |",
            ]
        )
        for p1_ch, p2_ch in zip(resume_info["pass1_cache_hits"], resume_info["pass2_cache_hits"]):
            h1 = p1_ch["cache_hits"]
            h2 = p2_ch["cache_hits"]
            lines.append(
                f"| {p1_ch['chapter_no']} | `{h1.get('parse')}/{h1.get('gen')}/{h1.get('eval')}/{h1.get('agg')}` | "
                f"`{h2.get('parse')}/{h2.get('gen')}/{h2.get('eval')}/{h2.get('agg')}` | `{p2_ch['status']}` |"
            )
    else:
        r1 = summary.get("rows_after_pass1", {})
        lines.append(
            f"- 未启用 `--verify-resume`；首刷 SQLite 行数：`tasks={r1.get('tasks', 0)}, blocks={r1.get('blocks', 0)}, critique_cards={r1.get('critique_cards', 0)}`。"
        )

    lines.extend(
        [
            "",
            "## 8. Token 消耗、外部检索 API 延迟/状态码/命中率与估算费用统计",
            (
                f"- **LLM 调用总次数**：`{usage_sum.get('total_calls', 0)}` | "
                f"**降级次数 / 降级率**：`{usage_sum.get('fallback_count', 0)}` (`{usage_sum.get('fallback_rate', 0.0):.2%}`) | "
                f"**Tokens（输入 / 缓存 / 输出）**：`{usage_sum.get('prompt_tokens', 0)}` / `{usage_sum.get('cache_hit_tokens', 0)}` / `{usage_sum.get('completion_tokens', 0)}`"
            ),
            (
                f"- **均值 TTFT**：`{usage_sum.get('avg_ttft_ms', 0.0)} ms` | "
                f"**累计思考字数**：`{usage_sum.get('reasoning_chars', 0)}` | "
                f"**参考估算费用**：`¥{usage_sum.get('total_cost_cny', 0.0):.6f}`"
            ),
            (
                f"- **外部检索请求总数**：`{tel_sum.get('total_requests', 0)}`（成功 `{tel_sum.get('ok_requests', 0)}`）"
            ),
            "",
            "### 8.1 LLM 分环节消耗统计",
            "| 环节 (`stage`) | 调用 | 降级 | 输入 Tokens | 缓存命中 | 输出 Tokens | 思考字数 | 均值 TTFT (ms) | 耗时 (ms) | 估算费用 (CNY) |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    by_stage = usage_sum.get("by_stage") or {}
    if by_stage:
        for st, st_stat in by_stage.items():
            lines.append(
                f"| `{st}` | {st_stat['calls']} | {st_stat['fallback_count']} | "
                f"{st_stat['prompt_tokens']} | {st_stat['cache_hit_tokens']} | {st_stat['completion_tokens']} | "
                f"{st_stat['reasoning_chars']} | {st_stat['avg_ttft_ms']} | {st_stat['elapsed_ms']} | {st_stat['cost_cny']:.6f} |"
            )
    else:
        lines.append("| (offline / cached) | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0.000000 |")

    lines.extend(
        [
            "",
            "### 8.2 外部检索源遥测汇总",
            "| 检索源 (`source`) | 请求次数 | 成功次数 | 成功率 | 状态码集合 | 均值命中数 | 均值延迟 (ms) |",
            "| :--- | ---: | ---: | ---: | :--- | ---: | ---: |",
        ]
    )
    by_src = tel_sum.get("by_source") or {}
    if by_src:
        for src, sstat in by_src.items():
            lines.append(
                f"| `{src}` | {sstat['requests']} | {sstat['ok_count']} | {sstat['success_rate']:.2%} | "
                f"`{sstat['status_codes']}` | {sstat['avg_hits']} | {sstat['avg_elapsed_ms']} |"
            )
    else:
        lines.append("| (none) | 0 | 0 | 0.00% | `[]` | 0 | 0 |")

    persisted_tel = summary.get("persisted_initial_compile_telemetry")
    if persisted_tel:
        pu = persisted_tel.get("usage_summary") or {}
        lines.extend(
            [
                "",
                "### 8.3 已落库首刷编译历史遥测（来自 SQLite）",
                (
                    f"- **首刷缓存命中判定**：`detected_cached_pass1={persisted_tel.get('detected_cached_pass1')}` | "
                    f"**SQLite 历史累计耗时**：`{persisted_tel.get('total_persisted_elapsed_ms', 0)} ms` | "
                    f"**历史 LLM 调用次数**：`{pu.get('total_calls', 0)}` | "
                    f"**降级次数 / 降级率**：`{pu.get('fallback_count', 0)}` (`{pu.get('fallback_rate', 0.0):.2%}`) | "
                    f"**Tokens（输入 / 缓存 / 输出）**：`{pu.get('prompt_tokens', 0)}` / `{pu.get('cache_hit_tokens', 0)}` / `{pu.get('completion_tokens', 0)}` | "
                    f"**均值 TTFT**：`{pu.get('avg_ttft_ms', 0.0)} ms` | "
                    f"**思考字数**：`{pu.get('reasoning_chars', 0)}` | "
                    f"**估算费用**：`¥{pu.get('total_cost_cny', 0.0):.6f}`"
                ),
                "",
                "| 章号 | SQLite 状态 | 首刷落库耗时 (ms) | 首刷 LLM 调用数 |",
                "| ---: | :--- | ---: | ---: |",
            ]
        )
        for ch_row in persisted_tel.get("chapters", []):
            lines.append(
                f"| {ch_row.get('chapter_no')} | `{ch_row.get('status')}` | "
                f"{ch_row.get('elapsed_ms', 0)} | {ch_row.get('call_count', 0)} |"
            )

    return "\n".join(lines)


def run_stage3_pipeline(
    file_path: Path,
    book_id: Optional[str] = None,
    copyright_policy: CopyrightPolicy = CopyrightPolicy.PUBLIC_DOMAIN,
    chapters_arg: str = "1,2,3",
    mode: str = "offline",
    critic_mode: Optional[str] = None,
    task_id: Optional[str] = None,
    search_sources: Optional[str] = None,
    max_claims: int = 4,
    max_rewrite_rounds: Optional[int] = None,
    agg_prompt_version: Optional[str] = None,
    eval_reasoning_effort: Optional[str] = None,
    critic_reasoning_effort: Optional[str] = None,
    verify_resume: bool = False,
    run_critic_bench: bool = False,
    critic_bench_live_limit: int = 4,
    run_fault_test: bool = False,
    allow_fallback: bool = True,
    force_recompute: bool = False,
    db_url: Optional[str] = None,
    gcemb_path: Optional[Path] = None,
    report_out: Optional[Path] = None,
) -> dict[str, Any]:
    """执行阶段三全链路编译与 Track 2 外部核验，按需执行续跑核验、基准评测与强杀测试。"""
    settings: ProbeSettings = get_settings()
    updates: dict[str, Any] = {}
    if eval_reasoning_effort is not None and eval_reasoning_effort.strip():
        updates["llm_eval_reasoning_effort"] = eval_reasoning_effort.strip()
    if critic_reasoning_effort is not None and critic_reasoning_effort.strip():
        updates["llm_critic_reasoning_effort"] = critic_reasoning_effort.strip()
    if max_rewrite_rounds is not None:
        updates["max_rewrite_rounds"] = max_rewrite_rounds
    if agg_prompt_version is not None and agg_prompt_version.strip():
        updates["agg_prompt_version"] = agg_prompt_version.strip()
    if updates:
        settings = settings.model_copy(update=updates)

    resolved_sources = _parse_sources(search_sources, settings)

    llm_client = LLMClient(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        default_model=settings.llm_strong_model,
        reasoning_effort=settings.llm_reasoning_effort,
        max_tokens=settings.llm_max_tokens,
        use_stream=settings.llm_use_stream,
        connect_timeout_sec=settings.llm_connect_timeout_sec,
        read_timeout_sec=settings.llm_read_timeout_sec,
        max_stream_sec=settings.llm_max_stream_sec,
        max_retries=settings.llm_max_retries,
        min_interval_sec=settings.llm_min_interval_sec,
        fallback_models=settings.parsed_fallback_models() if allow_fallback else [],
    )

    if mode == "live":
        effective_mode = "live"
    elif mode == "auto":
        effective_mode = "live" if llm_client.is_configured else "offline"
    else:
        effective_mode = "offline"

    if critic_mode is None or not critic_mode.strip():
        effective_critic_mode = effective_mode
    elif critic_mode.strip() == "auto":
        effective_critic_mode = "live" if llm_client.is_configured else "offline"
    else:
        effective_critic_mode = critic_mode.strip()

    resolved_db_url = db_url or _normalize_settings_db_url(settings.database_url)
    engine = build_engine(resolved_db_url)
    try:
        init_db(engine)

        parsed = parse_book(file_path, book_id=book_id)
        chapters_filter = _parse_chapter_filter(chapters_arg)
        selected_chapters = [
            ch
            for ch in parsed.chapters
            if chapters_filter is None or ch.chapter_no in chapters_filter
        ]

        resolved_task_id = (task_id or f"stage3_{effective_mode}_{parsed.book_id}")[:64]

        t_pass1 = time.perf_counter()
        pass1_res = run_book_compilation(
            parsed_book=parsed,
            engine=engine,
            settings=settings,
            task_id=resolved_task_id,
            copyright_policy=copyright_policy,
            chapters_filter=chapters_filter,
            mode=effective_mode,
            llm_client=llm_client,
            max_rewrite_rounds=settings.max_rewrite_rounds,
            faithfulness_threshold=settings.eval_faithfulness_threshold,
            completeness_threshold=settings.eval_completeness_threshold,
            force_recompute=force_recompute,
            allow_fallback=allow_fallback,
            gcemb_path=gcemb_path,
            enable_track2=True,
            search_sources=resolved_sources,
            max_claims=max_claims,
            critic_mode=effective_critic_mode,
            critic_reasoning_effort=settings.resolve_reasoning_effort("critic"),
        )
        pass1_elapsed_ms = round((time.perf_counter() - t_pass1) * 1000, 2)
        rows_after_pass1 = count_table_rows(engine, resolved_task_id)

        resume_verification: Optional[dict[str, Any]] = None
        pass2_res: Optional[dict[str, Any]] = None
        if verify_resume:
            t_pass2 = time.perf_counter()
            pass2_res = run_book_compilation(
                parsed_book=parsed,
                engine=engine,
                settings=settings,
                task_id=resolved_task_id,
                copyright_policy=copyright_policy,
                chapters_filter=chapters_filter,
                mode=effective_mode,
                llm_client=llm_client,
                max_rewrite_rounds=settings.max_rewrite_rounds,
                faithfulness_threshold=settings.eval_faithfulness_threshold,
                completeness_threshold=settings.eval_completeness_threshold,
                force_recompute=False,
                allow_fallback=allow_fallback,
                gcemb_path=gcemb_path,
                enable_track2=True,
                search_sources=resolved_sources,
                max_claims=max_claims,
                critic_mode=effective_critic_mode,
                critic_reasoning_effort=settings.resolve_reasoning_effort("critic"),
            )
            pass2_elapsed_ms = round((time.perf_counter() - t_pass2) * 1000, 2)
            rows_after_pass2 = count_table_rows(engine, resolved_task_id)
            pass2_usages = pass2_res.get("token_usages", [])
            pass2_tel = pass2_res.get("critic_telemetry", [])
            pass2_chapters = pass2_res.get("chapters", [])
            resume_verification = {
                "pass1_elapsed_ms": pass1_elapsed_ms,
                "pass2_elapsed_ms": pass2_elapsed_ms,
                "rows_after_pass1": rows_after_pass1,
                "rows_after_pass2": rows_after_pass2,
                "row_counts_identical": rows_after_pass1 == rows_after_pass2,
                "pass2_llm_call_count": len(pass2_usages),
                "pass2_http_call_count": len(pass2_tel),
                "pass2_all_cache_hit": all(
                    all(_field(ch, "cache_hits", {}).values()) for ch in pass2_chapters
                ),
                "pass1_cache_hits": [
                    {
                        "chapter_no": _field(ch, "chapter_no"),
                        "status": _field(ch, "status"),
                        "cache_hits": _to_jsonable(_field(ch, "cache_hits", {})),
                    }
                    for ch in pass1_res.get("chapters", [])
                ],
                "pass2_cache_hits": [
                    {
                        "chapter_no": _field(ch, "chapter_no"),
                        "status": _field(ch, "status"),
                        "cache_hits": _to_jsonable(_field(ch, "cache_hits", {})),
                    }
                    for ch in pass2_chapters
                ],
            }

        critic_benchmark_dict: Optional[dict[str, Any]] = None
        bench_usages: list[Any] = []
        bench_telemetry: list[Any] = []
        if run_critic_bench:
            bench_limit = critic_bench_live_limit if effective_critic_mode == "live" else None
            bench_res = run_critique_benchmark(
                mode=effective_critic_mode,  # type: ignore[arg-type]
                llm_client=llm_client,
                settings=settings,
                allow_fallback=allow_fallback,
                live_limit=bench_limit,
            )
            critic_benchmark_dict = _to_jsonable(bench_res)
            bench_usages = list(bench_res.get("token_usages", []))
            bench_telemetry = list(bench_res.get("telemetry", []))

        fault_resume_dict: Optional[dict[str, Any]] = None
        if run_fault_test:
            from eval.fault_resume_test import run_fault_resume_suite

            fault_resume_dict = _to_jsonable(
                run_fault_resume_suite(epub_path=file_path, chapters=chapters_arg)
            )

        all_usages = list(pass1_res.get("token_usages", [])) + bench_usages
        if pass2_res is not None:
            all_usages.extend(pass2_res.get("token_usages", []))

        all_telemetry = list(pass1_res.get("critic_telemetry", [])) + bench_telemetry
        if pass2_res is not None:
            all_telemetry.extend(pass2_res.get("critic_telemetry", []))

        chapter_metrics = [_extract_chapter_metrics(ch) for ch in pass1_res.get("chapters", [])]
        db_task_summary = get_task_summary(engine, resolved_task_id)

        has_cached_pass1 = any(
            _field(ch, "status") == "COMPLETED_CACHED"
            for ch in pass1_res.get("chapters", [])
        )
        persisted_rows = [
            r
            for r in db_task_summary
            if chapters_filter is None or r.get("chapter_no") in chapters_filter
        ]
        persisted_records: list[dict[str, Any]] = []
        persisted_chapters: list[dict[str, Any]] = []
        for row in persisted_rows:
            u_list = list(row.get("token_usage_json") or [])
            persisted_records.extend(u_list)
            persisted_chapters.append(
                {
                    "chapter_no": row.get("chapter_no"),
                    "status": row.get("status"),
                    "elapsed_ms": row.get("elapsed_ms", 0),
                    "call_count": len(u_list),
                }
            )
        persisted_initial_compile_telemetry: Optional[dict[str, Any]] = None
        if has_cached_pass1 or (not pass1_res.get("token_usages") and persisted_records):
            persisted_initial_compile_telemetry = {
                "task_id": resolved_task_id,
                "detected_cached_pass1": has_cached_pass1,
                "total_persisted_elapsed_ms": sum(
                    int(c.get("elapsed_ms") or 0) for c in persisted_chapters
                ),
                "chapters": persisted_chapters,
                "usage_summary": _summarize_usages(persisted_records),
            }

        summary: dict[str, Any] = {
            "task_id": resolved_task_id,
            "book_id": parsed.book_id,
            "title": parsed.title,
            "author": parsed.author,
            "source_path": parsed.source_path,
            "copyright_policy": copyright_policy.value,
            "total_chapters_in_book": len(parsed.chapters),
            "selected_chapters": len(selected_chapters),
            "requested_mode": mode,
            "effective_mode": effective_mode,
            "effective_critic_mode": effective_critic_mode,
            "environment": {
                "llm_strong_model": settings.llm_strong_model,
                "llm_gen_model": settings.llm_gen_model,
                "llm_eval_model": settings.llm_eval_model,
                "fallback_models": settings.parsed_fallback_models() if allow_fallback else [],
                "allow_fallback": allow_fallback,
                "llm_max_stream_sec": settings.llm_max_stream_sec,
                "max_rewrite_rounds": settings.max_rewrite_rounds,
                "search_sources": resolved_sources,
                "max_claims": max_claims,
                "critic_max_evidences_per_claim": settings.critic_max_evidences_per_claim,
                "critic_min_relevance_score": settings.critic_min_relevance_score,
                "critic_http_timeout_sec": settings.critic_http_timeout_sec,
                "openalex_api_key_configured": bool(settings.openalex_api_key),
                "parser_version": settings.parser_version,
                "gen_prompt_version": settings.gen_prompt_version,
                "eval_prompt_version": settings.eval_prompt_version,
                "agg_prompt_version": settings.agg_prompt_version,
                "reasoning_effort_stages": {
                    "keyfacts": settings.resolve_reasoning_effort("keyfacts"),
                    "gcemb": settings.resolve_reasoning_effort("gcemb"),
                    "gen": settings.resolve_reasoning_effort("gen"),
                    "eval": settings.resolve_reasoning_effort("eval"),
                    "rewrite": settings.resolve_reasoning_effort("rewrite"),
                    "claim": settings.resolve_reasoning_effort("claim"),
                    "critic": settings.resolve_reasoning_effort("critic"),
                },
            },
            "gcemb_path": str(pass1_res.get("gcemb_path", "")),
            "gcemb": _to_jsonable(pass1_res.get("gcemb", [])),
            "chapter_metrics": chapter_metrics,
            "pass1_chapters_detail": _to_jsonable(pass1_res.get("chapters", [])),
            "critique_cards": _to_jsonable(pass1_res.get("all_critique_cards", [])),
            "critic_audit": _to_jsonable(pass1_res.get("critic_audit")),
            "raw_evidence_pool_urls": _to_jsonable(pass1_res.get("raw_evidence_pool_urls", [])),
            "rows_after_pass1": rows_after_pass1,
            "resume_verification": resume_verification,
            "db_task_summary": _to_jsonable(db_task_summary),
            "critic_benchmark": critic_benchmark_dict,
            "fault_resume_suite": fault_resume_dict,
            "token_usage_summary": _summarize_usages(all_usages),
            "persisted_initial_compile_telemetry": persisted_initial_compile_telemetry,
            "telemetry_summary": _summarize_telemetry(all_telemetry),
            "total_elapsed_ms": pass1_elapsed_ms,
        }
    finally:
        engine.dispose()

    target_report = report_out or (BASE_DIR / "data" / "stage3_probe_report.md")
    target_report.parent.mkdir(parents=True, exist_ok=True)
    json_out = target_report.with_suffix(".json")
    json_out.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    md_text = _render_stage3_markdown(summary)
    target_report.write_text(md_text, encoding="utf-8")

    summary["report_md"] = str(target_report)
    summary["report_json"] = str(json_out)
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description="运行阶段三（Day 8–Day 10）全链路与 Track 2 外部批判核验探针")
    ap.add_argument(
        "--file",
        type=Path,
        default=BASE_DIR / "corpus" / "wealth_of_nations.epub",
        help="EPUB 或 TXT 原书路径",
    )
    ap.add_argument("--book-id", default=None, help="自定义 book_id")
    ap.add_argument(
        "--copyright-policy",
        default="PUBLIC_DOMAIN",
        choices=["PUBLIC_DOMAIN", "RESTRICTED_SANDBOX"],
        help="版权策略",
    )
    ap.add_argument("--chapters", default="1,2,3", help="试跑章节号（逗号分隔，空则全书）")
    ap.add_argument("--mode", default="offline", choices=["offline", "live", "auto"])
    ap.add_argument("--critic-mode", default=None, choices=["offline", "live", "auto"], help="覆盖 Track 2 核验模式")
    ap.add_argument("--task-id", default=None, help="自定义 task_id（<=64 字符）")
    ap.add_argument("--search-sources", default=None, help="外部检索源（逗号分隔，如 wikipedia,openalex）")
    ap.add_argument("--max-claims", type=int, default=4, help="每章最大抽取核验论断数")
    ap.add_argument("--max-rewrite-rounds", type=int, default=None, help="覆盖最大重写轮次")
    ap.add_argument("--agg-prompt-version", default=None, help="覆盖 Track 2 agg_prompt_version")
    ap.add_argument("--eval-reasoning-effort", default=None, help="覆盖 Track 1 评估 reasoning_effort")
    ap.add_argument("--critic-reasoning-effort", default=None, help="覆盖 Track 2 核验 reasoning_effort")
    ap.add_argument("--verify-resume", action="store_true", help="二刷验证四级哈希 SKIP_ALL 与三表幂等")
    ap.add_argument("--run-critic-bench", action="store_true", help="运行 Track 2 四档裁决基准评测")
    ap.add_argument("--critic-bench-live-limit", type=int, default=4, help="live 模式下四档基准分层抽样数")
    ap.add_argument("--run-fault-test", action="store_true", help="运行独立子进程强杀断点续跑套件")
    ap.add_argument("--no-fallback", action="store_true", help="禁用备选模型自动降级")
    ap.add_argument("--force-recompute", action="store_true", help="忽略已有缓存强制重算")
    ap.add_argument("--db-url", default=None, help="覆盖数据库连接串")
    ap.add_argument("--gcemb-path", type=Path, default=None, help="指定 GCEMB JSON 持久化路径")
    ap.add_argument(
        "--report-out",
        type=Path,
        default=BASE_DIR / "data" / "stage3_probe_report.md",
        help="Markdown 报告输出路径（同步生成同名 .json）",
    )
    args = ap.parse_args()

    res = run_stage3_pipeline(
        file_path=args.file,
        book_id=args.book_id,
        copyright_policy=CopyrightPolicy(args.copyright_policy),
        chapters_arg=args.chapters,
        mode=args.mode,
        critic_mode=args.critic_mode,
        task_id=args.task_id,
        search_sources=args.search_sources,
        max_claims=args.max_claims,
        max_rewrite_rounds=args.max_rewrite_rounds,
        agg_prompt_version=args.agg_prompt_version,
        eval_reasoning_effort=args.eval_reasoning_effort,
        critic_reasoning_effort=args.critic_reasoning_effort,
        verify_resume=args.verify_resume,
        run_critic_bench=args.run_critic_bench,
        critic_bench_live_limit=args.critic_bench_live_limit,
        run_fault_test=args.run_fault_test,
        allow_fallback=not args.no_fallback,
        force_recompute=args.force_recompute,
        db_url=args.db_url,
        gcemb_path=args.gcemb_path,
        report_out=args.report_out,
    )

    brief_out = {
        "task_id": res["task_id"],
        "book_id": res["book_id"],
        "effective_mode": res["effective_mode"],
        "effective_critic_mode": res["effective_critic_mode"],
        "chapter_metrics": res["chapter_metrics"],
        "critic_audit": res["critic_audit"],
        "resume_verification": (
            {
                "row_counts_identical": res["resume_verification"]["row_counts_identical"],
                "pass2_llm_call_count": res["resume_verification"]["pass2_llm_call_count"],
                "pass2_http_call_count": res["resume_verification"]["pass2_http_call_count"],
                "pass2_all_cache_hit": res["resume_verification"]["pass2_all_cache_hit"],
            }
            if res["resume_verification"]
            else None
        ),
        "critic_benchmark": (
            {
                "total": res["critic_benchmark"]["total"],
                "accuracy": res["critic_benchmark"].get(
                    "accuracy", res["critic_benchmark"].get("exact_match_rate")
                ),
                "false_refutation_on_insufficient": res["critic_benchmark"][
                    "false_refutation_on_insufficient"
                ],
            }
            if res["critic_benchmark"]
            else None
        ),
        "fault_resume_suite": (
            {
                "all_passed": res["fault_resume_suite"]["all_passed"],
                "total_elapsed_ms": res["fault_resume_suite"]["total_elapsed_ms"],
            }
            if res["fault_resume_suite"]
            else None
        ),
        "report_md": res["report_md"],
        "report_json": res["report_json"],
    }
    print(json.dumps(brief_out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

# -*- coding: utf-8 -*-
"""阶段二（Day 4–Day 7）双源编译、Track 1 闭环质检、多级缓存续跑与合成扰动端到端探针入口。"""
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
from eval.synth_perturb import (
    render_perturbation_markdown,
    run_perturbation_benchmark,
    run_rewrite_diff_showcase,
)
from pipeline.graph_book import run_book_compilation
from pipeline.parser import parse_book


def _parse_chapter_filter(raw: str) -> Optional[set[int]]:
    if not raw or not raw.strip():
        return None
    return {int(x.strip()) for x in raw.split(",") if x.strip()}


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


def _summarize_usages(usages: list[Any]) -> dict[str, Any]:
    records = [_to_jsonable(u) for u in usages]
    total_calls = len(records)
    fallback_count = sum(1 for r in records if r.get("fallback_used"))
    prompt_tokens = sum(int(r.get("prompt_tokens", 0) or 0) for r in records)
    cache_hit_tokens = sum(int(r.get("cache_hit_tokens", 0) or 0) for r in records)
    completion_tokens = sum(int(r.get("completion_tokens", 0) or 0) for r in records)
    reasoning_chars = sum(int(r.get("reasoning_chars", 0) or 0) for r in records)
    total_elapsed_ms = round(sum(float(r.get("elapsed_ms", 0.0) or 0.0) for r in records), 2)
    ttfts = [float(r.get("ttft_ms", 0.0) or 0.0) for r in records if float(r.get("ttft_ms", 0.0) or 0.0) > 0]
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


def _enum_val(v: Any) -> str:
    return v.value if isinstance(v, Enum) else str(v)


def _extract_chapter_metrics(ch_res: dict[str, Any]) -> dict[str, Any]:
    blocks = _field(ch_res, "blocks", []) or []
    eval_rep = _field(ch_res, "eval_report", {}) or {}
    diffs = _field(ch_res, "diffs", []) or []

    book_blocks = [b for b in blocks if _enum_val(_field(b, "block_type")) == BlockType.BOOK_CONTENT.value]
    ext_blocks = [b for b in blocks if _enum_val(_field(b, "block_type")) == BlockType.EXTERNAL_EXTENSION.value]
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
        "elapsed_ms": _field(ch_res, "elapsed_ms", 0),
    }


def _render_stage2_markdown(summary: dict[str, Any]) -> str:
    env = summary["environment"]
    eff = env["reasoning_effort_stages"]
    gcemb = summary.get("gcemb", [])
    ch_metrics = summary.get("chapter_metrics", [])
    resume_info = summary.get("resume_verification")
    pass1_chapters = summary.get("pass1_chapters_detail", [])
    real_diffs = summary.get("real_compile_diffs", [])
    showcase_diffs = summary.get("rewrite_diff_showcase", [])
    perturb = summary.get("perturbation_benchmark")
    usage_sum = summary.get("token_usage_summary", {})

    lines: list[str] = [
        f"# 阶段二探针实测报告：{summary['title']} (`{summary['book_id']}`)",
        "",
        "## 1. 运行环境与分阶段 reasoning_effort 配置",
        f"- **任务 ID**：`{summary['task_id']}` | **版权策略**：`{summary['copyright_policy']}`",
        f"- **源文件**：`{summary['source_path']}`（全书 {summary['total_chapters_in_book']} 章，本次编译 {summary['selected_chapters']} 章）",
        f"- **运行模式**：`{summary['effective_mode']}`（请求 `{summary['requested_mode']}`，自动备选降级 `allow_fallback={env['allow_fallback']}`）",
        f"- **主模型 / 生成模型 / 评估模型**：`{env['llm_strong_model']}` / `{env['llm_gen_model']}` / `{env['llm_eval_model']}`",
        f"- **备选模型池**：`{env['fallback_models']}` | **单次流式总超时**：`{env['llm_max_stream_sec']}s`",
        f"- **Track 1 阈值与重试上限**：`faithfulness >= {env['eval_faithfulness_threshold']}`, `completeness >= {env['eval_completeness_threshold']}`, `max_rewrite_rounds = {env['max_rewrite_rounds']}`",
        "",
        "| 环节 (Stage) | `reasoning_effort` |",
        "| :--- | :--- |",
        f"| `keyfacts` | `{eff['keyfacts']}` |",
        f"| `gcemb` | `{eff['gcemb']}` |",
        f"| `gen` | `{eff['gen']}` |",
        f"| `eval` | `{eff['eval']}` |",
        f"| `rewrite` | `{eff['rewrite']}` |",
        "",
        "## 2. 书级 GCEMB 演化明细表",
        f"- 共沉淀全局概念 **{len(gcemb)}** 条（持久化文件：`{summary.get('gcemb_path', '')}`）：",
        "",
        "| 概念 (`concept`) | 别名 (`aliases`) | 首现章节 | 首现段落 (`first_para_id`) | 简明释义 (`brief_def`) |",
        "| :--- | :--- | ---: | :--- | :--- |",
    ]
    if gcemb:
        for entry in gcemb:
            aliases = ", ".join(entry.get("aliases") or []) or "-"
            lines.append(
                f"| {entry.get('concept', '')} | {aliases} | {entry.get('first_chapter_no', '')} | "
                f"`{entry.get('first_para_id', '')}` | {entry.get('brief_def', '')} |"
            )
    else:
        lines.append("| - | - | - | - | （暂无 GCEMB 条目） |")

    lines.extend(
        [
            "",
            "## 3. 各章双源编译、质量评分与闭环重写统计表",
            "| 章号 | 章节标题 | 状态 | `BOOK_CONTENT` | `EXTERNAL_EXTENSION` | `recall_links` | `faithfulness` | `completeness` | `conciseness_ratio`（观测） | `rewrite_rounds` | `degraded_count` | 耗时 (ms) |",
            "| ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for cm in ch_metrics:
        f_val = f"{cm['faithfulness_score']:.4f}" if cm["faithfulness_score"] is not None else "-"
        c_val = f"{cm['completeness_score']:.4f}" if cm["completeness_score"] is not None else "-"
        r_val = f"{cm['conciseness_ratio']:.4f}" if cm["conciseness_ratio"] is not None else "-"
        lines.append(
            f"| {cm['chapter_no']} | {cm['chapter_title']} | `{cm['status']}` | "
            f"{cm['book_content_count']} | {cm['external_extension_count']} | {cm['recall_links_count']} | "
            f"{f_val} | {c_val} | {r_val} | {cm['rewrite_rounds']} | {cm['degraded_count']} | {cm['elapsed_ms']} |"
        )

    lines.extend(["", "## 4. 多级缓存断点续跑与 SQLite 幂等核验表"])
    if resume_info:
        r1 = resume_info["rows_after_pass1"]
        r2 = resume_info["rows_after_pass2"]
        lines.extend(
            [
                f"- **二刷 LLM 调用次数**：`{resume_info['pass2_llm_call_count']}`（全部缓存命中：`{resume_info['pass2_all_cache_hit']}`）",
                f"- **SQLite 行数幂等校验**：`identical={resume_info['row_counts_identical']}` | 首刷 `tasks={r1['tasks']}, blocks={r1['blocks']}, critique_cards={r1['critique_cards']}` vs 二刷 `tasks={r2['tasks']}, blocks={r2['blocks']}, critique_cards={r2['critique_cards']}`",
                f"- **首刷耗时**：`{resume_info['pass1_elapsed_ms']} ms` -> **二刷缓存命中耗时**：`{resume_info['pass2_elapsed_ms']} ms`",
                "",
                "| 章号 | 首刷缓存命中 (`parse/gen/eval`) | 二刷缓存命中 (`parse/gen/eval`) | 二刷状态 |",
                "| ---: | :--- | :--- | :--- |",
            ]
        )
        for p1_ch, p2_ch in zip(resume_info["pass1_cache_hits"], resume_info["pass2_cache_hits"]):
            h1 = p1_ch["cache_hits"]
            h2 = p2_ch["cache_hits"]
            lines.append(
                f"| {p1_ch['chapter_no']} | `{h1.get('parse')}/{h1.get('gen')}/{h1.get('eval')}` | "
                f"`{h2.get('parse')}/{h2.get('gen')}/{h2.get('eval')}` | `{p2_ch['status']}` |"
            )
    else:
        r1 = summary.get("rows_after_pass1", {})
        lines.append(
            f"- 未启用 `--verify-resume`；首刷 SQLite 行数：`tasks={r1.get('tasks', 0)}, blocks={r1.get('blocks', 0)}, critique_cards={r1.get('critique_cards', 0)}`。"
        )

    lines.extend(["", "## 5. 双源分块样例、recall_link 锚点与 <=100 字短引文合规抽检"])
    for ch in pass1_chapters:
        ch_no = ch.get("chapter_no")
        blocks = ch.get("blocks", [])
        lines.append(f"### 第 {ch_no} 章分块抽样（共 {len(blocks)} 块）")
        for b in blocks[:4]:
            btype = b.get("block_type")
            quotes = b.get("short_quotes") or []
            rlinks = b.get("recall_links") or []
            max_q = max((len(q) for q in quotes), default=0)
            lines.append(
                f"- `{b.get('block_id')}` [`{btype}`] `cited={b.get('cited_para_ids')}` "
                f"`quotes_max_len={max_q}` `degraded={b.get('degraded_to_quote')}` `rewrite_round={b.get('rewrite_round')}`"
            )
            lines.append(f"  - 正文摘要：{str(b.get('content', ''))[:160]}")
            for q in quotes[:2]:
                lines.append(f"  - 短引文（{len(q)} 字）：{q}")
            for rl in rlinks[:2]:
                lines.append(
                    f"  - `recall_link` -> Ch{rl.get('target_chapter_no')} `{rl.get('target_para_id')}` "
                    f"[{rl.get('anchor_text')}]: {rl.get('reason', '')}"
                )

    lines.extend(["", "## 6. 定点重写 Before/After Diff 对比与超限短引文降级示例"])
    if real_diffs:
        lines.append("### 6.1 真实编译闭环触发的定点重写 Diff")
        for d in real_diffs:
            lines.extend(
                [
                    f"- 块 `{d.get('block_id')}` (round={d.get('round_no')}, degraded={d.get('degraded_to_quote')}, changed={d.get('changed')})",
                    "```diff",
                    d.get("unified_diff") or "(no diff)",
                    "```",
                ]
            )
    else:
        lines.append("- 本次章节编译未触发额外重写 Diff（或可通过 `--inject-fault-once` 强制注入测试）。")

    if showcase_diffs:
        lines.append("")
        lines.append("### 6.2 标准定向扰动重写与超限降级演示（含 `untouched_preserved` 验证）")
        for sd in showcase_diffs:
            be = sd["before_eval"]
            ae = sd["after_eval"]
            lines.extend(
                [
                    f"- **`{sd['case_id']}`** (`{sd['perturbation_type']}`, `para_id={sd['para_id']}`, "
                    f"`degraded_to_quote={sd['degraded_to_quote']}`, `untouched_preserved={sd['untouched_preserved']}`)",
                    f"  - 重写前：`faithfulness={be['faithfulness_score']:.4f}`, `errors={be['error_count']}` -> "
                    f"重写后：`faithfulness={ae['faithfulness_score']:.4f}`, `errors={ae['error_count']}`",
                    "```diff",
                    sd.get("unified_diff") or "(no diff)",
                    "```",
                ]
            )

    lines.extend(["", "## 7. 合成扰动负样本评测报告"])
    if perturb:
        lines.extend(
            [
                f"- **评测模式**：`{perturb['mode']}` | **样本总数**：`{perturb['total']}`（含错正例 {perturb['positives']} / 忠实负例 {perturb['negatives']}）",
                "",
                "| TP | FP | TN | FN | Accuracy | Precision | Recall | F1 | FPR |",
                "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
                (
                    f"| {perturb['tp']} | {perturb['fp']} | {perturb['tn']} | {perturb['fn']} | "
                    f"{perturb['accuracy']:.4f} | {perturb['precision']:.4f} | {perturb['recall']:.4f} | "
                    f"{perturb['f1']:.4f} | {perturb['false_positive_rate']:.4f} |"
                ),
                "",
                "| 扰动类型 | 样本数 | 检出数 | 正确数 | 检出率 / CLEAN通过率 |",
                "| :--- | ---: | ---: | ---: | ---: |",
            ]
        )
        for ptype, stat in (perturb.get("by_type") or {}).items():
            lines.append(
                f"| `{ptype}` | {stat['total']} | {stat['detected']} | {stat['correct']} | {stat['rate']:.4f} |"
            )
    else:
        lines.append("- 未启用 `--run-perturb`，本次跳过合成扰动评测集。")

    lines.extend(
        [
            "",
            "## 8. Token 消耗、缓存命中、首 Token 延迟、思考字数、降级率与估算费用统计",
            (
                f"- **累计调用次数**：`{usage_sum.get('total_calls', 0)}` | "
                f"**降级次数 / 降级率**：`{usage_sum.get('fallback_count', 0)}` (`{usage_sum.get('fallback_rate', 0.0):.2%}`)"
            ),
            (
                f"- **Tokens（输入 / 缓存命中 / 输出）**：`{usage_sum.get('prompt_tokens', 0)}` / "
                f"`{usage_sum.get('cache_hit_tokens', 0)}` (`{usage_sum.get('cache_hit_ratio', 0.0):.2%}`) / "
                f"`{usage_sum.get('completion_tokens', 0)}`"
            ),
            (
                f"- **均值首 Token 延迟 (`avg_ttft_ms`)**：`{usage_sum.get('avg_ttft_ms', 0.0)} ms` | "
                f"**累计思考字数**：`{usage_sum.get('reasoning_chars', 0)}` | "
                f"**累计调用耗时**：`{usage_sum.get('total_elapsed_ms', 0.0)} ms`"
            ),
            f"- **参考估算总费用**：`¥{usage_sum.get('total_cost_cny', 0.0):.6f}`",
            "",
            "| 环节 (`stage`) | 调用次数 | 降级次数 | 输入 Tokens | 缓存命中 | 输出 Tokens | 思考字数 | 均值 TTFT (ms) | 累计耗时 (ms) | 估算费用 (CNY) |",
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

    return "\n".join(lines)


def _normalize_settings_db_url(raw_url: str) -> str:
    """将 .env 中的相对 sqlite:///./... 路径统一锚定至 BASE_DIR，避免受调用工作目录影响。"""
    if raw_url.startswith("sqlite:///") and not raw_url.endswith(":memory:"):
        db_part = raw_url.removeprefix("sqlite:///")
        p = Path(db_part)
        if not p.is_absolute():
            resolved = (BASE_DIR / p).resolve()
            return f"sqlite:///{resolved.as_posix()}"
    return raw_url


def run_stage2_pipeline(
    file_path: Path,
    book_id: Optional[str] = None,
    copyright_policy: CopyrightPolicy = CopyrightPolicy.PUBLIC_DOMAIN,
    chapters_arg: str = "1,2,3",
    mode: str = "offline",
    task_id: Optional[str] = None,
    max_rewrite_rounds: Optional[int] = None,
    eval_reasoning_effort: Optional[str] = None,
    verify_resume: bool = False,
    inject_fault_once: bool = False,
    run_perturb: bool = False,
    perturb_live_limit: int = 8,
    allow_fallback: bool = True,
    force_recompute: bool = False,
    db_url: Optional[str] = None,
    report_out: Optional[Path] = None,
) -> dict[str, Any]:
    """执行阶段二完整流水线并返回结构化实测汇总（同时按需落盘 .md/.json 报告）。"""
    settings: ProbeSettings = get_settings()
    updates: dict[str, Any] = {}
    if eval_reasoning_effort is not None and eval_reasoning_effort.strip():
        updates["llm_eval_reasoning_effort"] = eval_reasoning_effort.strip()
    if max_rewrite_rounds is not None:
        updates["max_rewrite_rounds"] = max_rewrite_rounds
    if updates:
        settings = settings.model_copy(update=updates)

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

        resolved_task_id = (task_id or f"stage2_{effective_mode}_{parsed.book_id}")[:64]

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
            inject_fault_once=inject_fault_once,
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
                inject_fault_once=False,
            )
            pass2_elapsed_ms = round((time.perf_counter() - t_pass2) * 1000, 2)
            rows_after_pass2 = count_table_rows(engine, resolved_task_id)
            pass2_usages = pass2_res.get("token_usages", [])
            pass2_chapters = pass2_res.get("chapters", [])
            resume_verification = {
                "pass1_elapsed_ms": pass1_elapsed_ms,
                "pass2_elapsed_ms": pass2_elapsed_ms,
                "rows_after_pass1": rows_after_pass1,
                "rows_after_pass2": rows_after_pass2,
                "row_counts_identical": rows_after_pass1 == rows_after_pass2,
                "pass2_llm_call_count": len(pass2_usages),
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

        perturb_report_dict: Optional[dict[str, Any]] = None
        diff_showcase: list[dict[str, Any]] = []
        extra_usages: list[Any] = []
        if run_perturb:
            p_limit = perturb_live_limit if effective_mode == "live" else None
            eval_effort = settings.resolve_reasoning_effort("eval")
            perturb_report = run_perturbation_benchmark(
                mode=effective_mode,  # type: ignore[arg-type]
                llm_client=llm_client,
                model=settings.llm_eval_model,
                reasoning_effort=eval_effort,
                chapters=selected_chapters,
                live_limit=p_limit,
                allow_fallback=allow_fallback,
            )
            perturb_report_dict = _to_jsonable(perturb_report)
            extra_usages.extend(perturb_report.token_usages)

            diff_showcase = run_rewrite_diff_showcase(
                mode=effective_mode,  # type: ignore[arg-type]
                llm_client=llm_client,
                model=settings.llm_eval_model,
                reasoning_effort=eval_effort,
                chapters=selected_chapters,
                max_cases=4,
                allow_fallback=allow_fallback,
            )
            for sd in diff_showcase:
                extra_usages.extend(sd.get("token_usages", []))

        all_usages = list(pass1_res.get("token_usages", [])) + extra_usages
        if pass2_res is not None:
            all_usages.extend(pass2_res.get("token_usages", []))

        chapter_metrics = [_extract_chapter_metrics(ch) for ch in pass1_res.get("chapters", [])]
        db_task_summary = get_task_summary(engine, resolved_task_id)
    finally:
        engine.dispose()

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
        "environment": {
            "llm_strong_model": settings.llm_strong_model,
            "llm_gen_model": settings.llm_gen_model,
            "llm_eval_model": settings.llm_eval_model,
            "fallback_models": settings.parsed_fallback_models() if allow_fallback else [],
            "allow_fallback": allow_fallback,
            "llm_max_stream_sec": settings.llm_max_stream_sec,
            "eval_faithfulness_threshold": settings.eval_faithfulness_threshold,
            "eval_completeness_threshold": settings.eval_completeness_threshold,
            "max_rewrite_rounds": settings.max_rewrite_rounds,
            "reasoning_effort_stages": {
                "keyfacts": settings.resolve_reasoning_effort("keyfacts"),
                "gcemb": settings.resolve_reasoning_effort("gcemb"),
                "gen": settings.resolve_reasoning_effort("gen"),
                "eval": settings.resolve_reasoning_effort("eval"),
                "rewrite": settings.resolve_reasoning_effort("rewrite"),
            },
        },
        "gcemb_path": str(pass1_res.get("gcemb_path", "")),
        "gcemb": _to_jsonable(pass1_res.get("gcemb", [])),
        "chapter_metrics": chapter_metrics,
        "pass1_chapters_detail": _to_jsonable(pass1_res.get("chapters", [])),
        "real_compile_diffs": _to_jsonable(pass1_res.get("all_diffs", [])),
        "rewrite_diff_showcase": _to_jsonable(diff_showcase),
        "rows_after_pass1": rows_after_pass1,
        "resume_verification": resume_verification,
        "db_task_summary": _to_jsonable(db_task_summary),
        "perturbation_benchmark": perturb_report_dict,
        "token_usage_summary": _summarize_usages(all_usages),
        "total_elapsed_ms": pass1_elapsed_ms,
    }

    target_report = report_out or (BASE_DIR / "data" / "stage2_probe_report.md")
    target_report.parent.mkdir(parents=True, exist_ok=True)
    json_out = target_report.with_suffix(".json")
    json_out.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    md_text = _render_stage2_markdown(summary)
    target_report.write_text(md_text, encoding="utf-8")

    summary["report_md"] = str(target_report)
    summary["report_json"] = str(json_out)
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description="运行阶段二（Day 4–Day 7）双源编译与质量评估探针")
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
    ap.add_argument("--task-id", default=None, help="自定义 task_id（<=64 字符）")
    ap.add_argument("--max-rewrite-rounds", type=int, default=None, help="覆盖最大重写轮次")
    ap.add_argument("--eval-reasoning-effort", default=None, help="覆盖 Track 1 评估阶段 reasoning_effort")
    ap.add_argument("--verify-resume", action="store_true", help="二刷验证多级哈希缓存与 SQLite 行数幂等")
    ap.add_argument("--inject-fault-once", action="store_true", help="首块注入可检出故障以实测闭环重写 Diff")
    ap.add_argument("--run-perturb", action="store_true", help="运行合成扰动评测集与重写/降级 Diff 演示")
    ap.add_argument("--perturb-live-limit", type=int, default=8, help="live 模式下合成扰动分层抽样数")
    ap.add_argument("--no-fallback", action="store_true", help="禁用备选模型自动降级")
    ap.add_argument("--force-recompute", action="store_true", help="忽略已有缓存强制重算")
    ap.add_argument("--db-url", default=None, help="覆盖数据库连接串")
    ap.add_argument(
        "--report-out",
        type=Path,
        default=BASE_DIR / "data" / "stage2_probe_report.md",
        help="Markdown 报告输出路径（同步生成同名 .json）",
    )
    args = ap.parse_args()

    res = run_stage2_pipeline(
        file_path=args.file,
        book_id=args.book_id,
        copyright_policy=CopyrightPolicy(args.copyright_policy),
        chapters_arg=args.chapters,
        mode=args.mode,
        task_id=args.task_id,
        max_rewrite_rounds=args.max_rewrite_rounds,
        eval_reasoning_effort=args.eval_reasoning_effort,
        verify_resume=args.verify_resume,
        inject_fault_once=args.inject_fault_once,
        run_perturb=args.run_perturb,
        perturb_live_limit=args.perturb_live_limit,
        allow_fallback=not args.no_fallback,
        force_recompute=args.force_recompute,
        db_url=args.db_url,
        report_out=args.report_out,
    )

    brief_out = {
        "task_id": res["task_id"],
        "book_id": res["book_id"],
        "effective_mode": res["effective_mode"],
        "gcemb_count": len(res["gcemb"]),
        "chapter_metrics": res["chapter_metrics"],
        "resume_verification": (
            {
                "row_counts_identical": res["resume_verification"]["row_counts_identical"],
                "pass2_llm_call_count": res["resume_verification"]["pass2_llm_call_count"],
                "pass2_all_cache_hit": res["resume_verification"]["pass2_all_cache_hit"],
            }
            if res["resume_verification"]
            else None
        ),
        "perturbation_summary": (
            {
                "total": res["perturbation_benchmark"]["total"],
                "precision": res["perturbation_benchmark"]["precision"],
                "recall": res["perturbation_benchmark"]["recall"],
                "f1": res["perturbation_benchmark"]["f1"],
                "false_positive_rate": res["perturbation_benchmark"]["false_positive_rate"],
            }
            if res["perturbation_benchmark"]
            else None
        ),
        "token_usage_summary": {
            k: v
            for k, v in res["token_usage_summary"].items()
            if k not in ("records", "by_stage")
        },
        "report_md": res["report_md"],
        "report_json": res["report_json"],
    }
    print(json.dumps(brief_out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

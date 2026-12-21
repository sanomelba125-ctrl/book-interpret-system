# -*- coding: utf-8 -*-
"""四级 SHA-256 哈希依赖缓存计算与断点增量判定。"""
import hashlib
import json
from typing import Any, Literal, Optional
from pydantic import BaseModel

ResumeStage = Literal["SKIP_ALL", "RUN_AGG", "RUN_EVAL", "RUN_GEN", "RUN_PARSE"]


def sha256_canonical(payload: Any) -> str:
    """对任意 JSON 可序列化对象做规范化 SHA-256 摘要。"""
    encoded = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compute_key_parse(chapter_raw_text: str, parser_version: str) -> str:
    return sha256_canonical(
        {"stage": "parse", "raw_text": chapter_raw_text, "parser_version": parser_version}
    )


def compute_key_gen(
    key_parse: str,
    gcemb_snapshot: list[Any],
    gen_prompt_version: str,
    gen_model: str,
    mode: str = "live",
    copyright_policy: str = "RESTRICTED_SANDBOX",
) -> str:
    normalized_gcemb = [
        item.model_dump() if hasattr(item, "model_dump") else item for item in gcemb_snapshot
    ]
    policy_str = (
        copyright_policy.value
        if hasattr(copyright_policy, "value")
        else str(copyright_policy)
    )
    return sha256_canonical(
        {
            "stage": "gen",
            "key_parse": key_parse,
            "gcemb": normalized_gcemb,
            "gen_prompt_version": gen_prompt_version,
            "gen_model": gen_model,
            "mode": str(mode),
            "copyright_policy": policy_str,
        }
    )


def compute_key_eval(
    key_gen: str,
    eval_prompt_version: str,
    eval_model: str,
    mode: str = "live",
    faithfulness_threshold: float = 0.85,
    completeness_threshold: float = 0.80,
    max_rewrite_rounds: int = 2,
) -> str:
    return sha256_canonical(
        {
            "stage": "eval",
            "key_gen": key_gen,
            "eval_prompt_version": eval_prompt_version,
            "eval_model": eval_model,
            "mode": str(mode),
            "faithfulness_threshold": round(float(faithfulness_threshold), 6),
            "completeness_threshold": round(float(completeness_threshold), 6),
            "max_rewrite_rounds": int(max_rewrite_rounds),
        }
    )


def compute_key_agg(
    key_eval: str,
    agg_prompt_version: str,
    search_sources: list[str] | tuple[str, ...],
    critic_mode: str = "live",
    strong_model: str = "",
    max_claims: int = 4,
) -> str:
    return sha256_canonical(
        {
            "stage": "agg",
            "key_eval": key_eval,
            "agg_prompt_version": agg_prompt_version,
            "search_sources": sorted(search_sources),
            "critic_mode": str(critic_mode),
            "strong_model": str(strong_model),
            "max_claims": int(max_claims),
        }
    )


class ChapterHashBundle(BaseModel):
    """单章四级级联哈希集合。"""

    key_parse: str
    key_gen: str
    key_eval: str
    key_agg: str


def build_chapter_hash_bundle(
    chapter_raw_text: str,
    parser_version: str,
    gcemb_snapshot: list[Any],
    gen_prompt_version: str,
    gen_model: str,
    eval_prompt_version: str,
    eval_model: str,
    agg_prompt_version: str,
    search_sources: list[str] | tuple[str, ...] = ("wikipedia", "openalex"),
    mode: str = "live",
    copyright_policy: str = "RESTRICTED_SANDBOX",
    faithfulness_threshold: float = 0.85,
    completeness_threshold: float = 0.80,
    max_rewrite_rounds: int = 2,
    critic_mode: Optional[str] = None,
    strong_model: str = "",
    max_claims: int = 4,
) -> ChapterHashBundle:
    eff_critic_mode = mode if critic_mode is None else critic_mode
    k_parse = compute_key_parse(chapter_raw_text, parser_version)
    k_gen = compute_key_gen(
        k_parse,
        gcemb_snapshot,
        gen_prompt_version,
        gen_model,
        mode=mode,
        copyright_policy=copyright_policy,
    )
    k_eval = compute_key_eval(
        k_gen,
        eval_prompt_version,
        eval_model,
        mode=mode,
        faithfulness_threshold=faithfulness_threshold,
        completeness_threshold=completeness_threshold,
        max_rewrite_rounds=max_rewrite_rounds,
    )
    k_agg = compute_key_agg(
        k_eval,
        agg_prompt_version,
        search_sources,
        critic_mode=eff_critic_mode,
        strong_model=strong_model,
        max_claims=max_claims,
    )
    return ChapterHashBundle(
        key_parse=k_parse,
        key_gen=k_gen,
        key_eval=k_eval,
        key_agg=k_agg,
    )


def decide_resume_stage(
    stored: Optional[dict[str, Any]],
    target: ChapterHashBundle,
) -> ResumeStage:
    """
    对比数据库已固化的阶段哈希与当前目标哈希，返回需要重新执行的最早阶段。
    约定：只有某阶段实际执行成功落库后，才将对应 key_* 写入 chapter_compile_tasks。
    """
    if not stored:
        return "RUN_PARSE"
    if stored.get("key_parse") != target.key_parse:
        return "RUN_PARSE"
    if stored.get("key_gen") != target.key_gen:
        return "RUN_GEN"
    if stored.get("key_eval") != target.key_eval:
        return "RUN_EVAL"
    if stored.get("key_agg") != target.key_agg:
        return "RUN_AGG"
    return "SKIP_ALL"

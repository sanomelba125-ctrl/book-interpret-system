# -*- coding: utf-8 -*-
"""商汤 SenseNova TokenPlan 连通性、思考深度与高容错调试脚本（绝不输出 API Key）。"""
import argparse
import json
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import BASE_DIR, get_settings
from core.llm_client import LLMClient
from pipeline.keyfacts import _KeyfactsResponse, _ground_llm_items
from pipeline.parser import parse_book


def probe_models_endpoint(base_url: str, api_key: str) -> list[str]:
    url = f"{base_url.rstrip('/')}/models"
    with httpx.Client(timeout=15.0, follow_redirects=True) as client:
        resp = client.get(url, headers={"Authorization": f"Bearer {api_key}"})
        resp.raise_for_status()
        data = resp.json()
    return [m.get("id", "") for m in data.get("data", []) if isinstance(m, dict)]


def main() -> None:
    settings = get_settings()
    ap = argparse.ArgumentParser(description="商汤 SenseNova 实测调试探针")
    ap.add_argument("--model", default=settings.llm_strong_model)
    ap.add_argument("--effort", default=settings.llm_reasoning_effort)
    ap.add_argument("--retries", type=int, default=4)
    ap.add_argument("--allow-fallback", action="store_true")
    args = ap.parse_args()

    if not settings.llm_api_key or "replace" in settings.llm_api_key.lower():
        raise SystemExit("未在 .env 配置有效的 LLM_API_KEY")

    models = probe_models_endpoint(settings.llm_base_url, settings.llm_api_key)
    print("AVAILABLE_MODELS:", json.dumps(models, ensure_ascii=False))

    book = parse_book(BASE_DIR / "corpus" / "wealth_of_nations.epub", book_id="wealth_of_nations")
    ch1 = book.chapters[0]
    sample_paras = ch1.paragraphs[:2]

    client = LLMClient(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        default_model=args.model,
        reasoning_effort=args.effort,
        max_tokens=settings.llm_max_tokens,
        use_stream=True,
        connect_timeout_sec=settings.llm_connect_timeout_sec,
        read_timeout_sec=settings.llm_read_timeout_sec,
        max_retries=args.retries,
        min_interval_sec=settings.llm_min_interval_sec,
        fallback_models=settings.parsed_fallback_models() if args.allow_fallback else [],
    )

    system_prompt = (
        "你是严谨的图书事实抽取助手。请根据提供的带坐标原文段落，提取 2 条核心事实（Keyfacts）。"
        "必须严格输出 JSON：{\"items\": [{\"statement\": \"...\", \"para_ids\": [\"...\"], \"quote_snippet\": \"...\"}]}。"
        "要求：para_ids 必须原样引用输入中的段落 ID，quote_snippet 必须摘自对应原文且不超过 100 字。"
    )
    context = "\n".join(f"[{p.para_id}] {p.text}" for p in sample_paras)
    user_prompt = f"章节：{ch1.chapter_title}\n原文段落：\n{context}"

    parsed, usage = client.chat_json(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        response_model=_KeyfactsResponse,
        model=args.model,
        stage="sensenova_probe",
        allow_fallback=args.allow_fallback,
    )
    grounded = _ground_llm_items(parsed.items, sample_paras, ch1.chapter_no, 1, 1)

    report = {
        "requested_model": args.model,
        "actual_model": usage.model,
        "fallback_used": usage.fallback_used,
        "reasoning_effort": args.effort,
        "attempts": usage.attempts,
        "elapsed_ms": usage.elapsed_ms,
        "ttft_ms": usage.ttft_ms,
        "reasoning_chars": usage.reasoning_chars,
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
        "cache_hit_tokens": usage.cache_hit_tokens,
        "grounded_keyfacts": [g.model_dump() for g in grounded],
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

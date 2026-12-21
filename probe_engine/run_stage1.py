# -*- coding: utf-8 -*-
"""阶段一（Day 1–Day 3）端到端探针入口：解析 → 幂等落库 → Keyfacts → ChromaDB 检索 → 实测报告。"""
import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.config import BASE_DIR, get_settings
from core.db import build_engine, init_db
from core.llm_client import LLMClient
from core.schemas import CopyrightPolicy
from eval.benchmark_embedding import query_gpu_stats, run_embedding_benchmark
from pipeline.keyfacts import extract_chapter_keyfacts
from pipeline.parser import ingest_book_to_db, parse_book
from pipeline.retriever import BookVectorStore, build_embedder


def _parse_chapter_filter(raw: str) -> set[int] | None:
    if not raw.strip():
        return None
    return {int(x.strip()) for x in raw.split(",") if x.strip()}


def run_stage1_pipeline(
    file_path: Path,
    book_id: str | None = None,
    copyright_policy: CopyrightPolicy = CopyrightPolicy.PUBLIC_DOMAIN,
    chapters_arg: str = "1,2",
    mode: str = "offline",
    embedding_provider: str = "local_hash",
    report_out: Path | None = None,
    db_url: str | None = None,
    chroma_dir: Path | None = None,
    allow_fallback: bool = True,
) -> dict[str, Any]:
    settings = get_settings()
    engine = build_engine(db_url or settings.database_url)
    init_db(engine)

    chapters_filter = _parse_chapter_filter(chapters_arg)

    t_parse_0 = time.perf_counter()
    parsed = parse_book(file_path, book_id=book_id)
    parse_ms = round((time.perf_counter() - t_parse_0) * 1000, 2)

    task_id = f"stage1_{parsed.book_id}"
    # 首刷入库
    t_ing1_0 = time.perf_counter()
    ingest_first = ingest_book_to_db(
        engine=engine,
        parsed_book=parsed,
        task_id=task_id,
        parser_version=settings.parser_version,
        copyright_policy=copyright_policy,
        chapters_filter=chapters_filter,
    )
    ingest1_ms = round((time.perf_counter() - t_ing1_0) * 1000, 2)

    # 二刷验证 Key_parse 幂等缓存跳过
    t_ing2_0 = time.perf_counter()
    ingest_second = ingest_book_to_db(
        engine=engine,
        parsed_book=parsed,
        task_id=task_id,
        parser_version=settings.parser_version,
        copyright_policy=copyright_policy,
        chapters_filter=chapters_filter,
    )
    ingest2_ms = round((time.perf_counter() - t_ing2_0) * 1000, 2)

    selected_chapters = [
        ch
        for ch in parsed.chapters
        if chapters_filter is None or ch.chapter_no in chapters_filter
    ]

    llm_client = LLMClient(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        default_model=settings.llm_strong_model,
        reasoning_effort=settings.llm_reasoning_effort,
        max_tokens=settings.llm_max_tokens,
        use_stream=settings.llm_use_stream,
        connect_timeout_sec=settings.llm_connect_timeout_sec,
        read_timeout_sec=settings.llm_read_timeout_sec,
        max_retries=settings.llm_max_retries,
        min_interval_sec=settings.llm_min_interval_sec,
        fallback_models=settings.parsed_fallback_models() if allow_fallback else [],
    )

    t_kf_0 = time.perf_counter()
    chapter_keyfacts: list[dict[str, Any]] = []
    all_usages: list[dict[str, Any]] = []
    for ch in selected_chapters:
        facts, usages = extract_chapter_keyfacts(
            ch,
            llm_client=llm_client,
            model=settings.llm_strong_model,
            mode=mode,  # type: ignore[arg-type]
            allow_fallback=allow_fallback,
        )
        chapter_keyfacts.append(
            {
                "chapter_no": ch.chapter_no,
                "chapter_title": ch.chapter_title,
                "para_count": len(ch.paragraphs),
                "keyfact_count": len(facts),
                "sample_keyfacts": [f.model_dump() for f in facts[:3]],
            }
        )
        all_usages.extend([u.model_dump() for u in usages])
    keyfacts_ms = round((time.perf_counter() - t_kf_0) * 1000, 2)

    # 向量建库与检索召回测试
    target_paras = [p for ch in selected_chapters for p in ch.paragraphs]
    embedder = build_embedder(provider=embedding_provider, settings=settings)
    store = BookVectorStore(
        persist_dir=chroma_dir or (BASE_DIR / "data" / "chroma_db"),
        collection_name=f"stage1_{parsed.book_id}_{embedding_provider}",
        embedder=embedder,
    )
    t_vec_0 = time.perf_counter()
    indexed_count = store.index_paragraphs(target_paras)
    vector_index_ms = round((time.perf_counter() - t_vec_0) * 1000, 2)

    # 取首个 Keyfact 的陈述作为检索测试 query
    sample_queries: list[tuple[str, str]] = []
    for item in chapter_keyfacts:
        if item["sample_keyfacts"]:
            kf = item["sample_keyfacts"][0]
            q = kf["statement"]
            kw = kf["quote_snippet"][:8].strip()
            sample_queries.append((q, kw))

    retrieval_samples: list[dict[str, Any]] = []
    t_q_0 = time.perf_counter()
    for q_text, _kw in sample_queries:
        hits = store.search(q_text, top_k=3, book_id=parsed.book_id)
        retrieval_samples.append(
            {
                "query": q_text,
                "hits": [
                    {
                        "para_id": h["para_id"],
                        "chapter_no": h["chapter_no"],
                        "score": h["score"],
                        "snippet": h["text"][:100],
                    }
                    for h in hits
                ],
            }
        )
    query_avg_ms = round(
        ((time.perf_counter() - t_q_0) * 1000) / max(len(sample_queries), 1), 2
    )

    gpu_info = query_gpu_stats()
    bench_summary = run_embedding_benchmark(
        paragraphs=target_paras[:60],
        queries=sample_queries or [(target_paras[0].text[:40], target_paras[0].text[:8])]
        if target_paras
        else [],
        provider=embedding_provider,
    )

    summary: dict[str, Any] = {
        "book_id": parsed.book_id,
        "title": parsed.title,
        "author": parsed.author,
        "source_path": parsed.source_path,
        "total_chapters_in_book": len(parsed.chapters),
        "selected_chapters_count": len(selected_chapters),
        "selected_paragraphs_count": len(target_paras),
        "mode": mode,
        "embedding_provider": embedding_provider,
        "timings_ms": {
            "parse_book": parse_ms,
            "db_ingest_first": ingest1_ms,
            "db_ingest_second_cache_hit": ingest2_ms,
            "keyfacts_extract": keyfacts_ms,
            "chroma_index": vector_index_ms,
            "chroma_avg_query": query_avg_ms,
        },
        "ingest_first": ingest_first,
        "ingest_second_cache_verify": ingest_second,
        "chapter_keyfacts": chapter_keyfacts,
        "token_usages": all_usages,
        "indexed_paragraphs": indexed_count,
        "retrieval_samples": retrieval_samples,
        "embedding_benchmark": bench_summary,
        "gpu_info": gpu_info,
    }

    if report_out is not None:
        report_out.parent.mkdir(parents=True, exist_ok=True)
        json_out = report_out.with_suffix(".json")
        json_out.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        md_lines = _render_markdown_report(summary)
        report_out.write_text("\n".join(md_lines), encoding="utf-8")

    return summary


def _render_markdown_report(s: dict[str, Any]) -> list[str]:
    gpu = s.get("gpu_info", {})
    t = s["timings_ms"]
    lines = [
        f"# 阶段一探针实测报告：{s['title']} (`{s['book_id']}`)",
        "",
        "## 1. 运行环境与语料概况",
        f"- **源文件**：`{s['source_path']}`",
        f"- **全书识别章节数**：{s['total_chapters_in_book']} 章（本次试跑 {s['selected_chapters_count']} 章，共 {s['selected_paragraphs_count']} 段）",
        f"- **运行模式**：`{s['mode']}` | **向量后端**：`{s['embedding_provider']}`",
        (
            f"- **本机 GPU 实测**：{gpu.get('gpu_name')}（总显存 {gpu.get('vram_total_mb')} MiB / 已用 {gpu.get('vram_used_mb')} MiB / 空闲 {gpu.get('vram_free_mb')} MiB）"
            if gpu.get("available")
            else "- **本机 GPU 实测**：未检测到 CUDA GPU"
        ),
        "",
        "## 2. 分阶段实测耗时与四级缓存命中验证",
        "| 环节 | 实测耗时 (ms) | 说明 |",
        "| :--- | ---: | :--- |",
        f"| 四级结构解析 (`parse_book`) | {t['parse_book']} | EPUB/TXT 切分为书—章—节—段坐标 |",
        f"| 首次落库 (`db_ingest_first`) | {t['db_ingest_first']} | 写入 `books` / `book_paragraphs` / `Key_parse` |",
        f"| 二刷复跑 (`db_ingest_second`) | {t['db_ingest_second_cache_hit']} | 验证 `Key_parse` 命中后幂等跳过 |",
        f"| 小节 Keyfacts 提取 | {t['keyfacts_extract']} | 每小节切片并绑定真实 `para_id` 与 `<=100` 字短引文 |",
        f"| ChromaDB 建库 (`chroma_index`) | {t['chroma_index']} | 写入 {s['indexed_paragraphs']} 个段落向量 |",
        f"| 单次检索均值 (`chroma_avg_query`) | {t['chroma_avg_query']} | Top-3 向量检索平均延迟 |",
        "",
        "### 二刷 `Key_parse` 幂等跳过验证",
    ]
    for item in s["ingest_second_cache_verify"]:
        lines.append(
            f"- 第 {item['chapter_no']} 章（{item['chapter_title']}）：`para_count={item['para_count']}`，`cache_hit={item['cache_hit']}`，`key_parse={item['key_parse'][:16]}...`"
        )

    lines.extend(["", "## 3. 抽取样章 Keyfacts 与 ChromaDB 检索命中验证"])
    for ck in s["chapter_keyfacts"]:
        lines.append(
            f"### 第 {ck['chapter_no']} 章：{ck['chapter_title']}（{ck['para_count']} 段，抽取 {ck['keyfact_count']} 条）"
        )
        for kf in ck["sample_keyfacts"]:
            lines.append(
                f"- `{kf['fact_id']}` | 绑定 `{kf['para_ids']}`：{kf['statement']}"
            )
            lines.append(f"  > 短引文（{len(kf['quote_snippet'])} 字）：{kf['quote_snippet']}")

    lines.extend(["", "### 向量检索 Top-3 命中样例"])
    for rs in s["retrieval_samples"]:
        lines.append(f"- **Query**：{rs['query']}")
        for h in rs["hits"]:
            lines.append(
                f"  - 命中 `{h['para_id']}`（第 {h['chapter_no']} 章，score={h['score']}）：{h['snippet']}..."
            )

    if s.get("token_usages"):
        lines.extend(
            [
                "",
                "### 大模型实测调用明细",
                "| 环节 | 实际命中模型 | 是否降级 | 重试累计次数 | 耗时 (ms) | 首Token延迟 (ms) | 思考字数 | 输入/缓存/输出 Tokens |",
                "| :--- | :--- | :---: | ---: | ---: | ---: | ---: | :--- |",
            ]
        )
        for u in s["token_usages"]:
            lines.append(
                f"| {u['stage']} | `{u['model']}` | {u.get('fallback_used', False)} | {u.get('attempts', 1)} | "
                f"{u.get('elapsed_ms', 0)} | {u.get('ttft_ms', 0)} | {u.get('reasoning_chars', 0)} | "
                f"{u['prompt_tokens']} / {u['cache_hit_tokens']} / {u['completion_tokens']} |"
            )

    bench = s.get("embedding_benchmark", {})
    lines.extend(
        [
            "",
            "## 4. 向量基准与后续 live 模式指令",
            f"- 基准测试（60 段样本）：建库 `{bench.get('index_elapsed_ms')} ms`，查询均值 `{bench.get('avg_query_ms')} ms`，Top-3 命中率 `{bench.get('top3_hit_rate')}`。",
            "- 若已在 `.env` 填入真实 API Key，可执行以下命令立即对比在线 LLM + 在线 `bge-m3` API 实测费用与延迟：",
            "```powershell",
            "python probe_engine\\run_stage1.py --file probe_engine\\corpus\\wealth_of_nations.epub --chapters 1,2 --mode live --embedding-provider api",
            "```",
        ]
    )
    return lines


def main() -> None:
    ap = argparse.ArgumentParser(description="运行阶段一（Day 1–Day 3）端到端探针")
    ap.add_argument("--file", required=True, help="EPUB 或 TXT 文件路径")
    ap.add_argument("--book-id", default=None, help="自定义 book_id")
    ap.add_argument(
        "--copyright",
        default="PUBLIC_DOMAIN",
        choices=["PUBLIC_DOMAIN", "RESTRICTED_SANDBOX"],
    )
    ap.add_argument("--chapters", default="1,2", help="试跑章节号，逗号分隔，空则全书")
    ap.add_argument("--mode", default="offline", choices=["offline", "live"])
    ap.add_argument(
        "--embedding-provider",
        default="local_hash",
        choices=["local_hash", "api", "local_rtx4050"],
    )
    ap.add_argument(
        "--report-out",
        default=str(BASE_DIR / "data" / "stage1_probe_report.md"),
    )
    ap.add_argument(
        "--no-fallback",
        action="store_true",
        help="禁用备选模型自动降级，严格仅测主模型",
    )
    args = ap.parse_args()

    res = run_stage1_pipeline(
        file_path=Path(args.file),
        book_id=args.book_id,
        copyright_policy=CopyrightPolicy(args.copyright),
        chapters_arg=args.chapters,
        mode=args.mode,
        embedding_provider=args.embedding_provider,
        report_out=Path(args.report_out),
        allow_fallback=not args.no_fallback,
    )
    print(
        json.dumps(
            {
                "book_id": res["book_id"],
                "title": res["title"],
                "total_chapters": res["total_chapters_in_book"],
                "selected_paragraphs": res["selected_paragraphs_count"],
                "timings_ms": res["timings_ms"],
                "report_md": str(args.report_out),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()

# -*- coding: utf-8 -*-
"""向量检索、BM25 基线与本机 GPU 显存基准测试工具。"""
import argparse
import gc
import json
import math
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import BASE_DIR, get_service_settings, get_settings
from core.schemas import ParagraphNode
from pipeline.parser import parse_book
from pipeline.retriever import BookVectorStore, LocalRTX4050Embedder, build_embedder

_ASCII_WORD_RE = re.compile(r"[a-z0-9]+")
_CJK_SEQ_RE = re.compile(r"[\u4e00-\u9fff]+")

PHASE4_BOOKS: tuple[tuple[str, int], ...] = (
    ("wealth_of_nations.epub", 4),
    ("autobiography_benjamin_franklin.epub", 3),
)

PHASE4_CATEGORIES: tuple[str, ...] = (
    "en_lexical",
    "en_semantic",
    "zh_cross_lingual",
)

# 20 条有真实章节依据的检索评测查询：12 条《国富论》(ch 1-4) + 8 条《富兰克林自传》(ch 1-3)
PHASE4_QUERY_SUITE: list[dict[str, Any]] = [
    # --- wealth_of_nations.epub (ch 1-4): 4 en_lexical + 4 en_semantic + 4 zh_cross_lingual ---
    {
        "book": "wealth_of_nations.epub",
        "query": "pin-maker eighteen distinct operations forty-eight thousand",
        "expected_keywords": ["pin-maker", "forty-eight thousand"],
        "category": "en_lexical",
    },
    {
        "book": "wealth_of_nations.epub",
        "query": "butcher brewer baker benevolence self-love",
        "expected_keywords": ["butcher", "brewer", "baker"],
        "category": "en_lexical",
    },
    {
        "book": "wealth_of_nations.epub",
        "query": "water-carriage Mediterranean Egypt Nile Ganges",
        "expected_keywords": ["water-carriage", "mediterranean"],
        "category": "en_lexical",
    },
    {
        "book": "wealth_of_nations.epub",
        "query": "greyhound bone spaniel barter treaty",
        "expected_keywords": ["greyhound", "barter"],
        "category": "en_lexical",
    },
    {
        "book": "wealth_of_nations.epub",
        "query": "specialization raises worker speed and eliminates switching delays",
        "expected_keywords": ["dexterity", "sauntering", "one simple operation"],
        "category": "en_semantic",
    },
    {
        "book": "wealth_of_nations.epub",
        "query": "ordinary garment requires cooperation of countless artisans and traders",
        "expected_keywords": ["woollen coat", "day-labourer"],
        "category": "en_semantic",
    },
    {
        "book": "wealth_of_nations.epub",
        "query": "remote inland regions cannot sustain specialized crafts without cheap freight",
        "expected_keywords": ["highlands", "nails", "water-carriage"],
        "category": "en_semantic",
    },
    {
        "book": "wealth_of_nations.epub",
        "query": "innate inclination for reciprocal trade rather than deliberate foresight",
        "expected_keywords": ["propensity", "trucking disposition", "human wisdom"],
        "category": "en_semantic",
    },
    {
        "book": "wealth_of_nations.epub",
        "query": "制针作坊分工使产量提高数千倍",
        "expected_keywords": ["pin-maker", "forty-eight thousand"],
        "category": "zh_cross_lingual",
    },
    {
        "book": "wealth_of_nations.epub",
        "query": "我们期待晚餐不是出于屠夫和面包师的仁慈",
        "expected_keywords": ["butcher", "brewer", "baker"],
        "category": "zh_cross_lingual",
    },
    {
        "book": "wealth_of_nations.epub",
        "query": "水路运输扩大市场规模促进地中海文明",
        "expected_keywords": ["water-carriage", "mediterranean"],
        "category": "zh_cross_lingual",
    },
    {
        "book": "wealth_of_nations.epub",
        "query": "一国劳动生产率取决于技能熟练程度和有效劳动比例",
        "expected_keywords": ["dexterity", "useful labour", "productive powers"],
        "category": "zh_cross_lingual",
    },
    # --- autobiography_benjamin_franklin.epub (ch 1-3): 3 en_lexical + 3 en_semantic + 2 zh_cross_lingual ---
    {
        "book": "autobiography_benjamin_franklin.epub",
        "query": "Duchess of Bourbon chess player court parties",
        "expected_keywords": ["duchess", "bourbon", "chess"],
        "category": "en_lexical",
    },
    {
        "book": "autobiography_benjamin_franklin.epub",
        "query": "tallow chandler grammar arithmetic Boston",
        "expected_keywords": ["tallow", "chandler", "arithmetic"],
        "category": "en_lexical",
    },
    {
        "book": "autobiography_benjamin_franklin.epub",
        "query": "Ecton Northamptonshire Banbury uncle ancestors",
        "expected_keywords": ["ecton", "northampton", "banbury"],
        "category": "en_lexical",
    },
    {
        "book": "autobiography_benjamin_franklin.epub",
        "query": "boys stole building rocks from a construction site to construct a fishing pier",
        "expected_keywords": ["wharf", "stones"],
        "category": "en_semantic",
    },
    {
        "book": "autobiography_benjamin_franklin.epub",
        "query": "early prose modeled after English essayists alongside Defoe and Bunyan",
        "expected_keywords": ["addison", "defoe", "bunyan"],
        "category": "en_semantic",
    },
    {
        "book": "autobiography_benjamin_franklin.epub",
        "query": "parents lived long healthy lives raising ten offspring without illness",
        "expected_keywords": ["constitution", "suckled", "ten children"],
        "category": "en_semantic",
    },
    {
        "book": "autobiography_benjamin_franklin.epub",
        "query": "富兰克林在波士顿早年的蜡烛制造学徒与算术学习",
        "expected_keywords": ["tallow", "chandler", "arithmetic"],
        "category": "zh_cross_lingual",
    },
    {
        "book": "autobiography_benjamin_franklin.epub",
        "query": "少年时期用工地石头在沼泽边堆砌钓鱼码头",
        "expected_keywords": ["wharf", "stones"],
        "category": "zh_cross_lingual",
    },
]


def _tokenize_mixed(text: str) -> list[str]:
    """切分英文小写词与中文 unigram/bigram。"""
    low = (text or "").lower()
    tokens: list[str] = _ASCII_WORD_RE.findall(low)
    for seq in _CJK_SEQ_RE.findall(low):
        for ch in seq:
            tokens.append(ch)
        for i in range(len(seq) - 1):
            tokens.append(seq[i : i + 2])
    return tokens


class BM25Retriever:
    """纯 Python Okapi BM25 词袋检索器（k1=1.5, b=0.75），返回结构对齐 BookVectorStore.search。"""

    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = float(k1)
        self.b = float(b)
        self._paragraphs: list[ParagraphNode] = []
        self._doc_tfs: list[Counter[str]] = []
        self._doc_lens: list[int] = []
        self._df: Counter[str] = Counter()
        self._avgdl: float = 0.0
        self._n_docs: int = 0

    def index_paragraphs(self, paragraphs: list[ParagraphNode]) -> int:
        self._paragraphs = list(paragraphs)
        self._doc_tfs = []
        self._doc_lens = []
        self._df = Counter()

        for p in self._paragraphs:
            toks = _tokenize_mixed(p.text)
            tf = Counter(toks)
            self._doc_tfs.append(tf)
            self._doc_lens.append(len(toks))
            for term in tf.keys():
                self._df[term] += 1

        self._n_docs = len(self._paragraphs)
        self._avgdl = (sum(self._doc_lens) / self._n_docs) if self._n_docs > 0 else 0.0
        return self._n_docs

    def _idf(self, term: str) -> float:
        df = self._df.get(term, 0)
        if df == 0 or self._n_docs == 0:
            return 0.0
        return math.log((self._n_docs - df + 0.5) / (df + 0.5) + 1.0)

    def search(self, query: str, top_k: int = 3) -> list[dict[str, Any]]:
        if self._n_docs == 0 or top_k <= 0:
            return []
        q_tokens = _tokenize_mixed(query)
        if not q_tokens:
            return []

        unique_q = set(q_tokens)
        denom_base = self.k1 * (1.0 - self.b)
        denom_len = self.k1 * self.b / max(self._avgdl, 1e-9)

        scored: list[tuple[float, int]] = []
        for idx, tf in enumerate(self._doc_tfs):
            dl = self._doc_lens[idx]
            norm = denom_base + denom_len * dl
            score = 0.0
            for term in unique_q:
                f = tf.get(term, 0)
                if f <= 0:
                    continue
                idf = self._idf(term)
                score += idf * (f * (self.k1 + 1.0)) / (f + norm)
            if score > 0.0:
                scored.append((score, idx))

        scored.sort(key=lambda item: (-item[0], item[1]))
        hits: list[dict[str, Any]] = []
        for score, idx in scored[:top_k]:
            p = self._paragraphs[idx]
            hits.append(
                {
                    "para_id": p.para_id,
                    "book_id": p.book_id,
                    "chapter_no": p.chapter_no,
                    "section_no": p.section_no,
                    "text": p.text,
                    "distance": round(max(0.0, 1.0 - min(score, 1.0)), 4),
                    "score": round(float(score), 4),
                }
            )
        return hits


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(float(ordered[idx]), 2)


def _resolve_hit_rank(item: dict[str, Any]) -> Optional[int]:
    if "hit_rank" in item:
        rank = item["hit_rank"]
        if isinstance(rank, int) and 1 <= rank <= 3:
            return rank
        return None
    if item.get("top1_matched"):
        return 1
    if item.get("top3_matched"):
        return 2
    return None


def compute_ir_metrics(
    results: list[dict[str, Any]], latencies_ms: list[float]
) -> dict[str, Any]:
    """计算 Top-1、Top-3、MRR@3 与查询延迟均值/P95。"""
    total = len(results)
    top1_hits = 0
    top3_hits = 0
    rr_sum = 0.0

    for item in results:
        rank = _resolve_hit_rank(item)
        if rank is not None and 1 <= rank <= 3:
            top3_hits += 1
            rr_sum += 1.0 / float(rank)
            if rank == 1:
                top1_hits += 1

    denom = max(total, 1)
    return {
        "top1_hit_rate": round(top1_hits / denom, 4),
        "top3_hit_rate": round(top3_hits / denom, 4),
        "mrr_at_3": round(rr_sum / denom, 4),
        "avg_query_ms": round(sum(latencies_ms) / max(len(latencies_ms), 1), 2)
        if latencies_ms
        else 0.0,
        "p95_query_ms": _percentile(latencies_ms, 95.0),
        "total_queries": total,
        "top3_hits": top3_hits,
        "top1_hits": top1_hits,
    }


def query_gpu_stats() -> dict[str, Any]:
    """调用 nvidia-smi 读取本机显卡实时显存状态。"""
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.used,memory.free",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=5,
        ).strip()
        if not out:
            return {"available": False}
        name, total, used, free = [x.strip() for x in out.splitlines()[0].split(",")]
        return {
            "available": True,
            "gpu_name": name,
            "vram_total_mb": int(total),
            "vram_used_mb": int(used),
            "vram_free_mb": int(free),
        }
    except Exception as exc:
        return {"available": False, "error": str(exc)}


def _match_keywords(text: str, keywords: list[str]) -> bool:
    low = (text or "").lower()
    return any(kw.lower() in low for kw in keywords if kw)


def _evaluate_hits(hits: list[dict[str, Any]], expected_keywords: list[str]) -> Optional[int]:
    for rank, hit in enumerate(hits[:3], start=1):
        if _match_keywords(hit.get("text", ""), expected_keywords):
            return rank
    return None


def _breakdown_by_category(
    samples: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    by_cat: dict[str, dict[str, Any]] = {}
    for cat in PHASE4_CATEGORIES:
        cat_samples = [s for s in samples if s.get("category") == cat]
        cat_lats = [float(s.get("latency_ms", 0.0)) for s in cat_samples]
        by_cat[cat] = compute_ir_metrics(cat_samples, cat_lats)
    return by_cat


def run_embedding_benchmark(
    paragraphs: list[ParagraphNode],
    queries: list[tuple[str, str]],
    provider: str = "local_hash",
    persist_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """
    评测向量建库耗时、平均检索延迟与 Top-3 关键词命中率。
    queries: [(query_text, expected_keyword), ...]
    """
    gpu_before = query_gpu_stats()
    settings = get_service_settings()
    embedder = build_embedder(provider=provider, settings=settings)

    tmp_ctx = None
    store = None
    if persist_dir is None:
        tmp_ctx = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        store_dir = Path(tmp_ctx.name)
    else:
        store_dir = persist_dir

    try:
        store = BookVectorStore(
            persist_dir=store_dir,
            collection_name=f"bench_{provider}",
            embedder=embedder,
        )
        t0 = time.perf_counter()
        indexed = store.index_paragraphs(paragraphs)
        index_ms = round((time.perf_counter() - t0) * 1000, 2)

        latencies: list[float] = []
        top3_hits = 0
        sample_results: list[dict[str, Any]] = []

        for q_text, expected_kw in queries:
            qt0 = time.perf_counter()
            hits = store.search(q_text, top_k=3)
            latencies.append((time.perf_counter() - qt0) * 1000)
            matched = any(expected_kw.lower() in h["text"].lower() for h in hits)
            if matched:
                top3_hits += 1
            sample_results.append(
                {
                    "query": q_text,
                    "expected_keyword": expected_kw,
                    "top3_matched": matched,
                    "top1_para_id": hits[0]["para_id"] if hits else None,
                    "top1_score": hits[0]["score"] if hits else None,
                }
            )

        gpu_after = query_gpu_stats()
        peak_cuda_mb = getattr(embedder, "last_peak_vram_mb", None)
        return {
            "provider": provider,
            "embedder_name": embedder.name,
            "embedder_dim": embedder.dim,
            "paragraphs_indexed": indexed,
            "index_elapsed_ms": index_ms,
            "avg_query_ms": round(sum(latencies) / max(len(latencies), 1), 2),
            "top3_hit_rate": round(top3_hits / max(len(queries), 1), 4),
            "top3_hits": top3_hits,
            "total_queries": len(queries),
            "gpu_before": gpu_before,
            "gpu_after": gpu_after,
            "peak_cuda_allocated_mb": peak_cuda_mb,
            "samples": sample_results,
        }
    finally:
        del store
        gc.collect()
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def _run_bm25_phase4(
    corpus_by_book: dict[str, list[ParagraphNode]],
    suite: list[dict[str, Any]],
) -> dict[str, Any]:
    total_index_ms = 0.0
    total_indexed = 0
    retrievers: dict[str, BM25Retriever] = {}
    for book_name, paras in corpus_by_book.items():
        ret = BM25Retriever(k1=1.5, b=0.75)
        t0 = time.perf_counter()
        total_indexed += ret.index_paragraphs(paras)
        total_index_ms += (time.perf_counter() - t0) * 1000.0
        retrievers[book_name] = ret

    samples: list[dict[str, Any]] = []
    latencies: list[float] = []
    for item in suite:
        ret = retrievers[item["book"]]
        qt0 = time.perf_counter()
        hits = ret.search(item["query"], top_k=3)
        q_ms = round((time.perf_counter() - qt0) * 1000.0, 2)
        latencies.append(q_ms)
        hit_rank = _evaluate_hits(hits, item["expected_keywords"])
        samples.append(
            {
                "book": item["book"],
                "category": item["category"],
                "query": item["query"],
                "expected_keywords": item["expected_keywords"],
                "hit_rank": hit_rank,
                "top1_matched": hit_rank == 1,
                "top3_matched": hit_rank is not None,
                "top1_para_id": hits[0]["para_id"] if hits else None,
                "top1_score": hits[0]["score"] if hits else None,
                "latency_ms": q_ms,
            }
        )

    metrics = compute_ir_metrics(samples, latencies)
    return {
        "provider": "bm25",
        "status": "ok",
        "embedder_name": "okapi_bm25_k1=1.5_b=0.75",
        "embedder_dim": None,
        "paragraphs_indexed": total_indexed,
        "index_elapsed_ms": round(total_index_ms, 2),
        **metrics,
        "by_category": _breakdown_by_category(samples),
        "samples": samples,
    }


def _run_vector_phase4(
    provider: str,
    corpus_by_book: dict[str, list[ParagraphNode]],
    suite: list[dict[str, Any]],
) -> dict[str, Any]:
    svc_settings = get_service_settings()
    api_key = (svc_settings.embedding_api_key or "").strip()
    if provider == "api" and (not api_key or "replace" in api_key.lower()):
        return {
            "provider": "api",
            "status": "skipped",
            "reason": "EMBEDDING_API_KEY not configured",
        }

    try:
        embedder = build_embedder(provider=provider, settings=svc_settings)
    except Exception as exc:
        return {
            "provider": provider,
            "status": "error",
            "error": str(exc),
        }

    tmp_ctx = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    stores: dict[str, BookVectorStore] = {}
    try:
        total_index_ms = 0.0
        total_indexed = 0
        for idx, (book_name, paras) in enumerate(corpus_by_book.items()):
            store = BookVectorStore(
                persist_dir=Path(tmp_ctx.name) / f"b_{idx}",
                collection_name=f"p4_{provider}_{idx}",
                embedder=embedder,
            )
            t0 = time.perf_counter()
            total_indexed += store.index_paragraphs(paras)
            total_index_ms += (time.perf_counter() - t0) * 1000.0
            stores[book_name] = store

        samples: list[dict[str, Any]] = []
        latencies: list[float] = []
        for item in suite:
            store = stores[item["book"]]
            qt0 = time.perf_counter()
            hits = store.search(item["query"], top_k=3)
            q_ms = round((time.perf_counter() - qt0) * 1000.0, 2)
            latencies.append(q_ms)
            hit_rank = _evaluate_hits(hits, item["expected_keywords"])
            samples.append(
                {
                    "book": item["book"],
                    "category": item["category"],
                    "query": item["query"],
                    "expected_keywords": item["expected_keywords"],
                    "hit_rank": hit_rank,
                    "top1_matched": hit_rank == 1,
                    "top3_matched": hit_rank is not None,
                    "top1_para_id": hits[0]["para_id"] if hits else None,
                    "top1_score": hits[0]["score"] if hits else None,
                    "latency_ms": q_ms,
                }
            )

        metrics = compute_ir_metrics(samples, latencies)
        return {
            "provider": provider,
            "status": "ok",
            "embedder_name": embedder.name,
            "embedder_dim": embedder.dim,
            "paragraphs_indexed": total_indexed,
            "index_elapsed_ms": round(total_index_ms, 2),
            **metrics,
            "by_category": _breakdown_by_category(samples),
            "samples": samples,
        }
    except Exception as exc:
        return {
            "provider": provider,
            "status": "error",
            "error": str(exc),
        }
    finally:
        stores.clear()
        gc.collect()
        tmp_ctx.cleanup()


def _render_phase4_embedding_md(report: dict[str, Any]) -> str:
    lines: list[str] = [
        "# Phase 4 检索与嵌入基准测试报告",
        "",
        f"- 生成时间 (UTC): `{report['generated_at']}`",
        f"- 查询总数: `{report['total_queries']}`（《国富论》12 条 + 《富兰克林自传》8 条）",
        f"- 语料规模: `wealth_of_nations.epub` ch 1-4 ({report['corpus_stats'].get('wealth_of_nations.epub', 0)} 段)，`autobiography_benjamin_franklin.epub` ch 1-3 ({report['corpus_stats'].get('autobiography_benjamin_franklin.epub', 0)} 段)",
        "",
        "## 1. GPU 环境",
        "",
    ]
    gpu = report.get("gpu", {})
    if gpu.get("available"):
        lines.append(
            f"- 显卡: `{gpu.get('gpu_name')}` | 总显存 `{gpu.get('vram_total_mb')} MB` | 已用 `{gpu.get('vram_used_mb')} MB` | 空闲 `{gpu.get('vram_free_mb')} MB`"
        )
    else:
        lines.append(f"- GPU 不可用: `{gpu.get('error', 'unknown')}`")

    lines.extend(
        [
            "",
            "## 2. 总体检索对比",
            "",
            "| Provider | 状态 | 索引耗时(ms) | Avg(ms) | P95(ms) | Top-1 | Top-3 | MRR@3 |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for p in report.get("providers", []):
        if p.get("status") != "ok":
            lines.append(
                f"| `{p['provider']}` | `{p.get('status')}` ({p.get('reason') or p.get('error', '')}) | - | - | - | - | - | - |"
            )
            continue
        lines.append(
            f"| `{p['provider']}` | `ok` | {p['index_elapsed_ms']:.2f} | {p['avg_query_ms']:.2f} | {p['p95_query_ms']:.2f} | {p['top1_hit_rate']:.2%} ({p['top1_hits']}/{p['total_queries']}) | {p['top3_hit_rate']:.2%} ({p['top3_hits']}/{p['total_queries']}) | {p['mrr_at_3']:.4f} |"
        )

    lines.extend(
        [
            "",
            "## 3. 分类别指标明细",
            "",
            "| Provider | 类别 | Queries | Top-1 | Top-3 | MRR@3 |",
            "| --- | --- | ---: | ---: | ---: | ---: |",
        ]
    )
    for p in report.get("providers", []):
        if p.get("status") != "ok":
            continue
        by_cat = p.get("by_category", {})
        for cat in PHASE4_CATEGORIES:
            m = by_cat.get(cat, {})
            lines.append(
                f"| `{p['provider']}` | `{cat}` | {m.get('total_queries', 0)} | {m.get('top1_hit_rate', 0.0):.2%} | {m.get('top3_hit_rate', 0.0):.2%} | {m.get('mrr_at_3', 0.0):.4f} |"
            )

    lines.extend(
        [
            "",
            "## 4. 关键发现与局限性说明",
            "",
            "- `bm25` 与 `local_hash`（384 维字符/词 N-gram 哈希）在英文词汇直匹配（`en_lexical`）上具备零成本、低延迟优势，但对跨语言（`zh_cross_lingual`）中文查询检索英文原段存在天然词汇鸿沟。",
            "- 若未配置 `EMBEDDING_API_KEY`，在线稠密向量 `api`（`BAAI/bge-m3`）自动标记为 `skipped`，不中断离线评测流程；配置后重新运行 `--suite phase4` 即可补齐跨语言对照数据。",
            "",
        ]
    )
    return "\n".join(lines)


def run_phase4_suite(
    out_json: Path,
    out_md: Path,
) -> dict[str, Any]:
    corpus_by_book: dict[str, list[ParagraphNode]] = {}
    corpus_stats: dict[str, int] = {}
    for book_file, max_ch in PHASE4_BOOKS:
        book = parse_book(BASE_DIR / "corpus" / book_file)
        paras = [p for ch in book.chapters[:max_ch] for p in ch.paragraphs]
        corpus_by_book[book_file] = paras
        corpus_stats[book_file] = len(paras)

    gpu_info = query_gpu_stats()
    results = [
        _run_bm25_phase4(corpus_by_book, PHASE4_QUERY_SUITE),
        _run_vector_phase4("local_hash", corpus_by_book, PHASE4_QUERY_SUITE),
        _run_vector_phase4("api", corpus_by_book, PHASE4_QUERY_SUITE),
    ]

    report = {
        "suite": "phase4",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_queries": len(PHASE4_QUERY_SUITE),
        "corpus_stats": corpus_stats,
        "gpu": gpu_info,
        "providers": results,
    }

    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(_render_phase4_embedding_md(report), encoding="utf-8")
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description="探针向量检索与显存基准测试")
    ap.add_argument("--file", default=str(BASE_DIR / "corpus" / "wealth_of_nations.epub"))
    ap.add_argument("--provider", default="local_hash", choices=["local_hash", "api", "local_rtx4050"])
    ap.add_argument("--max-paras", type=int, default=80)
    ap.add_argument("--out-json", default=None)
    ap.add_argument("--suite", choices=["phase4"], default=None)
    ap.add_argument("--out-md", default=str(BASE_DIR / "data" / "phase4_embedding_benchmark.md"))
    args = ap.parse_args()

    if args.suite == "phase4":
        out_json = (
            Path(args.out_json)
            if args.out_json
            else (BASE_DIR / "data" / "phase4_embedding_benchmark.json")
        )
        out_md = Path(args.out_md)
        report = run_phase4_suite(out_json=out_json, out_md=out_md)
        print(
            json.dumps(
                {
                    "suite": report["suite"],
                    "total_queries": report["total_queries"],
                    "out_json": str(out_json),
                    "out_md": str(out_md),
                    "providers": [
                        {
                            "provider": p["provider"],
                            "status": p["status"],
                            "top1_hit_rate": p.get("top1_hit_rate"),
                            "top3_hit_rate": p.get("top3_hit_rate"),
                            "mrr_at_3": p.get("mrr_at_3"),
                            "reason": p.get("reason"),
                        }
                        for p in report["providers"]
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    book = parse_book(args.file)
    paras = [p for ch in book.chapters[:2] for p in ch.paragraphs][: args.max_paras]
    queries = [
        ("division of labour pin factory", "pin"),
        ("exchange barter truck division", "exchange"),
        ("wealth productivity dexterity", "dexterity"),
    ]
    res = run_embedding_benchmark(paras, queries, provider=args.provider)
    out_path = Path(args.out_json) if args.out_json else (BASE_DIR / "data" / "embedding_benchmark.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

# -*- coding: utf-8 -*-
"""Stage 2/3 整书顺序编译外层图（LangGraph StateGraph）：逐章编译并演化持久化书级 GCEMB 记忆表，聚合 Track 2 核验卡片。"""
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy.engine import Engine

from core.config import BASE_DIR, ProbeSettings
from core.db import (
    list_book_concepts,
    replace_book_concepts,
    upsert_book,
    upsert_book_chapters,
)
from core.llm_client import LLMClient
from core.schemas import (
    BlockDiffRecord,
    CopyrightPolicy,
    CritiqueAuditSummary,
    CritiqueCard,
    ExternalSearchTelemetry,
    GCEMBEntry,
    TokenUsageRecord,
)
from pipeline.critic_verify import audit_critique_cards
from pipeline.graph_chapter import (
    build_chapter_graph,
    merge_gcemb,
    run_chapter_subgraph,
)
from pipeline.parser import ParsedBook, ParsedChapter


def load_gcemb_store(path: Path) -> dict[int, list[GCEMBEntry]]:
    """从磁盘 JSON 加载按章节索引的 GCEMB 持久化存储；文件不存在时返回空字典。"""
    if not path.exists():
        return {}
    raw_text = path.read_text(encoding="utf-8").strip()
    if not raw_text:
        return {}
    payload = json.loads(raw_text)
    if not isinstance(payload, dict):
        return {}
    store: dict[int, list[GCEMBEntry]] = {}
    for key, entries in payload.items():
        try:
            chap_no = int(key)
        except (TypeError, ValueError):
            continue
        if isinstance(entries, list):
            store[chap_no] = [GCEMBEntry.model_validate(item) for item in entries]
    return store


def save_gcemb_store(path: Path, data: dict[int, list[GCEMBEntry]]) -> None:
    """原子化写入按章节索引的 GCEMB JSON 存储（唯一 .tmp + os.replace）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = {
        str(chap_no): [entry.model_dump() for entry in entries]
        for chap_no, entries in sorted(data.items())
    }
    tmp_path = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp_path.write_text(
            json.dumps(serialized, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class BookGraphState(TypedDict, total=False):
    task_id: str
    parsed_book: ParsedBook
    chapters: list[ParsedChapter]
    chapter_idx: int
    copyright_policy: CopyrightPolicy
    mode: str
    max_rewrite_rounds: int
    faithfulness_threshold: float
    completeness_threshold: float
    force_recompute: bool
    allow_fallback: bool
    inject_fault_once: bool
    eval_reasoning_effort: Optional[str]
    enable_track2: bool
    search_sources: Optional[list[str]]
    max_claims: Optional[int]
    critic_mode: Optional[str]
    critic_reasoning_effort: Optional[str]
    retriever: Optional[Any]
    fault_hook: Optional[Callable[[str, int], None]]
    preserve_existing_metadata: bool
    gcemb_path: Path
    gcemb_store: dict[int, list[GCEMBEntry]]
    gcemb: list[GCEMBEntry]
    last_chapter_result: dict[str, Any]
    chapter_results: list[dict[str, Any]]
    token_usages: list[TokenUsageRecord]
    all_diffs: list[BlockDiffRecord]
    all_critique_cards: list[CritiqueCard]
    critic_telemetry: list[ExternalSearchTelemetry]
    raw_evidence_pool_urls: list[str]
    critic_downgraded_count: int
    critic_audit: Optional[CritiqueAuditSummary]
    t0: float
    total_elapsed_ms: float


def build_book_graph(
    engine: Engine,
    settings: ProbeSettings,
    llm_client: Optional[LLMClient] = None,
    on_chapter_done: Optional[Callable[[dict[str, Any], int, int], None]] = None,
) -> Any:
    """构建整书顺序编译与 GCEMB 增量演化的外层 LangGraph StateGraph。"""
    chapter_graph = build_chapter_graph(engine, settings, llm_client=llm_client)

    def init_book(state: BookGraphState) -> dict[str, Any]:
        parsed_book = state["parsed_book"]
        copyright_policy = state.get(
            "copyright_policy", CopyrightPolicy.PUBLIC_DOMAIN
        )
        upsert_book(
            engine=engine,
            book_id=parsed_book.book_id,
            title=parsed_book.title,
            author=parsed_book.author,
            copyright_policy=copyright_policy,
            source_path=parsed_book.source_path,
            total_chapters=len(parsed_book.chapters),
            preserve_existing_metadata=bool(
                state.get("preserve_existing_metadata", False)
            ),
        )
        upsert_book_chapters(engine, parsed_book)
        gcemb_path = state["gcemb_path"]
        gcemb_store = load_gcemb_store(gcemb_path)
        if not gcemb_store:
            db_concepts = list_book_concepts(
                engine, parsed_book.book_id, state["task_id"]
            )
            for row in db_concepts:
                concept_name = str(row.get("concept") or "").strip()
                if not concept_name:
                    continue
                cno = max(1, int(row.get("first_chapter_no") or 1))
                entry = GCEMBEntry(
                    concept=concept_name,
                    aliases=list(row.get("aliases") or []),
                    first_chapter_no=cno,
                    first_para_id=str(row.get("first_para_id") or "").strip(),
                    brief_def=str(row.get("brief_def") or "").strip(),
                )
                gcemb_store.setdefault(cno, []).append(entry)
        return {
            "chapter_idx": 0,
            "gcemb_store": gcemb_store,
            "gcemb": [],
            "chapter_results": [],
            "token_usages": [],
            "all_diffs": [],
            "all_critique_cards": [],
            "critic_telemetry": [],
            "raw_evidence_pool_urls": [],
            "critic_downgraded_count": 0,
            "critic_audit": None,
            "t0": state.get("t0") or time.perf_counter(),
        }

    def compile_chapter(state: BookGraphState) -> dict[str, Any]:
        chapters = state["chapters"]
        idx = int(state.get("chapter_idx", 0))
        chapter = chapters[idx]
        force_recompute = bool(state.get("force_recompute", False))
        gcemb_store = state.get("gcemb_store") or {}
        cached_updates = None if force_recompute else gcemb_store.get(chapter.chapter_no)
        inject_this_chapter = bool(state.get("inject_fault_once", False)) and idx == 0

        # 合并所有早于当前章的 GCEMB 快照（磁盘持久化 + 本轮已更新章节叠加），保证增量刷新与子集编译不丢失前序概念与 recall_links
        gcemb_in: list[GCEMBEntry] = []
        for prev_chap_no in sorted(gcemb_store.keys()):
            if prev_chap_no < chapter.chapter_no:
                gcemb_in = merge_gcemb(gcemb_in, gcemb_store[prev_chap_no])

        res = run_chapter_subgraph(
            chapter=chapter,
            engine=engine,
            settings=settings,
            task_id=state["task_id"],
            gcemb_in=gcemb_in,
            copyright_policy=state.get(
                "copyright_policy", CopyrightPolicy.PUBLIC_DOMAIN
            ),
            mode=state.get("mode", "offline"),
            llm_client=llm_client,
            max_rewrite_rounds=state.get("max_rewrite_rounds"),
            faithfulness_threshold=state.get("faithfulness_threshold"),
            completeness_threshold=state.get("completeness_threshold"),
            force_recompute=force_recompute,
            allow_fallback=bool(state.get("allow_fallback", True)),
            inject_fault_once=inject_this_chapter,
            eval_reasoning_effort=state.get("eval_reasoning_effort"),
            cached_gcemb_updates=cached_updates,
            compiled_graph=chapter_graph,
            enable_track2=bool(state.get("enable_track2", False)),
            search_sources=state.get("search_sources"),
            max_claims=state.get("max_claims"),
            critic_mode=state.get("critic_mode"),
            critic_reasoning_effort=state.get("critic_reasoning_effort"),
            retriever=state.get("retriever"),
            fault_hook=state.get("fault_hook"),
        )
        return {"last_chapter_result": res}

    def update_gcemb(state: BookGraphState) -> dict[str, Any]:
        res = state["last_chapter_result"]
        chap_no = int(res["chapter_no"])
        updates: list[GCEMBEntry] = list(res.get("gcemb_updates") or [])

        gcemb_store = dict(state.get("gcemb_store") or {})
        gcemb_store[chap_no] = updates
        save_gcemb_store(state["gcemb_path"], gcemb_store)

        full_book_gcemb: list[GCEMBEntry] = []
        for cno in sorted(gcemb_store.keys()):
            full_book_gcemb = merge_gcemb(full_book_gcemb, gcemb_store[cno])
        replace_book_concepts(
            engine,
            state["task_id"],
            state["parsed_book"].book_id,
            full_book_gcemb,
        )

        merged_gcemb: list[GCEMBEntry] = []
        for prev_chap_no in sorted(gcemb_store.keys()):
            if prev_chap_no <= chap_no:
                merged_gcemb = merge_gcemb(merged_gcemb, gcemb_store[prev_chap_no])
        chapter_results = list(state.get("chapter_results") or []) + [res]
        token_usages = list(state.get("token_usages") or []) + list(
            res.get("token_usages") or []
        )
        all_diffs = list(state.get("all_diffs") or []) + list(res.get("diffs") or [])
        all_cards = list(state.get("all_critique_cards") or []) + list(
            res.get("critique_cards") or []
        )
        telemetry = list(state.get("critic_telemetry") or []) + list(
            res.get("critic_telemetry") or []
        )
        seen_urls = set(state.get("raw_evidence_pool_urls") or [])
        pool_urls = list(state.get("raw_evidence_pool_urls") or [])
        for url in res.get("raw_evidence_pool_urls") or []:
            if url and url not in seen_urls:
                seen_urls.add(url)
                pool_urls.append(url)
        downgraded = int(state.get("critic_downgraded_count", 0)) + int(
            res.get("critic_downgraded_count", 0)
        )
        next_idx = int(state.get("chapter_idx", 0)) + 1
        if on_chapter_done is not None:
            total = len(state.get("chapters") or [])
            on_chapter_done(res, next_idx, total)

        return {
            "gcemb_store": gcemb_store,
            "gcemb": merged_gcemb,
            "chapter_results": chapter_results,
            "token_usages": token_usages,
            "all_diffs": all_diffs,
            "all_critique_cards": all_cards,
            "critic_telemetry": telemetry,
            "raw_evidence_pool_urls": pool_urls,
            "critic_downgraded_count": downgraded,
            "chapter_idx": next_idx,
        }

    def finalize_book(state: BookGraphState) -> dict[str, Any]:
        total_elapsed_ms = round((time.perf_counter() - state["t0"]) * 1000, 2)
        audit: Optional[CritiqueAuditSummary] = None
        if state.get("enable_track2"):
            all_cards = list(state.get("all_critique_cards") or [])
            pool_urls = set(state.get("raw_evidence_pool_urls") or [])
            downgraded = int(state.get("critic_downgraded_count", 0))
            audit = audit_critique_cards(
                all_cards,
                allowed_urls=pool_urls,
                downgraded_count=downgraded,
            )
        return {
            "total_elapsed_ms": total_elapsed_ms,
            "critic_audit": audit,
        }

    def _route_after_init(state: BookGraphState) -> str:
        return "compile_chapter" if state.get("chapters") else "finalize_book"

    def _route_after_update(state: BookGraphState) -> str:
        idx = int(state.get("chapter_idx", 0))
        total = len(state.get("chapters") or [])
        return "compile_chapter" if idx < total else "finalize_book"

    graph = StateGraph(BookGraphState)
    graph.add_node("init_book", init_book)
    graph.add_node("compile_chapter", compile_chapter)
    graph.add_node("update_gcemb", update_gcemb)
    graph.add_node("finalize_book", finalize_book)

    graph.add_edge(START, "init_book")
    graph.add_conditional_edges(
        "init_book",
        _route_after_init,
        {
            "compile_chapter": "compile_chapter",
            "finalize_book": "finalize_book",
        },
    )
    graph.add_edge("compile_chapter", "update_gcemb")
    graph.add_conditional_edges(
        "update_gcemb",
        _route_after_update,
        {
            "compile_chapter": "compile_chapter",
            "finalize_book": "finalize_book",
        },
    )
    graph.add_edge("finalize_book", END)

    return graph.compile()


def run_book_compilation(
    parsed_book: ParsedBook,
    engine: Engine,
    settings: ProbeSettings,
    task_id: str,
    copyright_policy: CopyrightPolicy = CopyrightPolicy.PUBLIC_DOMAIN,
    chapters_filter: Optional[set[int]] = None,
    mode: str = "offline",
    llm_client: Optional[LLMClient] = None,
    max_rewrite_rounds: Optional[int] = None,
    faithfulness_threshold: Optional[float] = None,
    completeness_threshold: Optional[float] = None,
    force_recompute: bool = False,
    allow_fallback: bool = True,
    inject_fault_once: bool = False,
    gcemb_path: Optional[Path] = None,
    eval_reasoning_effort: Optional[str] = None,
    enable_track2: bool = False,
    search_sources: Optional[list[str]] = None,
    max_claims: Optional[int] = None,
    critic_mode: Optional[str] = None,
    critic_reasoning_effort: Optional[str] = None,
    retriever: Optional[Any] = None,
    fault_hook: Optional[Callable[[str, int], None]] = None,
    on_chapter_done: Optional[Callable[[dict[str, Any], int, int], None]] = None,
    preserve_existing_metadata: bool = False,
) -> dict[str, Any]:
    """执行整书或指定章节子集的 Stage 2/3 顺序编译，并返回汇总结果、持久化 GCEMB 与 Track 2 审计。"""
    digest = hashlib.sha256(task_id.encode("utf-8")).hexdigest()[:8]
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", task_id).strip("_")[:48] or "default"
    safe_task_id = f"{stem}_{digest}"
    resolved_gcemb_path = gcemb_path or (
        BASE_DIR / "data" / f"gcemb_{safe_task_id}.json"
    )

    selected_chapters = [
        ch
        for ch in parsed_book.chapters
        if chapters_filter is None or ch.chapter_no in chapters_filter
    ]

    app = build_book_graph(
        engine,
        settings,
        llm_client=llm_client,
        on_chapter_done=on_chapter_done,
    )
    init_state: BookGraphState = {
        "task_id": task_id,
        "parsed_book": parsed_book,
        "chapters": selected_chapters,
        "copyright_policy": copyright_policy,
        "mode": mode,
        "max_rewrite_rounds": (
            settings.max_rewrite_rounds
            if max_rewrite_rounds is None
            else max_rewrite_rounds
        ),
        "faithfulness_threshold": (
            settings.eval_faithfulness_threshold
            if faithfulness_threshold is None
            else faithfulness_threshold
        ),
        "completeness_threshold": (
            settings.eval_completeness_threshold
            if completeness_threshold is None
            else completeness_threshold
        ),
        "force_recompute": force_recompute,
        "allow_fallback": allow_fallback,
        "inject_fault_once": inject_fault_once,
        "eval_reasoning_effort": eval_reasoning_effort,
        "enable_track2": enable_track2,
        "search_sources": search_sources,
        "max_claims": max_claims,
        "critic_mode": critic_mode,
        "critic_reasoning_effort": critic_reasoning_effort,
        "retriever": retriever,
        "fault_hook": fault_hook,
        "preserve_existing_metadata": preserve_existing_metadata,
        "gcemb_path": resolved_gcemb_path,
        "t0": time.perf_counter(),
    }

    recursion_limit = max(60, len(selected_chapters) * 6 + 24)
    final_state = app.invoke(
        init_state,
        config={"recursion_limit": recursion_limit},
    )

    return {
        "task_id": task_id,
        "book_id": parsed_book.book_id,
        "book_title": parsed_book.title,
        "chapters": final_state.get("chapter_results", []),
        "gcemb": final_state.get("gcemb", []),
        "gcemb_path": str(resolved_gcemb_path),
        "token_usages": final_state.get("token_usages", []),
        "total_elapsed_ms": float(final_state.get("total_elapsed_ms", 0.0)),
        "all_diffs": final_state.get("all_diffs", []),
        "all_critique_cards": final_state.get("all_critique_cards", []),
        "critic_telemetry": final_state.get("critic_telemetry", []),
        "critic_audit": final_state.get("critic_audit"),
        "raw_evidence_pool_urls": final_state.get("raw_evidence_pool_urls", []),
    }

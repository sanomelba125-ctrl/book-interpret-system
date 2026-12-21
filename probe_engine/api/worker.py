# -*- coding: utf-8 -*-
"""FastAPI 后台异步编译执行器：线程池调度、每书/每任务并发互斥、路径白名单与作业状态落库。"""
import hashlib
import logging
import re
import threading
import uuid
from concurrent.futures import Future, ThreadPoolExecutor, wait as futures_wait
from pathlib import Path
from typing import Any, Optional, Sequence
from urllib.parse import quote

import httpx
from sqlalchemy.engine import Engine

from core.config import BASE_DIR, ProbeSettings
from core.db import (
    count_completed_chapter_tasks,
    get_book,
    get_book_chapters,
    get_compile_job,
    get_task_owner_book_id,
    get_task_summary,
    patch_compile_job,
    upsert_compile_job,
    utc_now,
)
from core.llm_client import LLMClient
from core.schemas import CopyrightPolicy
from pipeline.graph_book import run_book_compilation
from pipeline.parser import ingest_book_to_db, parse_book

logger = logging.getLogger(__name__)

_SUPPORTED_SUFFIXES = frozenset({".epub", ".txt"})
_REDACT_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"sk-[A-Za-z0-9_\-]{6,}"), "[REDACTED_KEY]"),
    (re.compile(r"ghp_[A-Za-z0-9_]{6,}"), "[REDACTED_KEY]"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{6,}"), "[REDACTED_KEY]"),
    (
        re.compile(r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}(?:\.[A-Za-z0-9_\-]*)?"),
        "[REDACTED_JWT]",
    ),
    (
        re.compile(
            r"(?i)\b(?:mysql(?:\+\w+)?|sqlite|postgres(?:ql)?(?:\+\w+)?|mariadb(?:\+\w+)?|redis)://[^\s'\"<>|]+"
        ),
        "[REDACTED_DB_URI]",
    ),
    (re.compile(r"(://[^:/@\s]+):[^@\s]+@"), r"\1:***@"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(x-internal-token\s*[:=]\s*)[^\s,;'\"}]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(api[_-]?key\s*[=:]\s*)[^\s,;'\"}]+"), r"\1[REDACTED]"),
    (
        re.compile(r"(?i)((?:password|pwd|token)\s*[=:]\s*)[^\s,;'\"}]+"),
        r"\1[REDACTED]",
    ),
    (re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:\\[^\s'\"<>|]+"), "[REDACTED_PATH]"),
    (re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:/[^\s'\"<>|]+"), "[REDACTED_PATH]"),
    (
        re.compile(
            r"(?<![A-Za-z0-9_:/])/(?:app|home|opt|var|etc|usr|tmp|root|srv)/[^\s'\"<>|]+"
        ),
        "[REDACTED_PATH]",
    ),
)


class BookBusyError(RuntimeError):
    """同一 book_id 存在正在执行的编译任务时抛出，映射为 HTTP 409。"""


class TaskConflictError(RuntimeError):
    """task_id 跨书复用或正在并发执行时抛出，映射为 HTTP 409。"""


def sanitize_error_message(raw: str, max_len: int = 1000) -> str:
    """脱敏并截断错误摘要，避免密钥、口令、Token 或本机绝对路径写入数据库或响应。"""
    cleaned = str(raw or "")
    for pattern, repl in _REDACT_RULES:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned.strip()[:max_len]


def default_allowed_source_roots(upload_dir: Optional[str | Path] = None) -> list[Path]:
    """返回默认的电子书读取白名单目录（upload_dir 与 probe_engine/corpus）。"""
    resolved_upload = (
        Path(upload_dir).resolve()
        if upload_dir
        else (BASE_DIR.parent / "storage" / "uploads").resolve()
    )
    corpus_dir = (BASE_DIR / "corpus").resolve()
    roots: list[Path] = []
    for root in (resolved_upload, corpus_dir):
        if root not in roots:
            roots.append(root)
    return roots


def resolve_source_path(
    source_path: str,
    allowed_roots: Optional[Sequence[Path]] = None,
    upload_dir: Optional[str | Path] = None,
) -> Path:
    """严格在白名单目录内校验并解析电子书路径；越界、缺失或非法格式抛出 ValueError。"""
    raw = (source_path or "").strip()
    if not raw or "\x00" in raw:
        raise ValueError("source_path 不能为空或包含非法字符")

    roots = (
        [Path(r).resolve() for r in allowed_roots]
        if allowed_roots is not None
        else default_allowed_source_roots(upload_dir)
    )
    if not roots:
        raise ValueError("未配置允许的电子书目录白名单")

    candidate = Path(raw)
    resolved: Optional[Path] = None
    if candidate.is_absolute():
        abs_resolved = candidate.resolve()
        if any(abs_resolved.is_relative_to(root) for root in roots):
            resolved = abs_resolved
        else:
            raise ValueError("source_path 不在允许的目录范围内")
    else:
        in_root_candidates: list[Path] = []
        for root in roots:
            rel_resolved = (root / candidate).resolve()
            if rel_resolved.is_relative_to(root):
                in_root_candidates.append(rel_resolved)
        base_rel = (BASE_DIR / candidate).resolve()
        if any(base_rel.is_relative_to(root) for root in roots):
            in_root_candidates.append(base_rel)

        if not in_root_candidates:
            raise ValueError("source_path 不在允许的目录范围内")

        for item in in_root_candidates:
            if item.exists() and item.is_file():
                resolved = item
                break
        if resolved is None:
            resolved = in_root_candidates[0]

    if not resolved.exists() or not resolved.is_file():
        raise ValueError(f"找不到电子书文件: {resolved.name}")
    if resolved.suffix.lower() not in _SUPPORTED_SUFFIXES:
        raise ValueError(
            f"不支持的文件格式 '{resolved.suffix}'，仅支持 .epub 与 .txt"
        )
    return resolved


def _sanitize_task_id(task_id: str) -> str:
    raw = str(task_id or "")
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw).strip("_")[:48] or "default"
    return f"{stem}_{digest}"


def _build_llm_client(settings: ProbeSettings, allow_fallback: bool = True) -> LLMClient:
    return LLMClient(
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


class CompileWorker:
    """基于延迟初始化 ThreadPoolExecutor 的单机轻量异步编译调度器。"""

    def __init__(
        self,
        engine: Engine,
        settings: ProbeSettings,
        max_workers: int = 2,
        gcemb_dir: Optional[Path] = None,
        allowed_source_roots: Optional[Sequence[Path]] = None,
        lazy_start: bool = True,
    ) -> None:
        self._engine = engine
        self._settings = settings
        self._max_workers = max(1, max_workers)
        self._gcemb_dir = gcemb_dir or (BASE_DIR / "data")
        self._allowed_roots = (
            [Path(r).resolve() for r in allowed_source_roots]
            if allowed_source_roots is not None
            else default_allowed_source_roots(settings.upload_dir)
        )
        self._executor: Optional[ThreadPoolExecutor] = None
        self._state_lock = threading.Lock()
        self._named_locks: dict[str, tuple[threading.Lock, int]] = {}
        self._futures: set[Future[Any]] = set()
        self._shutdown_event = threading.Event()
        self._shared_llm_client: Optional[LLMClient] = None
        self._active_jobs = 0
        self._shutdown = False
        if not lazy_start:
            self.start()

    def _get_shared_llm_client(self, effective_settings: ProbeSettings) -> LLMClient:
        """懒加载并复用线程安全的共享 LLMClient（共享限速与冷却状态，关闭时统一释放）。"""
        with self._state_lock:
            if self._shared_llm_client is None:
                self._shared_llm_client = _build_llm_client(
                    effective_settings, allow_fallback=True
                )
            return self._shared_llm_client

    def _ensure_executor_locked(self) -> ThreadPoolExecutor:
        if self._shutdown:
            raise RuntimeError("CompileWorker 正在关闭，暂不接受新任务")
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=self._max_workers,
                thread_name_prefix="bishe-compile",
            )
        return self._executor

    def start(self) -> None:
        """启动或确保后台线程池已就绪（供 FastAPI lifespan 调用）。"""
        with self._state_lock:
            self._shutdown = False
            self._shutdown_event.clear()
            self._ensure_executor_locked()

    @property
    def active_jobs(self) -> int:
        with self._state_lock:
            return self._active_jobs

    def _try_acquire_locks(
        self, book_id: str, safe_task_id: str
    ) -> list[tuple[str, threading.Lock]]:
        keys = sorted({f"book:{book_id.strip().lower()}", f"task:{safe_task_id}"})
        acquired: list[tuple[str, threading.Lock]] = []
        with self._state_lock:
            if self._shutdown:
                raise RuntimeError("CompileWorker 正在关闭，暂不接受新任务")
            for key in keys:
                lock, refcount = self._named_locks.get(key, (threading.Lock(), 0))
                if not lock.acquire(blocking=False):
                    for prev_key, prev_lock in reversed(acquired):
                        prev_lock.release()
                        p_lock, p_ref = self._named_locks[prev_key]
                        if p_ref <= 1:
                            self._named_locks.pop(prev_key, None)
                        else:
                            self._named_locks[prev_key] = (p_lock, p_ref - 1)
                    if key.startswith("book:"):
                        raise BookBusyError(f"图书 '{book_id}' 已有进行中的编译任务")
                    raise TaskConflictError(
                        f"任务 '{safe_task_id}' 正在执行中，请勿并发重复提交"
                    )
                self._named_locks[key] = (lock, refcount + 1)
                acquired.append((key, lock))
            self._active_jobs += 1
            return acquired

    def _release_locks(self, acquired: list[tuple[str, threading.Lock]]) -> None:
        with self._state_lock:
            for key, lock in reversed(acquired):
                lock.release()
                entry = self._named_locks.get(key)
                if entry is not None:
                    stored_lock, refcount = entry
                    if refcount <= 1:
                        self._named_locks.pop(key, None)
                    else:
                        self._named_locks[key] = (stored_lock, refcount - 1)
            self._active_jobs = max(0, self._active_jobs - 1)

    def _clone_settings(
        self,
        agg_prompt_version: Optional[str],
        max_rewrite_rounds: Optional[int],
    ) -> ProbeSettings:
        updates: dict[str, Any] = {}
        if agg_prompt_version:
            updates["agg_prompt_version"] = agg_prompt_version.strip()[:64]
        if max_rewrite_rounds is not None:
            updates["max_rewrite_rounds"] = int(max_rewrite_rounds)
        return self._settings.model_copy(update=updates) if updates else self._settings

    def _notify_java_cache_evict(self, book_id: str) -> None:
        base_url = (self._settings.java_callback_base_url or "").strip().rstrip("/")
        if not base_url:
            return
        url = f"{base_url}/internal/v1/cache/evict/{quote(book_id, safe='')}"
        headers: dict[str, str] = {}
        token = (self._settings.internal_api_token or "").strip()
        if token:
            headers["X-Internal-Token"] = token
        try:
            with httpx.Client(timeout=2.0, trust_env=False) as client:
                client.post(url, headers=headers)
        except Exception as exc:
            logger.debug(
                "Best-effort Java cache eviction skipped for book_id=%s (%s)",
                book_id,
                type(exc).__name__,
            )

    def submit_job(
        self,
        *,
        book_id: str,
        source_path: str,
        job_type: str,
        copyright_policy: CopyrightPolicy,
        mode: str = "offline",
        enable_track2: bool = True,
        force_recompute: bool = False,
        task_id: Optional[str] = None,
        title: Optional[str] = None,
        author: Optional[str] = None,
        chapters: Optional[list[int]] = None,
        agg_prompt_version: Optional[str] = None,
        max_rewrite_rounds: Optional[int] = None,
    ) -> dict[str, Any]:
        """校验路径白名单、任务归属及双级互斥锁后，将编译任务提交至后台线程池。"""
        resolved_path = resolve_source_path(
            source_path, allowed_roots=self._allowed_roots
        )
        target_chapters: Optional[list[int]] = None
        if chapters is not None:
            cleaned = sorted({int(c) for c in chapters if int(c) >= 1})
            if not cleaned:
                raise ValueError("chapters 参数必须包含至少一个 >= 1 的章节号")
            target_chapters = cleaned

        resolved_task_id = (task_id or f"job_{uuid.uuid4().hex[:16]}").strip()[:64]
        safe_task_id = _sanitize_task_id(resolved_task_id)
        effective_settings = self._clone_settings(agg_prompt_version, max_rewrite_rounds)

        acquired_locks = self._try_acquire_locks(book_id, safe_task_id)
        existing_job: Optional[dict[str, Any]] = None
        job_written = False
        try:
            existing_job = get_compile_job(self._engine, resolved_task_id)
            if existing_job is not None and existing_job["book_id"] != book_id:
                raise TaskConflictError(
                    f"task_id '{resolved_task_id}' already belongs to book '{existing_job['book_id']}'"
                )
            owner_book_id = get_task_owner_book_id(self._engine, resolved_task_id)
            if owner_book_id is not None and owner_book_id != book_id:
                raise TaskConflictError(
                    f"task_id '{resolved_task_id}' already belongs to book '{owner_book_id}'"
                )

            if target_chapters is not None:
                known_chapters = get_book_chapters(self._engine, book_id)
                if known_chapters:
                    known_nos = {int(c["chapter_no"]) for c in known_chapters}
                    missing = sorted(set(target_chapters) - known_nos)
                    if missing:
                        raise ValueError(
                            f"Requested chapter(s) not found in book: {missing}"
                        )

            is_refresh_existing = (
                job_type == "CHAPTER_REFRESH" and existing_job is not None
            )
            if is_refresh_existing:
                patch_compile_job(
                    self._engine,
                    resolved_task_id,
                    status="QUEUED",
                    mode=mode,
                    enable_track2=enable_track2,
                    agg_prompt_version=effective_settings.agg_prompt_version,
                    force_recompute=force_recompute,
                    error_message=None,
                    finished_at=None,
                )
            else:
                upsert_compile_job(
                    self._engine,
                    task_id=resolved_task_id,
                    book_id=book_id,
                    job_type=job_type,
                    target_chapters=target_chapters,
                    status="QUEUED",
                    mode=mode,
                    enable_track2=enable_track2,
                    agg_prompt_version=effective_settings.agg_prompt_version,
                    force_recompute=force_recompute,
                    total_chapters=len(target_chapters) if target_chapters is not None else 0,
                    completed_chapters=0,
                    error_message=None,
                    finished_at=None,
                )
            job_written = True

            with self._state_lock:
                executor = self._ensure_executor_locked()
                fut = executor.submit(
                    self._run_job,
                    acquired_locks=acquired_locks,
                    task_id=resolved_task_id,
                    safe_task_id=safe_task_id,
                    book_id=book_id,
                    job_type=job_type,
                    is_refresh_existing=is_refresh_existing,
                    resolved_path=resolved_path,
                    title=title,
                    author=author,
                    copyright_policy=copyright_policy,
                    target_chapters=target_chapters,
                    mode=mode,
                    enable_track2=enable_track2,
                    force_recompute=force_recompute,
                    effective_settings=effective_settings,
                )
                self._futures.add(fut)

                def _discard_future(done_fut: Future[Any]) -> None:
                    with self._state_lock:
                        self._futures.discard(done_fut)

                fut.add_done_callback(_discard_future)
        except Exception:
            if job_written:
                try:
                    if existing_job is not None:
                        patch_compile_job(
                            self._engine,
                            resolved_task_id,
                            job_type=existing_job["job_type"],
                            target_chapters_json=existing_job["target_chapters"],
                            status=existing_job["status"],
                            mode=existing_job["mode"],
                            enable_track2=existing_job["enable_track2"],
                            agg_prompt_version=existing_job["agg_prompt_version"],
                            force_recompute=existing_job["force_recompute"],
                            total_chapters=existing_job["total_chapters"],
                            completed_chapters=existing_job["completed_chapters"],
                            error_message=existing_job["error_message"],
                            finished_at=existing_job["finished_at"],
                        )
                    else:
                        patch_compile_job(
                            self._engine,
                            resolved_task_id,
                            status="FAILED",
                            error_message="Worker failed to schedule task",
                            finished_at=utc_now(),
                        )
                except Exception:
                    logger.exception(
                        "Failed to rollback compile_jobs after submit error: task_id=%s",
                        resolved_task_id,
                    )
            self._release_locks(acquired_locks)
            raise

        return {
            "task_id": resolved_task_id,
            "book_id": book_id,
            "job_type": job_type,
            "status": "QUEUED",
            "chapter_no": (
                target_chapters[0]
                if job_type == "CHAPTER_REFRESH" and target_chapters
                else None
            ),
        }

    def _run_job(
        self,
        *,
        acquired_locks: list[tuple[str, threading.Lock]],
        task_id: str,
        safe_task_id: str,
        book_id: str,
        job_type: str,
        is_refresh_existing: bool,
        resolved_path: Path,
        title: Optional[str],
        author: Optional[str],
        copyright_policy: CopyrightPolicy,
        target_chapters: Optional[list[int]],
        mode: str,
        enable_track2: bool,
        force_recompute: bool,
        effective_settings: ProbeSettings,
    ) -> None:
        try:
            if self._shutdown_event.is_set():
                raise RuntimeError("CompileWorker shutting down")

            patch_compile_job(
                self._engine,
                task_id,
                status="RUNNING",
                mode=mode,
                enable_track2=enable_track2,
                error_message=None,
                finished_at=None,
            )

            existing_book = get_book(self._engine, book_id)
            effective_policy = (
                CopyrightPolicy(existing_book["copyright_policy"])
                if existing_book and existing_book.get("copyright_policy")
                else copyright_policy
            )

            llm_client: Optional[LLMClient] = None
            if mode == "live":
                llm_client = self._get_shared_llm_client(effective_settings)
                if not llm_client.is_configured:
                    raise RuntimeError("当前未配置有效的 LLM_API_KEY，无法执行 live 编译模式")

            parsed_book = parse_book(
                resolved_path,
                book_id=book_id,
                title=title,
                author=author,
            )
            chapters_filter = (
                set(target_chapters) if target_chapters is not None else None
            )
            if chapters_filter is not None:
                parsed_nos = {ch.chapter_no for ch in parsed_book.chapters}
                missing = sorted(chapters_filter - parsed_nos)
                if missing:
                    raise ValueError(
                        f"Requested chapter(s) not found in book: {missing}"
                    )
            selected_count = sum(
                1
                for ch in parsed_book.chapters
                if chapters_filter is None or ch.chapter_no in chapters_filter
            )
            if selected_count == 0:
                raise ValueError("Requested chapter(s) not found in book")

            job_total_cap = selected_count
            if is_refresh_existing:
                existing_job_now = get_compile_job(self._engine, task_id)
                if existing_job_now and int(existing_job_now.get("total_chapters") or 0) > 0:
                    job_total_cap = int(existing_job_now["total_chapters"])
            else:
                patch_compile_job(
                    self._engine,
                    task_id,
                    total_chapters=selected_count,
                )

            ingest_book_to_db(
                engine=self._engine,
                parsed_book=parsed_book,
                task_id=task_id,
                parser_version=effective_settings.parser_version,
                copyright_policy=effective_policy,
                chapters_filter=chapters_filter,
                preserve_existing_metadata=True,
            )

            gcemb_path = self._gcemb_dir / f"gcemb_{safe_task_id}.json"

            def _on_chapter_done(
                _chapter_res: dict[str, Any], done_count: int, _total_count: int
            ) -> None:
                try:
                    raw_completed = (
                        count_completed_chapter_tasks(self._engine, task_id)
                        if is_refresh_existing
                        else done_count
                    )
                    live_completed = min(raw_completed, max(job_total_cap, 0))
                    patch_compile_job(
                        self._engine,
                        task_id,
                        completed_chapters=live_completed,
                    )
                except Exception:
                    logger.exception(
                        "Failed to update live progress for task_id=%s", task_id
                    )

            result = run_book_compilation(
                parsed_book=parsed_book,
                engine=self._engine,
                settings=effective_settings,
                task_id=task_id,
                copyright_policy=effective_policy,
                chapters_filter=chapters_filter,
                mode=mode,
                llm_client=llm_client,
                max_rewrite_rounds=effective_settings.max_rewrite_rounds,
                force_recompute=force_recompute,
                allow_fallback=True,
                gcemb_path=gcemb_path,
                enable_track2=enable_track2,
                critic_mode=mode,
                on_chapter_done=_on_chapter_done,
                preserve_existing_metadata=True,
            )
            chapter_results = list(result.get("chapters") or [])
            if is_refresh_existing:
                all_task_chapters = get_task_summary(self._engine, task_id)
                effective_total = max(job_total_cap, len(all_task_chapters)) if job_total_cap <= 0 else job_total_cap
                completed_count = min(
                    count_completed_chapter_tasks(self._engine, task_id),
                    max(effective_total, 0),
                )
                has_degraded = any(
                    "DEGRADED" in str(ch.get("status") or "")
                    for ch in all_task_chapters
                ) or any(
                    int(item.get("degraded_count", 0)) > 0
                    or "DEGRADED" in str(item.get("status", ""))
                    for item in chapter_results
                )
            else:
                completed_count = min(len(chapter_results), max(selected_count, 0))
                has_degraded = any(
                    int(item.get("degraded_count", 0)) > 0
                    or "DEGRADED" in str(item.get("status", ""))
                    for item in chapter_results
                )
            final_status = "COMPLETED_DEGRADED" if has_degraded else "COMPLETED"
            self._notify_java_cache_evict(book_id)
            if is_refresh_existing:
                patch_compile_job(
                    self._engine,
                    task_id,
                    status=final_status,
                    mode=mode,
                    enable_track2=enable_track2,
                    completed_chapters=completed_count,
                    error_message=None,
                    finished_at=utc_now(),
                )
            else:
                patch_compile_job(
                    self._engine,
                    task_id,
                    status=final_status,
                    mode=mode,
                    enable_track2=enable_track2,
                    total_chapters=selected_count,
                    completed_chapters=completed_count,
                    error_message=None,
                    finished_at=utc_now(),
                )
        except Exception as exc:
            logger.exception(
                "Compile job failed: task_id=%s book_id=%s job_type=%s",
                task_id,
                book_id,
                job_type,
            )
            self._notify_java_cache_evict(book_id)
            try:
                patch_compile_job(
                    self._engine,
                    task_id,
                    status="FAILED",
                    error_message=sanitize_error_message(str(exc)),
                    finished_at=utc_now(),
                )
            except Exception:
                logger.exception(
                    "Failed to persist FAILED status for task_id=%s", task_id
                )
        finally:
            self._release_locks(acquired_locks)

    def shutdown(self, wait: bool = True, grace_sec: float = 2.0) -> None:
        """协同有界关闭后台线程池：短宽限等待在途任务，随后取消排队任务并释放共享 LLMClient。"""
        with self._state_lock:
            self._shutdown = True
            self._shutdown_event.set()
            executor = self._executor
            self._executor = None
            pending = list(self._futures)
            shared_llm = self._shared_llm_client
            self._shared_llm_client = None
        if wait and pending:
            futures_wait(pending, timeout=max(0.0, float(grace_sec)))
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)
        if shared_llm is not None:
            shared_llm.close()

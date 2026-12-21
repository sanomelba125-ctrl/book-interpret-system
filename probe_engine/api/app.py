# -*- coding: utf-8 -*-
"""Python AI 引擎 FastAPI 内部服务入口（仅绑定 loopback 供 Spring Boot 调用）。"""
import logging
import secrets
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional, Sequence

from fastapi import Depends, FastAPI, Header, HTTPException, status
from sqlalchemy import text
from sqlalchemy.engine import Engine

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api.schemas import (
    ChapterRefreshRequest,
    ChapterTaskStatusItem,
    CompileAcceptedResponse,
    CompileBookRequest,
    HealthResponse,
    TaskMetricsSummary,
    TaskStatusResponse,
)
from api.worker import BookBusyError, CompileWorker, TaskConflictError
from core.config import ProbeSettings, estimate_token_cost_cny, get_service_settings
from core.db import (
    build_engine,
    fail_stale_running_jobs,
    get_compile_job,
    get_task_summary,
    init_db,
)
from core.schemas import CopyrightPolicy

logger = logging.getLogger(__name__)


def _aggregate_task_metrics(chapters: list[dict[str, Any]]) -> TaskMetricsSummary:
    prompt_tokens = 0
    completion_tokens = 0
    cache_hit_tokens = 0
    estimated_cost = 0.0
    total_calls = 0
    fallback_calls = 0
    degraded_chapters = 0
    total_elapsed_ms = 0

    for ch in chapters:
        if "DEGRADED" in str(ch.get("status") or ""):
            degraded_chapters += 1
        total_elapsed_ms += int(ch.get("elapsed_ms") or 0)
        usages = ch.get("token_usage_json") or []
        if not isinstance(usages, list):
            continue
        for rec in usages:
            if not isinstance(rec, dict):
                continue
            total_calls += 1
            if rec.get("fallback_used"):
                fallback_calls += 1
            pt = int(rec.get("prompt_tokens", 0) or 0)
            ct = int(rec.get("completion_tokens", 0) or 0)
            cht = int(rec.get("cache_hit_tokens", 0) or 0)
            prompt_tokens += pt
            completion_tokens += ct
            cache_hit_tokens += cht
            rec_cost = float(rec.get("cost_cny") or 0.0)
            if rec_cost <= 0.0 and (pt > 0 or ct > 0):
                rec_cost = estimate_token_cost_cny(
                    model=str(rec.get("model") or "deepseek-flash"),
                    prompt_tokens=pt,
                    completion_tokens=ct,
                    cache_hit_tokens=cht,
                )
            estimated_cost += rec_cost

    return TaskMetricsSummary(
        total_tokens=prompt_tokens + completion_tokens,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cache_hit_tokens=cache_hit_tokens,
        estimated_cost_cny=round(estimated_cost, 6),
        total_llm_calls=total_calls,
        fallback_calls=fallback_calls,
        fallback_rate=round(fallback_calls / total_calls, 4) if total_calls else 0.0,
        degraded_chapters=degraded_chapters,
        total_elapsed_ms=total_elapsed_ms,
    )


def create_app(
    engine: Optional[Engine] = None,
    settings: Optional[ProbeSettings] = None,
    gcemb_dir: Optional[Path] = None,
    max_workers: int = 2,
    allowed_source_roots: Optional[Sequence[Path]] = None,
    worker: Optional[CompileWorker] = None,
) -> FastAPI:
    """构建 FastAPI 内部服务实例（延迟启动线程池，支持测试注入隔离引擎/白名单/Worker）。"""
    resolved_settings = settings or get_service_settings()
    owns_engine = engine is None
    resolved_engine = engine or build_engine(resolved_settings.database_url)
    owns_worker = worker is None
    resolved_worker = worker or CompileWorker(
        engine=resolved_engine,
        settings=resolved_settings,
        max_workers=max_workers,
        gcemb_dir=gcemb_dir,
        allowed_source_roots=allowed_source_roots,
        lazy_start=True,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if resolved_engine.dialect.name == "sqlite":
            init_db(resolved_engine)
        reconciled = fail_stale_running_jobs(
            resolved_engine, reason="Interrupted by service restart"
        )
        if reconciled > 0:
            logger.warning(
                "Reconciled %d stale QUEUED/RUNNING compile job(s) to FAILED on startup",
                reconciled,
            )
        resolved_worker.start()
        try:
            yield
        finally:
            if owns_worker:
                resolved_worker.shutdown(wait=True)
            if owns_engine:
                resolved_engine.dispose()

    fastapi_app = FastAPI(
        title="Bishe Book Interpretation AI Engine",
        version="2.0.0",
        docs_url="/internal/docs" if resolved_settings.allow_insecure_no_token else None,
        redoc_url=None,
        openapi_url=(
            "/internal/openapi.json"
            if resolved_settings.allow_insecure_no_token
            else None
        ),
        lifespan=lifespan,
    )
    fastapi_app.state.engine = resolved_engine
    fastapi_app.state.settings = resolved_settings
    fastapi_app.state.worker = resolved_worker

    def verify_internal_token(
        x_internal_token: Optional[str] = Header(
            default=None, alias="X-Internal-Token"
        ),
    ) -> None:
        expected = (resolved_settings.internal_api_token or "").strip()
        if not expected:
            if resolved_settings.allow_insecure_no_token:
                return
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="INTERNAL_API_TOKEN is not configured; refusing internal request",
            )
        if not x_internal_token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing X-Internal-Token",
            )
        try:
            provided_bytes = x_internal_token.encode("utf-8")
            expected_bytes = expected.encode("utf-8")
        except UnicodeEncodeError:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing X-Internal-Token",
            ) from None
        if not secrets.compare_digest(provided_bytes, expected_bytes):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing X-Internal-Token",
            )

    @fastapi_app.get("/internal/v1/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        db_ok = False
        try:
            with resolved_engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            db_ok = True
        except Exception:
            db_ok = False
        llm_key = resolved_settings.llm_api_key or ""
        llm_configured = bool(llm_key and "replace" not in llm_key.lower())
        return HealthResponse(
            status="ok" if db_ok else "degraded",
            db_dialect=resolved_engine.dialect.name,
            db_ok=db_ok,
            llm_configured=llm_configured,
            llm_gen_model=resolved_settings.llm_gen_model,
            llm_eval_model=resolved_settings.llm_eval_model,
            embedding_provider=resolved_settings.embedding_provider,
            active_jobs=resolved_worker.active_jobs,
        )

    @fastapi_app.post(
        "/internal/v1/compile/book",
        response_model=CompileAcceptedResponse,
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(verify_internal_token)],
    )
    def compile_book(req: CompileBookRequest) -> CompileAcceptedResponse:
        try:
            accepted = resolved_worker.submit_job(
                book_id=req.book_id,
                source_path=req.source_path,
                job_type="BOOK_COMPILE",
                copyright_policy=CopyrightPolicy(req.copyright_policy),
                mode=req.mode,
                enable_track2=req.enable_track2,
                force_recompute=req.force_recompute,
                task_id=req.task_id,
                title=req.title,
                author=req.author,
                chapters=req.chapters,
                agg_prompt_version=req.agg_prompt_version,
                max_rewrite_rounds=req.max_rewrite_rounds,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        except (BookBusyError, TaskConflictError) as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=str(exc)
            ) from exc
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
            ) from exc
        return CompileAcceptedResponse(**accepted)

    @fastapi_app.post(
        "/internal/v1/compile/chapter/refresh",
        response_model=CompileAcceptedResponse,
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(verify_internal_token)],
    )
    def refresh_chapter(req: ChapterRefreshRequest) -> CompileAcceptedResponse:
        try:
            accepted = resolved_worker.submit_job(
                book_id=req.book_id,
                source_path=req.source_path,
                job_type="CHAPTER_REFRESH",
                copyright_policy=CopyrightPolicy(req.copyright_policy),
                mode=req.mode,
                enable_track2=req.enable_track2,
                force_recompute=req.force_recompute,
                task_id=req.task_id,
                title=req.title,
                author=req.author,
                chapters=[req.chapter_no],
                agg_prompt_version=req.agg_prompt_version,
                max_rewrite_rounds=req.max_rewrite_rounds,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        except (BookBusyError, TaskConflictError) as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=str(exc)
            ) from exc
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
            ) from exc
        return CompileAcceptedResponse(**accepted)

    @fastapi_app.get(
        "/internal/v1/tasks/{task_id}",
        response_model=TaskStatusResponse,
        dependencies=[Depends(verify_internal_token)],
    )
    def get_task_status(task_id: str) -> TaskStatusResponse:
        job = get_compile_job(resolved_engine, task_id)
        if job is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Task '{task_id}' not found",
            )
        chapters = get_task_summary(resolved_engine, task_id)
        metrics = _aggregate_task_metrics(chapters)
        return TaskStatusResponse(
            **job,
            chapters=[ChapterTaskStatusItem(**ch) for ch in chapters],
            metrics=metrics,
        )

    return fastapi_app


_LAZY_APP: Optional[FastAPI] = None


def __getattr__(name: str) -> Any:
    """按需懒加载默认 app，避免导入 api.app 时触发 .env.docker 读取、建引擎或起线程池。"""
    global _LAZY_APP
    if name == "app":
        if _LAZY_APP is None:
            _LAZY_APP = create_app()
        return _LAZY_APP
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if __name__ == "__main__":
    import uvicorn

    cfg = get_service_settings()
    uvicorn.run(create_app(settings=cfg), host=cfg.api_host, port=cfg.api_port, reload=False)

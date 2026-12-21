# -*- coding: utf-8 -*-
"""FastAPI 内部服务请求与响应契约（Pydantic v2）。"""
import re
from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from core.schemas import CopyrightPolicy

_BOOK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def _validate_book_id_value(v: str) -> str:
    cleaned = (v or "").strip()
    if not cleaned:
        raise ValueError("book_id 不能为空或仅包含空白字符")
    if not _BOOK_ID_RE.match(cleaned):
        raise ValueError("book_id 仅允许字母、数字、下划线、点或短横线，且须以字母或数字开头")
    return cleaned


def _validate_optional_task_id(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    cleaned = v.strip()
    if not cleaned:
        raise ValueError("task_id 不能为空白字符")
    return cleaned


class CompileBookRequest(BaseModel):
    """整书或指定章节异步编译请求。"""

    task_id: Optional[str] = Field(default=None, max_length=64)
    book_id: str = Field(min_length=1, max_length=64)
    source_path: str = Field(min_length=1, max_length=512)
    title: Optional[str] = Field(default=None, max_length=255)
    author: Optional[str] = Field(default=None, max_length=128)
    copyright_policy: CopyrightPolicy = CopyrightPolicy.RESTRICTED_SANDBOX
    chapters: Optional[list[int]] = None
    mode: Literal["offline", "live"] = "offline"
    enable_track2: bool = True
    force_recompute: bool = False
    agg_prompt_version: Optional[str] = Field(default=None, max_length=64)
    max_rewrite_rounds: Optional[int] = Field(default=None, ge=0, le=5)

    @field_validator("book_id")
    @classmethod
    def _check_book_id(cls, v: str) -> str:
        return _validate_book_id_value(v)

    @field_validator("task_id")
    @classmethod
    def _check_task_id(cls, v: Optional[str]) -> Optional[str]:
        return _validate_optional_task_id(v)


class ChapterRefreshRequest(BaseModel):
    """单章或 agg_prompt_version 增量刷新请求。"""

    task_id: str = Field(min_length=1, max_length=64)
    book_id: str = Field(min_length=1, max_length=64)
    source_path: str = Field(min_length=1, max_length=512)
    chapter_no: int = Field(ge=1)
    title: Optional[str] = Field(default=None, max_length=255)
    author: Optional[str] = Field(default=None, max_length=128)
    copyright_policy: CopyrightPolicy = CopyrightPolicy.RESTRICTED_SANDBOX
    mode: Literal["offline", "live"] = "offline"
    enable_track2: bool = True
    force_recompute: bool = False
    agg_prompt_version: Optional[str] = Field(default=None, max_length=64)
    max_rewrite_rounds: Optional[int] = Field(default=None, ge=0, le=5)

    @field_validator("book_id")
    @classmethod
    def _check_book_id(cls, v: str) -> str:
        return _validate_book_id_value(v)

    @field_validator("task_id")
    @classmethod
    def _check_task_id(cls, v: str) -> str:
        cleaned = _validate_optional_task_id(v)
        assert cleaned is not None
        return cleaned


class CompileAcceptedResponse(BaseModel):
    """异步任务受理响应（HTTP 202）。"""

    task_id: str
    book_id: str
    job_type: str
    status: str
    chapter_no: Optional[int] = None


class ChapterTaskStatusItem(BaseModel):
    """单章编译状态与四级哈希明细。"""

    task_id: str
    book_id: str
    chapter_no: int
    status: str
    key_parse: str = ""
    key_gen: str = ""
    key_eval: str = ""
    key_agg: str = ""
    faithfulness_score: Optional[float] = None
    completeness_score: Optional[float] = None
    conciseness_ratio: Optional[float] = None
    rewrite_rounds: int = 0
    token_usage_json: Optional[list[dict[str, Any]]] = None
    elapsed_ms: int = 0


class TaskMetricsSummary(BaseModel):
    """任务级 Token、费用、降级率与耗时聚合指标。"""

    total_tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_hit_tokens: int = 0
    estimated_cost_cny: float = 0.0
    total_llm_calls: int = 0
    fallback_calls: int = 0
    fallback_rate: float = 0.0
    degraded_chapters: int = 0
    total_elapsed_ms: int = 0


class TaskStatusResponse(BaseModel):
    """作业详情、章节进度与聚合指标响应。"""

    task_id: str
    book_id: str
    job_type: str
    target_chapters: Optional[list[int]] = None
    status: str
    mode: str
    enable_track2: bool
    agg_prompt_version: str = ""
    force_recompute: bool = False
    total_chapters: int = 0
    completed_chapters: int = 0
    error_message: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    chapters: list[ChapterTaskStatusItem] = Field(default_factory=list)
    metrics: TaskMetricsSummary = Field(default_factory=TaskMetricsSummary)


class HealthResponse(BaseModel):
    """脱敏健康检查响应（严禁包含任何密钥、口令或原始连接串）。"""

    status: str
    db_dialect: str
    db_ok: bool
    llm_configured: bool
    llm_gen_model: str
    llm_eval_model: str
    embedding_provider: str
    active_jobs: int

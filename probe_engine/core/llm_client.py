# -*- coding: utf-8 -*-
"""高容错 OpenAI 兼容大模型客户端：SSE 流式保活、最大思考配置、429 退避、JSON 修复与可选降级。"""
import logging
import random
import re
import threading
import time
from typing import Any, Optional, Type, TypeVar

import httpx
import json_repair
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    BadRequestError,
    OpenAI,
    RateLimitError,
)
from pydantic import BaseModel, ValidationError

from core.config import estimate_token_cost_cny
from core.schemas import TokenUsageRecord

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
UNCLOSED_THINK_RE = re.compile(r"<think>.*$", re.IGNORECASE | re.DOTALL)
FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)
CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class EmptyLLMContentError(RuntimeError):
    """模型返回空正文（常见于思考耗尽 max_tokens 或流中途截断）。"""


def _extract_balanced_json(txt: str) -> Optional[str]:
    """扫描字符串提取首个成对平衡的 JSON 对象或数组（正确忽略字符串字面量内的括号）。"""
    start_idx = -1
    open_ch = ""
    close_ch = ""
    for i, ch in enumerate(txt):
        if ch == "{":
            start_idx, open_ch, close_ch = i, "{", "}"
            break
        if ch == "[":
            start_idx, open_ch, close_ch = i, "[", "]"
            break
    if start_idx < 0:
        return None

    depth = 0
    in_string = False
    escaped = False
    for idx in range(start_idx, len(txt)):
        ch = txt[idx]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return txt[start_idx : idx + 1].strip()
    # 未闭合时返回从起点到末尾的片段，留给 json_repair 兜底修复
    return txt[start_idx:].strip()


def strip_json_fence(raw_text: str) -> str:
    txt = THINK_BLOCK_RE.sub("", raw_text or "")
    # 剥离残留未闭合的 <think>... 块或孤立的 </think> 前缀
    if "</think>" in txt.lower():
        parts = re.split(r"</think>", txt, flags=re.IGNORECASE)
        txt = parts[-1]
    txt = UNCLOSED_THINK_RE.sub("", txt).strip()
    if not txt:
        return ""

    if txt.startswith("```"):
        txt = CODE_FENCE_RE.sub("", txt).strip()
    else:
        fence_m = FENCED_JSON_RE.search(txt)
        if fence_m and fence_m.group(1).strip():
            txt = fence_m.group(1).strip()

    if not txt:
        return ""
    if txt[0] in ("{", "["):
        balanced = _extract_balanced_json(txt)
        return balanced if balanced is not None else txt
    balanced = _extract_balanced_json(txt)
    if balanced is not None:
        return balanced
    return txt


def _extract_usage_counts(usage: Any) -> tuple[int, int, int]:
    if usage is None:
        return 0, 0, 0
    prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
    completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
    direct_hit = getattr(usage, "prompt_cache_hit_tokens", None)
    if direct_hit is not None:
        cache_hit = int(direct_hit or 0)
    else:
        details = getattr(usage, "prompt_tokens_details", None)
        cache_hit = int(getattr(details, "cached_tokens", 0) or 0) if details else 0
    return prompt_tokens, completion_tokens, cache_hit


def _build_openai_timeout(connect_sec: float, read_sec: float) -> Any:
    """兼容 openai 3.x (httpx2) 与 openai 1.x/2.x (httpx) 的分离连接/读取超时对象。"""
    try:
        from openai import Timeout as OpenAITimeout  # type: ignore[attr-defined]

        return OpenAITimeout(read_sec, connect=connect_sec)
    except Exception:
        pass
    try:
        import httpx2  # type: ignore[import-not-found]

        return httpx2.Timeout(read_sec, connect=connect_sec)
    except Exception:
        return httpx.Timeout(read_sec, connect=connect_sec)


class LLMClient:
    """面向高限流/慢响应免费网关的流式与重试容错封装（线程安全）。"""

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://token.sensenova.cn/v1",
        default_model: str = "deepseek-flash",
        reasoning_effort: str = "max",
        max_tokens: int = 16384,
        use_stream: bool = True,
        connect_timeout_sec: float = 15.0,
        read_timeout_sec: float = 90.0,
        max_stream_sec: float = 120.0,
        max_retries: int = 6,
        min_interval_sec: float = 1.5,
        fallback_models: Optional[list[str]] = None,
        client: Optional[Any] = None,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url
        self.default_model = default_model
        self.reasoning_effort = reasoning_effort
        self.max_tokens = max_tokens
        self.use_stream = use_stream
        self.connect_timeout_sec = connect_timeout_sec
        self.read_timeout_sec = read_timeout_sec
        self.max_stream_sec = max_stream_sec
        self.max_retries = max(1, max_retries)
        self.min_interval_sec = max(0.0, min_interval_sec)
        self.fallback_models = list(fallback_models or [])
        self._lock = threading.Lock()
        self._client = client
        self._owns_client = client is None
        self._last_call_ts = 0.0
        self._model_cooldown_until: dict[str, float] = {}

    @property
    def is_configured(self) -> bool:
        with self._lock:
            if self._client is not None:
                return True
        return bool(self.api_key and "replace" not in self.api_key.lower())

    def _get_client(self) -> Any:
        with self._lock:
            if self._client is None:
                self._client = OpenAI(
                    api_key=self.api_key,
                    base_url=self.base_url,
                    timeout=_build_openai_timeout(
                        self.connect_timeout_sec,
                        self.read_timeout_sec,
                    ),
                    max_retries=0,
                )
                self._owns_client = True
            return self._client

    def close(self) -> None:
        """关闭内部 OpenAI / httpx 连接池（仅关闭本实例创建的客户端）。"""
        with self._lock:
            client = self._client
            owns = self._owns_client
            if owns:
                self._client = None
        if owns and client is not None:
            close_fn = getattr(client, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    logger.debug("Ignoring error while closing LLMClient httpx pool", exc_info=True)

    def _pace_request(self) -> None:
        if self.min_interval_sec <= 0:
            return
        with self._lock:
            if self._client is not None and not isinstance(self._client, OpenAI):
                return
            now = time.monotonic()
            wait_s = self.min_interval_sec - (now - self._last_call_ts)
            if wait_s > 0:
                self._last_call_ts = now + wait_s
            else:
                self._last_call_ts = now
                wait_s = 0.0
        if wait_s > 0:
            time.sleep(wait_s)

    def _mark_call_ts(self) -> None:
        now = time.monotonic()
        with self._lock:
            if now > self._last_call_ts:
                self._last_call_ts = now

    def _compute_backoff(self, exc: Exception, attempt: int) -> float:
        if isinstance(exc, RateLimitError):
            resp = getattr(exc, "response", None)
            if resp is not None:
                ra = resp.headers.get("retry-after") or resp.headers.get("Retry-After")
                if ra:
                    try:
                        return min(60.0, max(1.0, float(ra)))
                    except ValueError:
                        pass
            base = min(32.0, 3.0 * (2 ** (attempt - 1)))
            return base + random.uniform(0.3, 1.5)
        base = min(16.0, 1.5 * (2 ** (attempt - 1)))
        return base + random.uniform(0.1, 0.8)

    def _call_once(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        include_effort: bool,
        include_temp: bool,
        reasoning_effort: Optional[str] = None,
        max_tokens: Optional[int] = None,
    ) -> tuple[str, int, Any, float]:
        client = self._get_client()
        effective_effort = (
            self.reasoning_effort if reasoning_effort is None else reasoning_effort
        ).strip()
        effective_max_tokens = (
            self.max_tokens if max_tokens is None else max_tokens
        )
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "max_tokens": effective_max_tokens,
        }
        if include_temp:
            kwargs["temperature"] = temperature
        if include_effort and effective_effort and effective_effort.lower() != "none":
            kwargs["reasoning_effort"] = effective_effort

        t0 = time.perf_counter()
        if self.use_stream:
            kwargs["stream"] = True
            kwargs["stream_options"] = {"include_usage": True}

        resp = client.chat.completions.create(**kwargs)

        # 兼容非流式返回值（包含测试 mock 或未启用 stream）
        if hasattr(resp, "choices"):
            choices = getattr(resp, "choices", None) or []
            if not choices:
                raise EmptyLLMContentError(f"模型 {model} 返回空 choices 列表")
            msg = choices[0].message
            content = getattr(msg, "content", "") or ""
            reasoning_txt = (
                getattr(msg, "reasoning_content", None)
                or getattr(msg, "reasoning", None)
                or ""
            )
            if not content.strip():
                raise EmptyLLMContentError(
                    f"模型 {model} 返回空正文（non-stream, reasoning_chars={len(reasoning_txt)}）"
                )
            ttft_ms = round((time.perf_counter() - t0) * 1000, 2)
            return content, len(reasoning_txt), getattr(resp, "usage", None), ttft_ms

        # SSE 流式逐片拼接
        content_parts: list[str] = []
        reasoning_chars = 0
        usage_obj: Any = None
        ttft_ms = 0.0
        finish_reason: Optional[str] = None

        try:
            for chunk in resp:
                if (time.perf_counter() - t0) > self.max_stream_sec:
                    raise TimeoutError(
                        f"模型 {model} 流式响应超过总耗时上限 {self.max_stream_sec}s"
                    )
                if getattr(chunk, "usage", None) is not None:
                    usage_obj = chunk.usage
                choices = getattr(chunk, "choices", None)
                if not choices:
                    continue
                choice = choices[0]
                delta = getattr(choice, "delta", None)
                if delta is not None:
                    rc = (
                        getattr(delta, "reasoning_content", None)
                        or getattr(delta, "reasoning", None)
                        or ""
                    )
                    if rc:
                        if ttft_ms == 0.0:
                            ttft_ms = round((time.perf_counter() - t0) * 1000, 2)
                        reasoning_chars += len(rc)
                    txt = getattr(delta, "content", None) or ""
                    if txt:
                        if ttft_ms == 0.0:
                            ttft_ms = round((time.perf_counter() - t0) * 1000, 2)
                        content_parts.append(txt)
                fr = getattr(choice, "finish_reason", None)
                if fr:
                    finish_reason = fr
        finally:
            close_fn = getattr(resp, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

        full_content = "".join(content_parts)
        if not full_content.strip():
            raise EmptyLLMContentError(
                f"模型 {model} 返回空正文（finish_reason={finish_reason}, reasoning_chars={reasoning_chars}）"
            )
        return full_content, reasoning_chars, usage_obj, ttft_ms

    def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Type[T],
        model: Optional[str] = None,
        stage: str = "llm",
        temperature: float = 0.1,
        allow_fallback: bool = True,
        reasoning_effort: Optional[str] = None,
        max_tokens: Optional[int] = None,
    ) -> tuple[T, TokenUsageRecord]:
        effective_effort = (
            self.reasoning_effort if reasoning_effort is None else reasoning_effort
        ).strip()
        effective_max_tokens = self.max_tokens if max_tokens is None else max_tokens
        primary_model = model or self.default_model
        candidates = [primary_model]
        if allow_fallback:
            for fb in self.fallback_models:
                if fb and fb not in candidates:
                    candidates.append(fb)

        total_attempts = 0
        last_exc: Optional[Exception] = None
        now_mono = time.monotonic()

        # 若主模型处于 429 冷却期且允许降级，把备选模型排到前面，但保留主模型在末尾兜底
        ordered_candidates = list(candidates)
        if allow_fallback and len(candidates) > 1:
            with self._lock:
                cooldown_snapshot = dict(self._model_cooldown_until)
            ready = [m for m in candidates if now_mono >= cooldown_snapshot.get(m, 0.0)]
            cooling = [m for m in candidates if m not in ready]
            if ready:
                ordered_candidates = ready + cooling

        for target_model in ordered_candidates:
            is_fallback = target_model != primary_model
            include_effort = True
            include_temp = True
            attempt = 1

            while attempt <= self.max_retries:
                total_attempts += 1
                self._pace_request()
                t_call0 = time.perf_counter()
                try:
                    content, reasoning_chars, usage, ttft_ms = self._call_once(
                        model=target_model,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        temperature=temperature,
                        include_effort=include_effort,
                        include_temp=include_temp,
                        reasoning_effort=effective_effort,
                        max_tokens=effective_max_tokens,
                    )
                    self._mark_call_ts()
                    with self._lock:
                        self._model_cooldown_until.pop(target_model, None)

                    cleaned = strip_json_fence(content)
                    if not cleaned:
                        raise EmptyLLMContentError(
                            f"模型 {target_model} 剥离思考块后正文为空"
                        )
                    repaired_obj = json_repair.loads(cleaned)
                    if not isinstance(repaired_obj, (dict, list)):
                        raise ValueError(
                            f"模型 {target_model} JSON 修复结果非对象或数组: {type(repaired_obj).__name__}"
                        )
                    parsed = response_model.model_validate(repaired_obj)

                    prompt_tokens, completion_tokens, cache_hit = _extract_usage_counts(usage)
                    cost = estimate_token_cost_cny(
                        model=target_model,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        cache_hit_tokens=cache_hit,
                    )
                    elapsed_ms = round((time.perf_counter() - t_call0) * 1000, 2)
                    record = TokenUsageRecord(
                        stage=stage,
                        model=target_model,
                        prompt_tokens=prompt_tokens,
                        cache_hit_tokens=cache_hit,
                        completion_tokens=completion_tokens,
                        cost_cny=cost,
                        reasoning_chars=reasoning_chars,
                        attempts=total_attempts,
                        elapsed_ms=elapsed_ms,
                        ttft_ms=ttft_ms,
                        fallback_used=is_fallback,
                    )
                    logger.info(
                        "[LLMClient] OK stage=%s model=%s effort=%s elapsed=%.2fms ttft=%.2fms reasoning=%dc tokens=%d/%d",
                        stage,
                        target_model,
                        effective_effort,
                        elapsed_ms,
                        ttft_ms,
                        reasoning_chars,
                        prompt_tokens,
                        completion_tokens,
                    )
                    return parsed, record

                except BadRequestError as exc:
                    self._mark_call_ts()
                    last_exc = exc
                    msg_low = str(exc).lower()
                    if "reasoning_effort" in msg_low and include_effort:
                        include_effort = False
                        continue
                    if "temperature" in msg_low and include_temp:
                        include_temp = False
                        continue
                    break

                except (
                    RateLimitError,
                    APITimeoutError,
                    APIConnectionError,
                    APIStatusError,
                    TimeoutError,
                    EmptyLLMContentError,
                    ValidationError,
                    ValueError,
                ) as exc:
                    self._mark_call_ts()
                    last_exc = exc
                    if isinstance(exc, APIStatusError) and exc.status_code < 500 and exc.status_code != 429:
                        break
                    if attempt < self.max_retries:
                        wait_s = self._compute_backoff(exc, attempt)
                        logger.warning(
                            "[LLMClient] stage=%s model=%s attempt=%d/%d err=%s -> retry in %.1fs",
                            stage,
                            target_model,
                            attempt,
                            self.max_retries,
                            type(exc).__name__,
                            wait_s,
                        )
                        time.sleep(wait_s)
                        attempt += 1
                        continue
                    if isinstance(exc, RateLimitError) and allow_fallback and len(candidates) > 1:
                        with self._lock:
                            self._model_cooldown_until[target_model] = time.monotonic() + 60.0
                        logger.warning(
                            "[LLMClient] model=%s 连续 429，进入 60s 冷却并切换备选模型",
                            target_model,
                        )
                    elif (
                        isinstance(exc, (TimeoutError, APITimeoutError))
                        and allow_fallback
                        and len(candidates) > 1
                    ):
                        with self._lock:
                            self._model_cooldown_until[target_model] = time.monotonic() + 45.0
                        logger.warning(
                            "[LLMClient] model=%s 连续超时，进入 45s 冷却并切换备选模型",
                            target_model,
                        )
                    break

        assert last_exc is not None
        raise last_exc

# -*- coding: utf-8 -*-
"""Python AI 引擎 FastAPI 异步服务包（延迟加载默认 app，避免导入即建库/起线程池）。"""
from typing import Any

from api.app import create_app

__all__ = ["app", "create_app"]


def __getattr__(name: str) -> Any:
    if name == "app":
        from api import app as app_module

        return app_module.app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

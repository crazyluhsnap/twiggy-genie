"""Uniform tool errors: services raise ToolError, `guarded` converts it to a typed ok=False result."""
from __future__ import annotations

import functools
from typing import Any

from .schemas import ErrorInfo


class ToolError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details


def guarded(model):
    """Decorator: run the service function; map ToolError -> model(ok=False, error=...)."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a, **k):
            try:
                return fn(*a, **k)
            except ToolError as e:
                return model(ok=False, error=ErrorInfo(code=e.code, message=e.message, details=e.details))
        return wrapper
    return deco


def to_int(v, name: str, default: int | None = None, lo: int | None = None, hi: int | None = None) -> int | None:
    if v is None:
        return default
    try:
        if isinstance(v, bool):
            raise ValueError
        iv = int(float(v))
    except (TypeError, ValueError):
        raise ToolError("invalid_argument", f"{name} must be a number")
    if lo is not None and iv < lo:
        raise ToolError("invalid_argument", f"{name} must be at least {lo}")
    if hi is not None and iv > hi:
        raise ToolError("invalid_argument", f"{name} must be at most {hi}")
    return iv

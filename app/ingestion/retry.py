"""Generic retry/backoff wrapper (§7 신뢰성 가드: 재시도·예외).

A call that still fails after max_attempts raises `ToolFailure` — callers map
this to 'undetermined/conflict', never to a silently defaulted value.
"""

from __future__ import annotations

import time
from functools import wraps
from typing import Callable, TypeVar

T = TypeVar("T")


class ToolFailure(Exception):
    pass


def with_retry(max_attempts: int = 3, base_delay: float = 1.0) -> Callable:
    def decorator(fn: Callable[..., T]) -> Callable[..., T]:
        @wraps(fn)
        def wrapper(*args, **kwargs) -> T:
            last_exc: Exception | None = None
            for attempt in range(max_attempts):
                try:
                    return fn(*args, **kwargs)
                except Exception as exc:  # noqa: BLE001 — intentionally broad, see module docstring
                    last_exc = exc
                    if attempt < max_attempts - 1:
                        time.sleep(base_delay * (2**attempt))
            raise ToolFailure(f"{fn.__name__} failed after {max_attempts} attempts: {last_exc}") from last_exc

        return wrapper

    return decorator

"""Token-bucket limiter shared by every external data client (§7 신뢰성 가드:
접근·예산 — EDGAR/OpenDART UA·초당 10회 준수)."""

from __future__ import annotations

import threading
import time


class RateLimiter:
    def __init__(self, max_per_second: float) -> None:
        self._min_interval = 1.0 / max_per_second
        self._lock = threading.Lock()
        self._last_call = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_call
            if elapsed < self._min_interval:
                time.sleep(self._min_interval - elapsed)
            self._last_call = time.monotonic()

"""Server-wide cost/concurrency guard — separate from the per-case $3/12-call/240s
budget enforced inside the agent graph (app/orchestration/budget.py). This guard
protects the server itself and applies regardless of whether Basic Auth is on
(승인된 계획 §4/§8). Used by the case-creation endpoint (built in Phase 1+)."""

from __future__ import annotations

import asyncio
import datetime
from contextlib import asynccontextmanager

from app.config import get_settings
from app.ledger.repo import add_daily_cost_usd, get_daily_cost_usd

_concurrency_semaphore: asyncio.Semaphore | None = None


def _get_semaphore() -> asyncio.Semaphore:
    global _concurrency_semaphore
    if _concurrency_semaphore is None:
        settings = get_settings()
        _concurrency_semaphore = asyncio.Semaphore(settings.global_max_concurrent_cases)
    return _concurrency_semaphore


class DailyBudgetExceeded(Exception):
    pass


class TooManyConcurrentCases(Exception):
    pass


def _today() -> str:
    # 2026-12-14 — 기록부(repo.add_daily_cost_usd)는 UTC 기준으로 쓰는데
    # 여기만 로컬 타임존이었다. 개발 PC(KST)와 컨테이너(UTC)에서 하루
    # 경계가 9시간 어긋나, 예산 리셋 시점이 환경마다 달라졌다.
    return datetime.datetime.now(datetime.timezone.utc).date().isoformat()


def check_daily_budget() -> None:
    settings = get_settings()
    spent = get_daily_cost_usd(_today())
    if spent >= settings.global_daily_budget_usd:
        raise DailyBudgetExceeded(
            f"일일 예산 ${settings.global_daily_budget_usd} 초과 (현재 ${spent:.2f}) — "
            "신규 케이스 실행을 거절합니다."
        )


def record_cost(cost_usd: float) -> None:
    add_daily_cost_usd(_today(), cost_usd)


@asynccontextmanager
async def guarded_case_slot():
    """Acquire a concurrency slot for one case run; raises immediately (no
    queueing) if the server-wide cap is already saturated or the daily budget
    is spent — callers map this to HTTP 429."""
    check_daily_budget()
    semaphore = _get_semaphore()
    if semaphore.locked():
        raise TooManyConcurrentCases("동시 실행 중인 케이스 수가 상한에 도달했습니다.")
    async with semaphore:
        yield

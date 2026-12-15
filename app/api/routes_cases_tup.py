"""Tupperware Brands(TUP) 전용 공개 API — 국도화학과 같은 단순 동기 실행
엔드포인트(승인 인터럽트 없음). `app/orchestration/case_pipeline_tup.py`를
그대로 노출한다 — 큐레이션된 단일 사례(FY2022 10-K)와 그 반증 탐색
(falsify_conclusion, RRX의 find_latest_subsequent_filing과 동일한 공통
함수 재사용) 둘 다 재현 가능.

fixture_key는 의도적으로 이 스키마에 없음 — 기존 공개 API와 동일한
신뢰성 정책(공개 데모가 항상 실제 조회를 한다는 보증을 지킴)."""

from __future__ import annotations

import dataclasses
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict

from app.api.global_guard import DailyBudgetExceeded, TooManyConcurrentCases, guarded_case_slot, record_cost
from app.api.serialization import desensitize_case_result
from app.auth.service import require_csrf_header
from app.llm.fixture_client import FixtureNotFound
from app.orchestration.case_pipeline_tup import run_tupperware_case, run_tupperware_falsify

router = APIRouter(prefix="/api/cases/tup", tags=["cases-tup"])


class CaseRunRequestTup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    as_of: date  # "10-K 접수 바로 다음" 등 — 2023-10-13(접수일) 이후여야 그 10-K가 조회됨
    tau: float = 0.0


class CaseFalsifyRequestTup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    as_of: date  # 반증 탐색 시점("오늘") — 원 사례의 as_of보다 뒤여야 후속 10-Q가 잡힘
    tau: float = 0.0


@router.post("/run")
async def run_case_tup_endpoint(request: CaseRunRequestTup, http_request: Request) -> dict:
    # 2026-12-10 — 공개 큐레이션 데모(로그인 불필요)라 CSRF 검사가 빠져
    # 있었다 — 실제 EDGAR·Claude 호출 비용이 드는 엔드포인트라 추가.
    require_csrf_header(http_request)
    try:
        async with guarded_case_slot():
            result = await run_in_threadpool(run_tupperware_case, request.as_of, request.tau)
    except TooManyConcurrentCases as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except DailyBudgetExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except FixtureNotFound as exc:
        raise HTTPException(status_code=503, detail=f"서버에 Claude API 키가 설정되지 않았습니다: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    record_cost(result.cost_usd)
    return desensitize_case_result(dataclasses.asdict(result))


@router.post("/falsify")
async def falsify_case_tup_endpoint(request: CaseFalsifyRequestTup, http_request: Request) -> dict:
    """원 사례(FY2022 10-K)를 먼저 다시 실행한 뒤(상태 저장이 없으므로
    매번 재실행 — 비용은 $0, 정규식 경로라 실제로 저렴함) 그 결과를 기준으로
    반증을 탐색한다."""
    require_csrf_header(http_request)
    try:
        async with guarded_case_slot():
            base = await run_in_threadpool(run_tupperware_case, date(2023, 10, 16), request.tau)
            falsify_result = await run_in_threadpool(run_tupperware_falsify, base, request.as_of)
    except TooManyConcurrentCases as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except DailyBudgetExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except FixtureNotFound as exc:
        raise HTTPException(status_code=503, detail=f"서버에 Claude API 키가 설정되지 않았습니다: {exc}") from exc

    # 2026-12-14 — base 재실행 비용이 빠져 있었다(KR 라우트는 둘 다 합산).
        # 전역 일일 예산 가드가 실제 지출을 과소 집계해 상한을 넘길 수 있었다.
        record_cost(base.cost_usd + falsify_result.cost_usd)
    base_dict = desensitize_case_result(dataclasses.asdict(base))
    falsify_dict = desensitize_case_result(dataclasses.asdict(falsify_result))
    return {"base": base_dict, "falsify": falsify_dict}

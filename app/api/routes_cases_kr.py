"""OpenDART 국내 발행사 파이프라인의 공개 API — 미국 LangGraph HITL
흐름(`routes_cases.py`)과 별개의 단순 동기 실행/결과 엔드포인트. 공시
조회 → 근거 추출·저장 → 기존 솔버 → 결과를 한 번의 호출로 끝까지 실행한다
(승인 인터럽트 없음 — 국내 1곳 연동은 조사할 미확인 변수가 신용한도
1개뿐이라 HITL이 필요한 범위가 아님).

fixture_key는 의도적으로 이 스키마에 없음 — 기존 `/api/cases/run`과 동일한
신뢰성 정책(공개 데모가 항상 실제 Claude를 호출한다는 보증을 지킴).

큐레이션 범위: 국도화학(KukDo Chemical, KOSPI 007690) 1곳으로 의도적으로
고정돼 있다(`_ALLOWED_STOCK_CODES`) — FY2023 사업보고서(DART 접수번호
20240307000864)에 D(유동성장기부채)·현금·신용한도(원화대출한도 약정한도/
사용액) 근거가 모두 실제로 확인됨(docs/WALKTHROUGH.md 참고). 2026-12-13 실제
OpenDART 키로 재검증 완료(이 문단은 그 전에 쓰여진 채 남아있던 것이라
갱신 — 과거엔 fixture로만 검증된 상태였음).

**임의의 한국 발행사**(이 1곳이 아닌 다른 종목코드)를 실행하려면 이
엔드포인트가 아니라 `routes_cases.py`의 `POST /api/cases`에
`market="kr-dart"`를 넘기는 일반 경로를 쓴다(HITL 승인 포함, "새 발행사
분석" 탭이 호출하는 경로가 이쪽) — 이 둘은 통합돼 있지 않고 의도적으로
분리된 두 경로다: 여기는 "국도화학 큐레이션 데모 전용 지름길", 저쪽은
"모든 발행사 공통 일반 경로". 둘 중 하나로 합치는 리팩터링은 하지
않았다(국도화학 데모만 건드리는 변경의 위험 대비 이득이 낮다고 판단).
"""

from __future__ import annotations

import dataclasses
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict

from app.api.global_guard import DailyBudgetExceeded, TooManyConcurrentCases, guarded_case_slot, record_cost
from app.api.serialization import desensitize_case_result
from app.auth.service import require_csrf_header
from app.ingestion.opendart_client import AsOfViolation, OpenDartKeyMissing
from app.llm.fixture_client import FixtureNotFound
from app.orchestration.case_pipeline_kr import run_case_kr, run_case_kr_falsify

router = APIRouter(prefix="/api/cases/kr", tags=["cases-kr"])

_ALLOWED_STOCK_CODES: set[str] = {"007690"}  # 국도화학

_DEFAULT_BSNS_YEAR = "2023"
_DEFAULT_REPRT_CODE = "11011"  # 사업보고서(연간)
_DEFAULT_FS_DIV = "CFS"  # 연결
# /falsify 전용 — Tupperware의 /falsify(routes_cases_tup.py)와 동일 설계:
# 상태 저장이 없으므로 원 사례를 큐레이션된 고정 as_of로 매번 재실행한
# 뒤(비용 $0 — 정규식 경로) 그 결과를 기준으로 반증을 탐색한다. 요청의
# as_of는 반증 탐색 시점("오늘")이고, 원 사례 자체의 as_of와는 다른 값.
_FALSIFY_BASE_AS_OF = date(2024, 4, 1)


class CaseRunRequestKR(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stock_code: str
    bsns_year: str = _DEFAULT_BSNS_YEAR
    as_of: str  # YYYY-MM-DD — 날짜 파싱은 case_pipeline_kr 쪽에서 하지 않고 여기서 date로 변환
    tau: float = 0.0
    reprt_code: str = _DEFAULT_REPRT_CODE
    fs_div: str = _DEFAULT_FS_DIV


class CaseFalsifyRequestKR(BaseModel):
    model_config = ConfigDict(extra="forbid")

    as_of: str  # 반증 탐색 시점(YYYY-MM-DD) — 원 사례 접수일(2024-03-07)보다 뒤여야 후속 정기공시가 잡힘
    tau: float = 0.0


@router.post("/run")
async def run_case_kr_endpoint(request: CaseRunRequestKR, http_request: Request) -> dict:
    from datetime import date as _date

    # 2026-12-10 — 공개 큐레이션 데모(로그인 불필요)라 CSRF 검사가 빠져
    # 있었다 — 실제 OpenDART·Claude 호출 비용이 드는 엔드포인트라 추가.
    require_csrf_header(http_request)
    if request.stock_code not in _ALLOWED_STOCK_CODES:
        raise HTTPException(status_code=400, detail=f"지원하지 않는 발행사입니다: {request.stock_code}")

    as_of = _date.fromisoformat(request.as_of)

    try:
        async with guarded_case_slot():
            result = await run_in_threadpool(
                run_case_kr, request.stock_code, request.bsns_year, as_of, request.tau,
                reprt_code=request.reprt_code, fs_div=request.fs_div,
            )
    except TooManyConcurrentCases as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except DailyBudgetExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except OpenDartKeyMissing as exc:
        raise HTTPException(status_code=503, detail=f"서버에 OpenDART API 키가 설정되지 않았습니다: {exc}") from exc
    except FixtureNotFound as exc:
        raise HTTPException(status_code=503, detail=f"서버에 Claude API 키가 설정되지 않았습니다: {exc}") from exc
    except AsOfViolation as exc:
        raise HTTPException(status_code=500, detail=f"내부 오류 — as_of 위반이 감지됨: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    record_cost(result.cost_usd)
    return desensitize_case_result(dataclasses.asdict(result))


@router.post("/falsify")
async def falsify_case_kr_endpoint(request: CaseFalsifyRequestKR, http_request: Request) -> dict:
    """원 사례(국도화학 FY2023 사업보고서)를 먼저 다시 실행한 뒤(Tupperware의
    /falsify — routes_cases_tup.py와 동일 설계: 상태 저장이 없어 매번
    재실행, 정규식 경로라 비용은 $0) 그 결과를 기준으로 반증을 탐색한다."""
    require_csrf_header(http_request)
    as_of = date.fromisoformat(request.as_of)

    try:
        async with guarded_case_slot():
            base = await run_in_threadpool(
                run_case_kr, "007690", _DEFAULT_BSNS_YEAR, _FALSIFY_BASE_AS_OF, request.tau,
                reprt_code=_DEFAULT_REPRT_CODE, fs_div=_DEFAULT_FS_DIV,
            )
            falsify_result = await run_in_threadpool(run_case_kr_falsify, base, as_of)
    except TooManyConcurrentCases as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except DailyBudgetExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except OpenDartKeyMissing as exc:
        raise HTTPException(status_code=503, detail=f"서버에 OpenDART API 키가 설정되지 않았습니다: {exc}") from exc
    except FixtureNotFound as exc:
        raise HTTPException(status_code=503, detail=f"서버에 Claude API 키가 설정되지 않았습니다: {exc}") from exc
    except AsOfViolation as exc:
        raise HTTPException(status_code=500, detail=f"내부 오류 — as_of 위반이 감지됨: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    record_cost(base.cost_usd + falsify_result.cost_usd)
    base_dict = desensitize_case_result(dataclasses.asdict(base))
    falsify_dict = desensitize_case_result(dataclasses.asdict(falsify_result))
    return {"base": base_dict, "falsify": falsify_dict}

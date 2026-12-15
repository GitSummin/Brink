from __future__ import annotations

import dataclasses
import json
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict

from app.api.global_guard import DailyBudgetExceeded, TooManyConcurrentCases, guarded_case_slot, record_cost
from app.ingestion.edgar_client import EdgarClient
from app.api.serialization import desensitize_case_result
from app.api.templating import COMMIT
from app.auth.service import get_current_user, require_csrf_header
from app.ledger import repo
from app.llm.client import get_llm_client
from app.llm.fixture_client import FixtureNotFound
from app.orchestration import graph as graph_engine
from app.orchestration.case_pipeline import run_case
from app.orchestration.replay_8k import REVOLVER_UNKNOWN_NAME, replay_8k_revolver

# "신규 발행사"(RRX 외 임의 티커) 경로는 로그인한 회원만 실행할 수 있다
# (2026-12-08 사용자 지침) — RRX 큐레이션 데모는 지금처럼 로그인 없이
# 공개로 남긴다. start_case_endpoint/approve_case_endpoint 둘 다 같은
# /api/cases 엔드포인트를 티커 값만 다르게 호출하므로(화면 쪽 runRrx()/
# runCommon() 참고), 여기서 티커로만 분기한다 — 기존 RRX 전용 테스트는
# 전혀 영향받지 않는다.
_OPEN_TICKER = "RRX"


def _require_login_for_gated_ticker(ticker: str, request: Request) -> dict | None:
    """ticker가 RRX면 통과(None 반환, 로그인 불필요). 그 외 티커는 로그인
    세션을 요구하고, 상태를 바꾸는 요청이므로 CSRF 헤더도 함께 검사한다.
    인증된 사용자 dict를 반환해 호출부가 이력 저장에 재사용할 수 있게 한다."""
    if ticker.strip().upper() == _OPEN_TICKER:
        return None
    require_csrf_header(request)
    user = get_current_user(request)
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="신규 발행사 분석은 로그인한 회원만 실행할 수 있습니다 — RRX 데모는 로그인 없이 그대로 이용할 수 있습니다.",
        )
    return user

router = APIRouter(prefix="/api/cases", tags=["cases"])

# /run(아래, 구 case_pipeline.py 선형 파이프라인 — RRX 전용 로직)만
# 큐레이션된 발행사로 제한한다(승인된 계획 §8). start_case_endpoint(공통
# EDGAR 경로, graph.py)는 사용자 지침(2026-12-06)에 따라 임의의 미국
# 발행사 티커를 받는다 — discover_facilities가 RRX 외 CIK는 이미 real
# 발견 경로를 타도록 이번 세션에서 일반화됐고, 동시실행 수·일일예산
# 전역 가드(global_guard.py)가 티커 제한과 무관하게 항상 적용되므로
# 안전장치는 유지된다.
_ALLOWED_TICKERS = {"RRX"}
_TICKER_RE = re.compile(r"^[A-Za-z]{1,6}$")
# 고도화(한국 신규 발행사 공개 API 개방, 2026-12-13) — 이전까지 이 티커
# 정규식이 영문 전용이라 한국 종목코드(숫자 6자리)를 아예 받을 방법이
# 없었다(graph.py의 start_case()는 이미 market kwarg를 받는데 라우트가
# 전달을 안 함, 실측 확인). market별로 분기한다.
_TICKER_RE_KR = re.compile(r"^\d{6}$")


def _validate_ticker_format(ticker: str, market: str) -> None:
    if market == "kr-dart":
        if not _TICKER_RE_KR.match(ticker):
            raise HTTPException(status_code=400, detail=f"티커 형식이 올바르지 않습니다(종목코드 숫자 6자리): {ticker}")
        return
    if not _TICKER_RE.match(ticker):
        raise HTTPException(status_code=400, detail=f"티커 형식이 올바르지 않습니다(영문 1~6자): {ticker}")


class CaseRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")  # fixture_key 등 알 수 없는 필드는 명시적으로 거부

    ticker: str
    as_of: date
    tau: float = 0.0
    # fixture_key는 의도적으로 공개 API 스키마에 없음 — 외부 호출자가 고정
    # 테스트 응답을 요청할 수 있으면 "데모가 항상 실제 Claude를 호출한다"는
    # 신뢰성 주장이 깨진다. fixture 검증은 내부 테스트(run_case() 직접 호출 /
    # pytest)에서만 한다.


@router.post("/run")
async def run_case_endpoint(request: CaseRunRequest, http_request: Request) -> dict:
    # 2026-12-10 — 이 엔드포인트는 로그인이 필요 없어(RRX 전용, 공개
    # 큐레이션 데모) _require_login_for_gated_ticker를 안 거치므로
    # CSRF 헤더 검사가 빠져 있었다. 비용이 실제로 발생하는 호출이라
    # 로그인 여부와 무관하게 항상 검사한다.
    require_csrf_header(http_request)
    if request.ticker.upper() not in _ALLOWED_TICKERS:
        raise HTTPException(status_code=400, detail=f"지원하지 않는 발행사입니다: {request.ticker}")

    try:
        async with guarded_case_slot():
            result = await run_in_threadpool(run_case, request.ticker, request.as_of, request.tau)
    except TooManyConcurrentCases as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except DailyBudgetExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except FixtureNotFound as exc:
        # 운영 환경에서 ANTHROPIC_API_KEY가 빠지면 get_llm_client()가 자동으로
        # fixture로 전환되는데, fixture_key가 없으니 여기서 즉시 분명하게
        # 실패한다 — 공개 데모가 조용히 가짜 결과를 내보내는 대신 막힌다.
        raise HTTPException(status_code=503, detail=f"서버에 Claude API 키가 설정되지 않았습니다: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    record_cost(result.cost_usd)
    return desensitize_case_result(dataclasses.asdict(result))


# --- LangGraph HITL flow (scope_approval 인터럽트 포함) -----------------
# 공개 API는 fixture_key를 받지 않음 — 위 /run과 동일한 신뢰성 정책.


class CaseStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticker: str
    as_of: date
    tau: float = 0.0
    # 시장 선택(한국 발행사 공개 API 개방, 2026-12-13) — graph.py의
    # start_case()가 이미 받는 market kwarg를 그대로 노출. 기본값은 기존
    # 동작 그대로 "us-gaap"이라 이 필드를 안 보내는 기존 호출자는 영향 없음.
    market: Literal["us-gaap", "kr-dart"] = "us-gaap"
    # 준부채(공급망금융 등) 포함 정책 — scope_approval 승인 시점의 범위 정책과
    # 동일한 개념이라 기본값 False로 두고 명시적으로 켜야만 sweep_debt_like가
    # 실행된다(기존 동작에 영향 없음).
    include_quasi_debt: bool = False


class CaseApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approved: bool


def _graph_result_to_dict(result: graph_engine.GraphCaseResult) -> dict:
    payload = {"case_id": result.case_id, "status": result.status}
    if result.interrupt is not None:
        payload["interrupt"] = result.interrupt
    if result.state is not None:
        payload["state"] = desensitize_case_result(result.state)
    return payload


@router.post("")
async def start_case_endpoint(request: CaseStartRequest, http_request: Request) -> dict:
    """새 케이스를 시작한다. scope_approval에서 즉시 멈추므로 비용이 들지
    않음 — 전역 가드(동시실행/일일예산)는 실제 비용이 발생하는 /approve에서만 적용."""
    _validate_ticker_format(request.ticker, request.market)
    _require_login_for_gated_ticker(request.ticker, http_request)

    result = await run_in_threadpool(
        graph_engine.start_case,
        request.ticker,
        request.as_of,
        request.tau,
        market=request.market,
        include_quasi_debt=request.include_quasi_debt,
    )
    return _graph_result_to_dict(result)


def _save_to_history_if_gated(ticker: str, user: dict | None, state: dict) -> bool:
    """로그인이 필요했던(RRX 외) 티커가 실제로 완료되면 user_analyses에
    자동 저장한다 — 별도 "저장" 버튼 없이 "실행하고 저장하는 흐름"을
    하나로 묶는다(사용자 지침). user가 None이면(게이트를 안 탄 RRX
    케이스) 저장하지 않는다."""
    if user is None or ticker.strip().upper() == _OPEN_TICKER:
        return False
    desensitized = desensitize_case_result(state)
    run_metadata = {
        "ticker": state.get("ticker"), "as_of": str(state.get("as_of") or ""), "tau": state.get("tau"),
        "generated_at": datetime.now(timezone.utc).isoformat(), "commit": COMMIT, "source": "own_history",
    }
    repo.save_user_analysis(
        user_id=user["user_id"], ticker=state.get("ticker") or ticker.upper(),
        as_of=state.get("as_of"), tau=state.get("tau") or 0.0,
        final_verdict=state.get("final_verdict"),
        status=state.get("terminal_reason") or "unknown",
        state_json={"state": desensitized, "run_metadata": run_metadata},
    )
    return True


@router.post("/{case_id}/approve")
async def approve_case_endpoint(case_id: str, request: CaseApproveRequest, http_request: Request) -> dict:
    # 실제 비용이 발생하기 전에(=resume_case 호출 전에) 게이트를 먼저
    # 확인한다 — 이 케이스의 티커는 pre-state에 이미 들어있다(graph.py의
    # 초기 invoke가 "ticker"를 state에 심어두므로, start 시점과 동일).
    pre_state = await run_in_threadpool(graph_engine.get_case_state, case_id)
    ticker = (pre_state or {}).get("ticker", "")
    current_user = _require_login_for_gated_ticker(ticker, http_request) if ticker else None

    try:
        async with guarded_case_slot():
            result = await run_in_threadpool(graph_engine.resume_case, case_id, request.approved)
    except TooManyConcurrentCases as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except DailyBudgetExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except FixtureNotFound as exc:
        raise HTTPException(status_code=503, detail=f"서버에 Claude API 키가 설정되지 않았습니다: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IndexError as exc:
        # ingest()의 edgar.get_filings(...)[0] — 자유 티커 입력(사용자 지침,
        # 2026-12-06)을 열면서 실제로 마주칠 수 있는 입력: 유효한 티커지만
        # 지정한 as_of 이전에 10-K가 전혀 없는 경우(예: 신규 상장).
        raise HTTPException(status_code=422, detail=f"지정한 공시 조회 기준일 이전에 10-K를 찾지 못했습니다: {exc}") from exc

    saved_to_history = False
    if result.state is not None:
        # verify_roll_forward의 비용은 일부러 state["cost_usd_used"](핵심 조사
        # 루프의 예산 게이트가 읽는 값)에 더하지 않는다 — roll_forward_verification
        # 안에 따로 기록해 둔 cost_usd를 여기서 합산해야 서버 전역 일일 예산
        # 집계(global_guard)가 실제 과금을 빠뜨리지 않는다.
        rf_cost = (result.state.get("roll_forward_verification") or {}).get("cost_usd", 0.0)
        record_cost(result.state.get("cost_usd_used", 0.0) + rf_cost)
        if result.status == "done":
            saved_to_history = _save_to_history_if_gated(ticker or result.state.get("ticker", ""), current_user, result.state)

    payload = _graph_result_to_dict(result)
    payload["saved_to_history"] = saved_to_history
    return payload


# --- 전체 사례 카탈로그(사용자 지침, 2026-12-06) ------------------------
# 저장 결과 조회는 LLM·공시 API를 전혀 호출하지 않는다 — eval/results/의
# 정적 파일을 그대로 읽어 돌려줄 뿐이다(eval/build_case_index.py로 생성).
# 아래 GET /{case_id}(동적 경로)보다 먼저 등록해야 한다 — FastAPI는
# 선언 순서대로 매칭하므로, 나중에 등록하면 "/catalog"가 case_id="catalog"
# 로 먼저 잡혀버린다(실제로 이 순서 문제 때문에 한 번 겪은 버그).

_EVAL_RESULTS_DIR = Path(__file__).resolve().parent.parent.parent / "eval" / "results"
_CASE_INDEX_PATH = _EVAL_RESULTS_DIR / "case_index.json"
_TICKER_SAFE_RE = re.compile(r"^[A-Za-z0-9]{1,10}$")


@router.get("/catalog")
async def case_catalog_endpoint() -> dict:
    if not _CASE_INDEX_PATH.exists():
        raise HTTPException(status_code=503, detail="사례 카탈로그가 아직 생성되지 않았습니다(eval/build_case_index.py 실행 필요).")
    return json.loads(_CASE_INDEX_PATH.read_text(encoding="utf-8"))


@router.get("/filing-coverage")
async def filing_coverage_endpoint() -> dict:
    """저장된 판정이 그 뒤에 나온 공시를 반영하고 있는지.

    `scripts/watchlist_check.py --out`이 찍어 둔 스냅샷만 읽는다 — 이
    엔드포인트는 EDGAR·DART를 호출하지 않는다. 페이지 로드마다 전수
    조회하면 발행사 수만큼(지금 91회) 외부 API를 치게 되고, 무료여도
    느리고 레이트 리밋에 걸린다.

    회사명은 스냅샷에 없어 카탈로그에서 붙인다 — 스냅샷을 다시 찍지
    않아도 이름이 최신으로 따라온다.
    """
    snapshot_path = _EVAL_RESULTS_DIR / "watchlist.json"
    if not snapshot_path.exists():
        raise HTTPException(
            status_code=503,
            detail="공시 반영 스냅샷이 아직 없습니다 — scripts/watchlist_check.py --out 실행이 필요합니다.",
        )
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))

    companies: dict[str, str] = {}
    if _CASE_INDEX_PATH.exists():
        catalog = json.loads(_CASE_INDEX_PATH.read_text(encoding="utf-8"))
        companies = {t: (v.get("company") or "") for t, v in catalog.get("tickers", {}).items()}

    covered, needs_review, not_checked = [], [], []
    for row in snapshot.get("details", []):
        item = {**row, "company": companies.get(row["ticker"], "")}
        status = row.get("status")
        if status == "up_to_date":
            covered.append(item)
        elif status == "watchlist_candidate":
            needs_review.append(item)
        else:
            not_checked.append(item)

    # 기준일이 오래된 것부터 — 가장 먼저 눈이 가야 할 순서.
    covered.sort(key=lambda x: x.get("last_considered") or "")
    needs_review.sort(key=lambda x: x.get("new_filing_filed_at") or "", reverse=True)
    # 기준일 "범위"는 내보내지 않는다(2026-12-11) — 화면에서 뺐고, 읽는
    # 곳이 없는 응답 필드는 죽은 값이다. 발행사별 기준일은 각 행에 이미
    # 들어 있고 그쪽이 범위보다 정확하다.
    return {
        "generated_at": snapshot.get("generated_at"),
        "checked": snapshot.get("checked", 0),
        "covered": covered,
        "needs_review": needs_review,
        "not_checked": not_checked,
    }


@router.get("/open-questions")
async def open_questions_endpoint() -> dict:
    """미결 건의 "무엇을 확인하면 판정이 나는가"를 발행사 횡단으로 모은다.

    재호출 없음 — 저장된 결과만 읽는다. 발행사별 상세 화면에는 이미
    실사 질의가 떠 있었지만, 미결 전체를 한 번에 보는 자리가 없었다.

    질의문(`question_text`)을 그대로 쓰지 않고 구조화 필드에서 다시
    조립한다: 저장된 문장 일부는 통화가 "USD"로 굳어 있는데(한국
    발행사도 그렇게 생성되던 결함, graph.py에서 2026-12-11 수정),
    문장을 그대로 옮기면 그 오류를 화면에 퍼뜨리게 된다. 단위는 저장된
    `market`에서 유도한다 — 근거 표가 쓰는 규칙과 동일하다.
    """
    pilot_dir = _EVAL_RESULTS_DIR / "new_issuer_pilot"
    if not pilot_dir.exists():
        raise HTTPException(status_code=503, detail="저장된 실행 결과가 아직 없습니다.")

    items: list[dict] = []
    without_question: list[dict] = []
    for path in sorted(pilot_dir.glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        state = raw["state"] if "state" in raw and "run_metadata" in raw else raw
        if state.get("final_verdict") != "undetermined":
            continue
        market = state.get("market") or "us-gaap"
        is_kr = market == "kr-dart"
        base = {
            "ticker": path.stem,
            "company": EdgarClient.normalize_company_name(raw.get("company", "")),
            "market": market,
            "currency": "KRW" if is_kr else "USD",
            "unit_label": "백만원" if is_kr else "백만 달러",
            "g_max": state.get("final_g_max"),
            "as_of": (raw.get("run_metadata") or {}).get("as_of") or state.get("as_of"),
        }
        question = state.get("dd_question") or {}
        if question.get("computable") and question.get("breakeven_value") is not None:
            items.append({
                **base,
                "decisive_variable_label": question.get("decisive_variable_label"),
                "breakeven_value": question.get("breakeven_value"),
                "required_data": question.get("required_data") or [],
                "basis": question.get("basis") or [],
            })
        else:
            without_question.append({**base, "terminal_reason": state.get("terminal_reason")})

    # 금액이 큰 순 — 먼저 확인해야 할 것이 위로 온다.
    items.sort(key=lambda x: x["breakeven_value"] or 0, reverse=True)
    return {
        "undetermined_total": len(items) + len(without_question),
        "with_question": items,
        "without_question": without_question,
    }


@router.get("/catalog/{ticker}/saved-result")
async def case_catalog_saved_result_endpoint(ticker: str) -> dict:
    """저장된 공통 EDGAR 경로 전체 실행 결과를 그대로 반환한다 — 재호출
    없음. 파일 자체가 이미 {"state": desensitize_case_result(...), "run_metadata": {...}}
    모양이다(공개 API가 돌려주는 state와 완전히 같은 직렬화를 거쳐 저장됨
    — eval/regenerate_pilot_result.py 참고, 2026-12-06에 과거의 손실 있는
    수동 덤프 형식을 대체). run_metadata가 없는(과거 형식) 파일은 명시적
    으로 빈 dict를 내려줘 프론트엔드가 "저장 기록 없음"을 보여줄 수 있게
    한다 — 현재 입력창이나 다른 실행 결과로 채워 넣지 않는다(사용자 지침)."""
    if not _TICKER_SAFE_RE.match(ticker):
        raise HTTPException(status_code=400, detail=f"티커 형식이 올바르지 않습니다: {ticker}")
    path = _EVAL_RESULTS_DIR / "new_issuer_pilot" / f"{ticker.upper()}.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"{ticker}의 저장된 전체 실행 결과가 없습니다 — 자료 확보 또는 다른 검증만 완료된 사례일 수 있습니다.")
    raw = json.loads(path.read_text(encoding="utf-8"))
    state = raw["state"] if "state" in raw and "run_metadata" in raw else raw  # 과거 형식(평평한 state) 하위 호환
    # 2026-12-14 — company를 함께 돌려준다. 저장 파일엔 이미 있는데 이
    # 엔드포인트가 빼고 있어서, PDF 파일명이 한국 발행사의 경우 종목코드만
    # 들어간 "011170 신용 메모.pdf"처럼 코드처럼 보였다(사용자 지적).
    return {
        "state": state, "run_metadata": raw.get("run_metadata") or {},
        "company": raw.get("company", ""), "saved": True,
    }


@router.get("/{case_id}")
async def get_case_endpoint(case_id: str) -> dict:
    state = await run_in_threadpool(graph_engine.get_case_state, case_id)
    if not state:
        raise HTTPException(status_code=404, detail=f"케이스를 찾을 수 없습니다: {case_id}")
    return desensitize_case_result(state)


# --- 8-K 재생 시연(replay_8k) — Pillar C-3 bonus, 1회 시연 전용 --------
# RRX의 실제 2025-11-25 8-K(리볼버 신용시설 재계약)를 재생. 완료된(승인·재계산
# 끝난) RRX 케이스에 얹어 D·현금·tau는 그대로 두고 리볼버 가용액만 접수 전(Q3
# 2025 10-Q, $1,570.0M)/접수 후($1,500.0M) 두 값으로 교체해 재계산한다. 큐레이션
# 범위 밖 티커·대상 변수 교체이므로 요청 바디 없음(고정 시나리오).


def _replay_8k_result_to_dict(case_id: str, replay: dict) -> dict:
    from app.api.serialization import desensitize_range

    after = desensitize_range(replay["after"])
    if after.get("scenario") is not None:
        after["scenario"] = desensitize_range(after["scenario"])

    return {
        "case_id": case_id,
        "filing_replayed": replay["filing_replayed"],
        "fixed_inputs": replay["fixed_inputs"],
        "before": desensitize_range(replay["before"]),
        "after": after,
        "verdict_changed": replay["verdict_changed"],
        "other_filings_in_between": replay["other_filings_in_between"],
        "llm_calls_used": replay["llm_calls_used"], "cost_usd": replay["cost_usd"],
        "input_tokens": replay["input_tokens"], "output_tokens": replay["output_tokens"],
    }


@router.post("/{case_id}/replay-8k")
async def replay_8k_endpoint(case_id: str, http_request: Request) -> dict:
    # 2026-12-10 — RRX 전용 공개 보너스 시연이라 로그인 게이트가 없고,
    # 그래서 CSRF 헤더 검사도 빠져 있었다(실비용 호출인데 보호가 없었음).
    require_csrf_header(http_request)
    state = await run_in_threadpool(graph_engine.get_case_state, case_id)
    if not state:
        raise HTTPException(status_code=404, detail=f"케이스를 찾을 수 없습니다: {case_id}")
    if state.get("ticker", "").upper() != "RRX":
        raise HTTPException(status_code=400, detail="8-K 재생 시연은 현재 RRX 사례로만 제공됩니다.")
    if state.get("final_verdict") is None:
        raise HTTPException(status_code=409, detail="케이스가 아직 완료되지 않았습니다(승인·재계산 완료 후 호출하세요).")

    resolved = state.get("resolved_resources", {})
    other_resolved = {k: v for k, v in resolved.items() if k != REVOLVER_UNKNOWN_NAME}
    unresolved = [n for n in state.get("remaining_candidates", []) if n != REVOLVER_UNKNOWN_NAME]

    try:
        async with guarded_case_slot():
            replay = await run_in_threadpool(
                replay_8k_revolver,
                d_value=state["d_value"], cash_value=state["cash_value"],
                other_resolved_resources=other_resolved, unresolved_candidate_names=unresolved,
                tau=state["tau"], llm=get_llm_client(),
                case_filing_accession=state.get("filing_accession"), case_filing_filed_at=state.get("filing_filed_at"),
            )
    except TooManyConcurrentCases as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except DailyBudgetExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except FixtureNotFound as exc:
        raise HTTPException(status_code=503, detail=f"서버에 Claude API 키가 설정되지 않았습니다: {exc}") from exc

    record_cost(replay["cost_usd"])
    return _replay_8k_result_to_dict(case_id, replay)

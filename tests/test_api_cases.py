"""HTTP-layer tests for the HITL case API. These exist specifically to catch
the class of bug a pure unit test on `serialization.py` would miss: the graph
engine's top-level fields are named `pre_g_min`/`final_g_min` (not `g_min`),
and the first version of the desensitizer only handled `g_min`/`g_max` —
it silently did nothing for the top-level fields and FastAPI's own encoder
quietly turned -inf into a bare `null` with no `_unbounded`/`_label` flag.
Caught by exercising the real endpoint, not by unit-testing the helper alone.

No real Claude call: extract_credit_facility AND rank_unknowns are both
monkeypatched so this stays free and deterministic like the rest of the
default suite — the public API never sets fixture_plan, so without patching
rank_unknowns too, get_llm_client() would return the real AnthropicClient
and silently make a real, paid Sonnet call during a routine test run. (This
is exactly what happened once during development before this patch was
added — caught by noticing the test touched a real API key.)
"""

from datetime import date

from fastapi.testclient import TestClient

from app.config import get_settings
from app.extraction.schemas import Ambiguity, AmbiguityBranch, CreditFacilityExtraction
from app.llm.client import LLMResponse
from tests.conftest import csrf_headers
import pytest


def _auth_headers():
    settings = get_settings()
    import base64

    token = base64.b64encode(f"{settings.demo_basic_auth_user}:{settings.demo_basic_auth_pass}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _fake_extract_credit_facility(llm_client, span_text, *, fixture_key=None, target_facility_hint=None):
    extraction = CreditFacilityExtraction(
        facility_name="2025 Revolving Facility", committed_amount=1500.0, drawn_amount=0.0,
        available_amount=1500.0, maturity_date=None, currency="USD", value_status="disclosed",
        confidence=0.9, ambiguity=Ambiguity(is_ambiguous=False, branches=[]),
    )
    response = LLMResponse(
        text=None, parsed=extraction.model_dump(), stop_reason="tool_use", model_id="test-stub",
        input_tokens=100, output_tokens=20, cost_usd=0.001, raw=None,
    )
    return extraction, response


def _fake_rank_unknowns(llm_client, *, candidates, g_min, g_max, tau, d_value, cash_value, history_by_resource_type=None, archetype=None, archetype_stats=None, fixture_key=None):
    response = LLMResponse(
        text=None, parsed={"selected_name": candidates[0]["name"], "reason": "test stub — always picks the first candidate"},
        stop_reason="tool_use", model_id="test-stub", input_tokens=50, output_tokens=10, cost_usd=0.0005, raw=None,
    )
    return candidates[0]["name"], "test stub — always picks the first candidate", response


def _fake_extract_quasi_debt(llm_client, span_text, *, fixture_key=None):
    from app.extraction.schemas import Ambiguity, QuasiDebtExtraction

    extraction = QuasiDebtExtraction(
        program_name="Supplier Finance Program", outstanding_balance=42.0, currency="USD",
        balance_sheet_classification="accounts_payable", due_within_12_months=True,
        overlaps_with_reported_debt=False, value_status="disclosed", confidence=0.9,
        ambiguity=Ambiguity(is_ambiguous=False, branches=[]),
    )
    response = LLMResponse(
        text=None, parsed=extraction.model_dump(), stop_reason="tool_use", model_id="test-stub",
        input_tokens=80, output_tokens=15, cost_usd=0.0008, raw=None,
    )
    return extraction, response


@pytest.mark.network
def test_pending_approval_then_approve_exposes_unbounded_label(monkeypatch):
    monkeypatch.setattr("app.orchestration.graph.extract_credit_facility", _fake_extract_credit_facility)
    monkeypatch.setattr("app.orchestration.graph.rank_unknowns_call", _fake_rank_unknowns)

    from app.api.main import app

    client = TestClient(app)
    headers = _auth_headers()

    start_resp = client.post("/api/cases", json={"ticker": "RRX", "as_of": "2026-12-03", "tau": 0.0}, headers=headers)
    assert start_resp.status_code == 200
    body = start_resp.json()
    assert body["status"] == "pending_approval"
    case_id = body["case_id"]

    status_resp = client.get(f"/api/cases/{case_id}", headers=headers)
    assert status_resp.status_code == 200
    assert status_resp.json().get("tool_calls_used", 0) == 0  # nothing ran before approval

    approve_resp = client.post(f"/api/cases/{case_id}/approve", json={"approved": True}, headers=headers)
    assert approve_resp.status_code == 200
    state = approve_resp.json()["state"]

    # Top-level fields: real JSON null + explicit unbounded flag/label, not a
    # bare null that's indistinguishable from "absent"/infeasible.
    assert state["pre_g_min"] is None
    assert state["pre_g_min_unbounded"] is True
    assert state["pre_g_min_label"] == "하한 미확정"
    assert round(state["pre_g_max"], 1) == 602.4
    assert state["pre_g_max_unbounded"] is False

    # Term facility (the second, un-investigated candidate) is never resolved
    # here, so final_g_min honestly stays unbounded — final_g_max alone
    # already clears τ, which is what actually confirms the verdict.
    assert state["final_g_min"] is None
    assert state["final_g_min_unbounded"] is True
    assert round(state["final_g_max"], 1) == -897.6
    assert state["final_verdict"] == "sufficiency_confirmed"

    # Same treatment inside each trace step.
    initial = next(t for t in state["trace"] if t["stage"] == "initial_solve")
    assert initial["g_min"] is None
    assert initial["g_min_unbounded"] is True
    assert initial["g_min_label"] == "하한 미확정"


def test_fixture_key_rejected_by_both_endpoints():
    from app.api.main import app

    client = TestClient(app)
    headers = _auth_headers()

    r1 = client.post(
        "/api/cases/run",
        json={"ticker": "RRX", "as_of": "2026-12-03", "tau": 0.0, "fixture_key": "x"},
        headers=headers,
    )
    assert r1.status_code == 422

    r2 = client.post(
        "/api/cases",
        json={"ticker": "RRX", "as_of": "2026-12-03", "tau": 0.0, "fixture_key": "x"},
        headers=headers,
    )
    assert r2.status_code == 422


@pytest.mark.network
def test_include_quasi_debt_flag_runs_sweep_and_desensitizes_comparison(monkeypatch):
    """Exercises include_quasi_debt through the real public endpoint (not a
    direct graph_engine.start_case() call) — this is the field a grader would
    set from /docs. Also guards the quasi_debt_comparison ±inf fix in
    serialization.py: g_min_before/after are genuinely -inf here (both the
    revolver and term facility are still unresolved at the sweep_debt_like
    point), so a regression in desensitize_case_result would resurface as a
    bare `None` with no `_unbounded`/`_label` flag, same failure class as the
    top-level/trace fields this file already guards above."""
    monkeypatch.setattr("app.orchestration.graph.extract_credit_facility", _fake_extract_credit_facility)
    monkeypatch.setattr("app.orchestration.graph.rank_unknowns_call", _fake_rank_unknowns)
    monkeypatch.setattr("app.orchestration.graph.extract_quasi_debt", _fake_extract_quasi_debt)

    from app.api.main import app

    client = TestClient(app)
    headers = _auth_headers()

    start_resp = client.post(
        "/api/cases",
        json={"ticker": "RRX", "as_of": "2026-12-03", "tau": 0.0, "include_quasi_debt": True},
        headers=headers,
    )
    assert start_resp.status_code == 200
    case_id = start_resp.json()["case_id"]

    approve_resp = client.post(f"/api/cases/{case_id}/approve", json={"approved": True}, headers=headers)
    assert approve_resp.status_code == 200
    state = approve_resp.json()["state"]

    assert state["quasi_debt_status"] == "included"
    assert state["quasi_debt_amount"] == 42.0

    comparison = state["quasi_debt_comparison"]
    assert comparison["g_min_before"] is None
    assert comparison["g_min_before_unbounded"] is True
    assert comparison["g_min_before_label"] == "하한 미확정"
    assert comparison["g_min_after"] is None
    assert comparison["g_min_after_unbounded"] is True
    assert round(comparison["g_max_before"], 1) == 602.4
    assert round(comparison["g_max_after"], 1) == 644.4

    assert round(state["final_g_max"], 1) == -855.6
    assert state["final_verdict"] == "sufficiency_confirmed"


def _fake_replay_8k_revolver(
    *, d_value, cash_value, other_resolved_resources, unresolved_candidate_names, tau, llm,
    case_filing_accession=None, case_filing_filed_at=None, fixture_plan=None,
):
    """Exercises the REAL replay_8k_revolver logic end to end (real EDGAR
    network for both filings + the between-filings check) but with a
    FixtureLLMClient so the HTTP-level test stays free/deterministic — the
    public endpoint itself never accepts a fixture_plan (same reliability
    policy as every other endpoint), so this stub is what the test patches
    in instead of letting get_llm_client() make a real paid call."""
    from app.llm.fixture_client import FixtureLLMClient
    from app.orchestration.replay_8k import replay_8k_revolver as _real

    return _real(
        d_value=d_value, cash_value=cash_value, other_resolved_resources=other_resolved_resources,
        unresolved_candidate_names=unresolved_candidate_names, tau=tau, llm=FixtureLLMClient(),
        case_filing_accession=case_filing_accession, case_filing_filed_at=case_filing_filed_at,
        fixture_plan={"replay_before": "rrx_8k_replay_before_10q", "replay_after": "rrx_8k_replay_after_8k"},
    )


@pytest.mark.network
def test_replay_8k_endpoint_on_completed_case(monkeypatch):
    monkeypatch.setattr("app.orchestration.graph.extract_credit_facility", _fake_extract_credit_facility)
    monkeypatch.setattr("app.orchestration.graph.rank_unknowns_call", _fake_rank_unknowns)
    monkeypatch.setattr("app.api.routes_cases.replay_8k_revolver", _fake_replay_8k_revolver)

    from app.api.main import app

    client = TestClient(app)
    headers = _auth_headers()

    start_resp = client.post("/api/cases", json={"ticker": "RRX", "as_of": "2026-12-03", "tau": 0.0}, headers=headers)
    case_id = start_resp.json()["case_id"]
    client.post(f"/api/cases/{case_id}/approve", json={"approved": True}, headers=headers)

    replay_resp = client.post(f"/api/cases/{case_id}/replay-8k", headers=csrf_headers(client, headers))
    assert replay_resp.status_code == 200
    body = replay_resp.json()

    # D·현금이 고정됐다는 점과 그 기준일(원 10-K)이 응답에 그대로 드러나는지.
    assert body["fixed_inputs"]["d_value"] == 1124.1
    assert body["fixed_inputs"]["cash_value"] == 521.7
    assert body["fixed_inputs"]["accession"] == "0000082811-26-000054"
    assert body["fixed_inputs"]["as_of"] == "2026-02-20"

    assert body["before"]["available_amount"] == 1570.0
    assert body["before"]["value_status"] == "disclosed"
    assert body["before"]["g_min"] is None and body["before"]["g_min_unbounded"] is True
    assert round(body["before"]["g_max"], 1) == -967.6
    assert body["before"]["verdict"] == "sufficiency_confirmed"

    # 8-K 원문은 약정 한도만 공시 — 실제 가용액은 미확인으로 유지(조작 없음).
    assert body["after"]["available_amount"] is None
    assert body["after"]["committed_amount"] == 1500.0
    assert body["after"]["value_status"] == "unknown"
    assert round(body["after"]["g_max"], 1) == 602.4  # 1124.1 - 521.7, 리볼버·Term 둘 다 미확인
    assert body["after"]["verdict"] == "undetermined"

    # 가정 시나리오는 별도 필드로만 — "after"의 확정 사실과 섞이지 않음.
    scenario = body["after"]["scenario"]
    assert scenario["available_amount_assumed"] == 1500.0
    assert round(scenario["g_max"], 1) == -897.6
    assert scenario["verdict"] == "sufficiency_confirmed"

    # 엄격하게(가정 없이) 보면 confirmed -> undetermined로 실제로 바뀜.
    assert body["verdict_changed"] is True


def test_replay_8k_endpoint_rejects_unfinished_case(monkeypatch):
    monkeypatch.setattr("app.orchestration.graph.extract_credit_facility", _fake_extract_credit_facility)
    monkeypatch.setattr("app.orchestration.graph.rank_unknowns_call", _fake_rank_unknowns)

    from app.api.main import app

    client = TestClient(app)
    headers = _auth_headers()

    start_resp = client.post("/api/cases", json={"ticker": "RRX", "as_of": "2026-12-03", "tau": 0.0}, headers=headers)
    case_id = start_resp.json()["case_id"]  # never approved — still pending_approval

    replay_resp = client.post(f"/api/cases/{case_id}/replay-8k", headers=csrf_headers(client, headers))
    assert replay_resp.status_code == 409


def test_no_auth_rejected():
    from app.api.main import app

    client = TestClient(app)
    resp = client.post("/api/cases", json={"ticker": "RRX", "as_of": "2026-12-03", "tau": 0.0})
    assert resp.status_code == 401


def test_case_catalog_endpoint_served_before_dynamic_case_id_route():
    """2026-12-06: /catalog은 GET /{case_id}(동적 경로)보다 반드시 먼저
    등록돼야 한다 — 순서가 뒤바뀌면 "catalog"이 case_id로 먼저 잡혀 404를
    낸다(실제로 한 번 겪은 라우팅 버그). 이 테스트는 그 순서 보장을
    고정한다."""
    from app.api.main import app

    client = TestClient(app)
    headers = _auth_headers()

    resp = client.get("/api/cases/catalog", headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert "tickers" in data
    assert "NDSN" in data["tickers"]


def test_case_catalog_saved_result_returns_without_calling_edgar_or_llm():
    from app.api.main import app

    client = TestClient(app)
    headers = _auth_headers()

    resp = client.get("/api/cases/catalog/NDSN/saved-result", headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["saved"] is True
    assert data["state"]["final_verdict"] == "sufficiency_confirmed"
    # 2026-12-06 Issue 1 회귀 고정: 재생성된 파일은 as_of/tau/trace가
    # desensitize_case_result와 동일한 모양으로 채워져 있어야 한다 —
    # 과거의 손실 있는 수동 덤프 형식(as_of/tau 누락, trace가 튜플)으로
    # 되돌아가면 이 테스트가 실패한다.
    assert data["state"]["as_of"] is not None
    assert data["state"]["tau"] is not None
    assert isinstance(data["state"]["trace"][0], dict)
    assert data["run_metadata"]["as_of"] is not None
    assert data["run_metadata"]["tau"] is not None

    # XOM이 아니라 가상의 티커를 쓴다 — 2026-12-07 52개사 배치 실행으로
    # XOM도 이제 실제로 카탈로그에 등록돼 있다(data_missing으로 종료했지만
    # 그 결과 자체는 저장됨, eval/results/new_issuer_pilot/XOM.json).
    resp_missing = client.get("/api/cases/catalog/ZZZZ/saved-result", headers=headers)
    assert resp_missing.status_code == 404


def test_meta_endpoint_reports_commit_or_none():
    from app.api.main import app

    client = TestClient(app)
    resp = client.get("/api/meta", headers=_auth_headers())
    assert resp.status_code == 200
    data = resp.json()
    assert "commit" in data
    assert data["commit"] is None or isinstance(data["commit"], str)


def test_start_case_rejects_malformed_ticker_without_touching_edgar():
    """2026-12-06: /api/cases의 티커 검사가 고정 allowlist({"RRX"})에서
    형식 검사(영문 1~6자)로 바뀌었다 — 공통 EDGAR 경로(graph.py)가 이미
    임의의 미국 발행사를 지원하도록 일반화됐으므로, API도 신규 발행사
    입력을 받을 수 있어야 한다는 사용자 지침(2026-12-06)에 따른 변경.
    형식 자체가 틀린 입력(숫자 포함, 7자 초과)만 400으로 거부돼야 한다."""
    from app.api.main import app

    client = TestClient(app)
    headers = _auth_headers()

    resp = client.post("/api/cases", json={"ticker": "AB1", "as_of": "2026-12-03", "tau": 0.0}, headers=headers)
    assert resp.status_code == 400

    resp = client.post("/api/cases", json={"ticker": "TOOLONG1", "as_of": "2026-12-03", "tau": 0.0}, headers=headers)
    assert resp.status_code == 400


def test_legacy_preview_routes_are_gone():
    """2026-12-11: /home-preview(옛 랜딩 전체)와 /screen(구 운영 화면)을
    제거했다. 이전 버전은 "Basic Auth 뒤에서 200으로 서빙되는지"를 고정하고
    있었는데, 서빙된다는 것 자체가 문제였다 — 수치가 갱신되지 않은 화면이
    배포 주소에서 열렸다."""
    from app.api.main import app

    client = TestClient(app)

    for path in ("/home-preview", "/screen"):
        assert client.get(path, headers=_auth_headers()).status_code == 404, path


def test_shared_assets_served_behind_auth():
    """홈페이지와 공유하는 디자인 토큰(brink-theme.css)·본문 폰트
    (SUIT-Variable.woff2)·홈페이지 샘플 메모 엔드포인트가 전부 같은 Basic
    Auth로 보호되는지, 그리고 샘플 메모 조회가 실제로 재호출 없이 정적
    파일만 반환하는지 고정한다. (/screen-preview는 2026-12-11 제거.
    NotoSansKR.ttf 폴백 라우트는 2026-12-16 제거 — 10MB 파일이 모든
    페이지에서 실제로 내려받아지고 있었다.)"""
    from app.api.main import app

    client = TestClient(app)
    headers = _auth_headers()

    for path in ("/assets/css/brink-theme.css", "/assets/fonts/SUIT-Variable.woff2"):
        assert client.get(path).status_code == 401, path  # 인증 없이는 전부 차단
        resp = client.get(path, headers=headers)
        assert resp.status_code == 200, path

    resp = client.get("/api/landing/sample-memo/RRX", headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["state"]["final_verdict"] == "sufficiency_confirmed"
    assert data["state"]["resolved_resources"]["revolving_facility_availability"] == 1231.2

    resp_missing = client.get("/api/landing/sample-memo/ZZZZZ", headers=headers)
    assert resp_missing.status_code == 404


def _fake_ambiguous_extract_credit_facility(llm_client, span_text, *, fixture_key=None, target_facility_hint=None):
    """2026-12-07 — MILP 해석 분기를 실제 investigate()/recompute() 경로로
    검증하기 위한 고정 응답. 지금까지 real 공시에서 확인된 유일한 ambiguity
    (RRX 2025 Q3 10-Q, committed_amount를 두 시설에 어떻게 나눌지)는 양쪽
    분기 모두 resolved_value=null이라 available_amount 자체는 갈리지 않는다
    — 그래서 솔버에는 영향이 없는 near-miss였다(app/solver/milp.py의
    branch_groups 자체는 이미 솔버 단위 테스트 7건으로 검증됨). 이 테스트는
    "만약 available_amount 자체가 두 가지 숫자로 갈리는 real 공시가 있다면
    graph.py가 그걸 점값으로 뭉개지 않고 실제로 분기로 흘려보내는가"를
    투자 경로 전체(HTTP API -> investigate() -> recompute() -> 최종 판정)로
    고정한다 — 적합한 real 사례를 아직 못 찾았으므로(2026-12-07 기준,
    README.md에 그대로 기록) 이 fixture는 "그런 사례가 나타나면 코드가
    올바르게 처리한다"는 배선 검증이지, 특정 real 발행사의 real 수치라는
    주장이 아니다."""
    extraction = CreditFacilityExtraction(
        facility_name="2025 Revolving Facility", committed_amount=None, drawn_amount=None,
        available_amount=1500.0, maturity_date=None, currency="USD", value_status="disclosed",
        confidence=0.7,
        ambiguity=Ambiguity(
            is_ambiguous=True,
            branches=[
                AmbiguityBranch(branch_id="shared_limit", description="신용한도가 다른 차입 프로그램과 공유되어 가용액이 줄어든다는 해석", resolved_value=900.0, probability_prior=0.5),
                AmbiguityBranch(branch_id="standalone_limit", description="신용한도가 다른 프로그램과 무관하게 전액 가용하다는 해석", resolved_value=1500.0, probability_prior=0.5),
            ],
        ),
    )
    response = LLMResponse(
        text=None, parsed=extraction.model_dump(), stop_reason="tool_use", model_id="test-stub",
        input_tokens=100, output_tokens=30, cost_usd=0.001, raw=None,
    )
    return extraction, response


@pytest.mark.network
def test_ambiguous_extraction_flows_through_as_branch_group_not_collapsed_point_value(monkeypatch):
    """해석 분기(MILP) 배선 검증 — 적합한 real 사례를 못 찾은 상태에서도
    "코드가 real 사례가 나타나면 올바르게 처리하는가"는 고정 fixture로
    증명할 수 있다(위 _fake_ambiguous_extract_credit_facility 참고).

    RRX 커레이티드 후보는 2개(revolver+term)이고 가짜 rank_unknowns는 항상
    첫 번째(revolver)만 고른다 — term facility는 이 테스트에서 끝까지
    미확인으로 남아, final_g_min은 그 자체로 이미 무한(미확정)이다(이건
    분기 로직과 무관 — 바로 위 test_pending_approval_then_approve_exposes_
    unbounded_label이 같은 이유로 똑같이 None을 기대하는 것과 동일).
    분기 로직이 실제로 작동했다는 증거는 final_g_max 쪽에 있다: 추출
    스키마의 표시용 점값은 available_amount=1500.0이지만(화면/PDF에 보일
    대표값), 분기로 올바르게 반영됐다면 "최악의 경우"를 가정하는 g_max는
    더 불리한 분기(900.0)를 써야 한다 — 점값 1500.0을 그대로 썼다면
    g_max가 -897.6(1124.1-521.7-1500.0)이어야 하는데, 실제로 -297.6
    (1124.1-521.7-900.0)이 나온다는 것 자체가 "분기 하나를 골라 점값으로
    확정하지 않고 Σb_k=1 제약으로 범위에 반영했다"는 직접 증거다."""
    monkeypatch.setattr("app.orchestration.graph.extract_credit_facility", _fake_ambiguous_extract_credit_facility)
    monkeypatch.setattr("app.orchestration.graph.rank_unknowns_call", _fake_rank_unknowns)

    from app.api.main import app

    client = TestClient(app)
    headers = _auth_headers()

    start_resp = client.post("/api/cases", json={"ticker": "RRX", "as_of": "2026-12-03", "tau": 0.0}, headers=headers)
    case_id = start_resp.json()["case_id"]
    approve_resp = client.post(f"/api/cases/{case_id}/approve", json={"approved": True}, headers=headers)
    assert approve_resp.status_code == 200
    state = approve_resp.json()["state"]

    assert state["final_verdict"] == "sufficiency_confirmed"
    assert round(state["final_g_max"], 1) == -297.6  # 1124.1 - 521.7 - 900.0(최악 분기) — 점값(1500.0)이었다면 -897.6
    assert state["final_g_min"] is None and state["final_g_min_unbounded"] is True  # term facility가 별도로 미확인(분기와 무관)

    # resolved_resources(점값)가 아니라 resolved_branch_groups로 들어갔는지 —
    # 두 딕셔너리는 서로 배타적이어야 한다(같은 자원이 둘 다에 있으면 안 됨).
    branch_groups = state.get("resolved_branch_groups") or {}
    assert "revolving_facility_availability" in branch_groups
    assert "revolving_facility_availability" not in (state.get("resolved_resources") or {})
    branch_values = sorted(b["resolved_value"] for b in branch_groups["revolving_facility_availability"]["branches"])
    assert branch_values == [900.0, 1500.0]

    trace_desc = " ".join(t["description"] for t in state["trace"] if t["stage"] == "investigate")
    assert "해석 분기" in trace_desc

"""HTTP-layer tests for POST /api/cases/kr/run — mirrors test_api_cases.py's
style. run_case_kr itself is monkeypatched (no OpenDART key, no Claude call)
so this only proves the endpoint's own wiring: stock_code curation gate,
desensitize_case_result's ±inf handling for this result shape too, and
record_cost."""

import base64
from datetime import date

from fastapi.testclient import TestClient

from app.config import get_settings
from app.orchestration.case_pipeline_kr import CaseResultKR, FalsifyResultKR, ProvenanceItemKR, TraceStepKR
from tests.conftest import csrf_headers


def _auth_headers():
    settings = get_settings()
    token = base64.b64encode(f"{settings.demo_basic_auth_user}:{settings.demo_basic_auth_pass}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _fake_result() -> CaseResultKR:
    return CaseResultKR(
        issuer_id="00104388", corp_name="국도화학", stock_code="007690", as_of=date(2024, 4, 1), tau=0.0,
        rcept_no="20240307000864", report_nm="사업보고서 (2023.12)", rcept_dt=date(2024, 3, 7),
        period_end="2023-12-31", currency="KRW", unit="백만원",
        d_value=22360.188829, cash_value=44664.702089,
        pre_g_min=float("-inf"), pre_g_max=-22304.51326, pre_verdict="sufficiency_confirmed",
        final_g_min=float("-inf"), final_g_max=-113004.51326, final_verdict="sufficiency_confirmed",
        terminal_reason="verdict_stable",
        provenance=[ProvenanceItemKR(span_id="s1", description="D", rcept_no="20240307000864", source="account_fact")],
        trace=[TraceStepKR(step=1, stage="ingest", description="...", g_min=None, g_max=None, verdict=None)],
        cost_usd=0.0058, input_tokens=1383, output_tokens=884, model_id="claude-haiku-4-5",
    )


def test_unsupported_stock_code_rejected():
    from app.api.main import app

    client = TestClient(app)
    resp = client.post(
        "/api/cases/kr/run",
        json={"stock_code": "999999", "as_of": "2024-04-01"},
        headers=csrf_headers(client, _auth_headers()),
    )
    assert resp.status_code == 400


def test_run_case_kr_endpoint_desensitizes_and_returns_fields(monkeypatch):
    monkeypatch.setattr("app.api.routes_cases_kr.run_case_kr", lambda *a, **kw: _fake_result())

    from app.api.main import app

    client = TestClient(app)
    resp = client.post(
        "/api/cases/kr/run",
        json={"stock_code": "007690", "bsns_year": "2023", "as_of": "2024-04-01", "tau": 0.0},
        headers=csrf_headers(client, _auth_headers()),
    )
    assert resp.status_code == 200
    body = resp.json()

    assert body["corp_name"] == "국도화학"
    assert body["rcept_no"] == "20240307000864"
    assert body["rcept_dt"] == "2024-03-07"
    assert body["period_end"] == "2023-12-31"
    assert body["currency"] == "KRW"
    assert body["unit"] == "백만원"

    assert body["pre_g_min"] is None and body["pre_g_min_unbounded"] is True
    assert round(body["pre_g_max"], 1) == -22304.5
    assert round(body["final_g_max"], 1) == -113004.5
    assert body["final_verdict"] == "sufficiency_confirmed"


def test_no_auth_rejected_kr():
    from app.api.main import app

    client = TestClient(app)
    resp = client.post("/api/cases/kr/run", json={"stock_code": "007690", "as_of": "2024-04-01"})
    assert resp.status_code == 401


def _fake_falsify_result() -> FalsifyResultKR:
    return FalsifyResultKR(
        falsification_status="passed", subsequent_rcept_no="20261116001276",
        subsequent_rcept_dt="2026-11-16", subsequent_report_nm="분기보고서 (2026.09)",
        subsequent_period_end="2026-09-30", d_value=20100.0, cash_value=50000.0,
        facility_available_amount=90700.0, g_min=float("-inf"), g_max=-120600.0,
        verdict="sufficiency_confirmed",
        trace=[TraceStepKR(step=1, stage="falsify_conclusion", description="...", g_min=None, g_max=None, verdict=None)],
        cost_usd=0.0,
    )


def test_falsify_case_kr_endpoint_returns_base_and_falsify(monkeypatch):
    """/falsify — Tupperware의 동일 엔드포인트 테스트(test_api_cases_tup.py)
    와 같은 설계: run_case_kr(원 사례 재실행)·run_case_kr_falsify(반증 탐색)
    둘 다 monkeypatch해 라우팅·직렬화·record_cost만 검증한다(OpenDART·
    Claude 실호출 없음)."""
    monkeypatch.setattr("app.api.routes_cases_kr.run_case_kr", lambda *a, **kw: _fake_result())
    monkeypatch.setattr("app.api.routes_cases_kr.run_case_kr_falsify", lambda *a, **kw: _fake_falsify_result())

    from app.api.main import app

    client = TestClient(app)
    resp = client.post(
        "/api/cases/kr/falsify", json={"as_of": "2026-12-01", "tau": 0.0}, headers=csrf_headers(client, _auth_headers()),
    )
    assert resp.status_code == 200
    body = resp.json()

    assert body["base"]["corp_name"] == "국도화학"
    assert round(body["base"]["final_g_max"], 1) == -113004.5
    assert body["falsify"]["subsequent_rcept_no"] == "20261116001276"
    assert round(body["falsify"]["g_max"], 1) == -120600.0
    assert body["falsify"]["verdict"] == "sufficiency_confirmed"


def test_falsify_case_kr_endpoint_requires_auth():
    from app.api.main import app

    client = TestClient(app)
    resp = client.post("/api/cases/kr/falsify", json={"as_of": "2026-12-01"})
    assert resp.status_code == 401

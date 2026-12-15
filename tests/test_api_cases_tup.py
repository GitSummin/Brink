"""HTTP-layer tests for POST /api/cases/tup/run and /falsify — mirrors
test_api_cases_kr.py's style. run_tupperware_case/run_tupperware_falsify are
monkeypatched (no EDGAR/Claude call) so this only proves the endpoints' own
wiring: desensitize_case_result's ±inf handling, record_cost, auth."""

import base64
from datetime import date

from fastapi.testclient import TestClient

from app.config import get_settings
from app.orchestration.case_pipeline_tup import CaseResultTup, FalsifyResultTup, TraceStepTup
from tests.conftest import csrf_headers


def _auth_headers():
    settings = get_settings()
    token = base64.b64encode(f"{settings.demo_basic_auth_user}:{settings.demo_basic_auth_pass}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _fake_case_result() -> CaseResultTup:
    return CaseResultTup(
        issuer_id="0001008654", ticker="TUP", as_of=date(2023, 10, 16), tau=0.0,
        filing_accession="0001008654-23-000079", period_end="2022-12-31",
        d_value=709.8, cash_value=110.1, credit_line_total_xbrl=120.1, credit_line_available_evidenced=13.8,
        g_min=585.9, g_max=585.9, verdict="shortfall_confirmed", terminal_reason="verdict_stable",
        trace=[TraceStepTup(step=1, stage="ingest", description="...", g_min=None, g_max=None, verdict=None)],
        cost_usd=0.0,
    )


def _fake_falsify_result() -> FalsifyResultTup:
    return FalsifyResultTup(
        falsification_status="passed", subsequent_filing_accession="0001008654-24-000035",
        subsequent_filing_filed_at="2024-03-29", subsequent_filing_primary_document="tup-20230930.htm",
        subsequent_period_end="2023-09-30",
        d_value=773.4, cash_value=122.7, credit_line_available_evidenced=14.6,
        g_min=636.1, g_max=636.1, verdict="shortfall_confirmed",
        trace=[TraceStepTup(step=1, stage="falsify_conclusion", description="...", g_min=None, g_max=None, verdict=None)],
        cost_usd=0.0,
    )


def test_run_case_tup_endpoint_desensitizes_and_returns_fields(monkeypatch):
    monkeypatch.setattr("app.api.routes_cases_tup.run_tupperware_case", lambda *a, **kw: _fake_case_result())

    from app.api.main import app

    client = TestClient(app)
    resp = client.post("/api/cases/tup/run", json={"as_of": "2023-10-16", "tau": 0.0}, headers=csrf_headers(client, _auth_headers()))
    assert resp.status_code == 200
    body = resp.json()

    assert body["ticker"] == "TUP"
    assert body["period_end"] == "2022-12-31"
    assert body["d_value"] == 709.8 and body["cash_value"] == 110.1
    assert body["credit_line_available_evidenced"] == 13.8
    assert round(body["g_max"], 1) == 585.9
    assert body["g_min_unbounded"] is False  # 미확인 변수 없음 — 항상 유한값
    assert body["verdict"] == "shortfall_confirmed"


def test_falsify_case_tup_endpoint_returns_base_and_falsify(monkeypatch):
    monkeypatch.setattr("app.api.routes_cases_tup.run_tupperware_case", lambda *a, **kw: _fake_case_result())
    monkeypatch.setattr("app.api.routes_cases_tup.run_tupperware_falsify", lambda *a, **kw: _fake_falsify_result())

    from app.api.main import app

    client = TestClient(app)
    resp = client.post("/api/cases/tup/falsify", json={"as_of": "2026-12-05", "tau": 0.0}, headers=csrf_headers(client, _auth_headers()))
    assert resp.status_code == 200
    body = resp.json()

    assert round(body["base"]["g_max"], 1) == 585.9
    assert body["falsify"]["subsequent_filing_accession"] == "0001008654-24-000035"
    assert round(body["falsify"]["g_max"], 1) == 636.1
    assert body["falsify"]["verdict"] == "shortfall_confirmed"


def test_no_auth_rejected_tup():
    from app.api.main import app

    client = TestClient(app)
    resp = client.post("/api/cases/tup/run", json={"as_of": "2023-10-16"})
    assert resp.status_code == 401

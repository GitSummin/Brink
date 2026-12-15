"""내 분석 이력 — 소유권 격리가 핵심 검증 대상이다: 사용자 A가 사용자
B의 analysis_id를 직접 요청해도 접근할 수 없어야 한다(2026-12-08 사용자
지침). 실제 유료 분석 없이 repo.save_user_analysis로 직접 시딩해
검증한다(무과금, 결정론적)."""

from __future__ import annotations

import base64
import datetime
import uuid

from fastapi.testclient import TestClient

from app.api.main import app
from app.config import get_settings
from app.ledger import repo
from tests.conftest import csrf_headers


def _basic_auth_headers() -> dict[str, str]:
    settings = get_settings()
    token = base64.b64encode(f"{settings.demo_basic_auth_user}:{settings.demo_basic_auth_pass}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _client() -> TestClient:
    return TestClient(app, headers=_basic_auth_headers())


def _sample_state(ticker: str = "NDSN") -> dict:
    """호출부마다 다른 티커로 시딩할 수 있어야 한다 — 고정된 dict를
    공유하면 ticker 컬럼(저장 시 넘긴 값)과 state_json 안의 ticker가
    어긋나는 테스트 버그가 생긴다(실제로 한 번 겪음)."""
    return {
        "state": {
            "ticker": ticker, "as_of": "2026-12-03", "tau": 0.0,
            "final_verdict": "sufficiency_confirmed", "final_g_max": -580.9,
            "final_g_max_unbounded": False, "final_g_min_unbounded": True, "final_g_min": None,
            "terminal_reason": "verdict_stable", "trace": [],
        },
        "run_metadata": {"ticker": ticker, "as_of": "2026-12-03", "tau": 0.0, "source": "own_history"},
    }


def _unique_email() -> str:
    return f"account_test_{uuid.uuid4().hex[:12]}@example.com"


def _signup(client: TestClient) -> tuple[str, str]:
    email = _unique_email()
    headers = csrf_headers(client)
    resp = client.post("/api/auth/signup", json={"email": email, "password": "testpass123"}, headers=headers)
    return resp.json()["user"]["user_id"], email


def test_analyses_list_requires_login():
    client = _client()
    resp = client.get("/api/account/analyses")
    assert resp.status_code == 401


def test_analyses_list_returns_only_own_rows():
    client_a = _client()
    user_a_id, _ = _signup(client_a)
    repo.save_user_analysis(
        user_id=user_a_id, ticker="NDSN", as_of=datetime.date(2026, 12, 3), tau=0.0,
        final_verdict="sufficiency_confirmed", status="verdict_stable", state_json=_sample_state("NDSN"),
    )

    client_b = _client()
    user_b_id, _ = _signup(client_b)
    repo.save_user_analysis(
        user_id=user_b_id, ticker="DBD", as_of=datetime.date(2026, 12, 3), tau=0.0,
        final_verdict=None, status="data_missing", state_json=_sample_state("DBD"),
    )

    resp_a = client_a.get("/api/account/analyses")
    tickers_a = [row["ticker"] for row in resp_a.json()["analyses"]]
    assert "NDSN" in tickers_a
    assert "DBD" not in tickers_a

    resp_b = client_b.get("/api/account/analyses")
    tickers_b = [row["ticker"] for row in resp_b.json()["analyses"]]
    assert "DBD" in tickers_b
    assert "NDSN" not in tickers_b


def test_user_cannot_read_another_users_analysis_by_id():
    """핵심 보안 요구사항: A가 B의 analysis_id를 알아도(또는 추측해도)
    그 내용을 읽을 수 없어야 한다 — 존재 여부조차 구분되지 않도록 404."""
    client_a = _client()
    user_a_id, _ = _signup(client_a)

    client_b = _client()
    user_b_id, _ = _signup(client_b)
    analysis_id = repo.save_user_analysis(
        user_id=user_b_id, ticker="DBD", as_of=datetime.date(2026, 12, 3), tau=0.0,
        final_verdict=None, status="data_missing", state_json=_sample_state("DBD"),
    )

    # B 본인은 읽을 수 있다
    own_resp = client_b.get(f"/api/account/analyses/{analysis_id}")
    assert own_resp.status_code == 200
    assert own_resp.json()["state"]["ticker"] == "DBD"

    # A가 B의 analysis_id로 직접 요청하면 404(소유자 아님 — 403이 아니라
    # 404로, 존재 자체도 흘리지 않는다)
    cross_resp = client_a.get(f"/api/account/analyses/{analysis_id}")
    assert cross_resp.status_code == 404


def test_unauthenticated_cannot_read_any_analysis():
    client = _client()
    _, _ = _signup(client)
    user_id, _ = _signup(_client())
    analysis_id = repo.save_user_analysis(
        user_id=user_id, ticker="NDSN", as_of=datetime.date(2026, 12, 3), tau=0.0,
        final_verdict="sufficiency_confirmed", status="verdict_stable", state_json=_sample_state("NDSN"),
    )
    anon_client = _client()
    resp = anon_client.get(f"/api/account/analyses/{analysis_id}")
    assert resp.status_code == 401


def test_random_analysis_id_returns_404_not_error():
    client = _client()
    _signup(client)
    resp = client.get(f"/api/account/analyses/{uuid.uuid4()}")
    assert resp.status_code == 404


def test_saves_state_holding_real_date_objects():
    """실제 그래프 state의 "as_of"는 ISO 문자열이 아니라 datetime.date다
    (graph.py가 state["as_of"].isoformat()을 부른다). 위 _sample_state는
    처음부터 문자열을 넣어둬서 이 경로를 한 번도 밟지 않았고, 그 사이
    save_user_analysis의 json.dumps에 default=str가 빠져 있어 유료 분석이
    끝난 직후 500으로 결과가 통째로 버려졌다(2026-12-15 실행 중 발견).

    그래서 여기서는 중첩된 trace 안까지 date 객체를 그대로 넣는다 —
    default=str를 지우면 이 테스트는 TypeError로 반드시 실패한다
    (교란 확인 완료)."""
    as_of = datetime.date(2026, 12, 15)
    state = {
        "state": {
            "ticker": "PFE", "as_of": as_of, "tau": 0.0,
            "final_verdict": "sufficiency_confirmed", "terminal_reason": "verdict_stable",
            "trace": [{"step": "ingest", "period_end": datetime.date(2026, 9, 30)}],
        },
        "run_metadata": {"ticker": "PFE", "as_of": str(as_of), "source": "own_history"},
    }

    client = _client()
    user_id, _ = _signup(client)
    analysis_id = repo.save_user_analysis(
        user_id=user_id, ticker="PFE", as_of=as_of, tau=0.0,
        final_verdict="sufficiency_confirmed", status="verdict_stable", state_json=state,
    )

    resp = client.get(f"/api/account/analyses/{analysis_id}")
    assert resp.status_code == 200
    saved = resp.json()["state"]
    # date는 ISO 문자열로 내려와야 한다 — 배치 러너의 파일 저장 경로와
    # 같은 모양이어야 프런트엔드가 두 경로를 구분 없이 렌더링한다.
    assert saved["as_of"] == "2026-12-15"
    assert saved["trace"][0]["period_end"] == "2026-09-30"

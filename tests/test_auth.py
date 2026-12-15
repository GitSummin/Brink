"""회원가입·로그인·로그아웃 — bcrypt 해시, 세션 쿠키, CSRF 헤더 검사.
Claude/OpenDART/EDGAR 호출이 전혀 없어 무과금으로 전부 검증 가능."""

from __future__ import annotations

import base64
import uuid

from fastapi.testclient import TestClient

from app.api.main import app
from app.config import get_settings
from tests.conftest import csrf_headers


def _basic_auth_headers() -> dict[str, str]:
    settings = get_settings()
    token = base64.b64encode(f"{settings.demo_basic_auth_user}:{settings.demo_basic_auth_pass}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _client() -> TestClient:
    return TestClient(app, headers=_basic_auth_headers())


def _unique_email() -> str:
    return f"auth_test_{uuid.uuid4().hex[:12]}@example.com"


def test_signup_requires_csrf_header():
    client = _client()
    resp = client.post("/api/auth/signup", json={"email": _unique_email(), "password": "testpass123"})
    assert resp.status_code == 403


def test_signup_creates_session_cookie():
    client = _client()
    resp = client.post(
        "/api/auth/signup",
        json={"email": _unique_email(), "password": "testpass123", "display_name": "Test"},
        headers=csrf_headers(client),
    )
    assert resp.status_code == 200
    assert "brink_session" in resp.cookies
    body = resp.json()
    assert body["user"]["is_admin"] is False
    assert "password" not in body["user"] and "password_hash" not in body["user"]


def test_signup_rejects_duplicate_email():
    client = _client()
    email = _unique_email()
    headers = csrf_headers(client)
    first = client.post("/api/auth/signup", json={"email": email, "password": "testpass123"}, headers=headers)
    assert first.status_code == 200
    second = client.post("/api/auth/signup", json={"email": email, "password": "anotherpass123"}, headers=headers)
    assert second.status_code == 409


def test_signup_rejects_short_password():
    client = _client()
    resp = client.post(
        "/api/auth/signup", json={"email": _unique_email(), "password": "short"},
        headers=csrf_headers(client),
    )
    assert resp.status_code == 422


def test_login_with_wrong_password_rejected():
    client = _client()
    email = _unique_email()
    headers = csrf_headers(client)
    client.post("/api/auth/signup", json={"email": email, "password": "correctpass123"}, headers=headers)
    resp = client.post("/api/auth/login", json={"email": email, "password": "wrongpass123"}, headers=headers)
    assert resp.status_code == 401


def test_login_with_correct_password_succeeds():
    client = _client()
    email = _unique_email()
    headers = csrf_headers(client)
    client.post("/api/auth/signup", json={"email": email, "password": "correctpass123"}, headers=headers)
    resp = client.post("/api/auth/login", json={"email": email, "password": "correctpass123"}, headers=headers)
    assert resp.status_code == 200
    assert "brink_session" in resp.cookies


def test_me_endpoint_reflects_session():
    client = _client()
    email = _unique_email()
    headers = csrf_headers(client)
    client.post("/api/auth/signup", json={"email": email, "password": "testpass123"}, headers=headers)

    me = client.get("/api/auth/me")
    assert me.json()["user"]["email"] == email


def test_logout_invalidates_session():
    client = _client()
    email = _unique_email()
    headers = csrf_headers(client)
    client.post("/api/auth/signup", json={"email": email, "password": "testpass123"}, headers=headers)
    assert client.get("/api/auth/me").json()["user"] is not None

    logout_resp = client.post("/api/auth/logout", headers=headers)
    assert logout_resp.status_code == 200

    # 세션이 실제로 서버에서 삭제됐는지(쿠키를 그대로 들고 있어도 무효)
    after = client.get("/api/auth/me")
    assert after.json()["user"] is None


def test_logout_requires_csrf_header():
    client = _client()
    email = _unique_email()
    headers = csrf_headers(client)
    client.post("/api/auth/signup", json={"email": email, "password": "testpass123"}, headers=headers)
    resp = client.post("/api/auth/logout")  # CSRF 헤더 없음
    assert resp.status_code == 403


def test_signup_does_not_grant_admin():
    client = _client()
    resp = client.post(
        "/api/auth/signup", json={"email": _unique_email(), "password": "testpass123"},
        headers=csrf_headers(client),
    )
    assert resp.json()["user"]["is_admin"] is False


def test_rrx_case_start_still_public_no_login_no_csrf():
    """로그인 게이트는 RRX 외 티커에만 적용된다 — 기존 공개 데모는
    그대로 동작해야 한다(회귀 방지, 2026-12-08)."""
    client = _client()
    resp = client.post("/api/cases", json={"ticker": "RRX", "as_of": "2026-12-03", "tau": 0.0})
    assert resp.status_code == 200
    assert resp.json()["status"] == "pending_approval"


def test_non_rrx_case_start_requires_login():
    client = _client()
    resp = client.post(
        "/api/cases", json={"ticker": "NDSN", "as_of": "2026-12-03", "tau": 0.0},
        headers=csrf_headers(client),
    )
    assert resp.status_code == 401


def test_non_rrx_case_start_requires_csrf_header_even_when_logged_in():
    client = _client()
    email = _unique_email()
    client.post(
        "/api/auth/signup", json={"email": email, "password": "testpass123"},
        headers=csrf_headers(client),
    )
    resp = client.post("/api/cases", json={"ticker": "NDSN", "as_of": "2026-12-03", "tau": 0.0})  # CSRF 헤더 없음
    assert resp.status_code == 403


def test_csrf_cookie_issued_on_first_page_visit():
    client = _client()
    resp = client.get("/")
    assert "brink_csrf" in resp.cookies
    assert len(resp.cookies["brink_csrf"]) > 20  # secrets.token_urlsafe(32), not a placeholder


def test_csrf_cookie_stable_across_visits():
    """세션처럼 요청마다 바뀌면 그 전에 읽어둔 페이지의 fetch 호출이
    전부 무효화된다 — 같은 브라우저(쿠키 보존)에서는 고정돼야 한다.
    두 번째 응답은 쿠키가 이미 있으므로 Set-Cookie를 다시 안 보낸다
    (resp.cookies가 아니라 클라이언트가 들고 있는 쿠키 저장소 자체를
    봐야 하는 이유 — 2026-12-10, 첫 시도에서 resp.cookies로 잘못 비교해
    직접 발견)."""
    client = _client()
    client.get("/")
    first = client.cookies.get("brink_csrf")
    client.get("/")
    second = client.cookies.get("brink_csrf")
    assert first is not None
    assert first == second


def test_signup_rejects_matching_header_value_without_real_csrf_cookie():
    """기존 X-Requested-With 고정값 검사만으로는 막지 못했던 경우 —
    더블 서브밋 쿠키가 아예 없는데 헤더만 보내면 거부돼야 한다(2026-12-10
    추가 방어)."""
    client = _client()
    resp = client.post(
        "/api/auth/signup", json={"email": _unique_email(), "password": "testpass123"},
        headers={"X-Requested-With": "brink-fetch", "X-CSRF-Token": "guessed-or-stale-value"},
    )
    assert resp.status_code == 403


def test_signup_rejects_csrf_token_header_mismatched_with_cookie():
    client = _client()
    headers = csrf_headers(client)
    headers["X-CSRF-Token"] = headers["X-CSRF-Token"] + "-tampered"
    resp = client.post(
        "/api/auth/signup", json={"email": _unique_email(), "password": "testpass123"}, headers=headers,
    )
    assert resp.status_code == 403


def test_non_rrx_case_start_succeeds_when_logged_in_with_csrf_zero_cost():
    """scope_approval에서 멈추므로 비용 없음(기존 동작) — 로그인한
    사용자는 신규 발행사도 시작할 수 있어야 한다."""
    client = _client()
    email = _unique_email()
    headers = csrf_headers(client)
    client.post("/api/auth/signup", json={"email": email, "password": "testpass123"}, headers=headers)
    resp = client.post("/api/cases", json={"ticker": "NDSN", "as_of": "2026-12-03", "tau": 0.0}, headers=headers)
    assert resp.status_code == 200
    assert resp.json()["status"] == "pending_approval"


def test_session_cookie_secure_flag_follows_settings(monkeypatch):
    """세션·CSRF 쿠키의 Secure 플래그가 설정을 따르는지(2026-12-11).

    이전에는 secure=False가 코드에 박혀 있어, HTTPS로 배포해도 세션 쿠키가
    평문 http 요청에 실려 나갈 수 있었다. 양성·음성 대조군을 함께 둔다 —
    "켜면 붙는다"만 확인하면 항상 붙는 구현도 통과한다.
    """
    from starlette.responses import Response

    from app.auth import service
    from app.config import get_settings

    for enabled in (True, False):
        get_settings.cache_clear()
        monkeypatch.setenv("SESSION_COOKIE_SECURE", "true" if enabled else "false")
        resp = Response()
        service.set_session_cookie(resp, "token-abc")
        header = resp.headers.get("set-cookie", "")
        assert ("Secure" in header) is enabled, (enabled, header)

    get_settings.cache_clear()

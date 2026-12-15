"""신규 페이지 라우트(/, /analysis, /cases, /methodology, /validation,
/signup, /login, /account, /admin) 스모크 테스트 — HTML이 내려오는지,
로그인 필요 페이지가 올바르게 리다이렉트하는지만 확인한다(화면 내용
자체는 Playwright로 별도 확인됨)."""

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


_PUBLIC_PAGES = ["/", "/analysis", "/cases", "/methodology", "/validation", "/signup", "/login"]


def test_public_pages_return_html_200():
    client = _client()
    for path in _PUBLIC_PAGES:
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert "text/html" in resp.headers["content-type"]


def test_account_redirects_to_login_when_not_authenticated():
    client = _client()
    resp = client.get("/account", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login?next=/account"


def test_admin_redirects_to_login_when_not_authenticated():
    client = _client()
    resp = client.get("/admin", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login?next=/admin"


def test_admin_redirects_home_for_non_admin_logged_in_user():
    client = _client()
    client.post(
        "/api/auth/signup",
        json={"email": f"pages_test_{uuid.uuid4().hex[:12]}@example.com", "password": "testpass123"},
        headers=csrf_headers(client),
    )
    resp = client.get("/admin", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"


def test_signup_page_redirects_away_when_already_logged_in():
    client = _client()
    client.post(
        "/api/auth/signup",
        json={"email": f"pages_test_{uuid.uuid4().hex[:12]}@example.com", "password": "testpass123"},
        headers=csrf_headers(client),
    )
    resp = client.get("/signup", follow_redirects=False)
    assert resp.status_code == 303


def test_legacy_preview_routes_removed():
    """/screen, /home-preview, /screen-preview는 2026-12-11에 제거했다.

    이 테스트는 "동결(계속 200이어야 함)"의 정반대로 뒤집은 것이다 — 그
    경로들이 배포 주소에서 열리던 게 문제였기 때문이다. /home-preview는
    수치가 52개사 시절에 멈춘 **옛 랜딩 전체**를 서빙하고 있었고,
    check_p4는 templates/home.html만 보기 때문에 CI 사각지대였다.
    되살아나면 여기서 잡힌다.
    """
    client = _client()
    for path in ["/screen", "/home-preview", "/screen-preview"]:
        assert client.get(path).status_code == 404, path


def test_api_docs_surface_disabled():
    """/docs·/redoc·/openapi.json — 내부 API 전체 스펙이 배포 주소에
    공개되고 있었다. 꺼진 상태를 고정한다."""
    client = _client()
    for path in ["/docs", "/redoc", "/openapi.json"]:
        assert client.get(path).status_code == 404, path

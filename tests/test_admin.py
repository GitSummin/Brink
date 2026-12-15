"""관리자 전용 API — 일반 회원은 차단되고 관리자만 허용돼야 한다.
가입 경로로는 관리자 권한이 생기지 않는다는 것도 함께 고정한다."""

from __future__ import annotations

import base64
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


def _unique_email() -> str:
    return f"admin_test_{uuid.uuid4().hex[:12]}@example.com"


def _signup(client: TestClient) -> str:
    email = _unique_email()
    resp = client.post(
        "/api/auth/signup", json={"email": email, "password": "testpass123"},
        headers=csrf_headers(client),
    )
    return resp.json()["user"]["user_id"]


def _signup_admin(client: TestClient) -> str:
    user_id = _signup(client)
    repo.get_connection().execute("UPDATE users SET is_admin = true WHERE user_id = ?", [user_id])
    return user_id


def test_admin_users_requires_login():
    client = _client()
    assert client.get("/api/admin/users").status_code == 401


def test_admin_users_rejects_non_admin():
    client = _client()
    _signup(client)
    resp = client.get("/api/admin/users")
    assert resp.status_code == 403


def test_admin_users_allows_admin():
    client = _client()
    _signup_admin(client)
    resp = client.get("/api/admin/users")
    assert resp.status_code == 200
    users = resp.json()["users"]
    assert isinstance(users, list) and len(users) >= 1
    # 비밀번호 해시는 응답에 절대 포함되지 않는다
    assert all("password_hash" not in u and "password" not in u for u in users)


def test_admin_stats_allows_admin_and_has_real_budget_data():
    client = _client()
    _signup_admin(client)
    resp = client.get("/api/admin/stats")
    assert resp.status_code == 200
    data = resp.json()
    assert "budget" in data and "total_cost_usd" in data["budget"]
    assert "users" in data and data["users"]["total"] >= 1
    assert "analyses" in data and "by_status" in data["analyses"]


def test_signup_never_grants_admin_even_with_is_admin_field_injected():
    """가입 스키마는 extra="forbid"라 is_admin 필드를 보내도 거부되거나
    무시돼야 한다 — 일반 가입으로 관리자 권한이 생기지 않는다는 요구사항."""
    client = _client()
    email = _unique_email()
    resp = client.post(
        "/api/auth/signup",
        json={"email": email, "password": "testpass123", "is_admin": True},
        headers=csrf_headers(client),
    )
    assert resp.status_code == 422  # extra="forbid"가 알 수 없는 필드를 거부


def test_deactivate_requires_admin():
    client = _client()
    target_user_id = _signup(client)
    other_client = _client()
    _signup(other_client)
    resp = other_client.post(
        f"/api/admin/users/{target_user_id}/deactivate", headers=csrf_headers(other_client),
    )
    assert resp.status_code == 403


def test_admin_can_deactivate_and_reactivate_user():
    admin_client = _client()
    _signup_admin(admin_client)
    target_client = _client()
    target_user_id = _signup(target_client)
    headers = csrf_headers(admin_client)

    deactivate_resp = admin_client.post(f"/api/admin/users/{target_user_id}/deactivate", headers=headers)
    assert deactivate_resp.status_code == 200

    # 비활성화된 계정은 더 이상 로그인 세션을 쓸 수 없다(get_current_user가 is_active 확인)
    blocked = target_client.get("/api/auth/me")
    assert blocked.json()["user"] is None

    reactivate_resp = admin_client.post(f"/api/admin/users/{target_user_id}/activate", headers=headers)
    assert reactivate_resp.status_code == 200


def test_admin_cannot_deactivate_self():
    client = _client()
    admin_user_id = _signup_admin(client)
    resp = client.post(
        f"/api/admin/users/{admin_user_id}/deactivate", headers=csrf_headers(client),
    )
    assert resp.status_code == 400


def test_admin_actions_require_csrf_header():
    admin_client = _client()
    _signup_admin(admin_client)
    target_client = _client()
    target_user_id = _signup(target_client)
    resp = admin_client.post(f"/api/admin/users/{target_user_id}/deactivate")  # CSRF 헤더 없음
    assert resp.status_code == 403

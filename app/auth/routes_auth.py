"""회원가입·로그인·로그아웃 — 비밀번호 해시는 app/auth/security.py,
세션은 app/auth/service.py. 비밀번호·세션 토큰은 응답 바디·로그 어디에도
내보내지 않는다."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict

from app.auth.security import hash_password, validate_email, validate_password, verify_password
from app.auth.service import (
    clear_session_cookie,
    get_current_user,
    require_csrf_header,
    set_session_cookie,
)
from app.ledger import repo

router = APIRouter(prefix="/api/auth", tags=["auth"])


class SignupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    password: str
    display_name: str | None = None


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    password: str


def _public_user(user: dict) -> dict:
    return {
        "user_id": user["user_id"], "email": user["email"],
        "display_name": user["display_name"], "is_admin": user["is_admin"],
    }


@router.post("/signup")
def signup(request: SignupRequest, http_request: Request, response: Response) -> dict:
    require_csrf_header(http_request)

    email_error = validate_email(request.email)
    if email_error:
        raise HTTPException(status_code=422, detail=email_error)
    password_error = validate_password(request.password)
    if password_error:
        raise HTTPException(status_code=422, detail=password_error)

    if repo.get_user_by_email(request.email):
        raise HTTPException(status_code=409, detail="이미 가입된 이메일입니다.")

    # 일반 가입은 항상 is_admin=false — 관리자는 scripts/create_admin.py로만 생성된다.
    user_id = repo.create_user(
        email=request.email, password_hash=hash_password(request.password),
        display_name=(request.display_name or None), is_admin=False,
    )
    token = repo.create_session(user_id)
    set_session_cookie(response, token)
    return {"user": _public_user(repo.get_user_by_id(user_id))}


@router.post("/login")
def login(request: LoginRequest, http_request: Request, response: Response) -> dict:
    require_csrf_header(http_request)

    user = repo.get_user_by_email(request.email)
    if user is None or not verify_password(request.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="이메일 또는 비밀번호가 올바르지 않습니다.")
    if not user["is_active"]:
        raise HTTPException(status_code=403, detail="비활성화된 계정입니다. 관리자에게 문의하세요.")

    token = repo.create_session(user["user_id"])
    set_session_cookie(response, token)
    return {"user": _public_user(user)}


@router.post("/logout")
def logout(http_request: Request, response: Response) -> dict:
    require_csrf_header(http_request)

    token = http_request.cookies.get("brink_session")
    if token:
        repo.delete_session(token)
    clear_session_cookie(response)
    return {"status": "ok"}


@router.get("/me")
def me(http_request: Request) -> dict:
    user = get_current_user(http_request)
    return {"user": _public_user(user) if user else None}

"""세션 쿠키 수명주기 + 로그인/관리자 여부를 확인하는 FastAPI 의존성들.
세션은 JWT가 아니라 서버 저장 불투명 토큰이다 — 로그아웃 시 테이블에서
바로 지우면 즉시 무효화된다(JWT는 블록리스트 없이 즉시 폐기가 안 됨)."""

from __future__ import annotations
from app.config import get_settings

import secrets

from fastapi import HTTPException, Request, Response

from app.ledger import repo

SESSION_COOKIE_NAME = "brink_session"
SESSION_TTL_DAYS = 7
# CSRF 완화 1단계: 상태 변경 요청에 이 커스텀 헤더 동반을 요구한다 — 일반
# <form> 제출이나 <img>/<script> 태그로는 커스텀 헤더를 실을 수 없어
# 막힌다. SameSite=Lax 쿠키와 함께 쓰는 방어선(바깥쪽 Basic Auth는 교차
# 사이트 요청에도 자동으로 실리므로 CSRF 방어로 보지 않는다 — Basic
# Auth는 "누가 볼 수 있는지"만 막지 "어떤 요청이 실행되는지"는 막지
# 못한다, 2026-12-10 재점검).
CSRF_HEADER_NAME = "x-requested-with"
CSRF_HEADER_VALUE = "brink-fetch"

# CSRF 완화 2단계(2026-12-10 추가) — 더블 서브밋 쿠키. 위 고정 헤더값은
# 공개 저장소에 그대로 노출돼 있어 "비밀값"이 아니다 — Content-Type:
# text/plain으로 보내 preflight를 피하면서 서버가 그래도 JSON으로
# 파싱해주는 경우처럼 커스텀 헤더 자체를 아예 안 거치는 우회 경로가
# 이론상 있다. 이 토큰은 매 응답(render_page)에서 발급하는 예측 불가능한
# 값이고, 교차출처 스크립트는 브라우저 동일출처 정책 때문에 이 쿠키 값을
# 읽어 헤더에 그대로 실어 보낼 수 없다 — 로그인 여부와 무관하게 전 페이지에
# 동일하게 적용되는 별도 비밀값이라는 점이 핵심(세션 토큰 자체와는 독립).
CSRF_TOKEN_COOKIE_NAME = "brink_csrf"
CSRF_TOKEN_HEADER_NAME = "x-csrf-token"


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE_NAME, token, max_age=SESSION_TTL_DAYS * 86400,
        httponly=True, samesite="lax",
        secure=get_settings().session_cookie_secure, path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")


def get_current_user(request: Request) -> dict | None:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None
    user = repo.get_session_user(token)
    if user is None or not user["is_active"]:
        return None
    return user


def require_user(request: Request) -> dict:
    user = get_current_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    return user


def require_admin(request: Request) -> dict:
    user = require_user(request)
    if not user["is_admin"]:
        raise HTTPException(status_code=403, detail="관리자 권한이 필요합니다.")
    return user


def ensure_csrf_cookie(request: Request, response: Response) -> str:
    """더블 서브밋 쿠키 발급 — 이미 있으면 그대로 반환(토큰이 요청마다
    바뀌면 그 전에 읽어둔 페이지의 폼·fetch 호출이 즉시 무효화되므로
    세션처럼 수명 동안 고정값을 유지한다), 없으면 새로 만들어 내려준다.
    HttpOnly를 주지 않는다 — 프런트 JS가 document.cookie로 읽어 헤더에
    그대로 싣는 것 자체가 이 패턴의 방어 근거(교차출처 스크립트는 애초에
    이 쿠키를 읽을 수 없다)."""
    token = request.cookies.get(CSRF_TOKEN_COOKIE_NAME)
    if not token:
        token = secrets.token_urlsafe(32)
        response.set_cookie(
            CSRF_TOKEN_COOKIE_NAME, token, max_age=SESSION_TTL_DAYS * 86400,
            httponly=False, samesite="lax",
            secure=get_settings().session_cookie_secure, path="/",
        )
    return token


def require_csrf_header(request: Request) -> None:
    if request.headers.get(CSRF_HEADER_NAME, "").lower() != CSRF_HEADER_VALUE:
        raise HTTPException(status_code=403, detail="잘못된 요청입니다(브라우저에서 다시 시도해주세요).")
    cookie_token = request.cookies.get(CSRF_TOKEN_COOKIE_NAME)
    header_token = request.headers.get(CSRF_TOKEN_HEADER_NAME)
    if not cookie_token or not header_token or not secrets.compare_digest(cookie_token, header_token):
        raise HTTPException(status_code=403, detail="잘못된 요청입니다(페이지를 새로고침한 뒤 다시 시도해주세요).")

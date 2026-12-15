"""Basic Auth middleware for the build-phase demo deployment.

승인된 계획 §4/§8: 빌드 기간은 Basic Auth로 팀원만 접근, 제출 직전 사용자 지시가
있을 때만 해제한다. `/health`는 Railway 자체 헬스체크가 쓰므로 항상 예외.
"""

from __future__ import annotations

import base64
import hmac

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.config import get_settings

_EXEMPT_PATHS = {"/healthz"}


class BasicAuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        settings = get_settings()
        if not settings.demo_basic_auth_enabled or request.url.path in _EXEMPT_PATHS:
            return await call_next(request)

        header = request.headers.get("authorization", "")
        if header.startswith("Basic "):
            try:
                decoded = base64.b64decode(header[len("Basic ") :]).decode("utf-8")
                user, _, password = decoded.partition(":")
            except Exception:
                user, password = "", ""
            valid_user = hmac.compare_digest(user, settings.demo_basic_auth_user)
            valid_pass = hmac.compare_digest(password, settings.demo_basic_auth_pass)
            if valid_user and valid_pass:
                return await call_next(request)

        return Response(
            status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="Brink demo"'},
        )

"""Jinja2 템플릿 공통 설정 — 모든 페이지 라우트(main.py, auth/account/admin)가
이 모듈 하나를 통해 템플릿을 렌더링한다. 헤더의 현재 로그인 사용자·버전
표시처럼 페이지마다 반복되는 컨텍스트를 여기서 한 번만 조립한다."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.auth.service import ensure_csrf_cookie

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_TEMPLATES_DIR = _REPO_ROOT / "frontend" / "templates"

templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))


def _git_commit() -> str | None:
    # Docker 이미지는 .git을 포함하지 않아(docker/Dockerfile 참고) 아래
    # 서브프로세스 방식이 항상 실패한다 — 빌드 시점에 ENV로 구워 넣은
    # GIT_COMMIT이 있으면 그걸 먼저 쓴다(로컬 개발 venv 실행은 이 환경변수가
    # 없으므로 기존 서브프로세스 방식 그대로 동작, 하위호환).
    baked_in = os.environ.get("GIT_COMMIT")
    if baked_in and baked_in != "unknown":
        return baked_in
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=_REPO_ROOT,
            capture_output=True, text=True, timeout=5,
        )
        return out.stdout.strip() or None if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


COMMIT = _git_commit()  # 서버 기동 시 1회만 조회


def render_page(
    request: Request,
    name: str,
    *,
    active_nav: str | None = None,
    current_user: Any = None,
    status_code: int = 200,
    **extra: Any,
) -> Any:
    context: dict[str, Any] = {
        "active_nav": active_nav,
        "current_user": current_user,
        "commit": COMMIT,
        **extra,
    }
    response = templates.TemplateResponse(request, name, context, status_code=status_code)
    ensure_csrf_cookie(request, response)
    return response

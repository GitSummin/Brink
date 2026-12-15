"""관리자 전용 — 회원 목록/활성·비활성화, 서비스 운영 현황. 실제 기록이
있는 지표만 숫자로 보여주고, 추적하지 않는 지표는 "집계 데이터 없음"을
프런트가 표시할 수 있도록 null/누락으로 내려준다(값을 지어내지 않음).
비밀번호 해시·세션 토큰·API 키는 여기서도 절대 내려주지 않는다."""

from __future__ import annotations

import datetime

from fastapi import APIRouter, Depends, HTTPException, Request

from app.auth.service import require_admin, require_csrf_header
from app.config import get_settings
from app.ledger import repo

router = APIRouter(prefix="/api/admin", tags=["admin"])

# user_analyses.status에 실제로 쓰이는 terminal_reason 값(app/orchestration/graph.py
# 참고) 중 "정상 종료"로 보는 것 — 그 외는 전부 "실패/미결"로 집계한다.
_SUCCESS_STATUSES = {"verdict_stable"}


def _public_user(user: dict) -> dict:
    return {
        "user_id": user["user_id"], "email": user["email"], "display_name": user["display_name"],
        "is_admin": user["is_admin"], "is_active": user["is_active"], "created_at": str(user["created_at"]),
    }


@router.get("/users")
def list_users(_admin: dict = Depends(require_admin)) -> dict:
    return {"users": [_public_user(u) for u in repo.list_users()]}


@router.post("/users/{user_id}/activate")
def activate_user(user_id: str, request: Request, _admin: dict = Depends(require_admin)) -> dict:
    require_csrf_header(request)
    repo.set_user_active(user_id, True)
    return {"status": "ok"}


@router.post("/users/{user_id}/deactivate")
def deactivate_user(user_id: str, request: Request, admin: dict = Depends(require_admin)) -> dict:
    require_csrf_header(request)
    if user_id == admin["user_id"]:
        raise HTTPException(status_code=400, detail="자기 자신의 계정은 비활성화할 수 없습니다.")
    repo.set_user_active(user_id, False)
    return {"status": "ok"}


@router.get("/stats")
def stats(_admin: dict = Depends(require_admin)) -> dict:
    settings = get_settings()
    today = datetime.date.today().isoformat()
    by_status = repo.count_user_analyses_by_status()
    total_analyses = sum(by_status.values())
    success = sum(v for k, v in by_status.items() if k in _SUCCESS_STATUSES)
    failure = total_analyses - success

    return {
        "budget": {
            "date": today,
            "total_cost_usd": repo.get_daily_cost_usd(today),
            "daily_budget_usd": settings.global_daily_budget_usd,
        },
        "users": {"total": repo.count_users()},
        "analyses": {
            # 이 회원 기능이 생긴 이후(user_analyses 테이블 도입) 새로 실행된
            # 분석만 집계된다 — 그 이전 /screen 실행 이력은 사용자에 연결된
            # 적이 없어 포함되지 않는다(화면에 그 범위를 그대로 밝힌다).
            "total": total_analyses, "success": success, "failure_or_pending": failure,
            "by_status": by_status,
        },
    }

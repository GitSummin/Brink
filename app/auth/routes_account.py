"""내 분석 이력 — 로그인한 회원 본인의 user_analyses만 조회한다.
analysis_id로 직접 요청해도 소유자가 아니면 404(다른 회원 것인지조차
알 수 없게, app/ledger/repo.py의 get_user_analysis 참고)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.auth.service import require_user
from app.ledger import repo

router = APIRouter(prefix="/api/account", tags=["account"])


@router.get("/analyses")
def list_my_analyses(user: dict = Depends(require_user)) -> dict:
    return {"analyses": repo.list_user_analyses(user["user_id"])}


@router.get("/analyses/{analysis_id}")
def get_my_analysis(analysis_id: str, user: dict = Depends(require_user)) -> dict:
    saved = repo.get_user_analysis(analysis_id, user["user_id"])
    if saved is None:
        raise HTTPException(status_code=404, detail="해당 분석 결과를 찾을 수 없습니다.")
    return saved

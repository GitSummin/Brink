"""비밀번호 해시(bcrypt)와 가입 입력 검증. 평문 비밀번호는 이 모듈
경계를 넘어가지 않는다 — 호출부는 해시만 저장·비교한다."""

from __future__ import annotations

import re

import bcrypt

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LENGTH = 8
# bcrypt는 72바이트를 넘는 입력을 조용히 잘라버리는 구현이 많아(버전마다
# 동작이 다름) — 사용자가 "더 긴 비밀번호를 썼는데 왜 안 되지" 식의
# 혼란을 겪지 않도록 가입 단계에서 먼저 길이를 제한한다.
MAX_PASSWORD_LENGTH = 72


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except ValueError:
        # 저장된 해시 형식이 깨진 경우(이론상 발생 안 해야 함) — 인증 실패로 처리
        return False


def validate_email(email: str) -> str | None:
    if not email or not _EMAIL_RE.match(email.strip()):
        return "올바른 이메일 형식이 아닙니다."
    return None


def validate_password(password: str) -> str | None:
    if not password or len(password) < MIN_PASSWORD_LENGTH:
        return f"비밀번호는 최소 {MIN_PASSWORD_LENGTH}자 이상이어야 합니다."
    if len(password.encode("utf-8")) > MAX_PASSWORD_LENGTH:
        return f"비밀번호는 {MAX_PASSWORD_LENGTH}자를 넘을 수 없습니다."
    return None

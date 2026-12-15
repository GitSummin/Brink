"""최초 관리자 계정 생성/승격 CLI — 일반 가입 화면에는 "관리자로 승격"
버튼이 없다(의도적으로 UI 밖에 둠, 2026-12-08 사용자 지침: "최초
관리자는 문서화된 로컬 설정 또는 CLI로 생성"). 로컬 서버가 쓰는 것과
같은 DuckDB 파일을 직접 여는 단일 프로세스 스크립트이므로, 서버가
실행 중일 때 함께 돌리면 안 된다(단일 writer 제약 — 서버를 잠깐
멈추고 실행).

사용법:
    python scripts/create_admin.py --email you@example.com --password ...
    (이미 가입된 이메일이면 비밀번호는 무시하고 is_admin=true로만 승격)
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.auth.security import hash_password, validate_email, validate_password  # noqa: E402
from app.ledger import repo  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--password", help="생략하면 안전하게 터미널에서 입력받는다(가입이 필요한 경우만 사용)")
    parser.add_argument("--display-name", default=None)
    args = parser.parse_args()

    email_error = validate_email(args.email)
    if email_error:
        print(f"오류: {email_error}", file=sys.stderr)
        return 1

    existing = repo.get_user_by_email(args.email)
    if existing:
        repo.get_connection().execute(
            "UPDATE users SET is_admin = true WHERE user_id = ?", [existing["user_id"]],
        )
        print(f"기존 계정 {args.email}을(를) 관리자로 승격했습니다.")
        return 0

    password = args.password or getpass.getpass("새 관리자 비밀번호: ")
    password_error = validate_password(password)
    if password_error:
        print(f"오류: {password_error}", file=sys.stderr)
        return 1

    user_id = repo.create_user(
        email=args.email, password_hash=hash_password(password),
        display_name=args.display_name, is_admin=True,
    )
    print(f"관리자 계정을 새로 만들었습니다: {args.email} (user_id={user_id})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

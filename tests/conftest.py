"""`live`-marked tests (real paid Claude API calls) are excluded from the
default `pytest` run regardless of whether ANTHROPIC_API_KEY is set — the
default regression suite must stay deterministic and free. Run them
explicitly with `pytest --run-live`."""

import os
import tempfile
import uuid
from datetime import date
from pathlib import Path

# 2026-12-14 — 테스트를 **운영 DuckDB에서 완전히 격리**한다.
# 지금까지 테스트가 사용자의 실제 data/brink.duckdb를 그대로 썼고, 그래서
# 실제 분석을 돌릴 때마다 테스트 결과가 바뀌었다. 실측으로 두 번 겪었다:
#  (1) 하루 실제 사용액이 GLOBAL_DAILY_BUDGET_USD($2)를 넘자 케이스 생성
#      엔드포인트가 429를 돌려줘 test_api_cases*.py 8건이 한꺼번에 깨짐.
#  (2) 발행사 확장 실행으로 investigation 이력이 쌓이자
#      should_cross_check()의 유형별 통계가 바뀌어 교차검증이 새로 발동,
#      fixture_plan에 cross_check 키가 없는 테스트 23건이 깨짐.
# 둘 다 "테스트가 가변적인 실제 누적 상태에 의존"하는 같은 결함이다.
# 세션마다 빈 임시 DB를 쓰면 이 부류가 통째로 사라진다 — 스키마는
# repo.get_connection()이 첫 연결에서 자동 적용하므로(schema.sql 전체가
# CREATE TABLE IF NOT EXISTS) 마이그레이션이 필요 없고, 데이터 시드만
# 아래에서 한 번 넣어 준다(CI가 이미 같은 순서로 돌고 있다).
#
# conftest는 app 모듈보다 먼저 로드되므로 get_settings()의 lru_cache보다
# 앞선다 — 환경변수가 .env보다 우선한다.
_TEST_DB_DIR = tempfile.mkdtemp(prefix="brink-test-db-")
os.environ["DUCKDB_PATH"] = str(Path(_TEST_DB_DIR) / "test.duckdb")
os.environ.setdefault("GLOBAL_DAILY_BUDGET_USD", "1000")

# 2026-12-14 — 테스트가 "실제 누적 일일 사용액"에 의존하던 결함을 막는다.
# app/api/global_guard.check_daily_budget()는 daily_budget_usage 테이블의
# 오늘 합계를 실제 .env의 GLOBAL_DAILY_BUDGET_USD(=2)와 비교하므로, 그날
# 실제 분석에 $2를 넘겨 쓰면 케이스 생성 엔드포인트가 429를 돌려주고
# test_api_cases*.py 8건이 한꺼번에 깨진다(실측으로 겪음 — 신규 발행사
# 확장 배치로 하루 $2.4를 쓴 직후 재현). 테스트는 과금 가드의 임계값을
# 검증하는 게 목적이 아니므로(그건 별도 단위 테스트의 몫) 여기서 넉넉한
# 값으로 고정한다. os.environ이 .env보다 우선하고, conftest는 app 모듈이
# import되기 전에 로드되므로 get_settings()의 lru_cache보다 앞선다.
# 실제 DB의 사용액 기록은 건드리지 않는다(사용자의 진짜 과금 추적 데이터).
os.environ.setdefault("GLOBAL_DAILY_BUDGET_USD", "1000")

import pytest
from fastapi.testclient import TestClient

from app.ledger import repo


def csrf_headers(client: TestClient, extra: dict[str, str] | None = None) -> dict[str, str]:
    """상태 변경 POST 전에 실제 브라우저가 하는 일(페이지 방문 -> 더블
    서브밋 쿠키 수신 -> 그 값을 헤더로 되돌려보냄)을 테스트에서 그대로
    재현한다(2026-12-10, app.auth.service.ensure_csrf_cookie/
    require_csrf_header 참고). BasicAuthMiddleware가 전역 적용돼 있어
    client가 기본 Authorization 헤더를 안 갖고 있으면(TestClient(app,
    headers=...) 패턴이 아니라 매 호출마다 넘기는 파일들, 예:
    test_api_cases.py) 이 함수의 내부 GET "/"도 extra로 그 헤더를 받아야
    한다 — 반환값에도 그대로 합쳐서 돌려주므로 호출부는 이 한 번의
    반환값만 그대로 요청 헤더로 쓰면 된다."""
    client.get("/", headers=extra)
    token = client.cookies.get("brink_csrf")
    result = {"X-Requested-With": "brink-fetch", "X-CSRF-Token": token or ""}
    if extra:
        result.update(extra)
    return result


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-live", action="store_true", default=False,
        help="also run tests marked 'live' (real Claude API calls, costs money)",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "live: makes a real Claude API call; run with --run-live")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--run-live"):
        return
    skip_live = pytest.mark.skip(reason="live test — run with 'pytest --run-live' to include it")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)


# 2026-12-14 — 신규발행사 교차검증 강제(graph.py::state["is_first_real_run"],
# repo.has_any_real_run) 추가 이후 실측으로 발견: 완전히 새 DB(CI 러너,
# 매번 비어 있음)에서는 test_api_cases.py의 RRX HTTP 레이어 테스트들이
# "이 세션에서 RRX를 처음 건드리는 테스트"가 됐을 때만 force=True가 걸려
# unmocked verify_extraction을 호출해 FixtureNotFound로 깨진다 — 어떤
# 테스트가 "처음"인지는 pytest 수집 순서에 좌우되는 취약한 우연이었다.
# RRX·Tupperware·국도화학(007690)은 실제 시스템에서 전혀 "신규"가 아닌
# 가장 많이 검증된 큐레이션 데모이므로, 세션 시작 시 한 번 "이미 real로
# 실행된 적 있음" 기록을 심어 두는 게 사실과도 맞다 — 개별 테스트를
# 하나씩 패치하는 대신(미래의 비슷한 테스트도 똑같이 취약해짐) 여기
# 한 곳에서 근본적으로 해결한다.
@pytest.fixture(autouse=True, scope="session")
def _seed_concept_tags_into_fresh_test_db() -> None:
    """위 임시 DB는 매 세션 비어 있으므로, concept_tag_candidates를 한 번
    시드한다 — resolve_concept_tags가 알려진 태그를 찾는다고 전제하는
    테스트가 많다(CI 워크플로가 pytest 앞에 같은 스크립트를 돌리는 것과
    동일한 이유·동일한 순서). 멱등이라 중복 실행해도 안전하다."""
    from scripts.seed_concept_tags import main as seed_concept_tags

    seed_concept_tags()


@pytest.fixture(autouse=True, scope="session")
def _seed_curated_tickers_as_not_new(request: pytest.FixtureRequest) -> None:
    if request.config.getoption("--run-live"):
        return  # live 테스트는 진짜 real 실행 이력을 그대로 보는 게 맞음
    for ticker in ("RRX", "TUP", "007690"):
        repo.insert_trace_event(
            case_id=str(uuid.uuid4()), ticker=ticker, as_of=date(2026, 1, 1), step=1, stage="ingest",
            description="test session seed — curated ticker treated as not-new", g_min=None, g_max=None,
            verdict=None, evidence_span_ids=[], trace_id="test-session-seed",
        )

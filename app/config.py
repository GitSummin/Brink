from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    anthropic_api_key: str = ""
    opendart_api_key: str = ""
    edgar_user_agent: str = "Brink-KIC-AI-Agent-Competition contact@example.com"

    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    demo_basic_auth_enabled: bool = True
    demo_basic_auth_user: str = "brink"
    demo_basic_auth_pass: str = "changeme"

    # 세션·CSRF 쿠키에 Secure 플래그를 붙일지(2026-12-11). 지금까지
    # secure=False가 코드에 박혀 있었다 — localhost(http)에서는 그래야
    # 쿠키가 붙지만, HTTPS로 배포하면 세션 쿠키가 평문 http 요청에도
    # 실려 나갈 수 있다. 기본값은 로컬 개발이 그대로 돌아가도록 False로
    # 두고, 배포 환경에서 SESSION_COOKIE_SECURE=true로 켠다.
    session_cookie_secure: bool = False

    # 서버 전역 가드 — 건당 예산($3/12회/240초, orchestration/budget.py)과는 별개로
    # Basic Auth 해제 여부와 무관하게 항상 적용되는 서버 전체 비용 안전장치.
    # 2026-12-14 — 기본값을 20.0에서 2.0으로 낮췄다: 로그인만 하면 누구나
    # "새 발행사 분석" 탭에서 실비용 실행을 걸 수 있는데(가입에 이메일 인증
    # 등 추가 제동이 없음), 실제 Anthropic Console 잔액이 이 기본값보다
    # 훨씬 적었던 시점에 $20 상한은 사실상 무제한이나 다름없었다. 실제
    # 배포 시에는 그 시점의 실제 잔액에 맞춰 이 값을 직접 조정할 것 — 이
    # 숫자는 "안전한 기본값"이지 실제 잔액을 아는 값이 아니다.
    global_max_concurrent_cases: int = 3
    global_daily_budget_usd: float = 2.0

    duckdb_path: str = "./data/brink.duckdb"

    # LangGraph 체크포인터 백엔드 — "memory" | "sqlite".
    # 개발 환경(이 저장소가 올라가 있는 공유 NFS 클러스터)에서는 SQLite 파일
    # 락이 NFS 위에서 멈춰버리는 현상(.nfs 고아 파일 생성, 잠금 대기 중 D-state
    # 행)이 실제로 재현되어 기본값을 memory로 둔다. Railway처럼 로컬 디스크를
    # 쓰는 배포 환경에서는 CHECKPOINT_BACKEND=sqlite로 바꿔 프로세스 재시작 간
    # 체크포인트가 파일에 남도록 전환한다.
    checkpoint_backend: str = "memory"
    checkpoint_sqlite_path: str = "./data/graph_checkpoints.db"

    # 고도화 5단계(검색 인프라 스케일링, 2026-12-13) — "bm25" | "hybrid".
    # 배선용 플래그만 — 이번 단계에서는 이 값을 실제로 읽어 분기하는
    # 호출부가 아직 없다(모든 프로덕션 노드는 여전히 locate_sections(BM25)
    # 를 직접 호출). 기본값 전환은 WMB 회귀 재검증 결과를 사용자가 확인한
    # 뒤 별도로 승인할 결정이라 의도적으로 보류.
    retrieval_backend: str = "bm25"


@lru_cache
def get_settings() -> Settings:
    return Settings()

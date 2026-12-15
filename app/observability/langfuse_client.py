"""Langfuse SDK 클라이언트 래퍼(관측성 인프라, 2026-12-11).

app/llm/client.py가 Anthropic SDK를 감싸는 것과 같은 역할 분리 — 이 모듈은
Langfuse SDK(v5, OTel 기반 통합 클라이언트) 호출만 알고 CaseState나 DuckDB는
전혀 모른다.

설치된 langfuse==5.3.0 소스(_client/client.py)를 직접 확인한 결과:
- public_key/secret_key에 ""를 넘기면 SDK 내부 가드(`if public_key is None`)가
  빈 문자열은 걸러내지 않아 실제로 리소스 매니저를 만들려다 실패한다 —
  "설정 안 됨" 판정은 우리 쪽에서 먼저 명시적으로 해야 한다.
- host=""는 SDK 내부 or-체인 때문에 사실 안전하지만, None으로 바꿔
  넘기는 쪽이 의도를 코드에서 바로 읽을 수 있다.
- SDK는 LANGFUSE_HOST/LANGFUSE_PUBLIC_KEY/LANGFUSE_SECRET_KEY를 자체적으로
  os.environ에서도 읽지만, 이 프로젝트는 pydantic-settings의 env_file
  파싱만 쓰고 os.environ을 실제로 채우는 load_dotenv() 호출이 없다 — 그래서
  이 래퍼는 항상 get_settings()에서 값을 명시적으로 꺼내 넘기고, SDK의
  환경변수 자동 인식에는 의존하지 않는다.

Langfuse는 판정 로직에 필요한 게 아니라 순수 관측 보조 기능이다 — 계정이
없으면(공개키·비밀키 둘 다 없음) get_langfuse_client()가 None을 돌려주고,
호출부(case_trace.py)가 그 경우 전송만 조용히 건너뛴다.
"""

from __future__ import annotations

from langfuse import Langfuse

from app.config import get_settings

_client: Langfuse | None = None
_configured: bool | None = None  # None=아직 판단 전; True/False로 캐싱(캐시된 "없음"과 "아직 안 봄"을 구분해야 함)


def get_langfuse_client() -> Langfuse | None:
    global _client, _configured
    if _configured is None:
        settings = get_settings()
        if settings.langfuse_public_key and settings.langfuse_secret_key:
            _client = Langfuse(
                public_key=settings.langfuse_public_key,
                secret_key=settings.langfuse_secret_key,
                host=settings.langfuse_host or None,
            )
            _configured = True
        else:
            _client = None
            _configured = False
    return _client


def reset_langfuse_client_cache() -> None:
    """설정을 바꾼 뒤 재평가가 필요한 테스트 전용 훅 — app.llm.client.
    reset_llm_client_cache와 동일한 목적·모양."""
    global _client, _configured
    _client = None
    _configured = None


def trace_id_for_case(case_id: str) -> str:
    """case_id에서 결정론적으로 Langfuse trace_id를 유도한다. 순수 함수
    (sha256(seed) 기반 해시 — 네트워크 호출도 클라이언트 인스턴스도
    필요 없음). start_case()가 scope_approval의 interrupt()에서 멈추고
    resume_case()가 나중에(다른 HTTP 요청, 심지어 다른 프로세스에서도)
    이어받는 구조라, case_id만으로 동일한 트레이스를 다시 찾아낼 수
    있어야 한다 — OTel의 ambient-context 자동 중첩은 이 경계를 넘지
    못한다. 매번 재계산한다(캐싱 안 함) — CaseState에 필드를 하나 더
    선언할 이유가 없을 만큼 쌈."""
    return Langfuse.create_trace_id(seed=case_id)

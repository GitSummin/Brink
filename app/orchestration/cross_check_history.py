"""신뢰도 인식 추출 + 2차 교차검증(고도화 3단계, 2026-12-11) — 언제
verify_extraction(app/extraction/cross_check.py)을 호출할지 결정하고,
그 결과를 영구 기록·조회한다. investigation_history.py(2단계)와 동일한
역할 분리 — 이 모듈은 CaseState를 전혀 모르는 순수 함수만 두고, graph.py
가 state에서 필요한 값을 뽑아 넘긴다.

트리거가 3종인 이유(기획서 원문은 confidence+이력 2종만 명시):
이 코드베이스에 이미 고정된 실제 라이브 버그(app/llm/fixtures/
rrx_8k_replay_after_wrong_facility.json — 한 문장에 두 시설이 나열되자
모델이 틀린 쪽을 골랐고, 그 confidence는 0.95였다) confidence 문턱만으론
못 잡는다 — "존재하는 여러 숫자 중 틀린 걸 선택"하는 오류라 모델이
스스로 틀렸다는 걸 알 신호가 없기 때문이다. 그래서 신뢰도·이력과
독립적인 구조적 트리거(다른 후보의 키워드가 같은 창에 같이 등장)를
추가했다 — 이미 계산돼 있는 데이터만 재사용해 추가 비용이 없다."""

from __future__ import annotations

import re

from app.extraction.guard import _GENERIC_FACILITY_WORDS
from app.ledger import repo

LOW_CONFIDENCE_THRESHOLD = 0.9
# 과거 검사가 이 건수 이상 쌓여야 불일치율을 신뢰한다(1~2건의 우연으로
# 트리거가 흔들리지 않게) — investigation_history.py의 priority_score가
# "데이터가 쌓이기 전엔 참고만" 두는 것과 같은 보수적 원칙.
_MIN_HISTORY_SAMPLE = 5
_HIGH_DISAGREEMENT_RATE = 0.3

# 키워드 근처(앞뒤 이 글자 수 이내)에 숫자가 있어야 "충돌"로 본다 —
# graph.py의 _SCALE_PROXIMITY_CHARS(60)와 같은 "같은 절 안" 기준. 실제
# 목표 버그(rrx_8k_replay_after_wrong_facility — 한 문장에 "Delayed Draw
# Term Loan $850.0M and ... Revolving line of credit $1,500.0M")처럼 다른
# 시설의 이름과 그 시설 자신의 금액이 가까이 붙어 있는 경우만 잡는다.
# 그냥 같은(최대 4500자) 창 안에 다른 시설 이름이 등장하기만 해도
# 충돌로 보면 NDSN류(여러 시설을 각자 문단에서 설명하되 같은 창에
# 들어오는 발행사)에서 거의 모든 조사가 트리거돼 버린다(실측으로 확인된
# 회귀, 2026-12-11) — "이름이 같은 창에 있다"가 아니라 "이름과 숫자가
# 같은 문장/절에 있다"로 좁혀야 실제 목표 버그의 전제조건과 정확히 맞는다.
_KEYWORD_NUMBER_PROXIMITY_CHARS = 60
_NUMBER_RE = re.compile(r"[\d][\d,]*\.?\d*")


def _has_keyword_near_a_number(text: str, keywords: list[str]) -> bool:
    for keyword in keywords:
        for match in re.finditer(re.escape(keyword), text, re.IGNORECASE):
            start = max(0, match.start() - _KEYWORD_NUMBER_PROXIMITY_CHARS)
            end = min(len(text), match.end() + _KEYWORD_NUMBER_PROXIMITY_CHARS)
            if _NUMBER_RE.search(text[start:end]):
                return True
    return False


def should_cross_check(
    *,
    confidence: float,
    resource_type: str | None,
    window_text: str,
    other_candidates: list[dict],
    history_by_resource_type: dict[str, dict] | None,
    force: bool = False,
) -> tuple[bool, str]:
    """반환값: (교차검증 실행 여부, 트리거 이유 — 'low_confidence' |
    'historical_disagreement' | 'keyword_collision' | 'first_real_run',
    여러 개면 '+'로 결합). 아무 트리거도 없으면 (False, "") — 이 경우
    verify_extraction은 호출 자체가 안 되므로 추가 비용이 0이다.

    force(2026-12-14 추가) — "이 발행사를 real로 실행해 본 적이 한 번도
    없다"는 사실 자체가 추가 안전장치가 필요하다는 신호라고 보고, 신뢰도·
    이력과 무관하게 무조건 교차검증한다(graph.py의 state["is_first_real_run"]
    에서 옴). 기본값 False라 호출부가 안 넘기면 기존과 완전히 동일하게
    동작 — 회귀 없음."""
    reasons: list[str] = []

    if force:
        reasons.append("first_real_run")

    if confidence < LOW_CONFIDENCE_THRESHOLD:
        reasons.append("low_confidence")

    if resource_type and history_by_resource_type:
        stats = history_by_resource_type.get(resource_type)
        if stats and stats.get("checked_count", 0) >= _MIN_HISTORY_SAMPLE:
            disagreement_rate = stats["disagree_count"] / stats["checked_count"]
            if disagreement_rate >= _HIGH_DISAGREEMENT_RATE:
                reasons.append("historical_disagreement")

    # "Facility"/"Credit"/"Loan" 같은 일반 단어는 신용계약 안의 모든 시설
    # 이름에 공통으로 들어가 있어 구분력이 없다(app/extraction/guard.py의
    # facility_identity_plausible이 같은 이유로 이미 제외하는 것과 동일한
    # 단어 집합) — 그 시설만의 구분력 있는 단어가 있을 때만 검사한다.
    for other in other_candidates:
        keywords = [
            k for k in (other.get("name_keywords") or ())
            if k.strip() and k.strip().lower() not in _GENERIC_FACILITY_WORDS
        ]
        if _has_keyword_near_a_number(window_text, keywords):
            reasons.append("keyword_collision")
            break

    if not reasons:
        return False, ""
    return True, "+".join(reasons)


def record_cross_check_outcome(
    *,
    case_label: str,
    ticker: str,
    cik: str | None,
    object_type: str,
    resource_type: str | None,
    resource_name: str,
    candidate_value: float,
    extraction_confidence: float,
    trigger_reason: str,
    outcome: str,
    corrected_value: float | None,
    reason: str,
    llm_calls: int,
    cost_usd: float,
) -> str:
    return repo.insert_extraction_cross_check(
        case_label=case_label, ticker=ticker, cik=cik, object_type=object_type,
        resource_type=resource_type, resource_name=resource_name, candidate_value=candidate_value,
        extraction_confidence=extraction_confidence, trigger_reason=trigger_reason, outcome=outcome,
        corrected_value=corrected_value, reason=reason, llm_calls=llm_calls, cost_usd=cost_usd,
    )


def get_disagreement_stats_for_resource_types(resource_types: list[str]) -> dict[str, dict]:
    """should_cross_check에 넘길 과거 통계를 조회한다. 이력이 없는
    resource_type은 반환 dict에 키가 없다."""
    stats = repo.get_cross_check_disagreement_stats(resource_types)
    for s in stats.values():
        s["disagreement_rate"] = s["disagree_count"] / s["checked_count"] if s["checked_count"] else 0.0
    return stats

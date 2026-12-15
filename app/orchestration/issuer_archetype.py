"""발행사 아키타입 분류(고도화, 2026-12-14) — "비슷한 유형의 발행사는
비슷하게 다룬다"는 일반화 축. investigation_history.py가 이미 자원
유형(resource_type)별 과거 조사 통계를 전체 발행사에 걸쳐 축적하는데,
그건 "같은 자원 유형"만 비교한다 — 이 모듈은 "발행사 자체의 특성"으로
한 단 더 묶는다.

2단계로 나눈 이유: 무료 스크리닝 단계(ingest 직후, D·현금 비율만 앎)에서
이미 "현금이 넉넉해 조사가 거의 필요 없을 발행사"와 "조사가 필요할
발행사"를 가를 수 있다(이번 세션의 한국 발행사 확장 때 손으로 하던
스크리닝을 그대로 코드화한 것). "시설이 1개뿐인지 여러 개 겹치는지"는
discover_facilities가 실제로 후보를 찾아야(= 이미 유료 호출 한 번
지불한 뒤) 알 수 있어 분리했다 — 완전 무료로는 얻을 수 없는 정보다
(discover_facilities 자체가 Haiku 1회 호출).

시장 공통 설계다 — 미국/한국 둘 다 이 두 단계만 쓴다. case_pipeline_kr.py
(국도화학 전용 구 파이프라인)의 "지급보증" 개념은 이 일반 공통 경로
(graph.py)에는 아예 없어서(그 전용 모듈에만 있는 로직) 아키타입에
포함하지 않았다 — 실제로 존재하지 않는 데이터로 분류하지 않는다."""

from __future__ import annotations

# 한국 발행사 확장 스크리닝 때 쓴 기준과 동일 — 현금이 D보다 여유 있게
# 많으면(20% 이상 초과) 투자 없이도 즉시 충족확정될 가능성이 높아
# "조사 우선순위"를 따질 필요 자체가 거의 없는 발행사로 본다.
_CASH_RICH_RATIO_THRESHOLD = 1.2

CASH_RICH = "현금풍부형"
NEEDS_INVESTIGATION = "조사필요형"
SINGLE_FACILITY = "단일시설형"
MULTI_FACILITY = "다중시설혼재형"


def classify_tier1(d_value: float, cash_value: float) -> tuple[str, dict]:
    """무료 1단계 — ingest() 직후(d_value/cash_value 확정 시점)에 호출.
    반환: (archetype, basis) — basis는 분류 근거를 숫자로 남겨 추측이
    아니라는 걸 나중에도 확인할 수 있게 한다."""
    ratio = (cash_value / d_value) if d_value else float("inf")
    archetype = CASH_RICH if ratio >= _CASH_RICH_RATIO_THRESHOLD else NEEDS_INVESTIGATION
    return archetype, {"cash_to_d_ratio": ratio, "d_value": d_value, "cash_value": cash_value}


def classify_tier2(facility_count: int) -> tuple[str, dict]:
    """유료 2단계 — discover_facilities() 이후(credit_facility_candidates
    확정 시점)에 호출. facility_count=0은 분류하지 않는다(호출부가 이미
    "후보 없음"을 다른 방식으로 처리하므로 이 분류 대상이 아님)."""
    archetype = SINGLE_FACILITY if facility_count <= 1 else MULTI_FACILITY
    return archetype, {"facility_count": facility_count}

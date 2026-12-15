"""verify_extraction — 신뢰도 인식 추출 + 2차 교차검증(고도화 3단계,
2026-12-11). extractor.py와는 방향이 반대다: extractor.py는 "원문에서
값을 뽑아낸다"(생성), 이 모듈은 "이미 나온 값이 맞는지 반증을
시도한다"(검증) — 그래서 별도 파일로 분리했다.

PLANNING 티어(Sonnet)로 호출한다 — extract_credit_facility은 항상
BULK_EXTRACTION(Haiku)이라, "더 저렴한 모델"이 아니라 "진짜 다른
가중치"가 기획서가 Qwen3-8B 대조로 의도했던 "독립적인 두 번째 체크"의
실질이다. 프롬프트도 한국어(이 코드베이스의 PLANNING 호출 관례 —
rank_unknowns/draft_dd_question과 동일, extractor.py의 영어 관례를
따르지 않음)."""

from __future__ import annotations

from app.extraction.schemas import CROSS_CHECK_TOOL_SCHEMA, CrossCheckResult
from app.llm.client import LLMClient, LLMResponse, ModelTier

_SYSTEM_PROMPT = (
    "당신은 공시 근거 기반 차환 위험 검토 Agent의 독립 재검증 모듈입니다. "
    "다른 모듈이 이미 발췌문에서 수치를 하나 추출했습니다 — 당신의 역할은 "
    "그 수치를 그대로 믿지 않고, 발췌문을 다시 처음부터 읽어 그 수치가 "
    "지정된 항목의 값으로 실제로 타당한지 독립적으로 판단하는 것입니다. "
    "같은 발췌문 안에 여러 시설·여러 숫자가 함께 등장할 수 있습니다 — "
    "후보 수치가 전체 합계나 다른 시설/항목의 숫자와 섞인 것은 아닌지 "
    "주의하세요. 후보 수치가 맞다고 판단되면 agrees_with_candidate=true로, "
    "다른 숫자가 더 적합하다고 판단되면 false와 그 숫자를 corrected_value로 "
    "응답하세요. 더 적합한 숫자를 찾지 못했지만 후보도 확신할 수 없으면 "
    "false와 corrected_value=null로 응답하세요 — 틀린 걸 맞다고 하는 것보다 "
    "확신 없음을 솔직히 표시하는 게 낫습니다. 제공된 도구로만 응답하세요."
)


def verify_extraction(
    llm_client: LLMClient,
    *,
    span_text: str,
    target_label: str,
    field_description: str,
    candidate_value: float,
    fixture_key: str | None = None,
) -> tuple[CrossCheckResult, LLMResponse]:
    """Returns (cross_check_result, llm_response). span_text는 investigate()가
    이미 조회해 둔 window_text를 그대로 재사용한다 — 새 검색·새 조회 비용이
    없다."""
    user = (
        f"<filing_excerpt>\n{span_text}\n</filing_excerpt>\n\n"
        f"확인 대상 항목: '{target_label}'의 {field_description}\n"
        f"다른 모듈이 추출한 후보 수치: {candidate_value:,.1f}\n\n"
        "위 발췌문이 이 후보 수치를 이 항목의 값으로 실제로 뒷받침하는지 확인하세요."
    )
    response = llm_client.complete_with_tool(
        tier=ModelTier.PLANNING, system=_SYSTEM_PROMPT, user=user, tool=CROSS_CHECK_TOOL_SCHEMA,
        fixture_key=fixture_key,
    )
    if response.parsed is None:
        raise ValueError(f"verify_extraction produced no tool call (stop_reason={response.stop_reason})")
    result = CrossCheckResult.model_validate(response.parsed)
    return result, response

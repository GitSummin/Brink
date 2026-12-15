"""개념(concept) -> 실제 태그/계정명 해석(고도화 1단계, 2026-12-10).

D(12개월 내 상환 원금)·현금 같은 "개념"이 발행사마다 다른 XBRL 태그
(RRX는 LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths,
Tupperware는 DebtCurrent)나 DART 계정명으로 보고된다. 지금까지는 이 매핑이
graph.py·case_pipeline_tup.py·case_pipeline_kr.py·roll_forward_verification.py
네 곳에 각자 다른 모양으로 하드코딩돼 있었다 — 모르는 태그를 만나면
투자·텍스트 검색·LLM 추론 어느 것도 시도하지 않고 바로 data_missing으로
끝났다(이번 세션의 ABBV·NDSN·XOM 버그와 같은 "새 발행사를 만날 때마다
사람이 코드를 고쳐야 하는" 패턴의 근본 원인).

이 모듈은 그 매핑을 concept_tag_candidates 테이블(app/ledger/schema.sql)로
옮긴다. 실제 공시 조회(EDGAR get_xbrl_concept_for_filing, OpenDART
get_account_facts)는 여전히 각 파이프라인이 담당한다 — 이 모듈은 "어떤
이름을 몇 번째로 시도할지"와 "전부 실패하면 무엇으로 대체할지"만 책임진다.

폴백(propose_fallback_tag)은 discover_facilities()(graph.py)와 같은 자리에
있다 — 발행사별 하드코딩 없이, 그 공시가 실제로 보고한 전체 태그/계정명
목록을 LLM에게 보여주고 고르게 한다. 그 선택이 그럴듯하다고 판단되면(호출부가
check_constraints를 통과시킨 뒤) record_inferred_tag로 테이블에 기록 —
다음 발행사부터는 이 추론이 seed 다음 순위로 재사용된다. 이게 "학습"의
1단계 버전이다: 케이스를 더 돌릴수록 사람이 패치할 일이 줄어든다.
"""

from __future__ import annotations

from app.ledger import repo
from app.llm.client import LLMClient, LLMResponse, ModelTier

# seed 신뢰도 — 기존에 하드코딩돼 있던, 이미 검증된 태그/계정명 전부 이 값으로
# 시딩한다(scripts/seed_concept_tags.py). 추론(inferred)은 항상 이보다 낮아야
# "검증된 것을 먼저, 추측한 것은 나중에" 순서가 보장된다.
SEED_CONFIDENCE = 1.0
INFERRED_CONFIDENCE = 0.6


def resolve_concept_tags(concept: str, market: str) -> list[str]:
    """confidence 내림차순으로 정렬된 후보 태그/계정명 이름 목록을 돌려준다.
    호출부가 이 순서대로 하나씩 실제 조회를 시도한다(기존 `d_fact =
    maturity_fact or balance_sheet_fact` 같은 수동 or-체인을 N개로 일반화한
    것 — 실제 공시 조회 자체는 여전히 시장별 클라이언트가 담당). 테이블이
    비어 있으면(시딩 전, 또는 완전히 새로운 concept) 빈 리스트 — 호출부는
    이걸 "폴백으로 바로 넘어가라"는 신호로 받아들인다."""
    return [c["tag_or_account"] for c in repo.list_concept_tag_candidates(concept, market)]


def record_inferred_tag(concept: str, market: str, tag_or_account: str, origin: str) -> None:
    """폴백 추론이 실제로 값을 돌려줬고 호출부가 그 값을 그럴듯하다고
    판단한 뒤에만 호출한다. 같은 태그가 이미 등록돼 있으면
    repo.insert_concept_tag_candidate가 조용히 아무 일도 하지 않는다 —
    같은 발행사를 여러 번 분석해도 중복으로 쌓이지 않는다.

    `origin`: 사람이 나중에 "왜 이 태그가 들어왔는지" 알아볼 수 있는 자유
    문자열(예: "AAPL@2026-09-28") — LangGraph 노드 안에서는 case_id가
    state에 없으므로(체크포인터가 외부에서 관리) 티커+기준일로 대신한다."""
    repo.insert_concept_tag_candidate(
        concept=concept, market=market, tag_or_account=tag_or_account,
        confidence=INFERRED_CONFIDENCE, source=f"inferred:{origin}",
    )


_FALLBACK_TOOL_NAME = "select_matching_tag"


def _build_fallback_tool_schema(tag_names: list[str]) -> dict:
    return {
        "name": _FALLBACK_TOOL_NAME,
        "description": "공시가 실제로 보고한 태그/계정명 중, 주어진 개념에 해당하는 것을 하나 선택한다. "
        "해당하는 것이 전혀 없으면 found=false로 응답한다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "found": {"type": "boolean"},
                "selected_tag": {"type": "string", "enum": [*tag_names, ""]},
                "reason": {"type": "string"},
            },
            "required": ["found", "selected_tag", "reason"],
            "additionalProperties": False,
        },
    }


_FALLBACK_SYSTEM_PROMPT = (
    "당신은 공시 근거 기반 차환 위험 검토 Agent의 개념 해석 폴백 모듈입니다. "
    "미리 알려진 태그/계정명으로는 찾지 못한 값을, 그 공시가 실제로 보고한 "
    "전체 태그/계정명 목록 중에서 찾아야 합니다. 개념의 정의에 정확히 부합하는 "
    "것만 고르고, 애매하면 found=false로 응답하세요 — 틀린 태그를 고르는 것보다 "
    "못 찾았다고 답하는 게 낫습니다. 제공된 도구로만 응답하세요."
)


def propose_fallback_tag(
    llm_client: LLMClient,
    *,
    concept_description: str,
    candidates_pool: list[tuple[str, float, str]],
    fixture_key: str | None = None,
) -> tuple[str | None, str, LLMResponse]:
    """candidates_pool: (tag_or_account, value, unit) 전체 목록 — EDGAR는
    get_company_facts_for_filing(), OpenDART는 get_account_facts(..., None)
    으로 얻는다(둘 다 그 발행사·그 공시 하나가 실제로 보고한 것만, 발행사별
    하드코딩 없음 — discover_facilities()와 동일한 설계 원칙).

    Returns (selected_tag_or_None, reason, llm_response). found=false면
    selected_tag=None — 호출부는 기존처럼 data_missing으로 종료한다(틀린
    태그를 거는 것보다 솔직하게 미확인으로 남기는 게 낫다는 원칙, 기존
    extraction guard와 동일)."""
    tag_names = [c[0] for c in candidates_pool]
    schema = _build_fallback_tool_schema(tag_names)
    pool_desc = "\n".join(f"- {tag}: {value:,.1f} {unit}" for tag, value, unit in candidates_pool)
    user = (
        f"찾는 개념: {concept_description}\n\n"
        f"이 공시가 실제로 보고한 태그/계정명과 값:\n{pool_desc}\n\n"
        "위 개념에 정확히 해당하는 태그/계정명을 하나 선택하세요."
    )
    response = llm_client.complete_with_tool(
        tier=ModelTier.PLANNING, system=_FALLBACK_SYSTEM_PROMPT, user=user, tool=schema, fixture_key=fixture_key,
    )
    if response.parsed is None:
        raise ValueError(f"propose_fallback_tag produced no tool call (stop_reason={response.stop_reason})")
    if not response.parsed["found"]:
        return None, response.parsed["reason"], response
    return response.parsed["selected_tag"], response.parsed["reason"], response

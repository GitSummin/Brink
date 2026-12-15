"""rank_unknowns (Tool #7) — chooses which unresolved unknown to investigate
next, with an explicit stated reason. Sonnet-tier (PLANNING): this is a
reasoning/prioritization step, not bulk extraction. Same fixture/real-client
split as extract_objects — fixture_key forces a deterministic, free choice
for regression tests; omitting it makes a real call.
"""

from __future__ import annotations

import re

from app.llm.client import LLMClient, LLMResponse, ModelTier


def _build_tool_schema(candidate_names: list[str]) -> dict:
    return {
        "name": "select_next_unknown",
        "description": "현재 미결 상태인 부족액 범위를 반전(확정)시킬 가능성이 가장 크면서 "
        "확인 비용이 낮아 보이는 미확인 변수를 하나 선택한다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "selected_name": {"type": "string", "enum": candidate_names},
                "reason": {"type": "string"},
            },
            "required": ["selected_name", "reason"],
            "additionalProperties": False,
        },
    }


_SYSTEM_PROMPT = (
    "당신은 공시 근거 기반 차환 위험 검토 Agent의 조사 우선순위 결정 모듈입니다. "
    "현재 부족액 범위가 미결 상태이며, 아래 미확인 자원 후보 중 어느 것을 먼저 "
    "조사해야 할지 선택해야 합니다. 판정을 반전시킬 가능성이 크면서 공시에서 "
    "직접 확인하기 쉬워 조사 비용이 낮아 보이는 변수를 우선하세요. 일부 후보에는 "
    "과거 조사 이력(같은 유형 자원이 과거에 판정을 뒤집은 비율과 평균 조사 비용)이 "
    "함께 제시됩니다 — 제시되면 그 수치를 실제로 반영해 판단하세요(과거에 판정을 "
    "자주 뒤집었고 비용이 낮았던 유형을 더 우선). 이력이 없는 후보는 설명과 "
    "직관만으로 판단하세요. 제공된 도구로만 응답하세요."
)


def _history_clause(resource_type: str | None, history_by_resource_type: dict[str, dict] | None) -> str:
    """resource_type에 대한 과거 통계가 있으면 한 구절로 렌더링, 없으면
    빈 문자열 — 이력이 없는 지금 대부분의 후보에서는 기존 프롬프트와
    바이트 단위로 동일한 텍스트가 나간다(회귀 없음)."""
    if not resource_type or not history_by_resource_type:
        return ""
    stats = history_by_resource_type.get(resource_type)
    if not stats or not stats.get("investigated_count"):
        return ""
    priority_note = (
        f", 참고 지표 π(뒤집은 비율/평균비용)={stats['priority_score']:.1f}"
        if stats.get("priority_score") is not None else ""
    )
    return (
        f" [과거 이력: 이 유형('{resource_type}') 조사 {stats['investigated_count']}건 중 "
        f"{stats['flip_count']}건에서 판정을 뒤집음({stats['flip_rate'] * 100:.0f}%), "
        f"평균 비용 ${stats['avg_cost_usd']:.4f}, 평균 호출 {stats['avg_tool_calls']:.1f}회{priority_note}]"
    )


def _archetype_clause(archetype: str | None, archetype_stats: dict | None) -> str:
    """발행사 아키타입(현금풍부형/조사필요형/단일시설형/다중시설혼재형) 한
    줄 — 자원 유형(resource_type)이 아니라 발행사 자체 특성으로 묶은
    참고 지표. archetype_stats가 없으면(같은 아키타입의 과거 이력이 아직
    없음) 아키타입 이름만 보여주고 통계는 생략한다 — 이력 없이 지어내지
    않는다."""
    if not archetype:
        return ""
    if not archetype_stats or not archetype_stats.get("investigated_count"):
        return f"\n이 발행사의 아키타입: '{archetype}' (같은 유형 발행사의 과거 조사 이력 없음)"
    flip_rate = archetype_stats["flip_count"] / archetype_stats["investigated_count"]
    return (
        f"\n이 발행사의 아키타입: '{archetype}' — 같은 유형 발행사 조사 "
        f"{archetype_stats['investigated_count']}건 중 {archetype_stats['flip_count']}건에서 판정을 뒤집음"
        f"({flip_rate * 100:.0f}%), 평균 비용 ${archetype_stats['avg_cost_usd']:.4f}"
    )


def rank_unknowns(
    llm_client: LLMClient,
    *,
    candidates: list[dict],  # [{"name": str, "label": str, "description": str, "resource_type": str | None}]
    g_min: float,
    g_max: float,
    tau: float,
    d_value: float,
    cash_value: float,
    history_by_resource_type: dict[str, dict] | None = None,
    archetype: str | None = None,
    archetype_stats: dict | None = None,
    fixture_key: str | None = None,
) -> tuple[str, str, LLMResponse]:
    """Returns (selected_name, reason, llm_response)."""
    candidate_names = [c["name"] for c in candidates]
    schema = _build_tool_schema(candidate_names)
    candidates_desc = "\n".join(
        f"- {c['name']}: {c['label']} — {c['description']}"
        f"{_history_clause(c.get('resource_type'), history_by_resource_type)}"
        for c in candidates
    )
    user = (
        f"D(12개월 내 상환 의무)={d_value:,.1f}백만 달러, 현금={cash_value:,.1f}백만 달러\n"
        f"현재 부족액 범위: [{g_min}, {g_max}], 임계값 τ={tau}"
        f"{_archetype_clause(archetype, archetype_stats)}\n\n"
        f"미확인 자원 후보:\n{candidates_desc}\n\n"
        "다음에 조사할 변수 하나를 선택하고 그 이유를 설명하세요."
    )
    response = llm_client.complete_with_tool(
        tier=ModelTier.PLANNING, system=_SYSTEM_PROMPT, user=user, tool=schema, fixture_key=fixture_key,
    )
    if response.parsed is None:
        raise ValueError(f"rank_unknowns produced no tool call (stop_reason={response.stop_reason})")
    return response.parsed["selected_name"], _strip_scaffolding(response.parsed["reason"]), response


# 모델이 도구 인자 안에 `</reason>` 같은 닫는 태그를 흘려 보내는 경우가 있다
# (저장 89건 중 2건: CHTR·GT). 그 문자열이 그대로 사용자 화면에 노출됐다 —
# 내부 프롬프트 구조가 새어 나가는 것이고, 읽는 사람에겐 의미 없는 잡음이다
# (DEFECT_LOG.md D-124).
_SCAFFOLD_TAG_RE = re.compile(r"</?(?:reason|thinking|answer|output|result)\s*/?>")


def _strip_scaffolding(text: str) -> str:
    if not isinstance(text, str):
        return text
    return _SCAFFOLD_TAG_RE.sub("", text).strip()

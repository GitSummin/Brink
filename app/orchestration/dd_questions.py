"""draft_dd_questions (Tool #10) — Pillar B-2.

The breakeven THRESHOLD is always computed by registered arithmetic (never
by the model, matching the project's "arithmetic stays in code" principle):
given the decisive unknown z_j held fixed at z_j*, solve max G(z|z_j=z_j*)=τ
for z_j* — this reduces to simple algebra once every OTHER contribution to R
is already known or conservatively assumed at its worst case (0), which is
exactly how solve_bounds already treats an unresolved unknown elsewhere.

The LLM (Sonnet-tier, strict tool-use) only PHRASES the question and the two
answer implications around numbers it is handed — it never invents z_j*
itself. If the LLM call is skipped (budget) or fails, a deterministic
template fallback still delivers a usable question — nothing about this
tool's core output depends on the model succeeding.
"""

from __future__ import annotations

from app.llm.client import LLMClient, LLMResponse, ModelTier

_TOOL_SCHEMA = {
    "name": "phrase_dd_question",
    "description": "주어진 손익분기 수치를 그대로 사용해 실사 담당자에게 보낼 예/아니오형 질의 "
    "문장과 각 답변(예/아니오)의 함의를 한국어로 작성한다. 새로운 숫자를 만들어내지 않는다.",
    "input_schema": {
        "type": "object",
        "properties": {
            "question_text": {"type": "string"},
            "if_yes_implication": {"type": "string"},
            "if_no_implication": {"type": "string"},
        },
        "required": ["question_text", "if_yes_implication", "if_no_implication"],
        "additionalProperties": False,
    },
}


def compute_breakeven(d_value: float | None, cash_value: float | None, resolved_values: dict[str, float], tau: float) -> float | None:
    """z_j* such that D - (cash + Σresolved + z_j*) = τ, i.e. the minimum
    confirmed value of the decisive unknown that alone suffices to bring
    G_max down to τ (every other still-unresolved candidate is already
    assumed at its conservative worst case of 0 elsewhere in this engine)."""
    if d_value is None or cash_value is None:
        return None
    r_known = cash_value + sum(resolved_values.values())
    return d_value - r_known - tau


def _template_fallback(label: str, breakeven: float, other_unresolved_labels: list[str]) -> tuple[str, str, str]:
    question = f"{label}의 확정(검증된) 가용액이 {breakeven:,.1f} 이상입니까?"
    if_yes = "예 — 해당 자원만으로 부족액 범위의 상한이 임계값 이하로 내려가 충족확정으로 종결됩니다."
    if other_unresolved_labels:
        if_no = (
            f"아니오 — 이 자원만으로는 부족을 배제할 수 없습니다. 다만 {', '.join(other_unresolved_labels)}가 "
            "아직 미확인 상태이므로 그 쪽에서 해소될 수 있어 즉시 부족확정은 아니며, 추가 확인이 필요합니다."
        )
    else:
        if_no = "아니오 — 더 이상 미확인 변수가 없으므로 부족확정으로 귀결됩니다."
    return question, if_yes, if_no


def draft_dd_question(
    llm_client: LLMClient,
    *,
    candidate_label: str,
    candidate_description: str,
    breakeven_value: float,
    currency: str,
    other_unresolved_labels: list[str],
    fixture_key: str | None = None,
) -> tuple[str, str, str, LLMResponse | None]:
    """Returns (question_text, if_yes_implication, if_no_implication, llm_response).
    llm_response is None when the template fallback was used (no call made)."""
    system = (
        "당신은 차환 위험 검토 Agent의 실사 질의 작성 모듈입니다. 제공된 손익분기 수치를 "
        "그대로 사용해 담당자가 발행사 IR에 보낼 수 있는 간결한 예/아니오형 질의 문장 하나와, "
        "각 답변이 판정에 어떤 의미인지 설명하세요. 숫자를 새로 만들거나 반올림 외의 방식으로 바꾸지 마세요."
    )
    other_note = f" (남은 미확인 변수: {', '.join(other_unresolved_labels)})" if other_unresolved_labels else " (다른 미확인 변수 없음)"
    user = (
        f"변수: {candidate_label} — {candidate_description}\n"
        f"손익분기 값(이 값 이상이면 충족 방향으로 확정): {breakeven_value:,.1f} {currency}{other_note}"
    )
    response = llm_client.complete_with_tool(
        tier=ModelTier.PLANNING, system=system, user=user, tool=_TOOL_SCHEMA, fixture_key=fixture_key,
    )
    if response.parsed is None:
        raise ValueError(f"draft_dd_question produced no tool call (stop_reason={response.stop_reason})")
    return response.parsed["question_text"], response.parsed["if_yes_implication"], response.parsed["if_no_implication"], response

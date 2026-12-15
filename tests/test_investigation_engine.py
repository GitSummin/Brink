"""Phase 2 investigation engine — the conditional loop, not just the Phase 1
single-pass result. Three scenarios the user asked to have verified:
1. success: 미확인 → 초기 미결 → 조사 대상 선택 → 원문 확인 → 재계산 → 충족확정
2. 근거를 찾지 못하면 미결로 종료 (evidence_exhausted)
3. 예산을 소진하면 미결로 종료 (budget_exhausted), 조사 자체를 실행하지 않음

All three use fixture_key for determinism — they exercise the control flow,
not the live Claude call (covered separately by test_case_pipeline_rrx_live.py).
"""

from datetime import date

from app.orchestration.budget import BudgetState
from app.orchestration.case_pipeline import run_case
import pytest


@pytest.mark.network
def test_success_path_reproduces_undetermined_then_sufficiency_confirmed():
    result = run_case("RRX", date(2026, 12, 3), tau=0.0, fixture_key="rrx_fy2025_credit_facility")

    stages = [s.stage for s in result.trace]
    assert stages == [
        "ingest", "check_constraints", "initial_solve", "rank_unknowns", "investigate", "recompute", "terminal",
    ]

    initial = next(s for s in result.trace if s.stage == "initial_solve")
    assert initial.g_min == float("-inf")  # genuinely unbounded, not fabricated
    assert round(initial.g_max, 1) == 602.4
    assert initial.verdict == "undetermined"

    investigate = next(s for s in result.trace if s.stage == "investigate")
    assert len(investigate.evidence_span_ids) == 1

    recompute = next(s for s in result.trace if s.stage == "recompute")
    assert round(recompute.g_min, 1) == -897.6
    assert recompute.g_min == recompute.g_max
    assert recompute.verdict == "sufficiency_confirmed"

    assert result.verdict == "sufficiency_confirmed"
    assert result.terminal_reason == "verdict_stable"
    assert round(result.g_min, 1) == -897.6

    # 9 tool calls (get_filings + 3×get_xbrl_facts + check_constraints +
    # solve_bounds×2 + rank_unknowns + locate_sections), 1 LLM call.
    assert result.budget_tool_calls_used == 9
    assert result.budget_llm_calls_used == 1


@pytest.mark.network
def test_evidence_not_found_ends_undetermined(monkeypatch):
    monkeypatch.setattr("app.orchestration.case_pipeline.locate_sections", lambda *a, **kw: [])

    result = run_case("RRX", date(2026, 12, 3), tau=0.0, fixture_key="rrx_fy2025_credit_facility")

    assert result.terminal_reason == "evidence_exhausted"
    assert result.verdict == "undetermined"
    # No LLM call was ever made — evidence ran out before extraction.
    assert result.model_id == ""
    assert result.cost_usd == 0.0
    terminal = result.trace[-1]
    assert terminal.stage == "terminal"
    assert "근거 소진" in result.trace[-2].description or "찾지 못함" in result.trace[-2].description


@pytest.mark.network
def test_budget_exhausted_stops_before_investigating():
    # 6 calls are spent by ingest+check+initial_solve alone; capping at 5
    # forces the stop to happen right after rank_unknowns, before any
    # locate_sections/extract_objects call is ever issued.
    tiny_budget = BudgetState(max_tool_calls=5)

    result = run_case("RRX", date(2026, 12, 3), tau=0.0, fixture_key="rrx_fy2025_credit_facility", budget=tiny_budget)

    assert result.terminal_reason == "budget_exhausted"
    assert result.verdict == "undetermined"
    assert result.model_id == ""  # investigation never ran
    stages = [s.stage for s in result.trace]
    assert "investigate" not in stages
    assert "recompute" not in stages

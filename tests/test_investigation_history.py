"""investigation_history(고도화 2단계, 2026-12-10) — 조사 라운드별 비용·
반전 이력이 올바르게 집계되는지, rank_unknowns 프롬프트에 이력이 있을
때만 반영되고 없을 때는 기존과 바이트 단위로 동일한지, graph.py의
_fail_investigation/recompute 훅이 각각 올바른 행을 기록하는지, 그리고
무엇보다 fixture 기반 실행이 이 테이블을 오염시키지 않는지(가장 중요한
안전장치)를 검증한다. 전부 무과금(fixture 스텁 또는 DB 조회만)."""

from __future__ import annotations

import uuid
from datetime import date

from app.ledger import repo
from app.llm.client import LLMResponse
from app.orchestration import investigation_history
from app.orchestration.graph import (
    _RRX_CURATED_CANDIDATES,
    _fail_investigation,
    recompute,
    resume_case,
    start_case,
)
from app.orchestration.rank_unknowns import _history_clause
from app.orchestration.rank_unknowns import rank_unknowns as rank_unknowns_call
import pytest


# scripts/seed_concept_tags.py가 이미 실행돼 있다는 전제는 이 파일에는
# 해당 없음(이 테이블은 시딩이 없음) — 다른 테스트들(test_concept_resolver.py
# 등)과 동일하게 실제 DuckDB 파일에 직접 쓰고 읽는다. 테스트 전용
# resource_type(uuid 접미사)을 써서 실제 자원 유형과 충돌하지 않게 한다.


def _insert_sample_outcome(resource_type: str, *, flipped: bool, cost_usd: float, tool_calls: int = 2) -> None:
    repo.insert_investigation_outcome(
        case_label="TESTCO@2026-01-01", ticker="TESTCO", cik=None,
        resource_type=resource_type, resource_name=f"{resource_type}_availability",
        rank_round=1, outcome="resolved", tool_calls=tool_calls, llm_calls=1, cost_usd=cost_usd,
        flipped_verdict=flipped, verdict_before="undetermined",
        verdict_after="sufficiency_confirmed" if flipped else "undetermined",
    )


def test_get_stats_for_resource_types_aggregates_correctly():
    test_type = f"test_type_{uuid.uuid4().hex[:8]}"
    _insert_sample_outcome(test_type, flipped=True, cost_usd=0.01, tool_calls=3)
    _insert_sample_outcome(test_type, flipped=False, cost_usd=0.03, tool_calls=1)

    stats = investigation_history.get_stats_for_resource_types([test_type])
    s = stats[test_type]
    assert s["investigated_count"] == 2
    assert s["flip_count"] == 1
    assert s["flip_rate"] == 0.5
    assert round(s["avg_cost_usd"], 4) == 0.02
    assert round(s["avg_tool_calls"], 1) == 2.0
    assert round(s["priority_score"], 2) == round(0.5 / 0.02, 2)


def test_get_stats_for_resource_types_returns_empty_dict_for_unknown_type():
    assert investigation_history.get_stats_for_resource_types([f"no_such_type_{uuid.uuid4().hex[:8]}"]) == {}


def test_get_stats_for_resource_types_returns_empty_dict_for_empty_input():
    assert investigation_history.get_stats_for_resource_types([]) == {}


def test_priority_score_is_none_when_avg_cost_is_zero():
    test_type = f"test_type_{uuid.uuid4().hex[:8]}"
    _insert_sample_outcome(test_type, flipped=True, cost_usd=0.0)

    stats = investigation_history.get_stats_for_resource_types([test_type])
    assert stats[test_type]["priority_score"] is None


def test_history_clause_renders_for_known_type_and_is_empty_for_unknown():
    history = {
        "revolving": {
            "investigated_count": 4, "flip_count": 3, "flip_rate": 0.75,
            "avg_cost_usd": 0.0025, "avg_tool_calls": 2.5, "priority_score": 300.0,
        },
    }
    rendered = _history_clause("revolving", history)
    assert "4건 중 3건" in rendered
    assert "75%" in rendered
    assert "0.0025" in rendered
    assert "300.0" in rendered

    assert _history_clause("term_loan", history) == ""  # 이력 없는 유형
    assert _history_clause(None, history) == ""  # resource_type 자체가 없는 후보(레거시 candidate dict 등)
    assert _history_clause("revolving", None) == ""
    assert _history_clause("revolving", {}) == ""


def test_priority_note_omitted_when_priority_score_is_none():
    history = {
        "term_loan": {
            "investigated_count": 1, "flip_count": 0, "flip_rate": 0.0,
            "avg_cost_usd": 0.0, "avg_tool_calls": 1.0, "priority_score": None,
        },
    }
    rendered = _history_clause("term_loan", history)
    assert "1건 중 0건" in rendered
    assert "참고 지표" not in rendered  # avg_cost_usd=0이면 π를 아예 표시하지 않음(0-division 회피)


class _FakeLLM:
    """complete_with_tool만 흉내내는 최소 스텁 — 실제로 전달된 user 프롬프트를
    캡처해 회귀(바이트 단위 동일성)를 검증한다(test_concept_resolver.py의
    _FakeLLM과 같은 패턴)."""

    def __init__(self, parsed: dict):
        self._parsed = parsed
        self.captured_user: str | None = None

    def complete_with_tool(self, *, tier, system, user, tool, max_tokens=4096, fixture_key=None) -> LLMResponse:
        self.captured_user = user
        return LLMResponse(
            text=None, parsed=self._parsed, stop_reason="tool_use", model_id="test-stub",
            input_tokens=10, output_tokens=5, cost_usd=0.0, raw=None,
        )


def _rank_unknowns_args(**overrides):
    kwargs = dict(
        candidates=[{"name": "revolving_facility_availability", "label": "Revolver", "description": "가용액 미확인", "resource_type": "revolving"}],
        g_min=-100.0, g_max=500.0, tau=0.0, d_value=1000.0, cash_value=400.0,
    )
    kwargs.update(overrides)
    return kwargs


def test_rank_unknowns_call_prompt_is_unchanged_when_history_absent():
    llm = _FakeLLM({"selected_name": "revolving_facility_availability", "reason": "가장 큼"})
    rank_unknowns_call(llm, **_rank_unknowns_args())  # history_by_resource_type 생략(기본값 None)
    assert "[과거 이력" not in llm.captured_user

    llm_no_history_dict = _FakeLLM({"selected_name": "revolving_facility_availability", "reason": "가장 큼"})
    rank_unknowns_call(llm_no_history_dict, **_rank_unknowns_args(history_by_resource_type={}))
    # 빈 dict도 "이력 없음"과 동일하게 — 두 호출의 프롬프트가 바이트 단위로 같아야 함
    assert llm_no_history_dict.captured_user == llm.captured_user


def test_rank_unknowns_call_prompt_includes_history_when_present():
    history = {
        "revolving": {
            "investigated_count": 2, "flip_count": 2, "flip_rate": 1.0,
            "avg_cost_usd": 0.003, "avg_tool_calls": 5.0, "priority_score": 333.3,
        },
    }
    llm = _FakeLLM({"selected_name": "revolving_facility_availability", "reason": "이력상 반전률 높음"})
    rank_unknowns_call(llm, **_rank_unknowns_args(history_by_resource_type=history))
    assert "[과거 이력" in llm.captured_user
    assert "2건 중 2건" in llm.captured_user


def test_fail_investigation_records_failed_round_with_zero_flip():
    test_type = f"test_type_{uuid.uuid4().hex[:8]}"
    name = "revolving_facility_availability"
    state = {
        "ticker": "TESTCO", "as_of": date(2026, 1, 1), "cik": "0000000000",
        "current_unknown_name": name,
        "credit_facility_candidates": [{"name": name, "label": "Revolver", "resource_type": test_type}],
        "remaining_candidates": [], "tool_calls_used": 5, "llm_calls_used": 1, "cost_usd_used": 0.01,
        "round_start_tool_calls_used": 3, "round_start_llm_calls_used": 1, "round_start_cost_usd_used": 0.01,
        "final_verdict": "undetermined", "trace": [],
        # fixture_plan 생략 — 실제 조사였다는 뜻(= 기록돼야 함, test_graph_engine.py의
        # 직접 recompute() 호출 패턴과 동일하게 fixture_plan 키 자체를 두지 않음).
    }
    update: dict = {"tool_calls_used": state["tool_calls_used"] + 1}  # investigate()가 쓴 locate_sections 1회

    _fail_investigation(state, update, "검색 누락", "원문에서 가용액 구간을 찾지 못함")

    stats = investigation_history.get_stats_for_resource_types([test_type])
    s = stats[test_type]
    assert s["investigated_count"] == 1
    assert s["flip_count"] == 0  # 실패는 항상 flipped_verdict=False
    assert round(s["avg_tool_calls"], 1) == 3.0  # update의 누적값 6 - round_start 3 = 3(누적값 그대로가 아님)


def test_fail_investigation_round_cost_is_delta_not_cumulative():
    """라운드 비용이 "이번 라운드에만 쓴 양"이지 누적값이 아님을 직접
    확인한다 — round_start_*를 일부러 크게 잡아서, 기록된 tool_calls가
    누적 총합(6)이 아니라 델타(2)인지 구분한다."""
    test_type = f"test_type_{uuid.uuid4().hex[:8]}"
    name = "term_facility_availability"
    state = {
        "ticker": "TESTCO2", "as_of": date(2026, 1, 1), "cik": None,
        "current_unknown_name": name,
        "credit_facility_candidates": [{"name": name, "label": "Term", "resource_type": test_type}],
        "remaining_candidates": [], "tool_calls_used": 6, "llm_calls_used": 2, "cost_usd_used": 0.05,
        "round_start_tool_calls_used": 4, "round_start_llm_calls_used": 1, "round_start_cost_usd_used": 0.02,
        "final_verdict": "undetermined", "trace": [],
    }
    update: dict = {}  # _fail_investigation이 tool_calls_used를 더 늘리지 않는 경로(순수 집계만 검증)

    _fail_investigation(state, update, "검색 누락", "상세")

    stats = investigation_history.get_stats_for_resource_types([test_type])
    s = stats[test_type]
    assert round(s["avg_tool_calls"], 1) == 2.0  # 6 - 4 = 2 (누적 6이 아님)
    assert round(s["avg_llm_calls"], 1) == 1.0  # 2 - 1 = 1
    assert round(s["avg_cost_usd"], 4) == 0.03  # 0.05 - 0.02


def test_recompute_records_resolved_round_with_correct_flip_flag():
    test_type = f"test_type_{uuid.uuid4().hex[:8]}"
    name = "revolving_facility_availability"
    candidates = [{**_RRX_CURATED_CANDIDATES[0], "name": name, "resource_type": test_type}]

    # 1라운드: undetermined -> sufficiency_confirmed(반전 있음, flipped_verdict=True)
    state_round1 = {
        "ticker": "TESTCO3", "as_of": date(2026, 1, 1), "cik": None,
        "current_unknown_name": name,
        "d_value": 100.0, "cash_value": 50.0, "tau": 0.0,
        "resolved_resources": {name: 1000.0},  # 현금+자원이 D를 넘김 -> 확정
        "remaining_candidates": [], "credit_facility_candidates": candidates,
        "tool_calls_used": 3, "llm_calls_used": 1, "cost_usd_used": 0.01,
        "round_start_tool_calls_used": 2, "round_start_llm_calls_used": 1, "round_start_cost_usd_used": 0.01,
        "max_tool_calls": 12, "max_llm_calls": 6, "max_cost_usd": 3.0,
        "trace": [],
        # final_verdict/pre_verdict 둘 다 없음 -> verdict_before는 "undetermined"(기본값)로 취급
    }
    recompute(state_round1)

    stats = investigation_history.get_stats_for_resource_types([test_type])
    s = stats[test_type]
    assert s["investigated_count"] == 1
    assert s["flip_count"] == 1  # undetermined -> sufficiency_confirmed


def test_recompute_does_not_flag_flip_when_verdict_stays_undetermined():
    test_type = f"test_type_{uuid.uuid4().hex[:8]}"
    name = "term_facility_availability"
    candidates = [
        {**_RRX_CURATED_CANDIDATES[1], "name": name, "resource_type": test_type},
        {"name": "another_pending", "label": "Another Facility", "resource_type": "other"},
    ]

    state_round1 = {
        "ticker": "TESTCO4", "as_of": date(2026, 1, 1), "cik": None,
        "current_unknown_name": name,
        "d_value": 5000.0, "cash_value": 50.0, "tau": 0.0,  # 자원 하나로는 못 넘김 -> 여전히 undetermined
        "resolved_resources": {name: 850.0},
        "remaining_candidates": ["another_pending"], "credit_facility_candidates": candidates,
        "tool_calls_used": 3, "llm_calls_used": 1, "cost_usd_used": 0.01,
        "round_start_tool_calls_used": 2, "round_start_llm_calls_used": 1, "round_start_cost_usd_used": 0.01,
        "max_tool_calls": 12, "max_llm_calls": 6, "max_cost_usd": 3.0,
        "trace": [], "final_verdict": "undetermined",
    }
    recompute(state_round1)

    stats = investigation_history.get_stats_for_resource_types([test_type])
    s = stats[test_type]
    assert s["flip_count"] == 0  # undetermined -> undetermined, 반전 아님


def test_recompute_skips_recording_when_no_investigation_happened():
    """route_after_initial_solve가 무조사 상태로 recompute에 바로 온
    경우(rank_round==0, current_unknown_name 없음) — 귀속시킬 조사가 없으니
    기록도 없어야 한다. test_graph_engine.py의 기존
    test_recompute_loops_back_when_first_facility_alone_is_not_enough와
    동일한 모양의 state(제로 조사)로 재확인."""
    test_type = f"test_type_{uuid.uuid4().hex[:8]}"
    before = investigation_history.get_stats_for_resource_types([test_type])
    assert before == {}

    state = {
        "ticker": "TESTCO5", "as_of": date(2026, 1, 1), "cik": None,
        "d_value": 100.0, "cash_value": 500.0, "tau": 0.0,  # 이미 현금만으로 확정
        "resolved_resources": {}, "remaining_candidates": [],
        "credit_facility_candidates": [{"name": "x", "label": "X", "resource_type": test_type}],
        "tool_calls_used": 1, "llm_calls_used": 0, "cost_usd_used": 0.0,
        "trace": [],
        # current_unknown_name 없음 — rank_unknowns/investigate가 아직 돌지 않음
    }
    recompute(state)

    after = investigation_history.get_stats_for_resource_types([test_type])
    assert after == {}  # 여전히 빈 결과 — 아무 행도 기록되지 않음


@pytest.mark.network
def test_fixture_driven_full_case_does_not_write_to_investigation_outcomes(monkeypatch):
    """가장 중요한 오염 방지 테스트: fixture_plan이 설정된 실제 그래프
    실행(rank_unknowns -> investigate -> recompute 전부 거침)이
    investigation_outcomes에 단 한 행도 쓰지 않아야 한다 — 이게 없으면
    pytest를 몇 번 돌렸는지가 "실제 조사 패턴" 통계에 섞여 들어간다.
    test_graph_engine.py의 test_success_path_investigates_only_the_decisive_facility
    와 같은 시나리오(같은 fixture 파일 재사용, 신규 fixture 불필요)."""
    monkeypatch.setattr("app.orchestration.graph.find_latest_subsequent_filing", lambda *a, **kw: None)

    before = repo.get_connection().execute("SELECT count(*) FROM investigation_outcomes").fetchone()[0]

    plan = {
        "rank_1": "rrx_rank_unknowns_round1",
        "extract_revolving_facility_availability": "rrx_fy2025_credit_facility",
    }
    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=plan)
    assert r1.status == "pending_approval"
    r2 = resume_case(r1.case_id, approved=True)
    assert r2.status == "done"
    assert r2.state["final_verdict"] == "sufficiency_confirmed"  # 조사 라운드가 실제로 돌았음을 확인(기록 기회가 있었음)

    after = repo.get_connection().execute("SELECT count(*) FROM investigation_outcomes").fetchone()[0]
    assert after == before  # fixture_plan 가드가 작동 — 행 수 변화 없음

"""신뢰도 인식 추출 + 2차 교차검증(고도화 3단계, 2026-12-11) 검증 — 트리거
3종(저신뢰·이력·키워드충돌) 각각의 단일 조건, verify_extraction의 프롬프트
구성·합의/불일치 round-trip, graph.py investigate()와의 통합(고신뢰 케이스는
추가 LLM 호출 0회, 저신뢰+합의/불일치 각각의 경로), 그리고 fixture 실행이
extraction_cross_checks를 오염시키지 않는지를 확인한다. 전부 무과금(fixture
스텁 또는 DB 조회만)."""

from __future__ import annotations

import uuid
from datetime import date

from app.extraction.cross_check import verify_extraction
from app.extraction.schemas import CrossCheckResult
from app.ledger import repo
from app.llm.client import LLMResponse
from app.orchestration import cross_check_history
from app.orchestration.graph import resume_case, start_case
import pytest


# --- should_cross_check 단위 테스트 -----------------------------------------


def test_should_cross_check_triggers_on_low_confidence():
    should_check, reason = cross_check_history.should_cross_check(
        confidence=0.6, resource_type="revolving", window_text="아무 숫자도 겹치지 않는 발췌문",
        other_candidates=[], history_by_resource_type=None,
    )
    assert should_check is True
    assert reason == "low_confidence"


def test_should_cross_check_does_not_trigger_on_high_confidence_with_no_history_or_collision():
    should_check, reason = cross_check_history.should_cross_check(
        confidence=0.95, resource_type="revolving", window_text="아무 숫자도 겹치지 않는 발췌문",
        other_candidates=[{"name": "other", "name_keywords": ("Term Loan",)}],
        history_by_resource_type={},
    )
    assert should_check is False
    assert reason == ""


def test_should_cross_check_triggers_on_keyword_collision_regardless_of_confidence():
    should_check, reason = cross_check_history.should_cross_check(
        confidence=0.99, resource_type="revolving",
        window_text="...Delayed Draw Term Loan $850.0 million and Revolving line of credit $1,500.0 million...",
        other_candidates=[{"name": "term", "name_keywords": ("Term Loan", "Delayed Draw")}],
        history_by_resource_type=None,
    )
    assert should_check is True
    assert reason == "keyword_collision"


def test_should_cross_check_triggers_on_historical_disagreement_when_sample_is_large_enough():
    history = {"revolving": {"checked_count": 10, "disagree_count": 4}}  # 40% >= 30% 문턱
    should_check, reason = cross_check_history.should_cross_check(
        confidence=0.95, resource_type="revolving", window_text="",
        other_candidates=[], history_by_resource_type=history,
    )
    assert should_check is True
    assert reason == "historical_disagreement"


def test_should_cross_check_ignores_disagreement_rate_when_sample_too_small():
    history = {"revolving": {"checked_count": 2, "disagree_count": 2}}  # 100%지만 표본 2건 < 최소 5건
    should_check, reason = cross_check_history.should_cross_check(
        confidence=0.95, resource_type="revolving", window_text="",
        other_candidates=[], history_by_resource_type=history,
    )
    assert should_check is False


def test_should_cross_check_combines_multiple_reasons():
    history = {"revolving": {"checked_count": 10, "disagree_count": 5}}
    should_check, reason = cross_check_history.should_cross_check(
        confidence=0.5, resource_type="revolving", window_text="Term Loan 850.0",
        other_candidates=[{"name": "term", "name_keywords": ("Term Loan",)}],
        history_by_resource_type=history,
    )
    assert should_check is True
    assert reason == "low_confidence+historical_disagreement+keyword_collision"


def test_should_cross_check_force_triggers_regardless_of_confidence_or_history():
    """신규발행사 교차검증 강제(2026-12-14) — 신뢰도 0.99(기존 기준 통과),
    이력 없음, 키워드 충돌 없음인데도 force=True 하나만으로 강제 트리거."""
    should_check, reason = cross_check_history.should_cross_check(
        confidence=0.99, resource_type="revolving", window_text="아무 숫자도 겹치지 않는 발췌문",
        other_candidates=[], history_by_resource_type=None, force=True,
    )
    assert should_check is True
    assert reason == "first_real_run"


def test_should_cross_check_force_combines_with_other_reasons():
    should_check, reason = cross_check_history.should_cross_check(
        confidence=0.6, resource_type="revolving", window_text="아무 숫자도 겹치지 않는 발췌문",
        other_candidates=[], history_by_resource_type=None, force=True,
    )
    assert should_check is True
    assert reason == "first_real_run+low_confidence"


def test_should_cross_check_force_defaults_to_false_no_regression():
    """force 매개변수를 아예 안 넘기면(기존 호출부 모양) 기존과 완전히
    동일하게 동작해야 한다 — 기본값 False 확인."""
    should_check, reason = cross_check_history.should_cross_check(
        confidence=0.95, resource_type="revolving", window_text="아무 숫자도 겹치지 않는 발췌문",
        other_candidates=[], history_by_resource_type=None,
    )
    assert should_check is False
    assert reason == ""


# --- get_disagreement_stats_for_resource_types 집계 테스트 ------------------


def test_get_disagreement_stats_for_resource_types_aggregates_correctly():
    test_type = f"test_type_{uuid.uuid4().hex[:8]}"
    repo.insert_extraction_cross_check(
        case_label="TESTCO@2026-01-01", ticker="TESTCO", cik=None, object_type="credit_facility",
        resource_type=test_type, resource_name="x", candidate_value=100.0, extraction_confidence=0.6,
        trigger_reason="low_confidence", outcome="agree", corrected_value=None, reason="ok", llm_calls=1, cost_usd=0.001,
    )
    repo.insert_extraction_cross_check(
        case_label="TESTCO@2026-01-01", ticker="TESTCO", cik=None, object_type="credit_facility",
        resource_type=test_type, resource_name="x", candidate_value=200.0, extraction_confidence=0.6,
        trigger_reason="low_confidence", outcome="disagree", corrected_value=150.0, reason="wrong", llm_calls=1, cost_usd=0.001,
    )

    stats = cross_check_history.get_disagreement_stats_for_resource_types([test_type])
    s = stats[test_type]
    assert s["checked_count"] == 2
    assert s["disagree_count"] == 1
    assert s["disagreement_rate"] == 0.5


def test_get_disagreement_stats_for_resource_types_returns_empty_dict_for_unknown_type():
    assert cross_check_history.get_disagreement_stats_for_resource_types([f"no_such_{uuid.uuid4().hex[:8]}"]) == {}


# --- verify_extraction(app/extraction/cross_check.py) 단위 테스트 -----------


class _FakeLLM:
    def __init__(self, parsed: dict):
        self._parsed = parsed
        self.captured_user: str | None = None

    def complete_with_tool(self, *, tier, system, user, tool, max_tokens=4096, fixture_key=None) -> LLMResponse:
        self.captured_user = user
        return LLMResponse(
            text=None, parsed=self._parsed, stop_reason="tool_use", model_id="test-stub",
            input_tokens=10, output_tokens=5, cost_usd=0.0, raw=None,
        )


def test_verify_extraction_prompt_includes_label_and_candidate_value():
    llm = _FakeLLM({"agrees_with_candidate": True, "corrected_value": None, "reason": "일치"})
    verify_extraction(
        llm, span_text="발췌문 본문", target_label="2025 Revolving Facility",
        field_description="가용(미인출) 금액", candidate_value=1500.0,
    )
    assert "2025 Revolving Facility" in llm.captured_user
    assert "1,500.0" in llm.captured_user
    assert "발췌문 본문" in llm.captured_user


def test_verify_extraction_round_trips_agree():
    llm = _FakeLLM({"agrees_with_candidate": True, "corrected_value": None, "reason": "일치"})
    result, response = verify_extraction(
        llm, span_text="x", target_label="label", field_description="금액", candidate_value=1.0,
    )
    assert isinstance(result, CrossCheckResult)
    assert result.agrees_with_candidate is True
    assert result.corrected_value is None
    assert response.model_id == "test-stub"


def test_verify_extraction_round_trips_disagree_with_corrected_value():
    llm = _FakeLLM({"agrees_with_candidate": False, "corrected_value": 850.0, "reason": "다른 시설 금액과 혼동"})
    result, _response = verify_extraction(
        llm, span_text="x", target_label="label", field_description="금액", candidate_value=1500.0,
    )
    assert result.agrees_with_candidate is False
    assert result.corrected_value == 850.0


def test_verify_extraction_raises_on_no_tool_call():
    llm = _FakeLLM(None)
    try:
        verify_extraction(llm, span_text="x", target_label="label", field_description="금액", candidate_value=1.0)
        assert False, "expected ValueError"
    except ValueError:
        pass


# --- graph.py investigate() 통합 테스트 -------------------------------------


_STUB_FALSIFY_PATH = "app.orchestration.graph.find_latest_subsequent_filing"


@pytest.mark.network
def test_high_confidence_extraction_never_triggers_cross_check(monkeypatch):
    """기존 고신뢰(0.95) fixture만 쓰는 시나리오 — cross_check fixture를
    전혀 등록하지 않았는데도 FixtureNotFound 없이 끝나면(= 호출 자체가
    없었다는 뜻) llm_calls_used가 기존 베이스라인(2)과 동일해야 한다."""
    monkeypatch.setattr(_STUB_FALSIFY_PATH, lambda *a, **kw: None)
    plan = {
        "rank_1": "rrx_rank_unknowns_round1",
        "extract_revolving_facility_availability": "rrx_fy2025_credit_facility",
    }
    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=plan)
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state
    assert s["final_verdict"] == "sufficiency_confirmed"
    assert s["llm_calls_used"] == 2  # rank_unknowns + extract만 — 교차검증 호출 없음(기존 베이스라인과 동일)
    assert "교차검증" not in "".join(t["description"] for t in s["trace"])


@pytest.mark.network
def test_low_confidence_extraction_triggers_cross_check_and_agree_proceeds_normally(monkeypatch):
    monkeypatch.setattr(_STUB_FALSIFY_PATH, lambda *a, **kw: None)
    plan = {
        "rank_1": "rrx_rank_unknowns_round1",
        "extract_revolving_facility_availability": "synthetic_low_confidence_extraction",
        "cross_check_revolving_facility_availability": "synthetic_cross_check_agree",
    }
    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=plan)
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state
    assert s["final_verdict"] == "sufficiency_confirmed"
    assert s["llm_calls_used"] == 3  # rank_unknowns + extract + cross_check
    assert s["resolved_resources"]["revolving_facility_availability"] == 1500.0

    row = repo.get_connection().execute(
        "SELECT cross_check_status FROM financial_objects WHERE issuer_id = ? ORDER BY created_at DESC LIMIT 1",
        [s["cik"]],
    ).fetchone()
    assert row[0] == "agree"


@pytest.mark.network
def test_cross_check_disagreement_routes_to_draft_dd_question(monkeypatch):
    monkeypatch.setattr(_STUB_FALSIFY_PATH, lambda *a, **kw: None)
    plan = {
        "rank_1": "rrx_rank_unknowns_round1",
        "rank_2": "rrx_rank_unknowns_round2",
        "extract_revolving_facility_availability": "synthetic_low_confidence_extraction",
        "cross_check_revolving_facility_availability": "synthetic_cross_check_disagree",
        "extract_term_facility_availability": "rrx_fy2025_term_facility",
        # Term 조사 라운드에도 교차검증이 트리거됨(실제 RRX 10-K 원문에서
        # Term 쪽 발췌 창에 "Revolving" 키워드가 같이 등장 — keyword_collision,
        # 실측으로 확인됨). 이 테스트는 "모든 후보가 불일치로 끝나 확인
        # 필요 상태로 멈추는" 전수 소진 경로를 보려는 것이므로 Term도 불일치로.
        "cross_check_term_facility_availability": "synthetic_cross_check_disagree",
        "dd_question": "rrx_dd_question_term_fully_exhausted",
    }
    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=plan, max_tool_calls=16)
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    assert s["resolved_resources"] == {}  # 양쪽 후보 모두 교차검증 불일치로 거부됨
    descriptions = [t["description"] for t in s["trace"]]
    assert sum("교차검증 불일치" in d for d in descriptions) == 2  # revolving·term 둘 다
    assert "draft_dd_question" in [t["stage"] for t in s["trace"]]
    assert s["final_verdict"] == "undetermined"


@pytest.mark.network
def test_fixture_driven_full_case_does_not_write_to_extraction_cross_checks(monkeypatch):
    """가장 중요한 오염 방지 테스트: fixture_plan이 설정된 실행(교차검증이
    실제로 트리거되는 시나리오 포함)이 extraction_cross_checks에 단 한
    행도 쓰지 않아야 한다."""
    monkeypatch.setattr(_STUB_FALSIFY_PATH, lambda *a, **kw: None)
    before = repo.get_connection().execute("SELECT count(*) FROM extraction_cross_checks").fetchone()[0]

    plan = {
        "rank_1": "rrx_rank_unknowns_round1",
        "extract_revolving_facility_availability": "synthetic_low_confidence_extraction",
        "cross_check_revolving_facility_availability": "synthetic_cross_check_agree",
    }
    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=plan)
    r2 = resume_case(r1.case_id, approved=True)
    assert r2.status == "done"
    assert r2.state["llm_calls_used"] == 3  # 교차검증이 실제로 트리거됐음을 확인(가드가 뭔가를 실제로 막고 있다는 뜻)

    after = repo.get_connection().execute("SELECT count(*) FROM extraction_cross_checks").fetchone()[0]
    assert after == before


# --- has_any_real_run / is_first_real_run(2026-12-14) -----------------------


def test_has_any_real_run_false_for_unseen_ticker():
    assert repo.has_any_real_run(f"NOSUCH{uuid.uuid4().hex[:8]}") is False


def test_has_any_real_run_true_after_a_trace_event_exists():
    ticker = f"TEST{uuid.uuid4().hex[:8].upper()}"
    assert repo.has_any_real_run(ticker) is False
    repo.insert_trace_event(
        case_id=str(uuid.uuid4()), ticker=ticker, as_of=date(2026, 1, 1), step=1, stage="ingest",
        description="test", g_min=None, g_max=None, verdict=None, evidence_span_ids=[], trace_id="test-trace",
    )
    assert repo.has_any_real_run(ticker) is True


@pytest.mark.network
def test_is_first_real_run_field_survives_checkpoint_boundary(monkeypatch):
    """CaseState에 선언하지 않은 필드는 scope_approval 인터럽트(resume_case)
    를 건너며 체크포인터가 조용히 버린다(case_id가 과거 똑같은 함정에
    두 번 빠졌던 것과 동일 클래스의 버그) — is_first_real_run이 선언돼
    있어 start_case → resume_case를 거친 뒤에도 키 자체가 살아있는지
    직접 고정한다. fixture_plan을 줘서(비용 없음) 값은 False가 되지만,
    이 테스트가 확인하는 건 "키가 아예 사라지지 않는가"다."""
    monkeypatch.setattr(_STUB_FALSIFY_PATH, lambda *a, **kw: None)
    plan = {
        "rank_1": "rrx_rank_unknowns_round1",
        "extract_revolving_facility_availability": "rrx_fy2025_credit_facility",
    }
    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=plan)
    r2 = resume_case(r1.case_id, approved=True)
    assert "is_first_real_run" in r2.state
    assert r2.state["is_first_real_run"] is False  # fixture_plan이 있었으므로

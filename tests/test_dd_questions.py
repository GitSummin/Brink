"""draft_dd_questions (Pillar B-2) — reuses the existing undetermined
scenario (revolver evidence not found) and adds a composite case where the
decisive variable's resolved figures mix two different filing dates (one
confirmed via falsify_conclusion's later 10-Q, the other from the original
10-K), proving the breakeven basis shows each figure's own as_of rather than
silently blending them.

The base single-variable case (breakeven=602.4, no date mixing) is covered
in test_graph_engine.py::test_evidence_not_found_ends_undetermined, reusing
the same fixture-based "evidence not found" scenario already verified there
— this file covers what that one doesn't: mixed dates, and the "threshold
not computable" fallback.
"""

from datetime import date
from types import SimpleNamespace

from app.llm.fixture_client import FixtureLLMClient
from app.orchestration.dd_questions import compute_breakeven, draft_dd_question
from app.orchestration.falsify import find_latest_subsequent_filing
from app.orchestration.graph import _RRX_CURATED_CANDIDATES, draft_dd_question_node, resume_case, start_case
from app.retrieval.bm25_index import locate_sections as real_locate_sections
import pytest


def _locate_sections_fail_for_term(document_text, query, top_k=1):
    if "Term Facility" in query:
        return []
    return real_locate_sections(document_text, query, top_k=top_k)


@pytest.mark.network
def test_dd_question_shows_mixed_as_of_dates_after_falsify_correction(monkeypatch):
    """Round 1 resolves the revolver from the ORIGINAL 10-K (2026-02-20).
    falsify_conclusion then corrects that same figure using a LATER 10-Q
    (2026-11-03, severe synthetic reduction -> reversal -> undetermined
    again). Round 2 tries the term facility but finds no evidence -> a DD
    question is drafted whose basis mixes both filing dates — and must show
    both, not silently use one.

    The synthetic 300.0 reduction is deliberately unrealistic (not grounded
    in the real subsequent 10-Q's actual text) and is correctly rejected by
    the prompt-injection guard (app/extraction/guard.py) — bypassed here
    since this test is about the mixed-as_of basis display, not evidence
    grounding (see tests/test_extraction_guard.py for that)."""
    monkeypatch.setattr("app.orchestration.graph.find_latest_subsequent_filing", find_latest_subsequent_filing)
    monkeypatch.setattr("app.orchestration.graph.locate_sections", _locate_sections_fail_for_term)
    monkeypatch.setattr("app.orchestration.graph.value_is_evidenced_in_text", lambda *a, **kw: True)

    plan = {
        "rank_1": "rrx_rank_unknowns_round1",
        "extract_revolving_facility_availability": "rrx_fy2025_credit_facility",
        "falsify_extract": "rrx_falsify_severe_reduction",  # -> 300.0, reverses to undetermined
        "rank_2": "rrx_rank_unknowns_round2",  # picks term_facility_availability
        "dd_question": "rrx_dd_question_term_mixed_dates",
    }
    # max_tool_calls bumped from the default 12 to 16 — this scenario (2
    # investigate rounds + a falsify round-trip) genuinely uses 14 tool
    # calls (2026-12-06: investigate() failures now retry the next
    # candidate instead of giving up immediately, which is the whole point
    # of this test's round-2 term-facility attempt — see graph.py's
    # _investigate_failure_outcome). This test is about the mixed-as_of DD
    # question basis, not budget limits, so we give it enough headroom to
    # genuinely exhaust both candidates rather than hit the default ceiling.
    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=plan, max_tool_calls=16)
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    assert s["falsification_status"] == "reversed"
    assert s["terminal_reason"] == "evidence_exhausted"
    assert s["final_verdict"] == "undetermined"

    q = s["dd_question"]
    assert q["computable"] is True
    assert q["decisive_variable"] == "term_facility_availability"
    # breakeven = D - (cash + corrected_revolver=300.0) - τ = 1124.1 - 821.7 = 302.4
    assert round(q["breakeven_value"], 1) == 302.4
    assert "302.4" in q["question_text"]

    basis_by_figure = {b["figure"]: b for b in q["basis"]}
    d_entry = basis_by_figure["D (12개월 내 상환 의무)"]
    revolver_entry = basis_by_figure["2025 Revolving Facility"]

    assert d_entry["accession"] == "0000082811-26-000054"  # original 10-K
    assert d_entry["as_of"] == "2026-02-20"
    assert revolver_entry["accession"] == "0000082811-26-000238"  # later Q3 2026 10-Q (falsify)
    assert revolver_entry["as_of"] == "2026-11-03"
    # The whole point: these two bases do NOT share an as_of/accession.
    # Opposite of the single-unknown case (test_graph_engine.py): no OTHER
    # candidate remains here (term facility was the last one), so a "no"
    # answer legitimately concludes shortfall outright.
    assert "부족확정" in q["if_no"]
    assert d_entry["as_of"] != revolver_entry["as_of"]
    assert d_entry["accession"] != revolver_entry["accession"]


def test_compute_breakeven_returns_none_when_basis_is_missing():
    assert compute_breakeven(None, 521.7, {}, 0.0) is None
    assert compute_breakeven(1124.1, None, {}, 0.0) is None


def test_draft_dd_question_node_falls_back_to_required_data_when_not_computable():
    """Direct unit test (no graph execution) of the 'insufficient basis'
    path — not reachable through the live graph today (ingest always
    establishes d_value/cash_value before this node could ever run), but the
    node must still degrade to a usable 'what to check, no number' result
    rather than crash if that ever changes."""
    state = {
        "current_unknown_name": "revolving_facility_availability",
        "d_value": None,  # missing basis
        "cash_value": 521.7,
        "tau": 0.0,
        "resolved_resources": {},
        "resolved_resource_sources": {},
        "remaining_candidates": [],
        "tool_calls_used": 0,
        "trace": [],
        "credit_facility_candidates": _RRX_CURATED_CANDIDATES,
    }
    update = draft_dd_question_node(state)
    q = update["dd_question"]
    assert q["computable"] is False
    assert q["decisive_variable"] == "revolving_facility_availability"
    assert "required_data" in q and len(q["required_data"]) >= 1
    assert "breakeven_value" not in q


def test_draft_dd_question_breakeven_includes_branch_grouped_resource_conservatively():
    """2026-12-07 상세 점검 중 발견: resolved_branch_groups(해석 분기로만
    확정된 자원, graph.py의 investigate() 참고)는 recompute()의 핵심 판정
    경로에는 반영되지만, 이 함수가 보던 resolved_resources(점값 전용)에는
    안 보여서 마치 전혀 조사 안 된 것처럼(기여분 0으로) 손익분기 계산에서
    빠졌었다 — 실제로는 revolver가 (범위는 있지만) 이미 조사·확정됐는데도
    말이다. _resolved_including_branch_groups_conservative가 분기 중
    최솟값(여기선 400.0 — recompute()의 G_max 최악 케이스 관례와 동일)을
    기여분으로 반영한 뒤의 수치를 고정한다: 400.0을 반영하면 손익분기가
    202.4(=1124.1-521.7-400.0)여야 하고, 반영 안 했을 때의 옛 값인
    602.4(=1124.1-521.7)가 나오면 회귀다."""
    state = {
        "current_unknown_name": "term_facility_availability",
        "d_value": 1124.1,
        "cash_value": 521.7,
        "tau": 0.0,
        "resolved_resources": {},
        "resolved_branch_groups": {
            "revolving_facility_availability": {
                "name": "revolving_facility_availability",
                "branches": [{"branch_id": "a", "resolved_value": 900.0}, {"branch_id": "b", "resolved_value": 400.0}],
            },
        },
        "resolved_resource_sources": {},
        "remaining_candidates": [],
        "tool_calls_used": 999, "max_tool_calls": 12,  # _budget_exceeded(state)=True -> 무료 템플릿 경로 강제
        "trace": [],
        "credit_facility_candidates": _RRX_CURATED_CANDIDATES,
    }
    update = draft_dd_question_node(state)
    q = update["dd_question"]
    assert q["computable"] is True
    assert round(q["breakeven_value"], 1) == 202.4

    basis_labels = {b["figure"]: b["value"] for b in q["basis"]}
    assert basis_labels["2025 Revolving Facility"] == 400.0  # 분기 자원도 근거 표에 정상 표시


def test_draft_dd_question_reused_directly_for_kukdo_evidence_withheld():
    """draft_dd_question_node itself is RRX-specific (looks up _UNKNOWN_BY_NAME,
    a module-level dict of RRX's own two credit facilities) and can't be
    reused as-is for another issuer. But its two underlying building blocks —
    compute_breakeven (pure arithmetic) and draft_dd_question (generic LLM
    phrasing, dd_questions.py) — take no RRX-specific input at all, so they
    can be called directly with Kukdo's own real D/cash, exactly like
    sweep_debt_like was reused directly for Tupperware. Real-call verified
    (2026-12-06): this reproduces the exact real Claude phrasing captured in
    the fixture. Kukdo only has ONE unresolved resource (unlike RRX's two),
    so a "no" answer legitimately concludes shortfall outright — the
    opposite branch from RRX's own fixture case."""
    d_value = 40364.761144  # 국도화학 FY2022 유동성장기부채
    cash_value = 29398.399906  # 현금및현금성자산
    breakeven = compute_breakeven(d_value, cash_value, {}, 0.0)
    assert round(breakeven, 1) == 10966.4

    question_text, if_yes, if_no, response = draft_dd_question(
        FixtureLLMClient(),
        candidate_label="원화대출한도(Working Capital Facility)",
        candidate_description="국도화학의 원화 운영자금 대출한도 — 약정한도 중 미사용분(가용액) 미확인",
        breakeven_value=breakeven,
        currency="백만원",
        other_unresolved_labels=[],
        fixture_key="kukdo_dd_question_credit_line",
    )
    assert "10,966.4" in question_text
    assert "충족" in if_yes
    assert "미충족" in if_no
    assert response.model_id == "fixture"


def test_draft_dd_question_reused_directly_for_tupperware_evidence_withheld():
    """Same direct-reuse pattern as the Kukdo test above, for Tupperware's
    real FY2022 D/cash. Real-call verified (2026-12-06, claude-sonnet-5,
    cost_usd=0.007302) — the fixture captures that exact phrasing. This is a
    FIXTURE variant (evidence intentionally withheld) — in reality
    tupperware_fy2022_shortfall_confirmed shows the $13.8M uncommitted-lines
    figure IS disclosed and was found by the real pipeline; this case only
    tests the draft_dd_questions code path in isolation, same convention as
    rrx_draft_dd_question_evidence_withheld."""
    d_value = 709.8
    cash_value = 110.1
    breakeven = compute_breakeven(d_value, cash_value, {}, 0.0)
    assert round(breakeven, 1) == 599.7

    question_text, if_yes, if_no, response = draft_dd_question(
        FixtureLLMClient(),
        candidate_label="미사용 신용한도(Credit Agreement + 비약정 한도)",
        candidate_description="Tupperware의 미사용 신용한도 — 약정(Credit Agreement)·비약정 포함 전체 가용액 미확인",
        breakeven_value=breakeven,
        currency="백만 달러",
        other_unresolved_labels=[],
        fixture_key="tup_dd_question_credit_line",
    )
    assert "599.7" in question_text
    assert "충족" in if_yes
    assert "미충족" in if_no
    assert response.model_id == "fixture"


def test_draft_dd_question_reused_directly_for_tupperware_q1_2023_evidence_withheld():
    """같은 direct-reuse 패턴, Tupperware 2023 Q1(T2) real D/현금 기준.
    RRX T1(FY2024)·국도화학 T2(FY2023)는 현금만으로 이미 D를 압도해
    breakeven이 음수라 이 과제 자체가 구조적으로 비적용이지만(72건 그리드
    README 참고), Tupperware 2023 Q1은 D=747.1 > 현금=116.7이라 신용한도가
    실제로 판정을 가르는 변수다 — 그래서 "근거를 가렸다"는 fixture 가정이
    성립하는 유일한 두 번째 real 시점. 실제 호출 검증(2026-12-06,
    claude-sonnet-5, cost_usd=0.007563)."""
    d_value = 747.1
    cash_value = 116.7
    breakeven = compute_breakeven(d_value, cash_value, {}, 0.0)
    assert round(breakeven, 1) == 630.4

    question_text, if_yes, if_no, response = draft_dd_question(
        FixtureLLMClient(),
        candidate_label="미사용 신용한도(Credit Agreement + 비약정 한도)",
        candidate_description="Tupperware의 2023 Q1 미사용 신용한도 — 약정(Credit Agreement)·비약정 포함 전체 가용액 미확인",
        breakeven_value=breakeven,
        currency="백만 달러",
        other_unresolved_labels=[],
        fixture_key="tup_q1_2023_dd_question_credit_line",
    )
    assert "630.4" in question_text
    assert "충족하는 방향" in if_yes
    assert "충족하지 못하는 방향" in if_no
    assert response.model_id == "fixture"


def test_draft_dd_questions_not_applicable_when_cash_alone_already_confirms():
    """RRX T1(FY2024)·국도화학 T2(FY2023)의 실제 D/현금으로 breakeven을
    계산하면 음수(또는 0 미만)가 나온다 — "가용액이 그 이상인가?"라는
    질의 자체가 의미를 잃는다(breakeven이 이미 음수면 그 어떤 실제 가용액
    (0 이상)도 자동으로 그 이상이므로). 이 두 칸을 fixture로도 채울 수
    없는 구조적 비적용으로 분류한 근거(eval/cases/README.md,
    eval/AGENT_BEHAVIOR_QUESTIONS.md)를 코드 차원에서 고정해 둔다."""
    rrx_t1_breakeven = compute_breakeven(5.0, 393.5, {}, 0.0)
    kukdo_t2_breakeven = compute_breakeven(22360.188829, 44664.702089, {}, 0.0)
    assert rrx_t1_breakeven < 0
    assert kukdo_t2_breakeven < 0


@pytest.mark.parametrize(
    "market, expected_currency, wrong_currency",
    [("kr-dart", "KRW", "USD"), ("us-gaap", "USD", "KRW")],
)
def test_dd_question_currency_follows_market(monkeypatch, market, expected_currency, wrong_currency):
    """실사 질의의 통화가 시장을 따라가는지(2026-12-11).

    graph.py의 이 호출부만 currency="USD"가 박혀 있어, 한국 발행사 질의가
    "… USD 이상입니까?"로 생성됐다. 같은 결함을 근거 표에서 이미 한 번
    고쳤었다(analysis-common.js: kr-dart면 KRW/백만원).

    양쪽 시장을 모두 돌려 "항상 KRW"나 "항상 USD"인 구현이 통과하지
    못하게 한다 — 한쪽만 보면 하드코딩을 못 잡는다.
    """
    captured = {}

    def _fake_draft(llm_client, *, candidate_label, candidate_description,
                    breakeven_value, currency, other_unresolved_labels, fixture_key):
        captured["currency"] = currency
        return (f"{candidate_label} 가용액이 {breakeven_value:,.1f} {currency} 이상입니까?",
                "예", "아니오", SimpleNamespace(cost_usd=0.0, model_id="fake",
                                               input_tokens=0, output_tokens=0))

    monkeypatch.setattr("app.orchestration.graph.draft_dd_question", _fake_draft)

    state = {
        "market": market,
        "current_unknown_name": "revolving_facility_availability",
        "d_value": 1124.1, "cash_value": 521.7, "tau": 0.0,
        "resolved_resources": {}, "resolved_resource_sources": {},
        "remaining_candidates": [], "tool_calls_used": 0, "trace": [],
        "credit_facility_candidates": _RRX_CURATED_CANDIDATES,
        "max_llm_calls": 10, "llm_calls_used": 0,
        "max_cost_usd": 3.0, "cost_usd_used": 0.0,
        "max_tool_calls": 20,
    }
    update = draft_dd_question_node(state)

    assert captured["currency"] == expected_currency, (market, captured)
    assert expected_currency in update["dd_question"]["question_text"]
    assert wrong_currency not in update["dd_question"]["question_text"]

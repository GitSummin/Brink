"""falsify_conclusion (Pillar C-2) — the three required paths:

1. 판정 유지: a REAL subsequent 10-Q (RRX Q3 2026, filed 2026-11-03, within
   as_of) really does disclose a reduced revolver availability (1,500.0 ->
   1,231.2) — applying it narrows the range but the verdict survives.
2. 판정 변경: a synthetic (severe) reduction fixture flips the verdict to
   undetermined, which then re-enters the investigation loop and resolves
   again once the second facility is investigated too.
3. 탐색 미완료: budget exhaustion and a lookup/query error both end with
   falsification_status reflecting "incomplete", never silently discarding
   the original tentative verdict.

Plus a focused, real-network unit test proving the as_of exclusion directly
against SEC EDGAR: the exact same later evidence that exists in reality
becomes unreachable once as_of predates it.
"""

from datetime import date

import pytest

from app.ingestion.edgar_client import EdgarClient
from app.ingestion.opendart_client import OpenDartClient
from app.orchestration.falsify import find_latest_subsequent_disclosure, find_latest_subsequent_filing
from app.orchestration.graph import (
    _RRX_CURATED_CANDIDATES,
    _bare_billion_literal_value_near,
    _correct_bare_billion_passthrough,
    _excerpt_has_explicit_dollar_scale,
    _excerpt_states_facility_terminated,
    _falsify_target_name,
    ingest,
    investigate,
    resume_case,
    start_case,
)
from app.orchestration.investigation_policy import decide_continue_investigation

_BASE_FIXTURE_PLAN = {
    "rank_1": "rrx_rank_unknowns_round1",
    "extract_revolving_facility_availability": "rrx_fy2025_credit_facility",
}


@pytest.mark.real_call
def test_subsequent_filing_lookup_respects_as_of_real_edgar():
    """No fixtures, no graph — a direct, real SEC EDGAR check that the same
    later evidence becomes unreachable once as_of predates its filing date."""
    edgar = EdgarClient()
    cik = edgar.get_cik_for_ticker("RRX")
    original_10k_filed_at = date(2026, 2, 20)

    as_of_after_q3 = find_latest_subsequent_filing(edgar, cik, date(2026, 12, 3), original_10k_filed_at, form="10-Q")
    assert as_of_after_q3.accession == "0000082811-26-000238"  # Q3 2026, filed 2026-11-03
    assert as_of_after_q3.filed_at == date(2026, 11, 3)

    # Same company, same evidence exists in reality — but as_of now predates
    # the Q3 filing, so the lookup must fall back to the next-most-recent
    # qualifying filing (Q2 2026, filed 2026-08-05), not silently skip ahead
    # to an even older one.
    as_of_before_q3 = find_latest_subsequent_filing(edgar, cik, date(2026, 10, 1), original_10k_filed_at, form="10-Q")
    assert as_of_before_q3.accession == "0000082811-26-000229"  # Q2 2026, filed 2026-08-05
    assert as_of_before_q3.filed_at < date(2026, 11, 3)


@pytest.mark.real_call
def test_subsequent_disclosure_lookup_respects_as_of_real_opendart():
    """find_latest_subsequent_disclosure(OpenDART 쪽 병렬 구현)도 같은
    as_of 차단 계약을 지키는지 실제 공시로 확인 — 국도화학 FY2023
    사업보고서(접수 2024-03-07) 이후의 실제 정기공시 체인."""
    dart = OpenDartClient()
    corp_code = dart.get_corp_code_for_stock_code("007690")
    original_rcept_dt = date(2024, 3, 7)

    latest = find_latest_subsequent_disclosure(
        dart, corp_code, date(2026, 12, 5), original_rcept_dt, bgn_de=date(2024, 1, 1),
    )
    assert latest.rcept_no == "20261116001276"  # 분기보고서 (2026.09), 접수 2026-11-16
    assert latest.rcept_dt == date(2026, 11, 16)

    # as_of를 2024-05-14 바로 다음날로 당기면 그 뒤의 더 최신 공시들이
    # 전부 안 보여야 하고, 그 시점 기준 가장 최근 것만 잡혀야 한다.
    earlier = find_latest_subsequent_disclosure(
        dart, corp_code, date(2024, 6, 1), original_rcept_dt, bgn_de=date(2024, 1, 1),
    )
    assert earlier.rcept_no == "20240514000717"  # 분기보고서 (2024.03), 접수 2024-05-14
    assert earlier.rcept_dt < date(2026, 11, 16)


@pytest.mark.real_call
def test_falsify_passes_with_real_reduced_availability(monkeypatch):
    """Real EDGAR lookup (Q3 2026 10-Q) + real disclosed figure (1,231.2,
    via fixture so no LLM cost) — range narrows, verdict survives."""
    monkeypatch.setattr("app.orchestration.graph.find_latest_subsequent_filing", find_latest_subsequent_filing)

    plan = {**_BASE_FIXTURE_PLAN, "falsify_extract": "rrx_falsify_q3_2026_real"}
    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=plan)
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    assert s["falsification_status"] == "passed"
    assert s["final_verdict"] == "sufficiency_confirmed"
    # 1124.1 - (521.7 + 1231.2) = -628.8 — narrower than the original -897.6,
    # but still comfortably confirms sufficiency.
    assert round(s["final_g_max"], 1) == -628.8
    falsify_step = next(t for t in s["trace"] if t["stage"] == "falsify_conclusion")
    assert "0000082811-26-000238" in falsify_step["description"] or "1,231.2" in falsify_step["description"]
    # 수치 기준일(그 10-Q 자신의 보고 기간)과 접수일(언제 SEC에 들어왔는지)은
    # 서로 다른 날짜 — 화면/PDF 메모에서 항목별로 구분해 보여주기 위해 둘 다 저장.
    revolver_source = s["resolved_resource_sources"]["revolving_facility_availability"]
    assert revolver_source["as_of"] == "2026-11-03"  # 접수일
    assert revolver_source["period_end"] == "2026-09-30"  # 수치 기준일(그 10-Q의 보고 기간)
    assert revolver_source["accession"] == "0000082811-26-000238"


@pytest.mark.network
def test_falsify_reverses_then_self_heals_via_second_investigation(monkeypatch):
    """Synthetic severe reduction (not real data) flips the tentative verdict
    to undetermined; the loop correctly re-enters investigation (term
    facility) rather than just reporting the reversal and stopping, and
    reaches a new, fully-resolved final verdict.

    This test is about the reversal/self-heal CONTROL FLOW, not evidence
    grounding — the synthetic 300.0 figure is deliberately unrealistic (it
    doesn't correspond to the real subsequent 10-Q's actual text) and is
    correctly rejected by the prompt-injection guard added in
    app/extraction/guard.py (see tests/test_extraction_guard.py for that
    behavior's own dedicated coverage) — bypass it here so this test keeps
    testing what it was written to test."""
    monkeypatch.setattr("app.orchestration.graph.find_latest_subsequent_filing", find_latest_subsequent_filing)
    monkeypatch.setattr("app.orchestration.graph.value_is_evidenced_in_text", lambda *a, **kw: True)

    plan = {
        **_BASE_FIXTURE_PLAN,
        "falsify_extract": "rrx_falsify_severe_reduction",  # synthetic: available_amount=300.0
        "rank_2": "rrx_rank_unknowns_round2",  # picks term_facility_availability
        "extract_term_facility_availability": "rrx_fy2025_term_facility",
        # term 발췌 창에 revolving 키워드가 근접 등장(실제 RRX 10-K 원문,
        # 고도화 3단계 keyword_collision 트리거) — 850.0이 실제로 맞는
        # 값이므로 합의 fixture로 통과.
        "cross_check_term_facility_availability": "synthetic_cross_check_agree",
    }
    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=plan)
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    assert s["falsification_status"] == "reversed"
    assert s["resolved_resources"]["revolving_facility_availability"] == 300.0

    # After the reversal: 1124.1 - (521.7+300) = 302.4 > 0 with the term
    # facility still unbounded -> briefly undetermined, then the loop
    # re-investigates it (850.0) and resolves fully.
    assert s["resolved_resources"]["term_facility_availability"] == 850.0
    assert s["remaining_candidates"] == []
    # 1124.1 - (521.7 + 300.0 + 850.0) = -547.6
    assert round(s["final_g_min"], 1) == round(s["final_g_max"], 1) == -547.6
    assert s["final_verdict"] == "sufficiency_confirmed"

    stages = [t["stage"] for t in s["trace"]]
    # falsify_conclusion ran once; the second investigation round reused the
    # normal rank_unknowns/investigate/recompute nodes, not a special path.
    assert stages.count("falsify_conclusion") == 1
    assert stages.count("rank_unknowns") == 2
    assert stages.count("investigate") == 2
    assert stages.count("recompute") == 2


@pytest.mark.network
def test_falsify_incomplete_on_budget_exhausted():
    """Budget is tight enough that by the time a confirmed verdict reaches
    falsify_conclusion, the cap is already past — it must bail out cleanly
    with an 'incomplete' status, not silently skip the step or crash, and the
    original tentative verdict must be preserved, not discarded."""
    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=_BASE_FIXTURE_PLAN, max_tool_calls=8)
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    assert s["falsification_status"] == "incomplete_budget"
    assert s["final_verdict"] == "sufficiency_confirmed"  # preserved, not discarded
    assert round(s["final_g_max"], 1) == -897.6
    stages = [t["stage"] for t in s["trace"]]
    assert stages[-2] == "falsify_conclusion"


@pytest.mark.network
def test_falsify_incomplete_on_query_error(monkeypatch):
    """A tool failure during the falsification lookup itself (network error,
    EDGAR outage, etc.) must not crash the case or silently report success —
    it's flagged 'incomplete', and the original tentative verdict stands."""

    def _raise(*_args, **_kwargs):
        raise RuntimeError("EDGAR lookup unavailable (simulated)")

    monkeypatch.setattr("app.orchestration.graph.find_latest_subsequent_filing", _raise)

    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=_BASE_FIXTURE_PLAN)
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    assert s["falsification_status"] == "incomplete_evidence_error"
    assert s["final_verdict"] == "sufficiency_confirmed"
    assert round(s["final_g_max"], 1) == -897.6


def _patch_subsequent_filing_and_tag(monkeypatch, *, tag_value, accession="0000082811-26-999999"):
    """증가 방향 테스트 공통 준비 — 후속 공시 하나를 가짜로 끼우고, 그
    공시에 대한 D 태그 조회만 바꿔치기한다. tag_value=None이면 "후속
    공시가 그 태그를 보고하지 않음"을 재현한다.

    감소 방향(_FALSIFY_QUERY)이 먼저 돌면서 같은 후속 공시의 원문을 읽는데,
    합성 텍스트가 감소 질의 토큰(revolving/available/borrowing/capacity/
    undrawn)을 하나도 안 갖도록 구성해 감소 탐색이 spans=[]로 끝나고
    'passed'가 되게 한다 — 그래야 증가 방향이 단독으로 평가된다."""
    from app.ingestion.edgar_adapter import EdgarAdapter
    from app.ingestion.edgar_client import Filing
    from app.ingestion.adapter import ConceptValue

    fake_raw_filing = Filing(
        accession=accession, form="10-Q", filed_at=date(2026, 11, 20),
        primary_document="x.htm", cik="0000082811", report_date=date(2026, 9, 30),
    )
    neutral_text = "\n".join([
        "Item 1. Business. The Company designs, manufactures and sells industrial products to "
        "customers across multiple end markets and geographies through several reportable segments.",
        "Item 3. Legal Proceedings. The Company is involved in various legal proceedings arising in "
        "the ordinary course of business, none of which are expected to have a material adverse effect.",
        "Item 5. Market for Registrant Common Equity. The Company common stock is listed on the New "
        "York Stock Exchange and the Company has not repurchased any shares during the periods.",
    ])
    monkeypatch.setattr("app.orchestration.graph.find_latest_subsequent_filing", lambda *a, **kw: fake_raw_filing)

    _real_text = EdgarAdapter.get_filing_text
    _real_url = EdgarAdapter.document_url
    _real_concept = EdgarAdapter.get_concept_value_for_tag

    def _text(self, filing):
        return neutral_text if filing.id == accession else _real_text(self, filing)

    def _url(self, filing):
        return f"https://www.sec.gov/Archives/edgar/data/synthetic/{filing.id}" if filing.id == accession else _real_url(self, filing)

    def _concept(self, issuer_id, tag_or_account, filing):
        if filing.id != accession:
            return _real_concept(self, issuer_id, tag_or_account, filing)
        if tag_value is None:
            return None
        return ConceptValue(
            value=tag_value, unit="USD", tag_or_account=tag_or_account,
            period_end=date(2026, 9, 30), source_filing_id=accession,
        )

    monkeypatch.setattr(EdgarAdapter, "get_filing_text", _text)
    monkeypatch.setattr(EdgarAdapter, "document_url", _url)
    monkeypatch.setattr(EdgarAdapter, "get_concept_value_for_tag", _concept)


@pytest.mark.network
def test_falsify_increase_reverses_verdict_when_subsequent_filing_shows_higher_d(monkeypatch):
    """증가 방향(2026-12-14 전면 재구현) — 후속 공시에서 **같은 태그**로
    D를 다시 조회해 늘어났으면 재계산하고, 판정이 실제로 바뀌면 reversed가
    된다. RRX 기본 케이스는 D=1,124.1 / 현금 521.7 + 확정자원 1,500.0
    (= 가용 2,021.7)으로 충족확정이므로, D를 2,500.0으로 올리면 상한이
    양수가 되어 판정이 뒤집혀야 한다(실측값 기준).

    이전 두 버전(BM25 텍스트 검색 + 정규식 후처리)은 실제 공시 132건 중
    88.6% -> 28.0%에서 발동하면서도 가정문·부정문·과거 발행을 구분하지
    못해 의미 있는 신호가 아니었다 — 지금은 숫자 대조라 LLM 호출 0회이고
    결정론적이다."""
    _patch_subsequent_filing_and_tag(monkeypatch, tag_value=2_500_000_000.0)

    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=_BASE_FIXTURE_PLAN)
    s = resume_case(r1.case_id, approved=True).state

    assert s["falsification_status"] == "reversed"
    assert s["final_verdict"] != "sufficiency_confirmed"
    assert s["d_value"] == 2500.0  # /1e6 정규화(ingest와 동일)
    assert s["d_value_anchor"] == 1124.1  # 원래 공시 기준 D는 보존
    step = [t for t in s["trace"] if t["stage"] == "falsify_conclusion"][-1]
    assert "판정 반전" in step["description"]
    assert "동일 태그" in step["description"]


@pytest.mark.network
def test_falsify_increase_keeps_verdict_when_d_grew_but_still_sufficient(monkeypatch):
    """D가 늘었어도 판정이 그대로면 passed를 유지한다 — 상태값이 "판정이
    살아남았는가"를 뜻한다는 기존 계약(감소 방향과 동일)."""
    _patch_subsequent_filing_and_tag(monkeypatch, tag_value=1_500_000_000.0)  # 1,124.1 -> 1,500.0 (가용 2,021.7보다 여전히 작음)

    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=_BASE_FIXTURE_PLAN)
    s = resume_case(r1.case_id, approved=True).state

    assert s["falsification_status"] == "passed"
    assert s["final_verdict"] == "sufficiency_confirmed"
    assert s["d_value"] == 1500.0
    step = [t for t in s["trace"] if t["stage"] == "falsify_conclusion"][-1]
    assert "판정 유지" in step["description"]


@pytest.mark.network
def test_falsify_increase_reports_when_subsequent_filing_lacks_the_same_tag(monkeypatch):
    """후속 공시가 같은 태그를 보고하지 않으면 **다른 태그로 갈아타지
    않는다** — 만기 스케줄 태그와 대차대조표 유동성 분류 태그는 서로 다른
    측정치라 섞어 비교하면 의미가 없다(이 방향이 원래 막혀 있던 이유).
    판정은 건드리지 않고 "대조 불가"만 기록한다."""
    _patch_subsequent_filing_and_tag(monkeypatch, tag_value=None)

    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=_BASE_FIXTURE_PLAN)
    s = resume_case(r1.case_id, approved=True).state

    assert s["falsification_status"] == "passed"
    assert s["final_verdict"] == "sufficiency_confirmed"
    assert round(s["final_g_max"], 1) == -897.6  # 기존 베이스라인 그대로
    step = [t for t in s["trace"] if t["stage"] == "falsify_conclusion"][-1]
    assert "대조 불가" in step["description"]
    assert "대체 비교하지 않음" in step["description"]


@pytest.mark.network
def test_falsify_increase_notes_when_d_did_not_grow(monkeypatch):
    """D가 줄거나 같으면 증가 근거 없음으로 기록하고 아무것도 바꾸지 않는다."""
    _patch_subsequent_filing_and_tag(monkeypatch, tag_value=1_000_000_000.0)  # 1,124.1 -> 1,000.0

    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=_BASE_FIXTURE_PLAN)
    s = resume_case(r1.case_id, approved=True).state

    assert s["falsification_status"] == "passed"
    assert s["d_value"] == 1124.1  # 변경 없음
    step = [t for t in s["trace"] if t["stage"] == "falsify_conclusion"][-1]
    assert "증가하지 않음" in step["description"]


def test_falsify_increase_search_is_skipped_when_reduction_already_reversed(monkeypatch):
    """증가 방향은 감소 방향이 이미 reversed(또는 incomplete_*)로 끝났으면
    아예 시도하지 않는다 — graph.py의 _falsify_conclusion_increase가
    reduction_update["falsification_status"] != "passed"일 때 None을
    즉시 반환하는 가드를 직접 고정한다(이미 '뭔가 바뀌었다'는 결론이
    났으면 이번 반증 단계는 그걸로 충분, 두 방향을 겹쳐 처리하지 않음)."""
    from app.orchestration.graph import _falsify_conclusion_increase

    reduction_update = {"falsification_status": "reversed", "final_verdict": "undetermined"}
    assert _falsify_conclusion_increase({}, reduction_update) is None

    reduction_update_incomplete = {"falsification_status": "incomplete_budget"}
    assert _falsify_conclusion_increase({}, reduction_update_incomplete) is None


@pytest.mark.real_call
def test_rrx_t1_anchored_falsify_reconfirmed_by_fy2025_10k_real_edgar():
    """real EDGAR + real Claude call (2026-12-06) — 72건 그리드의 "RRX T1
    × falsify_conclusion" 칸. 국도화학의 T1-anchored falsify(FY2022 결론을
    FY2023 사업보고서로 재확인)와 같은 패턴: RRX T1(FY2024,
    `rrx_fy2024_initial_solve_confirmed`, D=5.0·현금=393.5로 이미
    sufficiency_confirmed)을 기준으로, as_of를 T2(FY2025) 10-K 접수
    직후로 두면 `find_latest_subsequent_filing`이 T2의 10-K를 "후속 공시"
    로 찾는다. T1은 현금만으로 이미 확정이라 반증 이전엔 리볼빙을 조사할
    필요가 없었지만, 후속 공시(T2)의 D=1124.1·현금=521.7은 현금만으론
    부족해(D>현금) 이번엔 리볼빙 조사가 **필요**해진다 — "근거가 바뀌면
    (더 큰 D가 드러나면) 적절히 재조사하는가"를 그대로 보여주는 real
    사례(Q3 매트릭스, eval/AGENT_BEHAVIOR_QUESTIONS.md 참고).

    graph.py의 falsify_conclusion 노드 자체는 LangGraph 체크포인트에
    엮여 있어 Kukdo/Tupperware 전용 모듈처럼 간단히 재호출할 수 없다 —
    그 노드가 쓰는 공통 함수(find_latest_subsequent_filing, investigate,
    decide_continue_investigation)를 직접 호출해 같은 결과를 재현한다."""
    edgar = EdgarClient()
    cik = "0000082811"
    t1_filed_at = date(2025, 2, 21)  # RRX FY2024 10-K 접수일
    as_of = date(2026, 3, 1)  # T2(FY2025) 10-K 접수(2026-02-20) 직후

    subsequent = find_latest_subsequent_filing(edgar, cik, as_of, t1_filed_at, form="10-K")
    assert subsequent is not None
    assert subsequent.accession == "0000082811-26-000054"  # T2 자신의 10-K

    d_fact = edgar.get_xbrl_concept_for_filing(
        cik, "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths", subsequent,
    )
    cash_fact = edgar.get_xbrl_concept_for_filing(cik, "CashAndCashEquivalentsAtCarryingValue", subsequent)
    d_value = d_fact.value / 1_000_000
    cash_value = cash_fact.value / 1_000_000
    assert round(d_value, 1) == 1124.1 and round(cash_value, 1) == 521.7
    assert d_value > cash_value  # 현금만으로는 이제 부족 — 조사가 실제로 필요해짐(T1과 대조)

    state = {
        "current_unknown_name": "revolving_facility_availability",
        "cik": cik, "filing_accession": subsequent.accession, "filing_form": subsequent.form,
        "filing_filed_at": subsequent.filed_at, "filing_primary_document": subsequent.primary_document,
        "d_value": d_value, "cash_value": cash_value,
        "cash_period_end": cash_fact.period_end, "as_of": as_of, "fixture_plan": None,
        "tool_calls_used": 0, "llm_calls_used": 0, "cost_usd_used": 0.0,
        "input_tokens": 0, "output_tokens": 0, "provenance": [], "trace": [],
        "investigated_names": [], "remaining_candidates": ["term_facility_availability"],
        "credit_facility_candidates": _RRX_CURATED_CANDIDATES,
    }
    result = investigate(state)

    assert result["resolved_resources"] == {"revolving_facility_availability": 1500.0}  # T2 자신의 real 투자와 완전히 일치(같은 공시)

    decision = decide_continue_investigation(
        d_value, cash_value, result["resolved_resources"], ["term_facility_availability"], 0.0,
    )
    assert decision.verdict == "sufficiency_confirmed"
    assert round(decision.g_max, 1) == -897.6  # rrx_base_revolver_confirmed의 falsify 이전(pre-falsify) 수치와 완전히 일치
    assert "추가 조사 불필요" in decision.reason


def test_falsify_target_name_generalizes_beyond_rrx_hardcoded_candidate():
    """2026-12-06 수정 — _FALSIFY_TARGET_UNKNOWN을 "revolving_facility_
    availability"(RRX 전용 이름)로 하드코딩해 둔 탓에, 공통 경로(NDSN 등)
    에서는 실제로 확정된 자원 이름이 달라 키가 안 맞아 "원래 미확인"으로
    잘못 표시되는 버그가 real NDSN 실행에서 재현됐다. 일반 규칙(확정된
    자원 중 값이 가장 큰 것)으로 교체했는지 고정한다."""
    # NDSN류 공통 경로 — RRX 전용 이름과 전혀 다른 키.
    assert _falsify_target_name({"resolved_resources": {"revolving_facility_2": 787.5}}) == "revolving_facility_2"

    # 여러 자원이 확정된 경우 — 값이 가장 큰 것(판정을 가장 크게 좌우했을
    # 후보)을 고른다.
    assert _falsify_target_name({"resolved_resources": {"small_facility": 10.0, "big_facility": 500.0}}) == "big_facility"

    # 확정된 자원이 하나도 없는 경우(FLS/AOS처럼 현금만으로 이미 확정) — None,
    # "원래 미확인"이 정확한 설명이 되는 유일한 경우.
    assert _falsify_target_name({"resolved_resources": {}}) is None
    assert _falsify_target_name({}) is None

    # RRX 자신의 기존 하드코딩 이름도 (여전히 유효한 후보 이름이므로) 그대로 지원.
    assert _falsify_target_name({"resolved_resources": {"revolving_facility_availability": 1500.0}}) == "revolving_facility_availability"


def test_excerpt_explicit_dollar_scale_prevents_double_unit_conversion():
    """2026-12-06 real NDSN 10-Q 실행으로 발견한 버그: 발췌문이 "We have a
    $1,200,000 Revolving Credit Facility ... and $192 million of outstanding
    commercial paper"처럼 서로 다른 표기 단위를 한 문장에 섞어 쓰면, CP
    백스탑 차감(extractor.py 프롬프트 지시)을 계산해야 하는 모델이 두
    숫자를 이미 같은 배율(백만)로 맞춰 반환한다(committed=1200.0,
    drawn=192.0, available=1008.0 — real API 응답으로 확인). 이 상태에서
    문서 전체의 "in thousands" 선언(_detect_reporting_unit_divisor)을
    그대로 또 적용하면 1,008.0 -> 1.008로 깨진다(이중 변환). 발췌문
    자체에 이미 "$192 million"처럼 명시적 배율 리터럴이 있으면 문서 전체
    선언을 건너뛰어야 한다는 것을 고정한다."""
    real_ndsn_excerpt = (
        "We have a $1,200,000 Revolving Credit Facility that matures in January 2031. "
        "We have a commercial paper program of $1,200,000 that uses the Revolving Credit "
        "Facility as a liquidity backstop. At July 31, 2026, we had zero outstanding under "
        "the Revolving Credit Facility and $192 million of outstanding commercial paper."
    )
    assert _excerpt_has_explicit_dollar_scale(real_ndsn_excerpt) is True

    # 대조: 배율 단어 없이 숫자만 있는 평범한 발췌문은 그대로 False —
    # 이 가드가 모든 excerpt에서 문서 전체 선언을 무조건 무시하게 만들지
    # 않는다(그랬다면 investigate()의 기존 "in thousands" 정규화 자체가
    # 무력화된다).
    assert _excerpt_has_explicit_dollar_scale("We have a $1,200,000 Revolving Credit Facility.") is False


def test_excerpt_explicit_dollar_scale_requires_proximity_to_target_facility():
    """2026-12-06 — 위 가드 자체가 낸 새 오탐을 real NDSN "Term Loan
    Facility" 조사에서 재현해 고쳤다: investigate()의 신규 발행사 공통
    경로는 여러 span을 넓게 이어붙인 창을 쓰는데, 그 창 안에 대상 시설과
    전혀 무관한 "$X million" 문구(MD&A의 자사주 매입·배당 서술)가 같이
    들어오면, 대상 시설 자신의 금액(원문 "$300,000"/"$265,000", 천 달러
    단위)에 적용해야 할 문서 전체 단위 정규화를 건너뛰게 만들어 가용액이
    35.0 대신 35,000.0으로 1,000배 부풀려졌다(real 10-K 원문·real 추출
    응답으로 확인, committed=300000.0/drawn=265000.0/available=35000.0).
    키워드 근접성(같은 절 안, 60자) 기준을 추가해 이 오탐을 없앤다 —
    진짜 양성 사례(CP 백스탑, 키워드와 배율 문구가 5자 거리)는 그대로
    통과해야 한다."""
    # real Nordson FY2025 10-K(accession 0000072331-25-000144) MD&A 문단
    # 그대로 — 자사주 매입·배당 서술 바로 다음 문장에서 신용시설을
    # 설명하는 real 구조(119~209자 거리, 2026-12-06 직접 확인).
    real_ndsn_md_and_a_false_positive = (
        "During 2025, the Company was able to utilize its strong cashflow generation to "
        "repurchase over $300 million in common shares, reduce debt outstanding by "
        "approximately $224 million, pay $179 million in dividends, and fund capital "
        "projects to drive organic growth.\n"
        "We have a $1,150,000 unsecured multi-currency credit facility with a group of "
        "banks that provides for a term loan facility in the aggregate principal amount "
        "of $300,000, maturing in June 2026, and a multicurrency revolving credit "
        "facility in the aggregate principal amount of $850,000 (the \"Revolving "
        "Facility\"). The Company borrowed and has outstanding $265,000 on the Term Loan "
        "Facility and $135,000 on the Revolving Facility as of October 31, 2025."
    )
    assert _excerpt_has_explicit_dollar_scale(
        real_ndsn_md_and_a_false_positive, ("Term Loan", "Facility"),
    ) is False

    # 진짜 양성(키워드 바로 옆에 배율 문구)은 그대로 True.
    real_ndsn_cp_backstop_excerpt = (
        "We have a $1,200,000 Revolving Credit Facility that matures in January 2031. "
        "We have a commercial paper program of $1,200,000 that uses the Revolving Credit "
        "Facility as a liquidity backstop. At July 31, 2026, we had zero outstanding under "
        "the Revolving Credit Facility and $192 million of outstanding commercial paper."
    )
    assert _excerpt_has_explicit_dollar_scale(
        real_ndsn_cp_backstop_excerpt, ("Revolving", "Facility"),
    ) is True


def test_bare_billion_literal_corrected_real_abbv_text():
    """2026-12-09 real ABBV new-issuer pilot(5개사 파일럿) 버그: extract_
    credit_facility의 스키마 지시("same scale as the excerpt")가 "billion"을
    백만 단위로 환산하는 일을 전적으로 모델 판단에 맡겨 둔 결과, 같은 조사에서
    UNP의 "$2.0 billion"은 2000.0으로 정확히 환산됐지만 ABBV의 "$3.0
    billion"은 3.0(원문 숫자 그대로, 10억->백만 환산 누락)으로 반환됐다
    (financial_objects.available_amount=3.0, reporting_unit_divisor=null로
    real 확인). D=6,000.0·현금=5,229.0과 비교해 가용액 3.0은 명백히 작은데도
    _facility_value_scale_plausible은 "너무 큰" 값만 걸러내는 단방향 검사라
    통과했고, 결과적으로 G=768.0>0(부족확정)이라는 오판정으로 이어졌다(올바른
    3,000.0을 쓰면 G=-2,229.0<0, 충분확정이 맞다). 아래 발췌문은 ABBV
    2025 Form 10-K(accession 0001551152-26-000008) "Credit Facilities,
    Access to Capital and Credit Ratings" 절의 실제 원문 그대로다."""
    real_abbv_excerpt = (
        "Credit Facilities, Access to Capital and Credit Ratings\nCredit Facilities\n"
        "In January 2025, AbbVie entered into a new $3.0 billion five-year revolving "
        "credit facility that matures in January 2030 which is in addition to the "
        "existing $5.0 billion five-year revolving credit facility that matures in "
        "March 2028. The revolving\n2025 Form 10-K\n|\n44\ncredit facilities are "
        "available to support AbbVie's commercial paper program and enable the "
        "company to borrow funds to meet liquidity requirements on an unsecured basis "
        "at variable interest rates and contain various covenants. At December\xa031, "
        "2025, the company was in compliance with all covenants, and commitment fees "
        "under the revolving credit facilities were insignificant. No amounts were "
        "outstanding under the company's revolving credit facilities as of "
        "December\xa031, 2025 and December 31, 2024.\nIn April 2025, the company "
        "entered into a $4.0 billion 364-day term loan credit agreement. In May 2025, "
        "the company borrowed $2.0 billion under this term loan credit agreement."
    )
    # "new"는 "...entered into a new $3.0 billion..."처럼 $3.0bn 리터럴
    # 바로 앞에 있어 그 매치 근처(60자)에만 걸리고, $5.0bn/$4.0bn/$2.0bn
    # 근처에는 없다(직접 거리 계산으로 확인) — 근접성 검사가 올바른 시설의
    # 리터럴만 고른다는 것을 고정한다.
    assert _bare_billion_literal_value_near(real_abbv_excerpt, ("new",)) == 3.0
    assert _bare_billion_literal_value_near(real_abbv_excerpt, ("존재하지 않는 시설",)) is None
    # 참고(근접성은 순수 텍스트 거리일 뿐 의미 이해가 아님): "2030"은 $3.0bn
    # 시설 자신의 만기일인데도, 문장 구조상("...matures in January 2030
    # which is in addition to the existing $5.0 billion...") 오히려 $5.0bn
    # 리터럴에 더 가깝게 등장해 그쪽으로 매칭된다 — _excerpt_has_explicit_
    # dollar_scale이 이미 쓰는 것과 동일한 근접성 규칙이므로 이 특성도
    # 동일하게 상속한다.
    assert _bare_billion_literal_value_near(real_abbv_excerpt, ("2030",)) == 5.0

    corrected, note = _correct_bare_billion_passthrough(3.0, real_abbv_excerpt, ("new",))
    assert corrected == 3000.0
    assert "billion" in note and "3.0" in note


def test_bare_billion_correction_does_not_alter_already_correct_value_real_unp_text():
    """대조(회귀 방지): 같은 조사에서 UNP는 모델이 "$2.0 billion"을 이미
    2000.0으로 올바르게 환산해 반환했다(financial_objects.available_amount=
    2000.0, real 확인). 이 가드가 ABBV 버그는 잡으면서 이미 올바른 값까지
    건드리는 새 버그를 내지 않는다는 것을 고정한다.

    원문(evidence_spans, span_id=4f22d701-...) 그대로 가져오면 "$" 기호가
    캡처된 창의 시작 지점 바로 앞(ABBV discover 단계 span과 같은 특성 —
    원문 표/문단 레이아웃상 "$" 뒤에서 창이 시작)에 있어 이 발췌문 자체에는
    없다 — 그래서 아래 첫 번째 확인은 리터럴을 "못 찾아서"(None) 자연히
    보정도 안 되는 경우다. 두 번째 확인은 "$"를 복원해 리터럴을 실제로
    찾게 만든 뒤에도(바로 찾은 숫자가 2.0이지만 현재 추출값 2000.0과
    상대오차 2%를 한참 벗어나므로) 여전히 보정하지 않는다는 것을, 단순히
    "매치가 없어서"가 아니라 상대오차 조건 자체가 작동해서라는 것을
    확인한다."""
    real_unp_excerpt_as_captured = (
        "2.0 billion of credit available under our revolving credit facility (the "
        "Facility), which is designated for general corporate purposes and supports "
        "the issuance of commercial paper. During 2025, we issued $0 and repaid $0 "
        "through the Facility. As of both December 31, 2025 and 2024, we had $0 "
        "outstanding with the Facility."
    )
    assert _bare_billion_literal_value_near(real_unp_excerpt_as_captured, ("Facility",)) is None
    corrected, note = _correct_bare_billion_passthrough(2000.0, real_unp_excerpt_as_captured, ("Facility",))
    assert corrected == 2000.0
    assert note == ""

    real_unp_excerpt_with_dollar_sign = "We have $" + real_unp_excerpt_as_captured
    assert _bare_billion_literal_value_near(real_unp_excerpt_with_dollar_sign, ("Facility",)) == 2.0
    corrected, note = _correct_bare_billion_passthrough(2000.0, real_unp_excerpt_with_dollar_sign, ("Facility",))
    assert corrected == 2000.0
    assert note == ""


@pytest.mark.real_call
def test_ingest_handles_ticker_with_zero_10k_filings_as_data_missing_real_edgar():
    """2026-12-09, real 52개사 배치 실행 중 발견: SEC의 현재 ticker->CIK
    매핑이 "XOM"을 10-K를 아직 한 건도 내지 않은 새 CIK(2115436,
    "ExxonMobil Holdings Corp" — 진행 중인 지주사 구조 개편으로 보임)로
    돌린다. 실제 재무 공시(7건의 10-K)는 여전히 예전 CIK(0000034088,
    "EXXON MOBIL CORP")에 쌓여 있지만, 티커 문자열 매칭만으로는 그 사실을
    알 수 없다. 수정 전에는 `get_filings(...)[0]`이 빈 리스트에 인덱싱해
    IndexError로 죽었다(배치 로그에 "list index out of range"로 기록,
    cost=$0 — 과금 전에 죽어 손실은 없었음). ingest()가 이를 크래시가
    아니라 기존 data_missing과 같은 명시적 종료 사유로 처리하는지 고정한다.
    티커 자체가 SEC에 실재해야 하는 real 네트워크 테스트라, ExxonMobil
    Holdings Corp가 미래에 실제로 10-K를 내면(그러면 이 사각지대 자체가
    사라짐) 이 테스트는 깨지고 업데이트가 필요해진다 — 그 경우 이 테스트가
    실패하는 것 자체가 사각지대 해소를 알리는 신호다."""
    state = {"ticker": "XOM", "as_of": date(2026, 12, 7), "tool_calls_used": 0, "trace": []}
    update = ingest(state)
    assert update["terminal_reason"] == "data_missing"
    assert "10-K" in update["trace"][-1]["description"]


def test_excerpt_states_facility_terminated_blocks_dead_facility_as_code_backstop():
    """2026-12-07 — real NDSN 재실행 3건 대조 중 발견: "364-Day Term Loan
    Facility"는 2023년 ARAG 인수 브릿지론으로, 10-K 원문이 "was
    subsequently paid off in September 2023"라고 **명시**하는데도(filing
    기준일 2025-10-31보다 2년 이상 과거), discover_facilities의 프롬프트
    지시(85d2cba)가 매번 이 후보를 걸러내지는 못해 investigate()까지
    진행된 적이 real로 있었다 — 그 실행에서 모델은 이 죽은 시설의
    "가용액"으로 완전히 무관한 다른 채무상품("$500,000 aggregate
    principal amount of 5.800% Notes due 2033")의 금액을 가져와
    500.0(백만 달러)을 반환했다(그라운딩 가드는 숫자가 원문에 리터럴로
    있다는 것만 확인하지, 그 숫자가 '이 시설 자신의' 숫자인지는 모른다).
    프롬프트 방어 아래에 코드 레벨 백스톱을 추가해, 이런 명시적 상환
    서술이 있으면 추출을 아예 시도하지 않고 미확인으로 유지한다."""
    real_ndsn_364day_termination_excerpt = (
        "In anticipation of the acquisition, the Company entered into a €760,000 senior "
        "unsecured term loan facility with a group of banks in August 2023 (the "
        "\"364-Day Term Loan Facility\"). The all-cash ARAG acquisition of approximately "
        "€957,000, net of the repayment of approximately €30,300 of debt of the acquired "
        "companies, was funded using borrowings under the 364-Day Term Loan Facility and "
        "the Company's revolving credit facility. The 364-Day Term Loan Facility was "
        "subsequently paid off in September 2023 with the net proceeds of a senior notes "
        "offering."
    )
    assert _excerpt_states_facility_terminated(
        real_ndsn_364day_termination_excerpt, "364-Day Term Loan Facility",
    ) is True

    # 대조: 현재 살아있는 시설을 설명하는 평범한 발췌문은 그대로 False —
    # "상환"이라는 단어가 전혀 없는 발췌문까지 전부 막아버리면 정상적인
    # 조사까지 차단된다.
    real_ndsn_active_revolver_excerpt = (
        "We have a $1,200,000 Revolving Credit Facility that matures in January 2031. "
        "At July 31, 2026, we had zero outstanding under the Revolving Credit Facility."
    )
    assert _excerpt_states_facility_terminated(
        real_ndsn_active_revolver_excerpt, "Revolving Facility",
    ) is False


def test_excerpt_states_facility_terminated_disambiguates_substring_facility_names():
    """2026-12-07 — 위 백스톱 자체가 낸 새 오탐을 NDSN real 고정 입력
    회귀(tests/test_ndsn_candidate_order.py)에서 재현해 고쳤다: "Term Loan
    Facility"는 "364-Day Term Loan Facility"의 부분 문자열이라, 후자의
    상환 서술을 짧은 키워드로 검사하면 전혀 무관한(여전히 살아있는)
    전자까지 같이 걸린다. other_labels로 "더 구체적인(포함하는) 다른
    후보 이름"이 같은 근처에 있을 때만 건너뛰도록 방향성을 추가했다."""
    real_ndsn_excerpt = (
        "In anticipation of the acquisition, the Company entered into a €760,000 senior "
        "unsecured term loan facility with a group of banks in August 2023 (the "
        "\"364-Day Term Loan Facility\"). The 364-Day Term Loan Facility was subsequently "
        "paid off in September 2023 with the net proceeds of a senior notes offering."
    )
    # "Term Loan Facility"(짧은, 다른 후보 "364-Day Term Loan Facility"의
    # 부분 문자열) 자신은 여전히 살아있는 시설이므로 False여야 한다 —
    # other_labels에 더 구체적인 이름을 알려주면 오탐을 피한다.
    assert _excerpt_states_facility_terminated(
        real_ndsn_excerpt, "Term Loan Facility", other_labels=("364-Day Term Loan Facility", "Revolving Facility"),
    ) is False
    # 반대로 "364-Day Term Loan Facility" 자신에 대한 검사는 다른 후보
    # 이름("Term Loan Facility")이 그 안에 부분 문자열로 끼어 있어도
    # 여전히 True여야 한다(방향성 — 자신이 더 구체적인 쪽).
    assert _excerpt_states_facility_terminated(
        real_ndsn_excerpt, "364-Day Term Loan Facility", other_labels=("Term Loan Facility", "Revolving Facility"),
    ) is True


def test_falsify_scale_guard_blocks_values_that_are_orders_of_magnitude_too_small():
    """2026-12-14 실측 회귀 — 기존 가드는 **10배 큰 값만** 막았다. 위험한
    쪽은 오히려 작은 값이다: 1000배 작게 읽힌 값은 "가용액이 극적으로
    줄었다"는 그럴듯한 감소로 보여 그대로 반영되고 판정을 뒤집는다.

    실제로 Conagra Brands(CAG)에서 발생했다 — 원래 확정값 2,000.0(백만
    달러)인 리볼빙 가용액이 후속 공시에서 2.0으로 읽혀("$2.0 billion"
    표기로 추정) 충족확정이 미확정으로 뒤집혔다. 대조군 재실행을 넣지
    않았으면 못 잡았을 회귀다."""
    from app.orchestration.graph import _falsify_scale_mismatch

    # 실제 회귀 케이스 — 1000배 작음 -> 차단해야 한다
    assert _falsify_scale_mismatch(2.0, 2000.0)
    assert _falsify_scale_mismatch(150.0, 2000.0)  # 13배

    # 정상적인 감소는 그대로 통과해야 한다(RRX 실제 사례: 2,000 -> 1,231)
    assert not _falsify_scale_mismatch(1231.2, 2000.0)
    assert not _falsify_scale_mismatch(300.0, 2000.0)  # 6.7배 급감도 허용

    # 큰 쪽 차단은 기존 동작 그대로 유지
    assert _falsify_scale_mismatch(25000.0, 2000.0)

    # 0은 이 가드로 판단하지 않는다(별도 경로가 처리)
    assert not _falsify_scale_mismatch(0.0, 2000.0)

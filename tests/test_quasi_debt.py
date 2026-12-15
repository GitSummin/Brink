"""sweep_debt_like (Tool #8) — starting scope: supply-chain/supplier finance
programs (ASU 2022-04). Gated behind `include_quasi_debt` (a scope-approval
policy toggle, default False) so every pre-existing test/number is completely
unaffected unless a case explicitly opts in — matches the plan's own "호출조건:
준부채 정책 포함 시".

Real data: Regal Rexnord's FY2025 10-K genuinely discloses a Supplier Finance
Program with Bank of America, "classified within Accounts Payable", balance
$42.0M as of 2025-12-31 (roll-forward 41.0+173.0-172.0=42.0, matching the
real XBRL tag SupplierFinanceProgramObligation=42,000,000 exactly).
"""

from datetime import date

import pytest

from app.orchestration.graph import resume_case, sweep_debt_like, start_case
from app.retrieval.bm25_index import locate_sections as real_locate_sections

_BASE_PLAN = {
    "rank_1": "rrx_rank_unknowns_round1",
    "extract_revolving_facility_availability": "rrx_fy2025_credit_facility",
}

# 실제 Tupperware FY2022 10-K(0001008654-23-000079) 원문 발췌 2건, 실제
# 문서상 거리(약 177,500자)를 재현하기 위한 필러 — 쿼리("supplier finance
# program...")에 대해 무관한 "General Risk Factors" 문단이 실제로 ASU
# 2022-04 문단보다 BM25 순위가 근소하게 높다(두 번째 assert에서 재현
# 확인). sweep_debt_like가 top_k=1만 봤다면 평가에 쓰이는 실제 문단을
# 놓쳤을 상황.
_TUP_RISK_FACTOR_PARAGRAPH = (
    "General Risk Factors\nThe Company relies on third-party suppliers for raw materials and "
    "the loss of these suppliers, a supplier’s inability to supply a raw material or a "
    "disruption or interruption in the supply chain may adversely affect the Company’s "
    "business. The supply and cost of raw materials, particularly petroleum and natural "
    "gas-based resins, may have an impact on the availability or cost of the Company’s "
    "plastic products."
)
_TUP_ASU_PARAGRAPH = (
    "In September 2022, the FASB issued ASU No. 2022-04, “Liabilities – Supplier "
    "Finance Programs” (Subtopic 405—50) giving guidance to enhance the transparency "
    "of supplier finance programs to allow financial statement users to understand the effect "
    "on working capital, liquidity, and cash flows. Other requirements include the disclosure "
    "of the amount that remains unpaid as of the end of the reporting period. The Company does "
    "not expect the adoption to have a material impact on the Consolidated Financial Statements."
)
_TUP_FY2022_10K_EXCERPT = (
    "Item 1A. Risk Factors\n" + _TUP_RISK_FACTOR_PARAGRAPH
    + "\n...\n" + ("Unrelated filler text about packaging and segment results. " * 400)
    + "\nNote 1: Summary of Significant Accounting Policies\n" + _TUP_ASU_PARAGRAPH
    + "\n...\n" + ("Unrelated filler text about incentive compensation plans. " * 200)
)


@pytest.fixture(autouse=True)
def _stub_falsify_lookup(monkeypatch):
    """Not the focus of this file — keep falsify_conclusion's own subsequent-
    filing lookup fast/deterministic (same stub style as test_graph_engine.py)."""
    monkeypatch.setattr("app.orchestration.graph.find_latest_subsequent_filing", lambda *a, **kw: None)


@pytest.mark.network
def test_quasi_debt_included_changes_d_and_range_but_not_verdict_here():
    plan = {**_BASE_PLAN, "quasi_debt": "rrx_quasi_debt_supplier_finance"}
    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, include_quasi_debt=True, fixture_plan=plan)
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    assert s["quasi_debt_status"] == "included"
    assert s["quasi_debt_amount"] == 42.0
    assert s["d_value_pre_quasi_debt"] == 1124.1

    # Before/after comparison at the same pipeline point (sweep_debt_like,
    # pre-investigation) — both unknowns still fully unbounded either way.
    cmp = s["quasi_debt_comparison"]
    assert round(cmp["g_max_before"], 1) == 602.4          # 1124.1 - 521.7
    assert round(cmp["g_max_after"], 1) == 644.4           # (1124.1+42.0) - 521.7
    assert cmp["g_min_before"] == float("-inf") == cmp["g_min_after"]
    assert cmp["verdict_before"] == cmp["verdict_after"] == "undetermined"

    # The +42.0 correctly flows through to the FINAL verdict after investigation —
    # it narrows the range but, with a $1,500M revolver, doesn't flip it here.
    assert s["final_verdict"] == "sufficiency_confirmed"
    assert round(s["final_g_max"], 1) == -855.6            # (1124.1+42.0) - (521.7+1500.0)

    stages = [t["stage"] for t in s["trace"]]
    assert "sweep_debt_like" in stages
    sweep_step = next(t for t in s["trace"] if t["stage"] == "sweep_debt_like")
    assert "42.0" in sweep_step["description"]
    assert "602.4" in sweep_step["description"] and "644.4" in sweep_step["description"]


@pytest.mark.network
def test_quasi_debt_excluded_when_it_overlaps_reported_debt():
    plan = {**_BASE_PLAN, "quasi_debt": "synthetic_quasi_debt_overlap"}
    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, include_quasi_debt=True, fixture_plan=plan)
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    assert s["quasi_debt_status"] == "excluded_overlap"
    assert s["quasi_debt_amount"] == 0.0
    assert "quasi_debt_comparison" not in s or s.get("quasi_debt_comparison") is None
    # D must be untouched — same final numbers as the baseline (no quasi-debt) case.
    assert s["final_verdict"] == "sufficiency_confirmed"
    assert round(s["final_g_max"], 1) == -897.6


@pytest.mark.network
def test_quasi_debt_excluded_when_not_due_within_12_months():
    plan = {**_BASE_PLAN, "quasi_debt": "synthetic_quasi_debt_long_term"}
    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, include_quasi_debt=True, fixture_plan=plan)
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    assert s["quasi_debt_status"] == "excluded_not_due_12mo"
    assert s["quasi_debt_amount"] == 0.0
    assert s["final_verdict"] == "sufficiency_confirmed"
    assert round(s["final_g_max"], 1) == -897.6


@pytest.mark.network
def test_quasi_debt_not_found_leaves_d_unchanged(monkeypatch):
    def _locate_sections_fail_for_quasi_debt(document_text, query, top_k=1):
        if "supplier" in query.lower():
            return []
        return real_locate_sections(document_text, query, top_k=top_k)

    monkeypatch.setattr("app.orchestration.graph.locate_sections", _locate_sections_fail_for_quasi_debt)

    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, include_quasi_debt=True, fixture_plan=_BASE_PLAN)
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    assert s["quasi_debt_status"] == "not_found"
    assert s["quasi_debt_amount"] == 0.0
    assert s["d_value_pre_quasi_debt"] == 1124.1
    assert s["final_verdict"] == "sufficiency_confirmed"
    assert round(s["final_g_max"], 1) == -897.6


@pytest.mark.network
def test_quasi_debt_policy_off_by_default_matches_baseline():
    """No include_quasi_debt at all — sweep_debt_like must not even appear in
    the trace, and numbers must match the pre-quasi-debt baseline exactly."""
    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=_BASE_PLAN)
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    stages = [t["stage"] for t in s["trace"]]
    assert "sweep_debt_like" not in stages
    assert s.get("quasi_debt_status") is None
    assert round(s["final_g_max"], 1) == -897.6


def test_sweep_debt_like_is_issuer_agnostic_and_finds_lower_ranked_real_disclosure(monkeypatch):
    """sweep_debt_like takes only generic CaseState fields (filing_accession,
    cik, d_value, ...) — no RRX-specific code — so it should be directly
    reusable for Tupperware too. Real-text discovery (2026-12-05): with the
    query this module uses, Tupperware's real FY2022 10-K ranks an unrelated
    "General Risk Factors" paragraph ABOVE the actual ASU 2022-04 supplier-
    finance disclosure — a per-issuer BM25 ranking instability that top_k=1
    alone would miss (RRX's own real paragraph happened to rank #1, which is
    why this wasn't caught earlier). Reproducing the exact real-document BM25
    ranking in a short synthetic excerpt is unreliable, so this test instead
    pins `locate_sections` directly to return the irrelevant paragraph at
    rank #1 and the real ASU paragraph at rank #2 (matching the real
    document's observed order) and proves sweep_debt_like's top_k=3 +
    concatenate still captures the real disclosure and reaches the correct
    "no amount disclosed, D unchanged" verdict — the real-world Tupperware
    outcome (no supplier finance program exists, unlike RRX's)."""
    monkeypatch.setattr(
        "app.orchestration.graph.EdgarClient.get_filing_text", lambda self, filing: _TUP_FY2022_10K_EXCERPT
    )
    monkeypatch.setattr("app.orchestration.graph.EdgarClient.document_url", lambda self, filing: "https://example.test/tup-10k")

    risk_factor_start = _TUP_FY2022_10K_EXCERPT.index(_TUP_RISK_FACTOR_PARAGRAPH)
    asu_start = _TUP_FY2022_10K_EXCERPT.index(_TUP_ASU_PARAGRAPH)

    def _fake_locate_sections(document_text, query, top_k=1):
        spans = real_locate_sections(document_text, query, top_k=1)
        fake_span_cls = type(spans[0])
        candidates = [
            fake_span_cls(text="", char_offset_start=risk_factor_start, char_offset_end=risk_factor_start, score=2.0),
            fake_span_cls(text="", char_offset_start=asu_start, char_offset_end=asu_start, score=1.0),
        ]
        return candidates[:top_k]

    monkeypatch.setattr("app.orchestration.graph.locate_sections", _fake_locate_sections)

    state = {
        "cik": "0001008654", "filing_accession": "0001008654-23-000079", "filing_form": "10-K",
        "filing_filed_at": date(2023, 10, 13), "filing_primary_document": "tup-20221231.htm",
        "as_of": date(2023, 10, 16), "cash_period_end": date(2022, 12, 31),
        "d_value": 709.8, "cash_value": 110.1,
        "tool_calls_used": 0, "llm_calls_used": 0, "cost_usd_used": 0.0,
        "provenance": [], "trace": [],
        "fixture_plan": {"quasi_debt": "tup_fy2022_asu_2022_04_no_amount"},
    }

    result = sweep_debt_like(state)

    assert result["quasi_debt_status"] == "excluded_unknown_value"
    assert result["quasi_debt_amount"] == 0.0
    assert "d_value" not in result  # D 변경 없음
    span_ids = [p["span_id"] for p in result["provenance"]]
    assert len(span_ids) == 2  # 두 후보 윈도우 모두 evidence로 남음(risk-factor + 실제 ASU 문단)
    trace_step = next(t for t in result["trace"] if t["stage"] == "sweep_debt_like")
    assert sorted(trace_step["evidence_span_ids"]) == sorted(span_ids)
    assert "Supplier Finance Program (ASU 2022-04)" in trace_step["description"]


@pytest.mark.real_call
def test_sweep_debt_like_real_rrx_fy2024_10k_finds_prior_year_balance():
    """real EDGAR + real Claude call (2026-12-06) — RRX's FY2024 10-K (filed
    2025-02-21, accession 0000082811-25-000046) has its OWN real Supplier
    Finance Program balance ($41.0M as of 2024-12-31), one year before the
    $42.0M figure already covered by rrx_quasi_debt_included (FY2025). The
    roll-forward is internally consistent across the two independently-built
    cases: FY2024's ending balance ($41.0M) equals FY2025's own opening
    balance. Fills the "RRX T1(FY2024) × sweep_debt_like" grid cell — cash
    (393.5) already covers D (5.0) by itself, so including the $41.0M
    doesn't change the verdict, only narrows the range."""
    from app.ingestion.edgar_client import EdgarClient

    edgar = EdgarClient()
    cik = "0000082811"
    as_of = date(2025, 3, 1)
    filing = next(f for f in edgar.get_filings(cik, as_of, "10-K") if f.accession == "0000082811-25-000046")

    state = {
        "cik": cik, "filing_accession": filing.accession, "filing_form": filing.form,
        "filing_filed_at": filing.filed_at, "filing_primary_document": filing.primary_document,
        "as_of": as_of, "cash_period_end": date(2024, 12, 31), "tau": 0.0,
        "d_value": 5.0, "cash_value": 393.5,
        "tool_calls_used": 0, "llm_calls_used": 0, "cost_usd_used": 0.0,
        "provenance": [], "trace": [], "fixture_plan": None,
    }
    result = sweep_debt_like(state)

    assert result["quasi_debt_status"] == "included"
    assert result["quasi_debt_amount"] == 41.0
    assert result["d_value"] == 46.0  # 5.0 + 41.0
    cmp = result["quasi_debt_comparison"]
    assert round(cmp["g_max_before"], 1) == -388.5 and round(cmp["g_max_after"], 1) == -347.5
    assert cmp["verdict_before"] == cmp["verdict_after"] == "sufficiency_confirmed"


# ── 단위 정규화(D-170, 2026-12-15) ──────────────────────────────────
# FLS를 실제로 돌려보다 드러난 결함: sweep_debt_like가 모델이 돌려준
# outstanding_balance를 **원값 그대로** D에 더하고 있었다. 다른 두 추출
# 경로는 처음부터 _detect_reporting_unit_divisor를 거친다.
#
# 실측(2026-12-15): Flowserve FY2025 10-K의 공급망금융 잔액은 천 단위
# 표의 "8,097"(= 실제 XBRL 8,097,000 = $8.1백만)인데 8,097.0 백만 달러
# (=$8.1조)로 들어가, 충족확정이던 판정이 미결로 **거짓 전환**됐다.
#
# 위의 기존 8개 테스트는 전부 단위 선언이 없는 발췌문을 쓴다 — 그래서
# 정규화 경로를 한 번도 밟지 않았고 결함이 살아남았다(P5). 아래 두
# 테스트는 천/백만 선언을 각각 넣어 **변환하는 경우와 변환하면 안 되는
# 경우**를 같이 고정한다.
_SUPPLIER_FINANCE_NOTE = (
    "Note 14. Supplier Finance Programs\n"
    "The Company has agreements with third-party financial institutions under which "
    "participating suppliers may voluntarily elect to sell their receivables due from "
    "the Company. The Company's obligation to its suppliers, including amounts due and "
    "scheduled payment terms, is not affected by a supplier's participation. These "
    "obligations are classified within accounts payable on the consolidated balance "
    "sheets and are due within one year.\n"
)


def _unit_test_filing_text(unit_caption: str, amount_literal: str) -> str:
    """단위 캡션과 금액만 바꿔 같은 문서 골격을 쓴다 — 두 테스트가 BM25
    순위·윈도우 폭 같은 다른 변수에서 완전히 동일해야 '단위 선언 하나가
    결과를 가른다'를 증명할 수 있다."""
    return (
        "Item 8. Financial Statements\n"
        + ("Unrelated filler about segment results and backlog. " * 120)
        + "\n" + _SUPPLIER_FINANCE_NOTE
        + f"{unit_caption}\n"
        + "Confirmed obligations outstanding at the end of the period "
        + f"{amount_literal}\n"
        + ("Unrelated filler about pension obligations and leases. " * 120)
    )


def _unit_test_state(fixture_key: str) -> dict:
    """실제 FLS 실행에서 그대로 가져온 D·현금 — 이 값이어야 '잘못 더하면
    판정이 뒤집힌다'가 재현된다. 미확인 시설이 없으므로 G는 D-현금으로
    정확히 떨어진다: 49.631-760.183 = -710.552(충족확정)."""
    return {
        "cik": "0000030625", "filing_accession": "0000030625-26-000003", "filing_form": "10-K",
        "filing_filed_at": date(2026, 2, 18), "filing_primary_document": "fls-20251231.htm",
        "as_of": date(2026, 12, 15), "cash_period_end": date(2025, 12, 31),
        "d_value": 49.631, "cash_value": 760.183, "tau": 0.0,
        "tool_calls_used": 0, "llm_calls_used": 0, "cost_usd_used": 0.0,
        "provenance": [], "trace": [],
        "fixture_plan": {"quasi_debt": fixture_key},
    }


def _patch_filing_text(monkeypatch, text: str) -> None:
    monkeypatch.setattr("app.orchestration.graph.EdgarClient.get_filing_text", lambda self, filing: text)
    monkeypatch.setattr(
        "app.orchestration.graph.EdgarClient.document_url", lambda self, filing: "https://example.test/10k"
    )


def test_quasi_debt_normalizes_thousands_unit_and_does_not_flip_verdict(monkeypatch):
    """천 단위 표의 8,097 → 8.097로 정규화해야 한다. 정규화를 빼면 D가
    8,146.6이 되어 충족확정이 미결로 거짓 전환된다(실제 FLS에서 발생)."""
    _patch_filing_text(monkeypatch, _unit_test_filing_text("(Amounts in thousands)", "$ 8,097"))

    result = sweep_debt_like(_unit_test_state("synthetic_quasi_debt_thousands_unit"))

    assert result["quasi_debt_status"] == "included"
    assert result["quasi_debt_amount"] == pytest.approx(8.097)
    assert result["d_value"] == pytest.approx(57.728)  # 49.631 + 8.097
    comparison = result["quasi_debt_comparison"]
    assert comparison["verdict_before"] == "sufficiency_confirmed"
    assert comparison["verdict_after"] == "sufficiency_confirmed"  # 뒤집히지 않는다
    assert comparison["g_max_after"] == pytest.approx(-702.455)
    # 화면·로그에 원값과 나눈 배수를 함께 남겨, 심사위원이 "왜 8,097이
    # 8.097이 됐는지"를 되짚을 수 있어야 한다.
    trace_step = next(t for t in result["trace"] if t["stage"] == "sweep_debt_like")
    assert "1,000로 나눠 정규화" in trace_step["description"]
    assert "원값 8,097.0" in trace_step["description"]


def test_quasi_debt_leaves_millions_unit_untouched(monkeypatch):
    """대조군 — 백만 단위로 보고하는 발행사(화이자 모양)의 574는 이미
    파이프라인 기준 단위라 나누면 안 된다. 위 수정이 '항상 1000으로
    나누기'로 과잉 적용되면 이 테스트가 574.0 → 0.574로 깨진다."""
    _patch_filing_text(monkeypatch, _unit_test_filing_text("(Amounts in millions)", "$ 574"))

    result = sweep_debt_like(_unit_test_state("synthetic_quasi_debt_millions_unit"))

    assert result["quasi_debt_status"] == "included"
    assert result["quasi_debt_amount"] == pytest.approx(574.0)
    assert result["d_value"] == pytest.approx(623.631)  # 49.631 + 574.0
    trace_step = next(t for t in result["trace"] if t["stage"] == "sweep_debt_like")
    assert "정규화" not in trace_step["description"]

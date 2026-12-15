"""Tupperware Brands(TUP) 전용 파이프라인(case_pipeline_tup.py) — fixture 검증.

REAL, 원문 대조로 확인된 수치(2026-12-05, eval/cases/
tupperware_fy2022_shortfall_confirmed.yaml 참고): FY2022 10-K(접수번호
0001008654-23-000079, 접수일 2023-10-13, 기준일 2022-12-31) —

- DebtCurrent(XBRL): $709,800,000
- CashAndCashEquivalentsAtCarryingValue(XBRL): $110,100,000
- 원문(두 곳 동일): "$120.1 million of unused lines of credit, including
  $106.3 million under the committed, secured Credit Agreement, and $13.8
  million available under various uncommitted lines around the world." +
  "The Company had no availability to borrow further under its Revolver
  until August 2, 2023" — 약정 $106.3M은 인출 불가, 비약정 $13.8M만 가용.

이 테스트는 실제 EdgarClient 대신 가짜(fake)를 주입해 LLM 호출 없이(정규식
경로만) 결정론적으로 검증한다 — 실제 호출로 이미 똑같은 결과를 확인했음
(이번 세션, run_tupperware_case 직접 실행)."""

from dataclasses import dataclass
from datetime import date

import pytest

from app.ingestion.edgar_client import Filing, XbrlFact
from app.orchestration.case_pipeline_tup import run_tupperware_case, run_tupperware_falsify

_FILING = Filing(
    accession="0001008654-23-000079", form="10-K", filed_at=date(2023, 10, 13),
    primary_document="tup-20221231.htm", cik="0001008654", report_date=date(2022, 12, 31),
)

# 실제 원문에서 필요한 두 문장만 발췌(전체 817KB 파일을 fixture로 쓰지 않기
# 위해 축약) — regex가 요구하는 정확한 띄어쓰기(non-breaking space 포함)를
# 그대로 보존.
_FILING_TEXT_EXCERPT = (
    "Further, the Company’s current capacity under the Revolver, of up to $21.0 million subject to "
    "liquidity and other cash covenants, is significantly less than historical capacity. "
    "As of December 31, 2022, the Company had $120.1 million of unused lines of credit, including "
    "$106.3 million under the committed, secured Credit Agreement, and $13.8 million available under "
    "various uncommitted lines around the world. As of September 30, 2023, the Company had $16.3 million "
    "of unused lines of credit, including $13.1 million of unused Revolver capacity and $3.2 million "
    "available under various uncommitted lines around the world.\n"
    "As a result of the Third Amendment, the Revolver capacity was reduced by $30.0 million. The Company "
    "had no availability to borrow further under its Revolver until August 2, 2023, when it entered into "
    "the Debt Restructuring Agreement, which provided availability of up to $21.0 million."
)


@dataclass
class _FakeEdgarClientTup:
    def get_filings(self, cik, as_of, form):
        return [_FILING]

    def get_xbrl_concept_for_filing(self, cik, tag, filing, taxonomy="us-gaap"):
        if tag == "DebtCurrent":
            return XbrlFact(tag=tag, value=709_800_000.0, unit="USD", period_end=date(2022, 12, 31),
                             accession=filing.accession, filed_at=filing.filed_at, form=filing.form)
        if tag == "CashAndCashEquivalentsAtCarryingValue":
            return XbrlFact(tag=tag, value=110_100_000.0, unit="USD", period_end=date(2022, 12, 31),
                             accession=filing.accession, filed_at=filing.filed_at, form=filing.form)
        return None

    def get_filing_text(self, filing):
        return _FILING_TEXT_EXCERPT

    def document_url(self, filing):
        return f"https://www.sec.gov/Archives/edgar/data/{filing.cik}/{filing.accession}/{filing.primary_document}"

    def get_xbrl_concept(self, cik, tag, as_of, taxonomy="us-gaap"):
        return []  # 부채 증감 검증용 — 실제 Tupperware처럼 두 태그 모두 없음(real EDGAR로 확인)


def test_tupperware_excludes_covenant_restricted_committed_credit_line():
    """D·현금은 XBRL 그대로, 신용한도는 원문에서 약정/비약정을 분리하고
    인출 제약이 명시된 약정분을 제외 — 전액($120.1M)을 그대로 쓰면 틀린다."""
    fake = _FakeEdgarClientTup()
    result = run_tupperware_case(date(2023, 10, 16), tau=0.0, edgar_client=fake)

    assert result.d_value == 709.8
    assert result.cash_value == 110.1
    assert result.period_end == "2022-12-31"

    # 비약정분(13.8)만 반영 — 약정분(106.3)은 "인출 불가" 서술로 제외.
    assert result.credit_line_available_evidenced == 13.8
    assert result.g_min == result.g_max == 585.9  # 709.8 - 110.1 - 13.8
    assert result.verdict == "shortfall_confirmed"
    assert result.terminal_reason == "verdict_stable"

    assert result.cost_usd == 0.0  # 정규식 경로 — LLM 호출 없음
    assert len(result.provenance) == 3  # D, 현금, 신용한도 원문

    investigate_step = next(t for t in result.trace if t.stage == "investigate")
    assert "106.3" in investigate_step.description and "13.8" in investigate_step.description
    assert "인출 불가" in investigate_step.description or "제외" in investigate_step.description
    # $21.0M(다른 시점의 숫자)이 잘못 섞여 들어가지 않았는지 확인.
    assert "21.0" not in investigate_step.description

    # 부채 증감 검증(시장별 지원 확대, 2026-12-09) — RRX와 같은 issuer-agnostic
    # 함수(verify_debt_rollforward)를 연결했다. 이 fake는 XBRL 태그가 없고
    # (get_xbrl_concept=[]) 원문 발췌에도 롤포워드 관련 서술이 없어 — 두
    # 윈도우 모두 못 찾아 LLM 호출 없이 "검증 불가"로 끝난다(결정론적).
    # 핵심은: 이 보조 체크가 기존 판정(d_value/cash_value/g_min/g_max/verdict/
    # cost_usd)을 전혀 바꾸지 않는다는 것.
    assert result.d_value == 709.8 and result.g_min == result.g_max == 585.9
    assert result.cost_usd == 0.0
    rf = result.roll_forward_verification
    assert rf is not None
    assert rf["classification"] == "verification_impossible"
    assert rf["llm_calls"] == 0 and rf["cost_usd"] == 0.0


def test_tupperware_falls_back_when_fixed_sentence_not_found_and_no_other_evidence():
    """period_end에 고정된 문장이 없고 BM25로도 관련 근거를 못 찾으면
    (locate_sections가 빈 결과) '근거 없으면 unknown' 원칙대로 미확인으로
    끝나야 한다 — LLM 호출 없이."""

    @dataclass
    class _FakeEdgarClientNoFixedSentence(_FakeEdgarClientTup):
        def get_filing_text(self, filing):
            return "Unrelated boilerplate text about the company's history and operations.\n" * 3

    fake = _FakeEdgarClientNoFixedSentence()
    result = run_tupperware_case(date(2023, 10, 16), tau=0.0, edgar_client=fake)

    assert result.credit_line_available_evidenced is None
    assert result.terminal_reason == "evidence_exhausted"
    assert result.cost_usd == 0.0


# 실제 Q3 2023 10-Q(접수 2024-03-29, 기준일 2023-09-30) 원문 발췌 — eval/cases/
# tupperware_falsify_worsening_confirmed.yaml 참고. 세 분기치가 같은 날
# 지연 접수됐다는 사실 자체도 real evidence.
_Q3_2023_FILING = Filing(
    accession="0001008654-24-000035", form="10-Q", filed_at=date(2024, 3, 29),
    primary_document="tup-20230930.htm", cik="0001008654", report_date=date(2023, 9, 30),
)
_Q3_2023_TEXT_EXCERPT = (
    "Current debt and finance lease obligations $773.4 $709.8\n"
    "At September 30, 2023, the Company had $14.6 million of unused lines of credit, including $13.6 "
    "million of unused Revolver capacity and $1.0 million available under various uncommitted lines "
    "around the world.\n"
    "Between May and August 2023, the Company had no availability to borrow further under its Revolver "
    "Facility until it entered into the DRA, which enabled immediate access to a revolving borrowing "
    "capacity of up to approximately $21.0 million."
)


@dataclass
class _FakeEdgarClientTupWithFalsify(_FakeEdgarClientTup):
    def get_filings(self, cik, as_of, form):
        if form == "10-Q":
            return [_Q3_2023_FILING] if _Q3_2023_FILING.filed_at <= as_of else []
        return [_FILING]

    def get_xbrl_concept_for_filing(self, cik, tag, filing, taxonomy="us-gaap"):
        if filing.accession == _Q3_2023_FILING.accession:
            if tag == "DebtCurrent":
                return XbrlFact(tag=tag, value=773_400_000.0, unit="USD", period_end=date(2023, 9, 30),
                                 accession=filing.accession, filed_at=filing.filed_at, form=filing.form)
            if tag == "CashAndCashEquivalentsAtCarryingValue":
                return XbrlFact(tag=tag, value=122_700_000.0, unit="USD", period_end=date(2023, 9, 30),
                                 accession=filing.accession, filed_at=filing.filed_at, form=filing.form)
            return None
        return super().get_xbrl_concept_for_filing(cik, tag, filing, taxonomy)

    def get_filing_text(self, filing):
        if filing.accession == _Q3_2023_FILING.accession:
            return _Q3_2023_TEXT_EXCERPT
        return super().get_filing_text(filing)


def test_tupperware_falsify_reuses_common_subsequent_filing_lookup_and_confirms_worsening():
    """falsify_conclusion을 RRX와 완전히 같은 공통 함수
    (find_latest_subsequent_filing)로 Tupperware에 연결 — 반전이 아니라
    악화를 재확인하는 real 패턴(D 709.8→773.4, G 585.9→636.1, 판정은
    shortfall_confirmed 유지).

    credit_line_available_evidenced=14.6(전액, 약정 13.6+비약정 1.0)인
    이유(2026-12-06 수정): 이 10-Q의 "no availability..." 서술은 "Between
    May and August 2023"로 유효기간이 명시돼 있고, 이 사례의 기준일
    (2023-09-30)은 그 기간 밖이다 — _is_draw_restricted_at이 날짜까지
    비교해 "이 시점엔 제약이 적용되지 않는다"를 확인하므로 약정분도
    포함된다(기존엔 문서 어디에 그 문구가 있기만 하면 날짜 무관하게
    제외해 1.0만 반영했었다 — 이 케이스의 과거 notes에 "이후 턴에서
    정교화할 여지"로 이미 기록돼 있던 지점)."""
    fake = _FakeEdgarClientTupWithFalsify()
    base = run_tupperware_case(date(2023, 10, 16), tau=0.0, edgar_client=fake)
    assert base.g_min == base.g_max == 585.9

    fz = run_tupperware_falsify(base, date(2026, 12, 5), edgar_client=fake)

    assert fz.falsification_status == "passed"
    assert fz.subsequent_filing_accession == "0001008654-24-000035"
    assert fz.subsequent_period_end == "2023-09-30"
    assert fz.d_value == 773.4 and fz.cash_value == 122.7
    assert fz.credit_line_available_evidenced == 14.6  # 전액(제약 유효기간이 2023-09-30보다 앞서 끝남 — 위 docstring)
    assert round(fz.g_min, 1) == round(fz.g_max, 1) == 636.1  # 773.4 - 122.7 - 14.6
    assert fz.verdict == "shortfall_confirmed"  # 반전 아님 — 악화 재확인
    assert fz.cost_usd == 0.0


def test_tupperware_falsify_finds_nothing_when_as_of_predates_subsequent_filing():
    """원 사례의 as_of처럼 이른 시점에서는 아직 후속 10-Q가 접수 전이라
    반증 대상이 없어야 한다 — '판정 유지, 미검증 아님'(passed, 대상 없음)."""
    fake = _FakeEdgarClientTupWithFalsify()
    base = run_tupperware_case(date(2023, 10, 16), tau=0.0, edgar_client=fake)

    fz = run_tupperware_falsify(base, date(2023, 10, 16), edgar_client=fake)

    assert fz.falsification_status == "passed"
    assert fz.subsequent_filing_accession is None
    assert fz.verdict is None


@pytest.mark.real_call
def test_run_tupperware_case_raises_clear_error_when_as_of_predates_the_filing_real_edgar():
    """2026-12-07 상세 점검 중 real로 발견: 이 커레이티드 사례는 공개 API
    (POST /api/cases/tup/run)에서 as_of를 자유 입력으로 받는데, as_of가 이
    10-K 자신의 접수일(2023-10-13)보다 이르면 get_filings의 point-in-time
    필터가 이 accession을 제외해 내부의 `next(...)`가 기본값 없이 바로
    StopIteration으로 죽었다 — 판정 로직이 아니라 이 함수의 가장 첫 줄
    (파일링 조회)에서 실패하므로 가짜 EdgarClient가 아니라 real EDGAR로
    고정한다(무료 — LLM 호출까지 가지도 못하고 실패하는 경로이므로).
    고친 뒤에는 이 함수 안의 다른 모든 실패와 같은 모양(명확한
    ValueError, API 계층의 422 처리와 호환)으로 실패해야 한다."""
    import pytest

    with pytest.raises(ValueError, match="2023-10-13"):
        run_tupperware_case(date(2020, 1, 1), tau=0.0)


# ---- run_tupperware_8k_replay ----

from app.orchestration.case_pipeline_tup import (  # noqa: E402
    _BEFORE_10Q_FILING,
    _RESTRUCTURING_8K_FILING,
    run_tupperware_8k_replay,
)

# 실제 원문 발췌 — 접수 전(2022 Q3 10-Q)의 "미사용 한도" 고정 문장.
_BEFORE_10Q_TEXT_EXCERPT = (
    "The Company routinely increases its Revolver Facility borrowings under the Credit Agreement "
    "during each quarter to fund operating, investing and financing activities.\n"
    "At September\xa024, 2022, the Company had $135.3 million of unused lines of credit, including "
    "$131.3 million under the committed, secured Credit Agreement, and $4.0 million available under "
    "various uncommitted lines around the world."
)

# 실제 원문 발췌 — 접수 후(8-K)의 Introduction("즉시 가용액")과 Item 1.01
# ("신규 약정 한도") 두 문장, 실제로 2,600자 이상 떨어져 있는 걸 재현하기
# 위해 충분한 거리를 둔다(한 BM25 창으로 둘 다 못 잡는다는 걸 확인한 버그).
_8K_TEXT_EXCERPT = (
    "Introduction\nTupperware Brands Corporation (the “Company”) is filing this Current Report "
    "on Form 8-K to report its entry into the Debt Restructuring Agreement (as defined below), which is "
    "a comprehensive restructuring of the Company’s credit facility indebtedness that provides for, "
    "among other things, the reduction / reallocation of approximately $150 million of cash interest and "
    "fees, the extension of the stated maturity of approximately $348 million of principal and reallocated "
    "interest and fees to fiscal year 2027 with PIK interest, the reduction of amortization payments "
    "required to be paid through fiscal year 2025 by approximately $55 million, and immediate access to "
    "revolving borrowing capacity of approximately $21 million.\n"
    + ("(지면 간격을 벌리기 위한 무관한 문단)\n" * 80)
    + "Item 1.01 Entry into a Material Definitive Agreement.\n"
    "On August 2, 2023, the Company ... entered into a Debt Restructuring Agreement, which among other "
    "things, waives certain events of default ... such that, after giving effect to such reallocation and "
    "restructuring, the credit facilities evidenced by the Amended Credit Agreement consist of the "
    "following: (i) Global Tranche Revolving Commitments in an aggregate amount equal to $38,375,527.10, "
    "which revolving credit facility includes a sub-facility for letter of credit issuances in the amount "
    "of $22,327,163.13; (ii) USD Term A Loans in an aggregate principal amount equal to $425,000,000."
)


@dataclass
class _FakeEdgarClientTup8K:
    def get_filing_text(self, filing):
        if filing.accession == _BEFORE_10Q_FILING.accession:
            return _BEFORE_10Q_TEXT_EXCERPT
        if filing.accession == _RESTRUCTURING_8K_FILING.accession:
            return _8K_TEXT_EXCERPT
        raise ValueError(f"unexpected filing: {filing.accession}")

    def document_url(self, filing):
        return f"https://www.sec.gov/Archives/edgar/data/{filing.cik}/{filing.accession}/{filing.primary_document}"


def test_tupperware_8k_replay_compares_facility_terms_without_computing_g():
    """실제 Debt Restructuring Agreement(2023-08-02) 8-K 재생 — 접수 전
    (2022 Q3 10-Q, 이 8-K 이전 마지막 정기공시)과 접수 후(이 8-K 자체)의
    신용시설 조건만 비교한다. D·현금은 이 시점에 재구성할 수 없어(2023
    Q1/Q2 10-Q가 지연 접수) G를 계산하지 않고 missing_inputs에 명시해야
    한다(사용자 요청)."""
    fake = _FakeEdgarClientTup8K()
    r = run_tupperware_8k_replay(fixture_key="tup_8k_restructuring_committed", edgar_client=fake)

    assert r.before_committed == 131.3
    assert r.before_available == 135.3  # 약정+비약정, 인출 제약 서술 없음
    assert r.before_accession == "0001008654-22-000059"
    assert r.before_period_end == "2022-09-24"

    # 신규 약정 한도(LLM, 원 달러 → 백만달러 변환)와 즉시 가용액(정규식,
    # Introduction의 별도 문장 — LLM 윈도우가 못 찾는 걸 재현·수정한 부분).
    assert round(r.after_committed, 1) == 38.4
    assert r.after_available == 21.0
    assert r.after_accession == "0001008654-23-000062"

    assert len(r.missing_inputs) == 1
    assert "D(12개월" in r.missing_inputs[0] and "지연 접수" in r.missing_inputs[0]
    assert len(r.other_terms_changed) == 3

    g_trace = next(t for t in r.trace if "G 미계산" in t.description)
    assert g_trace is not None


# ---- _is_draw_restricted_at (날짜까지 비교하는 유효기간 파싱) ----

from app.orchestration.case_pipeline_tup import _is_draw_restricted_at  # noqa: E402

_SCOPED_RESTRICTION_TEXT = (
    "At April 1, 2023, the Company had $37.6 million of unused lines of credit, including $30.9 "
    "million under the committed, secured Amended Credit Agreement, and $6.7 million available "
    "under various uncommitted lines around the world. Between May and August 2023, the Company had "
    "no availability to borrow further under its Revolver Facility until it entered into the DRA."
)

_UNSCOPED_RESTRICTION_TEXT = (
    "The Company had no availability to borrow further under its Revolver until August 2, 2023, "
    "when it entered into the Debt Restructuring Agreement."
)


def test_is_draw_restricted_at_respects_explicit_date_range():
    """실제 2023 Q1/Q3 10-Q 원문으로 발견한 버그 수정: "Between May and
    August 2023" 같은 유효기간이 명시돼 있으면, anchor_date가 그 기간 밖일
    때는 제약이 적용되지 않는다고 판단해야 한다(기존엔 문서 어디에 그
    문구가 있기만 하면 날짜 무관하게 항상 '제약 중'으로 처리해, 유효기간이
    끝난 뒤의 시점까지도 과대하게 제외했다)."""
    assert _is_draw_restricted_at(_SCOPED_RESTRICTION_TEXT, date(2023, 4, 1)) is False  # 유효기간 이전
    assert _is_draw_restricted_at(_SCOPED_RESTRICTION_TEXT, date(2023, 6, 15)) is True  # 유효기간 내(5~8월)
    assert _is_draw_restricted_at(_SCOPED_RESTRICTION_TEXT, date(2023, 9, 30)) is False  # 유효기간 이후
    # 유효기간 명시가 없으면(FY2022 10-K 스타일) 기존처럼 날짜 무관하게 "제약 중"으로 보수적 처리.
    assert _is_draw_restricted_at(_UNSCOPED_RESTRICTION_TEXT, date(2022, 12, 31)) is True
    # 제약 서술 자체가 전혀 없으면 — 근거 없음(None, 호출부에서 보수적으로 제외하되 사유만 다르게 기록).
    assert _is_draw_restricted_at("아무 관련 없는 문장입니다.", date(2023, 4, 1)) is None


@pytest.mark.real_call
def test_tupperware_q1_2023_10q_includes_committed_amount_outside_restriction_window_real_edgar():
    """real EDGAR call (2026-12-06) — Tupperware의 "72건 그리드" 두 번째
    real 시점(T2) 후보. 2023 Q1 10-Q(기준일 2023-04-01, 접수
    2024-03-29 — Q1/Q2/Q3가 지연 접수로 한꺼번에 올라옴)는 "Between May
    and August 2023"로 인출 제약의 유효기간이 명시돼 있고, 이 필링의
    기준일(2023-04-01)은 그 기간보다 앞선다 — 따라서 약정 $30.9M도
    비약정 $6.7M과 함께 가용자원으로 포함돼야 한다(FY2022 10-K의 기준일
    처리와는 다른, 날짜로 근거가 갈리는 사례)."""
    # 2026-12-10: 이 모듈 전용 _D_TAG/_CASH_TAG 상수는 고도화 1단계로
    # concept_tag_candidates 테이블로 옮겨졌다(_resolve_d_and_cash 참고) —
    # 이 real-call 테스트는 Tupperware의 실제 태그 이름을 그대로 리터럴로
    # 쓴다(이미 CIK·접수번호도 이 테스트 안에 하드코딩돼 있는 것과 같은 성격).
    from app.orchestration.case_pipeline_tup import _CIK, _investigate_credit_line
    from app.ingestion.edgar_client import EdgarClient, Filing
    from app.llm.client import get_llm_client
    from app.solver.milp import classify_verdict, solve_bounds

    edgar = EdgarClient()
    filing = Filing(
        accession="0001008654-24-000033", form="10-Q", filed_at=date(2024, 3, 29),
        primary_document="tup-20230401.htm", cik=_CIK, report_date=date(2023, 4, 1),
    )
    d_fact = edgar.get_xbrl_concept_for_filing(_CIK, "DebtCurrent", filing)
    cash_fact = edgar.get_xbrl_concept_for_filing(_CIK, "CashAndCashEquivalentsAtCarryingValue", filing)
    d_value = d_fact.value / 1_000_000
    cash_value = cash_fact.value / 1_000_000
    assert round(d_value, 1) == 747.1
    assert round(cash_value, 1) == 116.7

    trace: list[tuple[str, str]] = []
    available, terminal_reason, llm_response = _investigate_credit_line(
        edgar, get_llm_client(), filing, date(2023, 4, 1),
        fixture_key=None, provenance=[], _trace=lambda stage, description, **kw: trace.append((stage, description)),
    )

    assert available == 37.6  # 약정 30.9 + 비약정 6.7 전액
    assert terminal_reason == "verdict_stable"
    assert llm_response is None  # 정규식 경로 — LLM 호출 없음
    assert "유효기간 밖" in trace[0][1]

    result = solve_bounds(d_value=d_value, r_known=cash_value + available, unknowns=[])
    verdict = classify_verdict(result.g_min, result.g_max, 0.0)
    assert round(result.g_max, 1) == 592.8  # 747.1 - 116.7 - 37.6
    assert verdict == "shortfall_confirmed"

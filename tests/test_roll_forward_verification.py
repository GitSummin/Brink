"""check_roll_forward 실제 연결(app/solver/roll_forward_verification.py) —
XBRL 경로의 match/mismatch/verification_impossible 3분류 + 범위 일치
검증을 합성 데이터로 검증한다. real EDGAR 교차검증은
test_verify_debt_rollforward_matches_real_duke_energy_fy2025_10k 참고
(2026-12-06, DUK/HCA/RRX 등 7개사 실제 조회로 세 분류 모두 재현 확인)."""

from dataclasses import dataclass
from datetime import date

import pytest

from app.ingestion.edgar_client import Filing, XbrlFact
from app.solver.roll_forward_verification import verify_debt_rollforward_from_xbrl

_ACC = "0000000001-26-000001"
_FILING = Filing(accession=_ACC, form="10-K", filed_at=date(2026, 2, 1), primary_document="x.htm", cik="0000000001")


@dataclass
class _FakeEdgar:
    facts_by_tag: dict

    def get_xbrl_concept(self, cik, tag, as_of, taxonomy="us-gaap"):
        return self.facts_by_tag.get(tag, [])


def _fact(tag, value, period_end, period_start=None, accession=_ACC):
    return XbrlFact(tag=tag, value=value, unit="USD", period_end=period_end, accession=accession,
                     filed_at=date(2026, 2, 1), form="10-K", period_start=period_start)


def _clean_four_point_facts(ending_noncurrent, ending_current, beginning_noncurrent, beginning_current, issuances, repayments):
    return {
        "LongTermDebtNoncurrent": [
            _fact("LongTermDebtNoncurrent", beginning_noncurrent, date(2025, 12, 31)),
            _fact("LongTermDebtNoncurrent", ending_noncurrent, date(2026, 12, 31)),
        ],
        "LongTermDebtCurrent": [
            _fact("LongTermDebtCurrent", beginning_current, date(2025, 12, 31)),
            _fact("LongTermDebtCurrent", ending_current, date(2026, 12, 31)),
        ],
        "ProceedsFromIssuanceOfLongTermDebt": [
            _fact("ProceedsFromIssuanceOfLongTermDebt", issuances, date(2026, 12, 31), period_start=date(2026, 1, 1)),
        ],
        "RepaymentsOfLongTermDebt": [
            _fact("RepaymentsOfLongTermDebt", repayments, date(2026, 12, 31), period_start=date(2026, 1, 1)),
        ],
    }


def test_match_when_identity_holds_within_materiality():
    # 1000 + 200 - 150 = 1050, 기말과 정확히 일치(ε=0)
    facts = _clean_four_point_facts(
        ending_noncurrent=1000.0, ending_current=50.0,
        beginning_noncurrent=900.0, beginning_current=100.0,
        issuances=200.0, repayments=150.0,
    )
    result = verify_debt_rollforward_from_xbrl(_FakeEdgar(facts), "0000000001", _FILING)
    assert result.classification == "match"
    assert result.epsilon == 0.0
    assert result.flag is None


def test_mismatch_when_residual_exceeds_materiality():
    # 기초 1000, 발행 100, 상환 50 -> 산출 기말 1050, 실제 기말 1200 (ε=150, 15%)
    facts = _clean_four_point_facts(
        ending_noncurrent=1150.0, ending_current=50.0,
        beginning_noncurrent=900.0, beginning_current=100.0,
        issuances=100.0, repayments=50.0,
    )
    result = verify_debt_rollforward_from_xbrl(_FakeEdgar(facts), "0000000001", _FILING)
    assert result.classification == "mismatch"
    assert result.epsilon == 150.0
    assert result.flag is not None
    assert result.flag.code == "roll_forward_residual"


def test_verification_impossible_when_duration_tag_missing():
    facts = _clean_four_point_facts(
        ending_noncurrent=1000.0, ending_current=50.0,
        beginning_noncurrent=900.0, beginning_current=100.0,
        issuances=200.0, repayments=150.0,
    )
    del facts["RepaymentsOfLongTermDebt"]
    result = verify_debt_rollforward_from_xbrl(_FakeEdgar(facts), "0000000001", _FILING)
    assert result.classification == "verification_impossible"
    assert any("RepaymentsOfLongTermDebt" in r for r in result.reasons)
    assert result.epsilon is None


def test_verification_impossible_when_balance_tag_missing_entirely():
    result = verify_debt_rollforward_from_xbrl(_FakeEdgar({}), "0000000001", _FILING)
    assert result.classification == "verification_impossible"
    assert any("태그 둘 다 없음" in r for r in result.reasons)


def test_verification_impossible_when_duration_fact_covers_wrong_period_length():
    # 발행 사실의 duration이 6개월(분기 수치가 아니라 반기 수치라고 치자)뿐 —
    # ~1년 기준(±10일)을 벗어나므로 인정하지 않는다.
    facts = _clean_four_point_facts(
        ending_noncurrent=1000.0, ending_current=50.0,
        beginning_noncurrent=900.0, beginning_current=100.0,
        issuances=200.0, repayments=150.0,
    )
    facts["ProceedsFromIssuanceOfLongTermDebt"] = [
        _fact("ProceedsFromIssuanceOfLongTermDebt", 200.0, date(2026, 12, 31), period_start=date(2026, 7, 1)),
    ]
    result = verify_debt_rollforward_from_xbrl(_FakeEdgar(facts), "0000000001", _FILING)
    assert result.classification == "verification_impossible"
    assert any("ProceedsFromIssuanceOfLongTermDebt" in r for r in result.reasons)


def test_verification_impossible_when_scope_differs_between_beginning_and_ending():
    # 기말은 유동+비유동 둘 다 보고하는데 기초는 비유동만 보고 — 유동·비유동
    # 재분류로 "총부채" 정의 자체가 두 시점에서 달라졌을 위험이 있으므로
    # 역산하지 않고 검증 불가로 분류해야 한다(사용자 지침 핵심 요구).
    facts = _clean_four_point_facts(
        ending_noncurrent=1000.0, ending_current=50.0,
        beginning_noncurrent=900.0, beginning_current=100.0,
        issuances=200.0, repayments=150.0,
    )
    facts["LongTermDebtCurrent"] = [facts["LongTermDebtCurrent"][1]]  # 기초(2025-12-31) 행만 제거
    result = verify_debt_rollforward_from_xbrl(_FakeEdgar(facts), "0000000001", _FILING)
    assert result.classification == "verification_impossible"
    assert any("채무 범위 불일치" in r for r in result.reasons)


def test_caveat_noted_but_classification_proceeds_when_same_partial_scope_both_years():
    # HCA 실사례 패턴 재현: LongTermDebtCurrent가 두 해 모두 없음(비유동만
    # 일관되게 비교) — 범위는 내부적으로 일관되므로 분류는 진행하되, 총부채
    # 중 일부만 포함할 수 있다는 참고 사유를 반드시 남겨야 한다.
    facts = _clean_four_point_facts(
        ending_noncurrent=950.0, ending_current=50.0,
        beginning_noncurrent=900.0, beginning_current=100.0,
        issuances=200.0, repayments=150.0,
    )
    del facts["LongTermDebtCurrent"]
    result = verify_debt_rollforward_from_xbrl(_FakeEdgar(facts), "0000000001", _FILING)
    assert result.classification == "match"  # 950 = 900 + 200 - 150(비유동만)
    assert any("참고" in r and "일부만 포함" in r for r in result.reasons)
    assert "비유동" in result.debt_scope  # HCA 패턴 — "총부채"로 뭉개지 않고 범위를 결과 자체에 표시


def test_verify_debt_rollforward_matches_real_duke_energy_fy2025_10k():
    """real EDGAR 교차검증(2026-12-06) — Duke Energy FY2025 10-K
    (accession 0001326160-26-000014): 기초 총부채 80,689.0M, 발행
    11,891.0M, 상환 5,652.0M, 산출 기말 86,928.0M, 실제 기말 87,212.0M —
    ε=284.0M(0.35%), 5% 기준 내로 'match'. 다른 세션에서 재현 가능하도록
    실제 값을 하드코딩(네트워크 호출 없이 고정)."""
    _duk_acc = "0001326160-26-000014"
    facts = {
        "LongTermDebtNoncurrent": [
            _fact("LongTermDebtNoncurrent", 76_340_000_000.0, date(2024, 12, 31), accession=_duk_acc),
            _fact("LongTermDebtNoncurrent", 80_108_000_000.0, date(2025, 12, 31), accession=_duk_acc),
        ],
        "LongTermDebtCurrent": [
            _fact("LongTermDebtCurrent", 4_349_000_000.0, date(2024, 12, 31), accession=_duk_acc),
            _fact("LongTermDebtCurrent", 7_104_000_000.0, date(2025, 12, 31), accession=_duk_acc),
        ],
        "ProceedsFromIssuanceOfLongTermDebt": [
            _fact("ProceedsFromIssuanceOfLongTermDebt", 11_891_000_000.0, date(2025, 12, 31), period_start=date(2025, 1, 1), accession=_duk_acc),
        ],
        "RepaymentsOfLongTermDebt": [
            _fact("RepaymentsOfLongTermDebt", 5_652_000_000.0, date(2025, 12, 31), period_start=date(2025, 1, 1), accession=_duk_acc),
        ],
    }
    filing = Filing(accession="0001326160-26-000014", form="10-K", filed_at=date(2026, 2, 26),
                     primary_document="duk-20251231.htm", cik="0001326160")
    result = verify_debt_rollforward_from_xbrl(_FakeEdgar(facts), "0001326160", filing)
    assert result.classification == "match"
    assert abs(result.epsilon - 284_000_000.0) < 1.0
    assert result.pct_of_beginning < 0.05


@pytest.mark.real_call
def test_verify_debt_rollforward_tupperware_xbrl_is_impossible_real_edgar():
    """real EDGAR 확인(2026-12-09, 시장별 지원 확대 — Tupperware 부채 증감
    검증 연결 전): FY2022 10-K(accession 0001008654-23-000079)는
    LongTermDebtNoncurrent/LongTermDebtCurrent 태그를 둘 다 보고하지 않는다
    (Tupperware는 이 두 태그 대신 자체 재무상태표 행만 쓴다) — XBRL 경로는
    항상 '검증 불가'로 끝나고 원문 보완 경로(verify_debt_rollforward_from_text)
    로만 평가 가능함을 실제 조회로 고정한다. 네트워크 호출만 있고(무료),
    LLM 호출은 없다."""
    from app.ingestion.edgar_client import EdgarClient

    edgar = EdgarClient()
    filing = Filing(accession="0001008654-23-000079", form="10-K", filed_at=date(2023, 10, 13),
                     primary_document="tup-20221231.htm", cik="0001008654")
    result = verify_debt_rollforward_from_xbrl(edgar, "0001008654", filing)
    assert result.classification == "verification_impossible"
    assert "기말 총부채" in result.reasons[0]


@pytest.mark.real_call
def test_verify_debt_rollforward_tupperware_text_fallback_also_impossible_real_claude():
    """real Claude 교차검증(2026-12-09, claude-haiku-4-5, 실 호출 2건·
    $0.007478) — 위 테스트처럼 XBRL이 '검증 불가'인 뒤 원문 보완 경로까지
    실제로 돌려봤다. Tupperware FY2022 10-K는 코베넌트 위반·채무 재조정
    서술 위주라 RRX·Duke Energy처럼 깔끔한 기초/기말 장기부채 증감표
    자체가 없다 — 대차대조표·현금흐름표 쪽 위치 질의 둘 다 found=false로
    응답했다(환각 없이 정직하게 '없음'으로 답함). 같은 세션에서 실제로
    확인한 응답을 fixture로 고정해, 이후에는 비용 없이 같은 결과를
    재현한다(실제 원문은 그대로 불러온다 — 요금이 드는 쪽만 fixture)."""
    from app.ingestion.edgar_client import EdgarClient
    from app.llm.fixture_client import FixtureLLMClient
    from app.solver.roll_forward_verification import verify_debt_rollforward

    edgar = EdgarClient()
    llm = FixtureLLMClient()
    filing = Filing(accession="0001008654-23-000079", form="10-K", filed_at=date(2023, 10, 13),
                     primary_document="tup-20221231.htm", cik="0001008654")
    result = verify_debt_rollforward(edgar, llm, "0001008654", filing, fixture_key="tup_rollforward_real_not_found")
    assert result.classification == "verification_impossible"
    assert result.source == "filing_text"  # XBRL 쪽도 검증 불가라 원문 보완 경로까지 실제로 간 것 확인
    assert any("위치를 찾지 못함" in r for r in result.reasons)


# --- 한국(kr-dart, 고도화 4단계 Phase B, 2026-12-12) -----------------------
# verify_debt_rollforward_from_account_facts — case_pipeline_kr.py의
# _build_roll_forward_scenario(이미 real OpenDART로 검증됨, 2026-12-09)와
# 동일한 계산을 공통 RollForwardResult 타입으로 반환하는지 확인한다. 아래
# fixture는 tests/test_case_pipeline_kr.py::test_roll_forward_kukdo_real_numbers_match_real_opendart
# 와 바이트 단위로 동일한 입력 — 두 경로가 같은 답을 내는지 교차검증.

from app.ingestion.opendart_client import AccountFact  # noqa: E402
from app.solver.roll_forward_verification import verify_debt_rollforward_for_market  # noqa: E402


@dataclass
class _FakeOpenDartRollForwardKR:
    facts: list

    def get_account_facts(self, corp_code, bsns_year, reprt_code, account_names, *, fs_div="CFS"):
        if account_names is None:
            return list(self.facts)
        return [f for f in self.facts if f.account_nm in account_names]


class _FakeKrAdapter:
    market = "kr-dart"

    def __init__(self, raw_client):
        self.raw_client = raw_client


_KUKDO_ROLLFORWARD_FACTS = [
    AccountFact(account_nm="장기차입금", thstrm_amount=50_791_455_500.0, frmtrm_amount=72_247_209_277.0,
                currency="KRW", rcept_no="20240307000864", bsns_year="2023", reprt_code="11011", sj_div="BS"),
    AccountFact(account_nm="유동성장기부채", thstrm_amount=22_360_188_829.0, frmtrm_amount=40_364_761_144.0,
                currency="KRW", rcept_no="20240307000864", bsns_year="2023", reprt_code="11011", sj_div="BS"),
    AccountFact(account_nm="장기차입금의 증가", thstrm_amount=0.0, currency="KRW",
                rcept_no="20240307000864", bsns_year="2023", reprt_code="11011", sj_div="CF"),
    AccountFact(account_nm="장기차입금의 감소", thstrm_amount=-200_000_000.0, currency="KRW",
                rcept_no="20240307000864", bsns_year="2023", reprt_code="11011", sj_div="CF"),
    AccountFact(account_nm="유동성장기부채의감소", thstrm_amount=-40_005_094_554.0, currency="KRW",
                rcept_no="20240307000864", bsns_year="2023", reprt_code="11011", sj_div="CF"),
]


def test_roll_forward_from_account_facts_matches_kukdo_real_numbers():
    from app.ingestion.adapter import FilingRef
    from app.solver.roll_forward_verification import verify_debt_rollforward_from_account_facts

    filing_ref = FilingRef(id="20240307000864", form_label="사업보고서 (2023.12)", filed_at=date(2024, 3, 7))
    result = verify_debt_rollforward_from_account_facts(
        _FakeOpenDartRollForwardKR(facts=_KUKDO_ROLLFORWARD_FACTS), "00104388", filing_ref,
    )
    assert result.classification == "match"
    assert result.source == "account_fact"
    assert result.llm_calls == 0 and result.cost_usd == 0.0
    assert abs(result.pct_of_beginning - 0.00661) < 0.0001
    assert abs(result.epsilon - 744.768462) < 0.01  # 백만원 단위 — test_case_pipeline_kr.py와 동일 수치


def test_roll_forward_from_account_facts_impossible_when_no_debt_accounts():
    from app.ingestion.adapter import FilingRef
    from app.solver.roll_forward_verification import verify_debt_rollforward_from_account_facts

    filing_ref = FilingRef(id="x", form_label="사업보고서 (2023.12)", filed_at=date(2024, 3, 7))
    result = verify_debt_rollforward_from_account_facts(_FakeOpenDartRollForwardKR(facts=[]), "00000000", filing_ref)
    assert result.classification == "verification_impossible"
    assert all(b.value is None for b in result.basis)  # 계정 자체가 없어 전부 미확인(0으로 채우지 않음)


def test_verify_debt_rollforward_for_market_dispatches_to_account_facts_for_kr_dart():
    from app.ingestion.adapter import FilingRef

    filing_ref = FilingRef(id="20240307000864", form_label="사업보고서 (2023.12)", filed_at=date(2024, 3, 7))
    adapter = _FakeKrAdapter(_FakeOpenDartRollForwardKR(facts=_KUKDO_ROLLFORWARD_FACTS))
    result = verify_debt_rollforward_for_market(adapter, llm=None, issuer_id="00104388", filing_ref=filing_ref)
    assert result.classification == "match" and result.source == "account_fact"


# ── 2026-12-14 보완: 모회사·자회사 혼재 방어 + 잠재 TypeError + 미공시 명시 ──
#
# 아래 4건은 이번 라운드에 실제로 고친 결함을 고정한다. 전부 합성 데이터·
# fake 클라이언트로 돌아가므로 네트워크·과금 없음.

def test_stitched_window_orders_spans_by_document_position_not_bm25_score():
    """locate_sections(BM25)는 관련도 점수 내림차순으로 돌려주는데,
    _stitched_window의 병합 조건은 스팬이 '위치순'으로 온다고 가정한다 —
    정렬이 빠져 있던 탓에 이어붙인 발췌문이 문서 순서와 다르게 배열될 수
    있었다. 지주회사 10-K에서 자회사 구간이 BM25 점수가 더 높으면
    모회사 구간보다 앞에 붙어, LLM이 '먼저 보이는' 자회사 숫자를 쓰게
    되는 바로 그 경로다(graph.py의 쌍둥이 함수는 호출부가 미리 정렬해서
    이 문제가 없었다)."""
    from app.solver import roll_forward_verification as rf
    from app.retrieval.bm25_index import Span

    # 문서 뒤쪽(자회사, offset 500)이 점수가 더 높게 돌아오는 상황을 재현
    document_text = "A" * 200 + "PARENT_SECTION" + "B" * 280 + "SUBSIDIARY_SECTION" + "C" * 200
    parent_at = document_text.index("PARENT_SECTION")
    subsidiary_at = document_text.index("SUBSIDIARY_SECTION")
    fake_spans = [
        Span(text="sub", char_offset_start=subsidiary_at, char_offset_end=subsidiary_at + 18, score=9.9),
        Span(text="par", char_offset_start=parent_at, char_offset_end=parent_at + 14, score=1.1),
    ]
    original = rf.locate_sections
    rf.locate_sections = lambda *a, **kw: fake_spans  # type: ignore[assignment]
    try:
        window = rf._stitched_window(document_text, "q", 4, 60)
    finally:
        rf.locate_sections = original  # type: ignore[assignment]

    assert window is not None
    # 모회사 구간이 자회사 구간보다 앞에 와야 한다.
    assert window.index("PARENT_SECTION") < window.index("SUBSIDIARY_SECTION")


def test_same_reporting_entity_rejects_parent_vs_subsidiary_only_when_clear():
    """실체 판정은 '분명히 갈릴 때만' 불일치로 본다 — 근거가 약할 때
    거부로 기울면 지금까지 정상 검증되던 케이스(DUK 등)가 깨진다."""
    from app.solver.roll_forward_verification import _same_reporting_entity

    # 분명히 갈리는 경우 -> 불일치
    assert not _same_reporting_entity(
        "Consolidated total debt (the Company)", "Transco guarantor subsidiary statements of cash flows"
    )
    assert not _same_reporting_entity("연결 기준 장기차입금 합계", "종속기업 현금흐름표")
    # 같은 쪽이거나 판단 불가 -> 기존 동작 유지(통과)
    assert _same_reporting_entity("Consolidated long-term debt", "Parent company consolidated cash flows")
    assert _same_reporting_entity("Total long-term debt", "Total debt")


def test_xbrl_reasons_say_components_are_not_disclosed_in_plain_language():
    """발행·상환 구성요소가 둘 다 없을 때, 태그 이름만 나열하는 대신
    '이 발행사는 집계 공시하지 않는다'를 먼저 사실로 적는다(사용자 요청,
    2026-12-14). ROP처럼 실제로 구성요소를 공시하지 않는 발행사가 있다."""
    facts = {
        "LongTermDebtNoncurrent": [
            _fact("LongTermDebtNoncurrent", 1000.0, date(2025, 12, 31)),
            _fact("LongTermDebtNoncurrent", 1050.0, date(2026, 12, 31)),
        ],
        "LongTermDebtCurrent": [
            _fact("LongTermDebtCurrent", 100.0, date(2025, 12, 31)),
            _fact("LongTermDebtCurrent", 100.0, date(2026, 12, 31)),
        ],
        # 발행·상환 태그 자체가 없음
    }
    result = verify_debt_rollforward_from_xbrl(_FakeEdgar(facts), "0000000001", _FILING)

    assert result.classification == "verification_impossible"
    assert any("집계해 공시하지 않습니다" in r for r in result.reasons), result.reasons
    assert any("추정하지 않으므로" in r for r in result.reasons), result.reasons

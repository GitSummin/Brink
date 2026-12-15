"""OpenDartAdapter(고도화 4단계 Phase B, 2026-12-12) — IngestionAdapter를
기존 OpenDartClient 위에 구현했는지 확인한다. 실제 OPENDART_API_KEY 없이도
돌아가도록(tests/test_case_pipeline_kr.py·test_opendart_client.py와 동일한
기존 관례) 전부 fake 클라이언트로 검증한다 — 실제 호출은 없음, 무과금.

국도화학(007690, corp_code 00104388) FY2023 사업보고서 실측값(D=22,360.2,
현금=44,664.7, 신용한도 가용액=90,700.0, 전부 백만원)은
tests/test_case_pipeline_kr.py의 기존 fixture와 동일 — 두 경로(구 선형
파이프라인 vs 신규 공통 어댑터)가 같은 입력에서 같은 답을 내는지 교차검증."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pytest

from app.ingestion.adapter import ConceptValue, FilingRef, IngestionAdapter
from app.ingestion.opendart_adapter import OpenDartAdapter
from app.ingestion.opendart_client import AccountFact, Disclosure

_KUKDO_CORP_CODE = "00104388"
_KUKDO_AS_OF = date(2024, 4, 1)

_KUKDO_ANNUAL_DISCLOSURE = Disclosure(
    rcept_no="20240307000864", corp_code=_KUKDO_CORP_CODE, corp_name="국도화학",
    stock_code="007690", report_nm="사업보고서 (2023.12)", rcept_dt=date(2024, 3, 7),
)
_KUKDO_QUARTERLY_DISCLOSURE = Disclosure(
    rcept_no="20231114000111", corp_code=_KUKDO_CORP_CODE, corp_name="국도화학",
    stock_code="007690", report_nm="분기보고서 (2023.09)", rcept_dt=date(2023, 11, 14),
)
_KUKDO_FACTS = [
    AccountFact(account_nm="유동성장기부채", thstrm_amount=22_360_188_829.0, frmtrm_amount=40_364_761_144.0,
                currency="KRW", rcept_no="20240307000864", bsns_year="2023", reprt_code="11011", sj_div="BS"),
    AccountFact(account_nm="현금및현금성자산", thstrm_amount=44_664_702_089.0, currency="KRW",
                rcept_no="20240307000864", bsns_year="2023", reprt_code="11011", sj_div="BS"),
]

# test_case_pipeline_kr.py의 _REAL_LAYOUT_FACILITY_TEXT와 동일한 실제 문서
# 레이아웃(다열 표가 평문으로 평탄화된 구조) — 국도화학 FY2023 실제 원문.
_DISTRACTOR_TEXT = (
    "회사의 개요\n당사는 에폭시 수지 및 도료 등을 생산하는 특수화학 제조기업으로, "
    "국내외 주요 생산기지를 통해 안정적인 공급망을 유지하고 있습니다.\n\n"
)
_REAL_LAYOUT_FACILITY_TEXT = (
    _DISTRACTOR_TEXT
    + "우발상황 및 약정사항\n"
    "(2) 당기말 현재 연결회사의 주요 약정사항은 다음과 같습니다.\n"
    "(원화단위 : 천원, USD, EUR, CNY, INR)\n"
    "약정사항의종류\n원화대출한도\n일반대출한도\n"
    "금융기관\n신한은행 외\n신한은행 외\n"
    "약정한도\n153,200,000\nCNY 108,000,000\n"
    "사 용 액\n62,500,000\nCNY 108,000,000\n"
    "내     용\n무역금융 외\n운영자금 외\n"
    + _DISTRACTOR_TEXT
)
_ROW_LAYOUT_FACILITY_TEXT = (
    _DISTRACTOR_TEXT
    + "차입금 및 약정사항\n"
    "당사의 원화대출한도(신한은행 외)는 한도 153,200,000천원 중 62,500,000천원을 "
    "사용하고 있습니다.\n"
    + _DISTRACTOR_TEXT
)


@dataclass
class _FakeOpenDartClient:
    disclosures: list
    facts: list
    filing_text: str = ""

    def get_corp_code_for_stock_code(self, stock_code):
        assert stock_code == "007690"
        return _KUKDO_CORP_CODE

    def get_disclosures(self, corp_code, as_of, *, bgn_de, report_type="A"):
        # 실제 OpenDartClient.get_disclosures와 동일한 계약 — 최신순 정렬
        # (find_latest_subsequent_disclosure의 "첫 번째만 고르면 된다"는
        # 가정이 이 정렬에 의존한다, app/orchestration/falsify.py 참고).
        matching = [d for d in self.disclosures if d.rcept_dt <= as_of]
        return sorted(matching, key=lambda d: d.rcept_dt, reverse=True)

    def get_account_facts(self, corp_code, bsns_year, reprt_code, account_names, *, fs_div="CFS"):
        if account_names is None:
            return list(self.facts)
        return [f for f in self.facts if f.account_nm in account_names]

    def get_filing_text(self, rcept_no):
        return self.filing_text

    def document_url(self, rcept_no):
        return f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}"


def _adapter(disclosures=None, facts=None, filing_text=""):
    client = _FakeOpenDartClient(
        disclosures=disclosures if disclosures is not None else [_KUKDO_ANNUAL_DISCLOSURE],
        facts=facts if facts is not None else _KUKDO_FACTS, filing_text=filing_text,
    )
    return OpenDartAdapter(client)


def test_opendart_adapter_satisfies_ingestion_adapter_protocol():
    adapter = _adapter()
    assert isinstance(adapter, IngestionAdapter)
    assert adapter.source_system == "OPENDART"
    assert adapter.market == "kr-dart"
    assert adapter.default_subsequent_filing_form == "A"


def test_resolve_issuer_delegates_to_client():
    assert _adapter().resolve_issuer("007690") == _KUKDO_CORP_CODE


def test_list_filings_filters_to_annual_report_only():
    # 두 disclosure가 모두 as_of 이전인데, report_nm이 "사업보고서"로
    # 시작하는 것만 남아야 한다(DART report_type="A"는 분기보고서도
    # 같이 돌려주므로 — 모듈 docstring 참고).
    adapter = _adapter(disclosures=[_KUKDO_QUARTERLY_DISCLOSURE, _KUKDO_ANNUAL_DISCLOSURE])
    filings = adapter.list_filings(_KUKDO_CORP_CODE, _KUKDO_AS_OF, form_or_report_type="10-K")
    assert len(filings) == 1
    assert isinstance(filings[0], FilingRef)
    assert filings[0].id == "20240307000864"
    assert filings[0].form_label == "사업보고서 (2023.12)"
    assert filings[0].filed_at == date(2024, 3, 7)


def test_list_filings_keeps_content_correction_but_drops_attachment_correction():
    """2026-12-14 실측 회귀 방지 — [첨부정정]은 첨부서류만 고친 정정본이라
    본문 문서가 아예 없고(document.xml이 status 014 "파일이 존재하지
    않습니다"를 돌려준다), 목록이 접수일 내림차순이라 이게 맨 앞에 오면
    ingest()가 그걸 집어 분석이 불가능해진다 — 현대제철(004020)이 신규
    발행사 확장 배치에서 2회 연속 실패한 실제 원인이다.

    반대로 [기재정정]은 본문을 고친 정정본이라 본문이 있으므로 남겨야
    한다 — 이미 실행된 한국 18개사 중 8개사가 바로 이 [기재정정]본을
    쓰고 있어서, 여기서 같이 걸러내면 그 8건이 전부 깨진다."""
    attachment_correction = Disclosure(
        rcept_no="20260319000868", corp_code=_KUKDO_CORP_CODE, corp_name="국도화학",
        stock_code="007690", report_nm="[첨부정정]사업보고서 (2023.12)", rcept_dt=date(2024, 3, 20),
    )
    content_correction = Disclosure(
        rcept_no="20240310000222", corp_code=_KUKDO_CORP_CODE, corp_name="국도화학",
        stock_code="007690", report_nm="[기재정정]사업보고서 (2023.12)", rcept_dt=date(2024, 3, 10),
    )
    adapter = _adapter(disclosures=[attachment_correction, content_correction, _KUKDO_ANNUAL_DISCLOSURE])
    labels = [f.form_label for f in adapter.list_filings(_KUKDO_CORP_CODE, _KUKDO_AS_OF, form_or_report_type="10-K")]

    assert "[첨부정정]사업보고서 (2023.12)" not in labels
    assert "[기재정정]사업보고서 (2023.12)" in labels
    assert "사업보고서 (2023.12)" in labels


def test_get_concept_value_for_tag_matches_kukdo_real_numbers():
    adapter = _adapter()
    filing = adapter.list_filings(_KUKDO_CORP_CODE, _KUKDO_AS_OF, form_or_report_type="10-K")[0]

    d_cv = adapter.get_concept_value_for_tag(_KUKDO_CORP_CODE, "유동성장기부채", filing)
    cash_cv = adapter.get_concept_value_for_tag(_KUKDO_CORP_CODE, "현금및현금성자산", filing)

    assert isinstance(d_cv, ConceptValue) and isinstance(cash_cv, ConceptValue)
    assert round(d_cv.value / 1_000_000, 1) == 22360.2  # test_case_pipeline_kr.py와 동일(단위: 백만원)
    assert round(cash_cv.value / 1_000_000, 1) == 44664.7
    assert d_cv.period_end == date(2023, 12, 31)
    assert d_cv.source_filing_id == filing.id
    # DART는 전년도 비교값을 같은 응답에서 공짜로 준다(EDGAR와의 비대칭).
    assert d_cv.prior_period_value == 40_364_761_144.0


def test_get_concept_value_for_tag_returns_none_for_unknown_tag():
    adapter = _adapter()
    filing = adapter.list_filings(_KUKDO_CORP_CODE, _KUKDO_AS_OF, form_or_report_type="10-K")[0]
    assert adapter.get_concept_value_for_tag(_KUKDO_CORP_CODE, "존재하지않는계정", filing) is None


def test_get_concept_candidates_pool_returns_all_accounts_unfiltered():
    adapter = _adapter()
    filing = adapter.list_filings(_KUKDO_CORP_CODE, _KUKDO_AS_OF, form_or_report_type="10-K")[0]
    pool = adapter.get_concept_candidates_pool(_KUKDO_CORP_CODE, filing)
    assert ("유동성장기부채", 22_360_188_829.0, "KRW") in pool
    assert ("현금및현금성자산", 44_664_702_089.0, "KRW") in pool


def test_get_filing_text_and_document_url_delegate_to_client():
    adapter = _adapter(filing_text=_REAL_LAYOUT_FACILITY_TEXT)
    filing = adapter.list_filings(_KUKDO_CORP_CODE, _KUKDO_AS_OF, form_or_report_type="10-K")[0]
    assert adapter.get_filing_text(filing) == _REAL_LAYOUT_FACILITY_TEXT
    assert adapter.document_url(filing) == "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20240307000864"


def test_try_structured_table_parse_matches_kukdo_real_layout():
    adapter = _adapter()
    committed, available = adapter.try_structured_table_parse(_REAL_LAYOUT_FACILITY_TEXT)
    assert committed == 153200.0  # 153,200,000천원 / 1000 -> 백만원
    assert available == 90700.0  # (153,200,000-62,500,000) / 1000 — test_case_pipeline_kr.py와 동일


def test_try_structured_table_parse_returns_none_for_other_layouts():
    adapter = _adapter()
    assert adapter.try_structured_table_parse(_ROW_LAYOUT_FACILITY_TEXT) is None


def test_find_latest_subsequent_filing_respects_graph_module_monkeypatch(monkeypatch):
    """EdgarAdapter의 동일 회귀 테스트(tests/test_ingestion_adapter.py)와
    같은 이유 — OpenDartAdapter.find_latest_subsequent_filing은
    app.orchestration.graph 네임스페이스의 find_latest_subsequent_disclosure를
    호출 시점에 찾아 쓴다(지연 import). 이 경로가 깨지면 그 이름을
    monkeypatch하는 기존 테스트들이 조용히 무효화되고 실제 OpenDART
    네트워크를 친다."""
    calls = []

    def _fake(dart, corp_code, as_of, after_rcept_dt, *, bgn_de, report_type="A"):
        calls.append((corp_code, as_of, after_rcept_dt, bgn_de, report_type))
        return None

    monkeypatch.setattr("app.orchestration.graph.find_latest_subsequent_disclosure", _fake)

    adapter = _adapter()
    result = adapter.find_latest_subsequent_filing(_KUKDO_CORP_CODE, date(2024, 11, 1), date(2024, 3, 7))

    assert result is None
    assert calls == [(_KUKDO_CORP_CODE, date(2024, 11, 1), date(2024, 3, 7), date(2024, 3, 7), "A")]


def test_find_latest_subsequent_filing_returns_filing_ref_for_fake_lookup():
    # 분기보고서(2023-11-14)·사업보고서(2024-03-07) 둘 다 after_filed_at
    # (2023-01-01)보다 뒤 — "가장 최근" 쪽(사업보고서)이 선택돼야 한다.
    adapter = _adapter(disclosures=[_KUKDO_QUARTERLY_DISCLOSURE, _KUKDO_ANNUAL_DISCLOSURE])
    result = adapter.find_latest_subsequent_filing(_KUKDO_CORP_CODE, date(2024, 12, 1), date(2023, 1, 1))
    assert isinstance(result, FilingRef)
    assert result.id == "20240307000864"


@pytest.mark.parametrize("stock_code", ["007690"])
def test_adapter_raw_client_escape_hatch_is_the_fake_client(stock_code):
    client = _FakeOpenDartClient(disclosures=[_KUKDO_ANNUAL_DISCLOSURE], facts=_KUKDO_FACTS)
    adapter = OpenDartAdapter(client)
    assert adapter.raw_client is client

"""EdgarAdapter(고도화 4단계 Phase A, 2026-12-11) — IngestionAdapter를
기존 EdgarClient에 순수 위임으로 구현했는지 확인한다. 새 조회 로직이
없으므로(행동 변화 0이 Phase A의 성공 기준), RRX(0000082811)의 실제
EDGAR 응답(디스크 캐시, 무과금)과 기존 테스트들이 이미 고정해 둔 값을
그대로 재사용해 검증한다. Claude 호출은 전혀 없다."""

from __future__ import annotations

from datetime import date

import pytest

from app.ingestion.adapter import ConceptValue, FilingRef, IngestionAdapter
from app.ingestion.edgar_adapter import EdgarAdapter

_RRX_CIK = "0000082811"
_RRX_AS_OF = date(2026, 3, 1)  # T2(FY2025 10-K, accession 0000082811-26-000054) 접수 직후


def test_edgar_adapter_satisfies_ingestion_adapter_protocol():
    adapter = EdgarAdapter()
    assert isinstance(adapter, IngestionAdapter)
    assert adapter.source_system == "SEC_EDGAR"
    assert adapter.market == "us-gaap"
    assert adapter.default_subsequent_filing_form == "10-Q"


def test_resolve_issuer_matches_known_cik():
    assert EdgarAdapter().resolve_issuer("RRX") == _RRX_CIK


@pytest.mark.network
def test_list_filings_returns_filing_refs_with_expected_accession():
    filings = EdgarAdapter().list_filings(_RRX_CIK, _RRX_AS_OF, form_or_report_type="10-K")
    assert filings, "RRX가 10-K를 최소 1건은 제출했어야 함"
    assert all(isinstance(f, FilingRef) for f in filings)
    latest = filings[0]
    assert latest.id == "0000082811-26-000054"
    assert latest.form_label == "10-K"
    assert latest.raw.get("primary_document")
    assert latest.raw.get("cik") == _RRX_CIK


@pytest.mark.real_call
def test_get_concept_value_for_tag_matches_known_real_values():
    adapter = EdgarAdapter()
    filing = adapter.list_filings(_RRX_CIK, _RRX_AS_OF, form_or_report_type="10-K")[0]

    d_cv = adapter.get_concept_value_for_tag(_RRX_CIK, "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths", filing)
    cash_cv = adapter.get_concept_value_for_tag(_RRX_CIK, "CashAndCashEquivalentsAtCarryingValue", filing)

    assert isinstance(d_cv, ConceptValue) and isinstance(cash_cv, ConceptValue)
    # test_falsify_conclusion.py의 real EDGAR 고정값과 동일(단위: 백만 달러)
    assert round(d_cv.value / 1_000_000, 1) == 1124.1
    assert round(cash_cv.value / 1_000_000, 1) == 521.7
    assert d_cv.source_filing_id == filing.id
    # EDGAR는 전년도 비교값을 공짜로 안 준다 — 암묵적 2차 호출을 만들지 않는다.
    assert d_cv.prior_period_value is None


@pytest.mark.network
def test_get_concept_value_for_tag_returns_none_for_unknown_tag():
    adapter = EdgarAdapter()
    filing = adapter.list_filings(_RRX_CIK, _RRX_AS_OF, form_or_report_type="10-K")[0]
    assert adapter.get_concept_value_for_tag(_RRX_CIK, "NoSuchTagEverReported", filing) is None


@pytest.mark.network
def test_get_filing_text_and_document_url_delegate_to_client():
    adapter = EdgarAdapter()
    filing = adapter.list_filings(_RRX_CIK, _RRX_AS_OF, form_or_report_type="10-K")[0]
    assert "Regal Rexnord" in adapter.get_filing_text(filing) or len(adapter.get_filing_text(filing)) > 1000
    url = adapter.document_url(filing)
    assert url.startswith("https://www.sec.gov/")


def test_try_structured_table_parse_always_none_for_edgar():
    assert EdgarAdapter().try_structured_table_parse("아무 표 레이아웃 텍스트") is None


def test_find_latest_subsequent_filing_respects_graph_module_monkeypatch(monkeypatch):
    """가장 중요한 회귀 테스트 — EdgarAdapter.find_latest_subsequent_filing은
    app.orchestration.graph 네임스페이스의 find_latest_subsequent_filing을
    그 호출 시점에 찾아서 쓴다(지연 import). graph.py의 기존 테스트 다수가
    이 이름을 monkeypatch해 실제 EDGAR 호출을 피하는데, 이 경로가 깨지면
    그 monkeypatch들이 조용히 무효화되고 테스트가 실제 네트워크를 친다 —
    Phase A 구현 중 실제로 발견하고 고친 문제라 직접 고정해 둔다."""
    calls = []

    def _fake(edgar, issuer_id, as_of, after_filed_at, form="10-Q"):
        calls.append((issuer_id, as_of, after_filed_at, form))
        return None

    monkeypatch.setattr("app.orchestration.graph.find_latest_subsequent_filing", _fake)

    adapter = EdgarAdapter()
    result = adapter.find_latest_subsequent_filing(_RRX_CIK, date(2026, 3, 1), date(2025, 2, 21))

    assert result is None
    assert calls == [(_RRX_CIK, date(2026, 3, 1), date(2025, 2, 21), "10-Q")]


@pytest.mark.real_call
def test_find_latest_subsequent_filing_returns_filing_ref_for_real_lookup():
    adapter = EdgarAdapter()
    # default_subsequent_filing_form="10-Q" — RRX는 이 구간(2025-02-21 이후,
    # as_of=2026-03-01 이전)에 분기보고서를 최소 1건 냈어야 한다(달력 분기
    # 보고 기업). 특정 accession을 고정하지 않는다 — 어떤 10-Q가 "가장
    # 최근"인지는 실제 제출 일정에 좌우되고, 이 테스트의 목적은 그 값이
    # 아니라 FilingRef로 올바르게 변환되는지다.
    result = adapter.find_latest_subsequent_filing(_RRX_CIK, _RRX_AS_OF, date(2025, 2, 21))
    assert isinstance(result, FilingRef)
    assert result.form_label == "10-Q"
    assert date(2025, 2, 21) < result.filed_at <= _RRX_AS_OF

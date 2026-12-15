"""OpenDartClient — no real key available yet (OPENDART_API_KEY is still
empty, per the user's own staged plan: fixture-verify first, real key and
real-filing verification come later). These tests monkeypatch `_get` to
return canned JSON (same shape OpenDART's public, stable spec documents) so
the parsing/as_of-filtering LOGIC is proven now, independent of the key."""

from dataclasses import dataclass
from datetime import date

import pytest

from app.ingestion.opendart_client import AsOfViolation, OpenDartClient, OpenDartKeyMissing


def test_missing_api_key_fails_fast():
    with pytest.raises(OpenDartKeyMissing):
        OpenDartClient(api_key="")


@dataclass
class _FakeResponse:
    _data: dict

    def json(self):
        return self._data


def _client_with_fake_get(monkeypatch, canned: dict):
    client = OpenDartClient(api_key="test-key")
    monkeypatch.setattr(client, "_get", lambda path, **params: _FakeResponse(canned))
    return client


def test_get_disclosures_filters_strictly_by_as_of(monkeypatch):
    canned = {
        "status": "000", "message": "정상",
        "list": [
            {"rcept_no": "A1", "corp_code": "00000001", "corp_name": "테스트", "stock_code": "000001",
             "report_nm": "사업보고서 (2025.12)", "rcept_dt": "20260320"},
            {"rcept_no": "A2", "corp_code": "00000001", "corp_name": "테스트", "stock_code": "000001",
             "report_nm": "사업보고서 (2024.12)", "rcept_dt": "20250318"},
        ],
    }
    client = _client_with_fake_get(monkeypatch, canned)

    # as_of before the 2026 filing's own receipt date — must not see it.
    result = client.get_disclosures("00000001", date(2026, 3, 1), bgn_de=date(2024, 1, 1))
    assert [d.rcept_no for d in result] == ["A2"]

    # as_of on/after — both visible, most recent first.
    result2 = client.get_disclosures("00000001", date(2026, 3, 20), bgn_de=date(2024, 1, 1))
    assert [d.rcept_no for d in result2] == ["A1", "A2"]


def test_get_disclosures_empty_result_status_013(monkeypatch):
    client = _client_with_fake_get(monkeypatch, {"status": "013", "message": "조회된 데이타가 없습니다."})
    assert client.get_disclosures("00000001", date(2026, 1, 1), bgn_de=date(2024, 1, 1)) == []


def test_get_account_facts_parses_comma_amounts_and_filters_by_name(monkeypatch):
    canned = {
        "status": "000", "message": "정상",
        "list": [
            {"account_nm": "현금및현금성자산", "thstrm_amount": "12,345,000,000", "currency": "KRW",
             "rcept_no": "A1", "bsns_year": "2025", "reprt_code": "11011", "sj_div": "BS"},
            {"account_nm": "유동성장기부채", "thstrm_amount": "3,210,000,000", "currency": "KRW",
             "rcept_no": "A1", "bsns_year": "2025", "reprt_code": "11011", "sj_div": "BS"},
            {"account_nm": "영업이익", "thstrm_amount": "999,000,000", "currency": "KRW",
             "rcept_no": "A1", "bsns_year": "2025", "reprt_code": "11011", "sj_div": "IS"},
        ],
    }
    client = _client_with_fake_get(monkeypatch, canned)

    facts = client.get_account_facts("00000001", "2025", "11011", ["현금및현금성자산", "유동성장기부채"])
    by_name = {f.account_nm: f for f in facts}
    assert set(by_name) == {"현금및현금성자산", "유동성장기부채"}  # 영업이익 제외
    assert by_name["현금및현금성자산"].thstrm_amount == 12_345_000_000.0
    assert by_name["유동성장기부채"].thstrm_amount == 3_210_000_000.0

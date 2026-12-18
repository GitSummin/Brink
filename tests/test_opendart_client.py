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


# ── ZIP 엔드포인트의 에러 본문 (D-023 재발, 2026-12-17) ──────────────
# corpCode.xml·document.xml은 성공 시 ZIP 바이너리를 주지만, 실패는
# **HTTP 200 + XML 에러 본문**으로 알린다. 그걸 zipfile에 그대로 넘기면
# `BadZipFile: File is not a zip file`이 되어 원인이 사라진다.
#
# D-023 때 document.xml만 고치고 corpCode.xml을 빠뜨렸는데, 로컬에는
# 30MB corpCode 캐시가 남아 있어 그 경로를 한 번도 타지 않았다 — 캐시가
# 없는 배포 환경에서만 재발했고 한국 신규 발행사 분석이 전부 불능이었다.
# 그래서 **캐시가 없는 상태**를 명시적으로 만들어 그 경로를 타게 한다.

class _FakeZipErrorResponse:
    """OpenDART가 ZIP 대신 돌려주는 에러 본문."""

    def __init__(self, status: str, message: str):
        self._text = (f'<?xml version="1.0" encoding="UTF-8"?><result>'
                      f"<status>{status}</status><message>{message}</message></result>")

    @property
    def content(self) -> bytes:
        return self._text.encode("utf-8")

    @property
    def text(self) -> str:
        return self._text


def test_corp_code_error_body_reports_dart_status_not_badzipfile(monkeypatch, tmp_path):
    """캐시가 없을 때 corpCode.xml이 에러 본문을 주면, BadZipFile이 아니라
    DART의 status·message가 그대로 보여야 한다. 가드를 지우면 이 테스트는
    BadZipFile로 실패한다(교란 확인)."""
    import app.ingestion.opendart_client as mod

    monkeypatch.setattr(mod, "_CORP_CODE_CACHE", tmp_path / "없는파일.xml")
    client = mod.OpenDartClient(api_key="test-key")
    monkeypatch.setattr(
        client, "_get",
        lambda path, **params: _FakeZipErrorResponse("020", "요청 제한을 초과하였습니다."),
    )

    with pytest.raises(ValueError) as exc:
        client.get_corp_code_for_stock_code("051910")

    msg = str(exc.value)
    assert "corpCode.xml" in msg          # 어느 엔드포인트인지
    assert "020" in msg                   # DART status 코드
    assert "요청 제한" in msg              # DART가 돌려준 사유
    assert "051910" in msg                # 어떤 종목을 찾다 터졌는지


def test_document_text_error_body_still_reports_status(monkeypatch, tmp_path):
    """D-023에서 고친 쪽(document.xml)도 공용 가드로 옮긴 뒤 그대로 동작하는지 —
    리팩터링이 기존 동작을 깨지 않았음을 고정한다."""
    import app.ingestion.opendart_client as mod

    monkeypatch.setattr(mod, "_CACHE_DIR", tmp_path)
    client = mod.OpenDartClient(api_key="test-key")
    monkeypatch.setattr(
        client, "_get",
        lambda path, **params: _FakeZipErrorResponse("014", "파일이 존재하지 않습니다."),
    )

    with pytest.raises(ValueError) as exc:
        client.get_filing_text("20260312001037")

    msg = str(exc.value)
    assert "document.xml" in msg
    assert "014" in msg
    assert "20260312001037" in msg


# corpCode 캐시 조회는 29MB XML을 통째로 DOM에 올렸다 — 실측 피크 261MB.
# 컨테이너 기준선 280MB에 얹히면 Railway Free의 512MB를 정확히 때려
# OOM으로 죽고, 사용자에게는 `502 upstream error`로 보였다. 한국 신규
# 발행사 분석이 **배포 환경에서만** 5분쯤 돌다 끊기던 원인이다
# (2026-12-18). 로컬에서는 메모리가 넉넉해 끝까지 드러나지 않았다.

def _write_corpcode_cache(path, entries: int, target: str, target_name: str) -> None:
    """실제 corpCode.xml과 같은 모양의 합성 캐시. 찾는 종목을 **맨 끝**에
    두어, 전체를 훑어야만 찾도록 한다(일찍 break해서 통과하는 것 방지)."""
    with path.open("w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<result>\n')
        for i in range(entries):
            # 100000~999999만 쓴다 — 0으로 시작하는 실제 종목코드와 절대
            # 겹치지 않게. (처음엔 i % 1000000으로 써서 i=51910이 찾는
            # 종목과 충돌해 엉뚱한 항목을 집었다.)
            f.write(f"<list><corp_code>{i:08d}</corp_code>"
                    f"<corp_name>회사{i}</corp_name>"
                    f"<stock_code>{i % 900000 + 100000:06d}</stock_code>"
                    f"<modify_date>20260101</modify_date></list>\n")
        f.write(f"<list><corp_code>00356361</corp_code>"
                f"<corp_name>{target_name}</corp_name>"
                f"<stock_code>{target}</stock_code>"
                f"<modify_date>20260101</modify_date></list>\n</result>\n")


def test_corp_code_lookup_streams_instead_of_loading_whole_file(monkeypatch, tmp_path):
    """조회 피크 메모리가 **파일 크기에 비례하지 않아야** 한다.

    예전 구현(ElementTree.fromstring)은 파일의 8~9배를 썼다. 이 테스트를
    두고 구현을 되돌리면 피크가 파일 크기를 훌쩍 넘어 실패한다(교란 확인).
    """
    import tracemalloc
    import app.ingestion.opendart_client as mod

    cache = tmp_path / "corpcode.xml"
    _write_corpcode_cache(cache, 60_000, "051910", "LG화학")
    size = cache.stat().st_size
    monkeypatch.setattr(mod, "_CORP_CODE_CACHE", cache)

    tracemalloc.start()
    found = mod._scan_corp_code_cache("051910")
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()

    assert found == ("00356361", "LG화학")       # 끝까지 훑어 제대로 찾았는지
    assert size > 3_000_000, "합성 캐시가 너무 작으면 차이가 드러나지 않는다"
    assert peak < size / 4, (
        f"조회 피크 {peak/1024/1024:.1f}MB가 파일 {size/1024/1024:.1f}MB에 비례한다 — "
        "전체를 DOM에 올리고 있다(Railway Free 512MB에서 OOM난 그 코드)"
    )


def test_corp_code_lookup_returns_expected_fields(monkeypatch, tmp_path):
    """스트리밍으로 바꾼 뒤에도 corp_code·corp_name을 둘 다 바르게 돌려주고,
    없는 종목코드에는 각각 예외와 빈 문자열이어야 한다."""
    import app.ingestion.opendart_client as mod

    cache = tmp_path / "corpcode.xml"
    _write_corpcode_cache(cache, 50, "051910", "LG화학")
    monkeypatch.setattr(mod, "_CORP_CODE_CACHE", cache)
    client = mod.OpenDartClient(api_key="test-key")

    assert client.get_corp_code_for_stock_code("051910") == "00356361"
    assert client.get_corp_name_for_stock_code("051910") == "LG화학"
    assert client.get_corp_name_for_stock_code("999999") == ""
    with pytest.raises(ValueError, match="corp_code를 찾지 못함"):
        client.get_corp_code_for_stock_code("999999")

"""EdgarClient._company_tickers_map caching (2026-12-09).

Real finding this guards against: the 52-company batch runner's rehearsal
mode calls get_cik_for_ticker() 50 times in a tight loop to resolve the
cohort — before this cache existed, that meant 50 back-to-back fetches of
the same ~10,000-row company_tickers.json, which tripped SEC's rate limiter
(429 Too Many Requests) and had a ripple effect that failed 32 unrelated
tests relying on real EDGAR calls in the same session. RateLimiter(8 req/s)
already existed and didn't help, because the problem wasn't *speed*, it was
*redundancy* — fetching the same largely-static reference file dozens of
times when once would do."""

import json
from pathlib import Path

import pytest

from app.ingestion.edgar_client import EdgarClient


@pytest.fixture(autouse=True)
def _isolated_cache_path(tmp_path, monkeypatch):
    """Point the module-level cache path at a scratch location so this test
    never reads/writes the real data/sec_company_tickers.json."""
    import app.ingestion.edgar_client as mod

    monkeypatch.setattr(mod, "_TICKER_MAP_CACHE_PATH", tmp_path / "sec_company_tickers.json")
    yield


def test_get_cik_for_ticker_hits_network_once_for_repeated_calls(monkeypatch):
    fake_data = {"0": {"cik_str": 82811, "ticker": "RRX", "title": "Regal Rexnord"}}
    call_count = 0

    class _FakeResponse:
        def json(self):
            return fake_data

    def _fake_get(self, url, allow_404=False):
        nonlocal call_count
        call_count += 1
        return _FakeResponse()

    monkeypatch.setattr(EdgarClient, "_get", _fake_get)
    client = EdgarClient()

    for _ in range(5):
        cik = client.get_cik_for_ticker("RRX")
        assert cik == "0000082811"

    assert call_count == 1  # 5 calls, 1 real fetch — the other 4 came from the on-disk cache


def test_cache_is_reused_across_separate_client_instances(tmp_path, monkeypatch):
    import app.ingestion.edgar_client as mod

    cache_path = tmp_path / "shared_cache.json"
    monkeypatch.setattr(mod, "_TICKER_MAP_CACHE_PATH", cache_path)
    fake_data = {"0": {"cik_str": 1008654, "ticker": "TUP", "title": "Tupperware"}}
    cache_path.write_text(json.dumps(fake_data), encoding="utf-8")

    def _fail_get(self, url, allow_404=False):
        raise AssertionError("should not hit the network — a fresh cache file already exists")

    monkeypatch.setattr(EdgarClient, "_get", _fail_get)
    client = EdgarClient()
    assert client.get_cik_for_ticker("TUP") == "0001008654"


def test_stale_cache_triggers_one_fresh_fetch(tmp_path, monkeypatch):
    import os
    import time

    import app.ingestion.edgar_client as mod

    cache_path = tmp_path / "stale_cache.json"
    monkeypatch.setattr(mod, "_TICKER_MAP_CACHE_PATH", cache_path)
    monkeypatch.setattr(mod, "_TICKER_MAP_CACHE_MAX_AGE_S", 1)  # 1 second, so "stale" is easy to simulate
    cache_path.write_text(json.dumps({"0": {"cik_str": 1, "ticker": "OLD", "title": "x"}}), encoding="utf-8")
    old_time = time.time() - 10
    os.utime(cache_path, (old_time, old_time))

    fresh_data = {"0": {"cik_str": 82811, "ticker": "RRX", "title": "Regal Rexnord"}}
    call_count = 0

    class _FakeResponse:
        def json(self):
            return fresh_data

    def _fake_get(self, url, allow_404=False):
        nonlocal call_count
        call_count += 1
        return _FakeResponse()

    monkeypatch.setattr(EdgarClient, "_get", _fake_get)
    client = EdgarClient()
    assert client.get_cik_for_ticker("RRX") == "0000082811"
    assert call_count == 1


@pytest.mark.parametrize(
    "raw, expected",
    [
        # SEC가 붙이는 설립 주 꼬리표 — 떼어낸다.
        ("MARRIOTT INTERNATIONAL INC /MD/", "MARRIOTT INTERNATIONAL INC"),
        ("CHARTER COMMUNICATIONS, INC. /MO/", "CHARTER COMMUNICATIONS, INC."),
        ("OCCIDENTAL PETROLEUM CORP /DE/", "OCCIDENTAL PETROLEUM CORP"),
        ("ACME CO /de/", "ACME CO"),          # 소문자 변종
        ("WALT DISNEY CO/", "WALT DISNEY CO"),  # 주 코드 없이 빗금만 남은 변종
        # --- 음성 대조군: 건드리면 안 되는 것들 ---
        ("NEXTERA ENERGY INC", "NEXTERA ENERGY INC"),
        ("한화솔루션", "한화솔루션"),
        ("A/B TEST INC", "A/B TEST INC"),      # 이름 중간의 빗금은 보존
        ("", ""),
    ],
)
def test_normalize_company_name(raw, expected):
    """표시용 회사명 정규화(2026-12-11).

    음성 대조군이 핵심이다 — "/"를 전부 지우는 구현이면 'A/B TEST INC'가
    깨지고, 끝의 두 글자를 무조건 떼면 'NEXTERA ENERGY INC'가 깨진다.
    양성만 보면 그런 과잉 구현을 못 잡는다.
    """
    from app.ingestion.edgar_client import EdgarClient

    assert EdgarClient.normalize_company_name(raw) == expected

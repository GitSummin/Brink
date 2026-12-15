"""SEC EDGAR client — public API, no key required, but a compliant User-Agent
and a request-rate cap are mandatory (SEC's own usage policy; also §7 of the
plan). Every method takes `as_of` and enforces it as a hard filter here, not
left to the caller — this is the look-ahead-prevention guarantee (§7):
nothing dated after as_of ever leaves this module.
"""

from __future__ import annotations

import json
import os
import re
import time
import warnings
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx
from bs4 import BeautifulSoup
from bs4 import XMLParsedAsHTMLWarning

from app.config import get_settings
from app.ingestion.rate_limit import RateLimiter
from app.ingestion.retry import with_retry

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

_BASE_WWW = "https://www.sec.gov"
_BASE_DATA = "https://data.sec.gov"
_FILINGS_CACHE_DIR = Path("data/filings")
_TICKER_MAP_CACHE_PATH = Path("data/cache/sec_company_tickers.json")
_TICKER_MAP_CACHE_MAX_AGE_S = 7 * 24 * 3600  # 1주 — 거의 안 바뀌는 참조 파일, 매 호출마다
# 전체(~1만개사) 목록을 다시 받을 필요가 없다. 실제로 발견한 문제(2026-12-09): 52개사
# 배치 러너가 get_cik_for_ticker를 50회 연속 호출하자 이 특정 엔드포인트에서 SEC가
# 429(Too Many Requests)를 반환했고, 그 여파로 같은 세션의 다른 real-EDGAR 테스트
# 32건이 연쇄로 실패했다 — RateLimiter(8req/s)는 이미 있었지만 "같은 대용량 파일을
# 반복 요청하지 않는다"는 것과는 다른 문제라 별도로 캐시가 필요했다.


@dataclass
class Filing:
    accession: str  # dash-formatted, e.g. "0000082811-26-000054"
    form: str
    filed_at: date  # 접수일(filingDate) — when SEC received it
    primary_document: str
    cik: str
    report_date: date | None = None  # 수치 기준일(reportDate) — the period this filing covers; optional, defaults to None for existing call sites that construct Filing manually without it


@dataclass
class XbrlFact:
    tag: str
    value: float
    unit: str
    period_end: date
    accession: str
    filed_at: date
    form: str
    # duration 사실(현금흐름표의 발행·상환 등)만 채워짐 — instant 사실(대차대조표
    # 잔액)은 SEC가 "start"를 주지 않으므로 None. check_roll_forward가 발행·상환
    # 금액의 보고 기간이 기초/기말 잔액의 기간과 실제로 같은지 검증하는 데 필요
    # (사용자 요청: "같은 보고기간... 설명하는 경우에만 XBRL 값을 함께 사용").
    period_start: date | None = None


class AsOfViolation(Exception):
    """A result would have leaked data dated after the case's as_of cutoff."""


class EdgarClient:
    def __init__(self, user_agent: str | None = None, max_requests_per_second: float = 8.0) -> None:
        settings = get_settings()
        self._headers = {"User-Agent": user_agent or settings.edgar_user_agent}
        self._limiter = RateLimiter(max_requests_per_second)
        self._http = httpx.Client(headers=self._headers, timeout=30.0)
        _FILINGS_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    @with_retry(max_attempts=3)
    def _get(self, url: str, allow_404: bool = False) -> httpx.Response:
        self._limiter.wait()
        response = self._http.get(url)
        if allow_404 and response.status_code == 404:
            return response
        response.raise_for_status()
        return response

    def _company_tickers_map(self) -> dict:
        if _TICKER_MAP_CACHE_PATH.exists():
            age_s = time.time() - _TICKER_MAP_CACHE_PATH.stat().st_mtime
            if age_s < _TICKER_MAP_CACHE_MAX_AGE_S:
                return json.loads(_TICKER_MAP_CACHE_PATH.read_text(encoding="utf-8"))
        data = self._get(f"{_BASE_WWW}/files/company_tickers.json").json()
        _TICKER_MAP_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _TICKER_MAP_CACHE_PATH.write_text(json.dumps(data), encoding="utf-8")
        return data

    def get_cik_for_ticker(self, ticker: str) -> str:
        data = self._company_tickers_map()
        ticker_upper = ticker.upper()
        for row in data.values():
            if row["ticker"] == ticker_upper:
                return str(row["cik_str"]).zfill(10)
        raise ValueError(f"Ticker not found in SEC EDGAR company list: {ticker}")

    @staticmethod
    def normalize_company_name(name: str) -> str:
        """SEC가 붙이는 설립 주 꼬리표를 떼어 화면에 쓸 이름으로 만든다.

        `company_tickers.json`의 `title`은 "MARRIOTT INTERNATIONAL INC /MD/",
        "WALT DISNEY CO/"처럼 등록 주(state of incorporation) 코드와 남은
        빗금을 달고 온다. 심사역이 보는 화면에 들어갈 이름이 아니다
        (2026-12-11 — 실사 질의 화면에서 `/MD/`·`/MO/`·`/OH/`가 그대로
        노출된 것을 보고 찾음. 저장 결과 5건·카탈로그에도 같은 값이 있다).

        정의는 여기 한 곳뿐이다 — 카탈로그 빌더와 API가 각자 같은 정규식을
        복붙하면 반드시 어긋난다(이 저장소에서 반복된 실패 유형).
        """
        cleaned = re.sub(r"\s*/[A-Za-z]{2}/\s*$", "", (name or "").strip())
        return cleaned.rstrip("/").strip()

    def get_company_name_for_ticker(self, ticker: str) -> str:
        """SEC company_tickers.json이 들고 있는 정식 회사명(`title`). 이미
        디스크 캐시되는 같은 맵을 재사용하므로 추가 네트워크 호출이 없다.
        2026-12-14 추가 — 배치 러너가 저장 결과의 `company`를 늘 빈
        문자열로 남겨(공개 getter가 없다는 이유로) 카탈로그 화면에서
        회사명이 안 보이고 이름 검색도 안 되는 문제가 있었고, 그 임시
        보완으로 프런트엔드에 TICKER_COMPANY_OVERRIDES 하드코딩 목록이
        따로 있었다 — 그 근본 원인을 없앤다. 못 찾으면 빈 문자열(호출부가
        기존처럼 빈 값을 그대로 쓸 수 있게 — 예외를 던져 배치를 깨지
        않는다)."""
        for row in self._company_tickers_map().values():
            if row["ticker"] == ticker.upper():
                return self.normalize_company_name(str(row.get("title", "")))
        return ""

    def get_filings(self, cik: str, as_of: date, form: str) -> list[Filing]:
        """Point-in-time filing list: only filings filed on/before as_of."""
        cik_padded = cik.zfill(10)
        data = self._get(f"{_BASE_DATA}/submissions/CIK{cik_padded}.json").json()
        recent = data["filings"]["recent"]
        filings: list[Filing] = []
        for i in range(len(recent["form"])):
            if recent["form"][i] != form:
                continue
            filed_at = date.fromisoformat(recent["filingDate"][i])
            if filed_at > as_of:
                continue
            report_date_raw = recent.get("reportDate", [None] * len(recent["form"]))[i]
            filings.append(
                Filing(
                    accession=recent["accessionNumber"][i],
                    form=recent["form"][i],
                    filed_at=filed_at,
                    primary_document=recent["primaryDocument"][i],
                    cik=cik_padded,
                    report_date=date.fromisoformat(report_date_raw) if report_date_raw else None,
                )
            )
        filings.sort(key=lambda f: f.filed_at, reverse=True)
        return filings

    def get_xbrl_concept(
        self, cik: str, tag: str, as_of: date, taxonomy: str = "us-gaap"
    ) -> list[XbrlFact]:
        """Point-in-time XBRL fact history for one concept, filtered to facts
        *reported* (filed) on/before as_of — a later restatement of the same
        period must not leak into a case whose as_of predates that restatement.
        """
        cik_padded = cik.zfill(10)
        url = f"{_BASE_DATA}/api/xbrl/companyconcept/CIK{cik_padded}/{taxonomy}/{tag}.json"
        response = self._get(url, allow_404=True)
        if response.status_code == 404:
            return []
        data = response.json()
        facts: list[XbrlFact] = []
        for unit, entries in data.get("units", {}).items():
            for entry in entries:
                filed_at = date.fromisoformat(entry["filed"])
                if filed_at > as_of:
                    continue
                facts.append(
                    XbrlFact(
                        tag=tag,
                        value=float(entry["val"]),
                        unit=unit,
                        period_end=date.fromisoformat(entry["end"]),
                        accession=entry["accn"],
                        filed_at=filed_at,
                        form=entry.get("form", ""),
                        period_start=date.fromisoformat(entry["start"]) if entry.get("start") else None,
                    )
                )
        for fact in facts:
            if fact.filed_at > as_of:
                raise AsOfViolation(f"{tag}: {fact.filed_at} > as_of {as_of}")
        return facts

    def get_xbrl_concept_for_filing(
        self, cik: str, tag: str, filing: Filing, taxonomy: str = "us-gaap"
    ) -> XbrlFact | None:
        """The value of `tag` exactly as reported *by this specific filing* —
        not just 'most recent as of some date'. A case is anchored to one
        chosen 10-K/10-Q (e.g. Regal Rexnord FY2025 10-K), and the figures
        used must be the ones that filing itself reported, not a later
        filing's restated/updated figure for an overlapping period."""
        facts = self.get_xbrl_concept(cik, tag, filing.filed_at, taxonomy=taxonomy)
        matches = [f for f in facts if f.accession == filing.accession]
        if not matches:
            return None
        # A filing can report the same tag for multiple periods (e.g. current +
        # two prior comparative years); take the one ending closest to the
        # filing's own fiscal year-end (the largest period_end not after filed_at).
        return max(matches, key=lambda f: f.period_end)

    def get_company_facts_for_filing(
        self, cik: str, filing: Filing, taxonomy: str = "us-gaap"
    ) -> list[tuple[str, float, str]]:
        """Every tag *this specific filing* reported (not the company's whole
        multi-year history) — used only as the candidate pool for the
        concept-resolution fallback (app/orchestration/concept_resolver.py)
        when none of the already-known tags for a concept match. Filtering to
        one filing's own accession keeps the list short (a few dozen tags,
        not a company's entire multi-year XBRL history) and point-in-time
        correct, same rationale as get_xbrl_concept_for_filing."""
        cik_padded = cik.zfill(10)
        url = f"{_BASE_DATA}/api/xbrl/companyfacts/CIK{cik_padded}.json"
        response = self._get(url, allow_404=True)
        if response.status_code == 404:
            return []
        data = response.json()
        results: list[tuple[str, float, str]] = []
        for tag, tag_data in data.get("facts", {}).get(taxonomy, {}).items():
            for unit, entries in tag_data.get("units", {}).items():
                matches = [e for e in entries if e.get("accn") == filing.accession]
                if not matches:
                    continue
                best = max(matches, key=lambda e: e.get("end", ""))
                results.append((tag, float(best["val"]), unit))
        return results

    def get_filing_text(self, filing: Filing) -> str:
        """Fetch the primary document and return plain text, content-cached
        on disk by accession (point-in-time snapshot — filings are immutable
        once filed, so caching by accession is always safe)."""
        cache_path = _FILINGS_CACHE_DIR / f"{filing.accession}.txt"
        if cache_path.exists():
            return cache_path.read_text(encoding="utf-8")

        cik_no_dashes = filing.cik.lstrip("0") or "0"
        accession_no_dashes = filing.accession.replace("-", "")
        url = f"{_BASE_WWW}/Archives/edgar/data/{cik_no_dashes}/{accession_no_dashes}/{filing.primary_document}"
        response = self._get(url)
        soup = BeautifulSoup(response.text, "lxml")
        # '\n' separator (not ' ') so block/cell boundaries survive as line
        # breaks — app/retrieval/chunker.py groups lines back into paragraphs.
        text = soup.get_text("\n", strip=True)
        cache_path.write_text(text, encoding="utf-8")
        return text

    def document_url(self, filing: Filing) -> str:
        cik_no_dashes = filing.cik.lstrip("0") or "0"
        accession_no_dashes = filing.accession.replace("-", "")
        return f"{_BASE_WWW}/Archives/edgar/data/{cik_no_dashes}/{accession_no_dashes}/{filing.primary_document}"

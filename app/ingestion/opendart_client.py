"""OpenDART 클라이언트 — 금융감독원 전자공시시스템 Open API(국내 발행사
1곳 연동, 본선 Phase 4). EdgarClient와 같은 point-in-time 원칙을 그대로
적용: `list.json`의 `rcept_dt`(접수일자)가 as_of를 넘는 공시는 절대 쓰지
않는다 — 여기서 하드 필터(프롬프트가 아님).

EDGAR와의 차이 — API 키: OpenDART REST API는 전부 `crtfc_key` 파라미터가
필요하다(EDGAR처럼 키 없이 쓸 수 있는 공개 API가 아님). 키가 없으면
(.env `OPENDART_API_KEY` 공란) 생성 시점에 바로 명확히 실패한다 — 조용히
빈 결과로 넘어가지 않음.

필드명 참고: `list.json`/`fnlttSinglAcntAll.json`/`document.xml`은 OpenDART의
공개·안정 스펙(https://opendart.fss.or.kr/guide/main.do)을 따른 것이고,
2026-12-13 실제 키로 국도화학 포함 8개사를 real 호출해 필드명·단위
표기를 확인했다(eval/results/new_issuer_pilot/*.json 참고, 총 비용
$0.2837) — 이 문단은 그 전에 쓰여진 채 남아있던 것이라 갱신한다.
"""

from __future__ import annotations

import io
import re
import warnings
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from xml.etree import ElementTree

import httpx
from bs4 import BeautifulSoup
from bs4 import XMLParsedAsHTMLWarning

from app.config import get_settings
from app.ingestion.rate_limit import RateLimiter
from app.ingestion.retry import with_retry

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

_BASE = "https://opendart.fss.or.kr/api"
_CACHE_DIR = Path("data/filings")
_CORP_CODE_CACHE = _CACHE_DIR / "opendart_corpcode.xml"


def _raise_if_error_body(response: httpx.Response, endpoint: str, **context) -> None:
    """OpenDART는 ZIP을 돌려주는 엔드포인트에서도 실패를 **HTTP 200 + XML
    에러 본문**으로 알린다. 그걸 그대로 zipfile에 넘기면
    `BadZipFile: File is not a zip file`이 되어 진짜 원인(키 문제인지
    할당량 초과인지 시스템 점검인지)이 통째로 사라진다.

    D-023이 바로 이것이었는데, 그때 `document.xml` 한 군데만 고치고
    `corpCode.xml`을 빠뜨렸다. 로컬에는 30MB짜리 corpCode 캐시가 남아 있어
    그 경로를 한 번도 타지 않았고, 캐시가 없는 **배포 환경에서만** 같은
    예외로 재발했다(2026-12-17, 한국 신규 발행사 분석 전체 불능).
    ZIP을 받는 호출은 전부 이 함수를 거치게 해, 세 번째 엔드포인트가
    생겨도 같은 실수를 반복하지 않게 한다."""
    if response.content[:5] != b"<?xml":
        return  # 정상 응답은 ZIP 바이너리다.
    status = re.search(r"<status>(\d+)</status>", response.text)
    message = re.search(r"<message>(.*?)</message>", response.text, re.S)
    where = ", ".join(f"{k}={v}" for k, v in context.items())
    raise ValueError(
        f"OpenDART {endpoint} 오류: {status.group(1) if status else '?'} "
        f"{message.group(1).strip() if message else response.text[:200]}"
        + (f" ({where})" if where else "")
    )


def _scan_corp_code_cache(stock_code: str) -> tuple[str, str] | None:
    """캐시를 **스트리밍으로** 훑어 (corp_code, corp_name)을 돌려준다.

    예전에는 `ElementTree.fromstring(캐시.read_bytes())`로 29MB XML을 통째로
    DOM에 올렸다. 실측 피크가 **232MB**다(항목 120,151개). 컨테이너 기준선
    280MB에 얹히면 Railway Free의 512MB를 정확히 때려 OOM으로 죽고, 그게
    사용자에게는 `502 upstream error`로 보였다 — 한국 신규 발행사 분석이
    배포 환경에서만 5분쯤 돌다 끊기던 원인이다(2026-12-18).

    iterparse로 바꾸고 처리한 엘리먼트를 즉시 비운다. `elem.clear()`만으로는
    루트에 빈 `<list>`가 12만 개 쌓이므로 루트도 같이 비워야 한다 — 그래야
    피크가 파일 크기와 무관하게 평평해진다.
    """
    context = ElementTree.iterparse(_CORP_CODE_CACHE, events=("start", "end"))
    _, root = next(context)
    found: tuple[str, str] | None = None
    for event, elem in context:
        if event != "end" or elem.tag != "list":
            continue
        if (elem.findtext("stock_code") or "").strip() == stock_code:
            found = ((elem.findtext("corp_code") or "").strip(),
                     (elem.findtext("corp_name") or "").strip())
            break
        elem.clear()
        root.clear()
    return found


# 사업/반기/1분기/3분기보고서 — 수치 기준일(결산기준일) 역산용.
_REPORT_PERIOD_END = {"11011": "-12-31", "11012": "-06-30", "11013": "-03-31", "11014": "-09-30"}


class OpenDartKeyMissing(Exception):
    pass


class AsOfViolation(Exception):
    """A result would have leaked data dated after the case's as_of cutoff."""


@dataclass
class Disclosure:
    rcept_no: str
    corp_code: str
    corp_name: str
    stock_code: str
    report_nm: str
    rcept_dt: date  # 접수일자


@dataclass
class AccountFact:
    account_nm: str
    thstrm_amount: float  # 원 단위(raw KRW) — 정규화는 호출부 책임
    currency: str
    rcept_no: str
    bsns_year: str
    reprt_code: str
    sj_div: str  # BS/IS/CIS/CF/SCE
    frmtrm_amount: float | None = None  # 전기(직전 연도 비교) 금액 — DART가 같은 행에 함께
    # 보고한다(EDGAR처럼 별도 fact 조회가 필요 없음). 부채 증감 검증(roll-forward)의
    # 기초 잔액에 쓴다 — API가 그 행 자체를 내려주지 않으면 None(추정하지 않음).


def period_end_for_report(bsns_year: str, reprt_code: str) -> str:
    suffix = _REPORT_PERIOD_END.get(reprt_code)
    if suffix is None:
        raise ValueError(f"알 수 없는 reprt_code: {reprt_code}")
    return f"{bsns_year}{suffix}"


_REPORT_NM_MONTH_TO_REPRT_CODE = {"12": "11011", "06": "11012", "03": "11013", "09": "11014"}
_REPORT_NM_PERIOD_RE = re.compile(r"\((\d{4})\.(\d{2})\)")


def bsns_year_and_reprt_code_from_report_nm(report_nm: str) -> tuple[str, str]:
    """report_nm(예: "분기보고서 (2026.09)", "[기재정정]반기보고서
    (2024.06)")에서 get_account_facts가 요구하는 bsns_year/reprt_code를
    역산한다 — Disclosure/FilingRef 자체는 이 둘을 들고 있지 않다(DART
    list.json이 안 내려줌). 고도화 4단계(시장 어댑터 통합, 2026-12-11) —
    app/orchestration/case_pipeline_kr.py의 같은 이름 함수(2026-12-09)와
    동일한 로직 — 그 모듈은 strangler-fig로 그대로 두고(건드리지 않음),
    OpenDartAdapter·roll_forward_verification 두 신규 경로가 이 공개
    버전을 공유한다."""
    m = _REPORT_NM_PERIOD_RE.search(report_nm)
    if not m:
        raise ValueError(f"report_nm에서 결산월을 찾지 못함: {report_nm!r}")
    year, month = m.groups()
    reprt_code = _REPORT_NM_MONTH_TO_REPRT_CODE.get(month)
    if reprt_code is None:
        raise ValueError(f"알 수 없는 결산월: {report_nm!r}")
    return year, reprt_code


class OpenDartClient:
    def __init__(self, api_key: str | None = None, max_requests_per_second: float = 5.0) -> None:
        # `api_key=""` (explicitly empty, e.g. a test asserting "no key
        # configured") must NOT silently fall back to settings — only
        # api_key=None ("caller didn't pass one at all") should.
        self._api_key = api_key if api_key is not None else get_settings().opendart_api_key
        if not self._api_key:
            raise OpenDartKeyMissing("OPENDART_API_KEY가 설정되지 않았습니다 — .env에 키를 추가한 뒤 다시 시도하세요.")
        self._limiter = RateLimiter(max_requests_per_second)
        self._http = httpx.Client(timeout=30.0)
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)

    @with_retry(max_attempts=3)
    def _get(self, path: str, **params) -> httpx.Response:
        self._limiter.wait()
        response = self._http.get(f"{_BASE}/{path}", params={"crtfc_key": self._api_key, **params})
        response.raise_for_status()
        return response

    def _ensure_corp_code_cache(self, stock_code: str) -> None:
        if _CORP_CODE_CACHE.exists():
            return
        response = self._get("corpCode.xml")
        _raise_if_error_body(response, "corpCode.xml", stock_code=stock_code)
        with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
            _CORP_CODE_CACHE.write_bytes(zf.read("CORPCODE.xml"))

    def get_corp_code_for_stock_code(self, stock_code: str) -> str:
        """corpCode.xml(전체 상장사 목록 ZIP, ~120K건)을 1회 받아 디스크
        캐시하고, 종목코드로 DART 내부 corp_code(8자리)를 조회한다."""
        self._ensure_corp_code_cache(stock_code)
        found = _scan_corp_code_cache(stock_code)
        if found is None:
            raise ValueError(f"OpenDART corp_code를 찾지 못함: stock_code={stock_code}")
        return found[0]

    def get_corp_name_for_stock_code(self, stock_code: str) -> str:
        """corpCode.xml이 들고 있는 정식 회사명(`corp_name`). 위
        get_corp_code_for_stock_code와 같은 디스크 캐시를 재사용하므로
        추가 네트워크 호출이 없다(캐시가 없으면 거기서 1회 받아온다).
        2026-12-14 추가 — EdgarClient.get_company_name_for_ticker와 같은
        이유(배치 저장 결과의 `company`가 늘 빈 문자열이었음). 못 찾으면
        빈 문자열 — 예외로 배치를 깨지 않는다."""
        self._ensure_corp_code_cache(stock_code)
        found = _scan_corp_code_cache(stock_code)
        return "" if found is None else found[1]

    def get_disclosures(
        self, corp_code: str, as_of: date, *, bgn_de: date, report_type: str = "A",
    ) -> list[Disclosure]:
        """Point-in-time 공시 목록 — rcept_dt(접수일자) <= as_of만 반환, 이후
        것이 섞여 있으면 즉시 AsOfViolation(look-ahead 차단과 동일 원칙)."""
        response = self._get(
            "list.json", corp_code=corp_code, bgn_de=bgn_de.strftime("%Y%m%d"),
            end_de=as_of.strftime("%Y%m%d"), pblntf_ty=report_type, page_count=100,
        )
        data = response.json()
        if data.get("status") == "013":  # 조회된 데이타가 없습니다
            return []
        if data.get("status") != "000":
            raise ValueError(f"OpenDART list.json 오류: {data.get('status')} {data.get('message')}")

        disclosures = []
        for row in data.get("list", []):
            raw = row["rcept_dt"]
            rcept_dt = date(int(raw[:4]), int(raw[4:6]), int(raw[6:8]))
            if rcept_dt > as_of:
                continue
            disclosures.append(Disclosure(
                rcept_no=row["rcept_no"], corp_code=row["corp_code"], corp_name=row["corp_name"],
                stock_code=row.get("stock_code", ""), report_nm=row["report_nm"], rcept_dt=rcept_dt,
            ))
        disclosures.sort(key=lambda d: d.rcept_dt, reverse=True)
        for d in disclosures:
            if d.rcept_dt > as_of:
                raise AsOfViolation(f"{d.rcept_no}: {d.rcept_dt} > as_of {as_of}")
        return disclosures

    def get_account_facts(
        self, corp_code: str, bsns_year: str, reprt_code: str, account_names: list[str] | None, *, fs_div: str = "CFS",
    ) -> list[AccountFact]:
        """단일회사 전체 재무제표(fnlttSinglAcntAll) — EDGAR의 XBRL 개념
        조회와 같은 역할(구조화된 숫자, LLM 추출 아님). account_names=None이면
        필터 없이 그 재무제표의 계정 전부를 반환한다 — 개념 해석 폴백
        (app/orchestration/concept_resolver.py)이 "이 중 어느 계정이 D에
        해당하는가"를 LLM에게 묻기 위한 후보 목록으로 쓴다(2026-12-10 추가,
        기존 호출부는 전부 명시적 리스트를 넘기므로 동작 그대로)."""
        response = self._get(
            "fnlttSinglAcntAll.json", corp_code=corp_code, bsns_year=bsns_year, reprt_code=reprt_code, fs_div=fs_div,
        )
        data = response.json()
        if data.get("status") == "013":
            return []
        if data.get("status") != "000":
            raise ValueError(f"OpenDART fnlttSinglAcntAll.json 오류: {data.get('status')} {data.get('message')}")

        facts = []
        for row in data.get("list", []):
            if account_names is not None and row.get("account_nm") not in account_names:
                continue
            raw_amount = str(row.get("thstrm_amount", "0")).replace(",", "").strip()
            raw_frmtrm = row.get("frmtrm_amount")
            frmtrm_amount = float(str(raw_frmtrm).replace(",", "").strip()) if raw_frmtrm not in (None, "") else None
            facts.append(AccountFact(
                account_nm=row["account_nm"], thstrm_amount=float(raw_amount or 0),
                currency=row.get("currency", "KRW"), rcept_no=row["rcept_no"],
                bsns_year=row["bsns_year"], reprt_code=row["reprt_code"], sj_div=row.get("sj_div", ""),
                frmtrm_amount=frmtrm_amount,
            ))
        return facts

    def get_filing_text(self, rcept_no: str) -> str:
        """공시 원문(document.xml — 전체 보고서 XML 묶음 ZIP) → 평문 텍스트.
        접수번호 단위로 불변이므로 디스크 캐시 안전(EDGAR get_filing_text와
        동일 원칙).

        실제 응답으로 확인된 점: DART의 document.xml 내부 XML은 표준을
        따르지 않는 부분이 있어(실제 국도화학 응답에서 확인 — 세 파일 모두
        `xml.etree.ElementTree`가 "mismatched tag"로 파싱 실패) 엄격한 XML
        파서로는 못 읽는다. EDGAR의 HTML과 동일하게 `BeautifulSoup(lxml)`로
        느슨하게 파싱한다(관용적 파서라 깨진 태그도 복구).

        2026-12-14 — 이 메서드만 OpenDART의 status 코드 확인이 빠져 있었다
        (list.json·fnlttSinglAcntAll.json은 둘 다 확인한다). document.xml은
        문서 파일이 없는 접수번호에 대해 **HTTP 200 + XML 에러 본문**
        (`<status>014</status><message>파일이 존재하지 않습니다.</message>`)
        을 돌려주는데, 그걸 그대로 ZIP으로 열어 `BadZipFile: File is not a
        zip file`로 터졌다 — 원인을 전혀 알 수 없는 메시지였다. 현대제철
        (004020)의 최신 사업보고서가 `[첨부정정]사업보고서`(첨부 정정본,
        본문 문서 없음)라서 실측으로 발견했다."""
        cache_path = _CACHE_DIR / f"dart_{rcept_no}.txt"
        if cache_path.exists():
            return cache_path.read_text(encoding="utf-8")

        response = self._get("document.xml", rcept_no=rcept_no)
        _raise_if_error_body(response, "document.xml", rcept_no=rcept_no)
        texts: list[str] = []
        with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
            for name in zf.namelist():
                raw = zf.read(name)
                soup = BeautifulSoup(raw, "lxml")
                texts.append(soup.get_text("\n", strip=True))
        text = "\n".join(texts)
        cache_path.write_text(text, encoding="utf-8")
        return text

    def document_url(self, rcept_no: str) -> str:
        return f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}"

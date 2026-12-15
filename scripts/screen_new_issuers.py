"""신규 발행사 후보 무료 스크리닝(2026-12-14).

유료 파이프라인(start_case)을 돌리기 **전에**, 완전 무료 조회만으로
"이 발행사가 애초에 들여다볼 가치가 있는가"를 먼저 걸러낸다:

- 미국: EDGAR XBRL companyconcept(키 불필요, 공개 API)로 D(차기 12개월
  상환 예정 원금)와 현금 잔액을 그 발행사의 최근 10-K 기준으로 조회.
- 한국: OpenDART fnlttSinglAcntAll(키 필요하지만 호출 자체는 무료)로
  같은 두 계정을 조회.

두 시장 모두 **태그/계정 이름은 scripts/seed_concept_tags.py의 시드와
동일한 우선순위**를 쓴다 — 스크리닝용으로 새 기준을 만들지 않는다(여기서
다른 태그를 쓰면 스크리닝 결과와 실제 파이프라인 결과가 어긋난다).
단, 스크리닝은 DB를 건드리지 않아야 하므로(배치 실행 중 DuckDB가 단일
프로세스 배타 락을 잡는다 — 실측 확인) concept_tag_candidates 테이블을
조회하는 대신 같은 값을 상수로 복제해 둔다.

분류 기준(현금/D 비율)은 app/orchestration/issuer_archetype.py의
Tier-1 임계값(1.2)을 그대로 재사용한다 — 스크리닝과 아키타입 분류가
같은 선을 쓰게 해서 "스크리닝에서 조사필요형으로 잡힌 게 실제 실행
후에도 조사필요형"이 되도록 맞춘다.

실행(무료):
  python -m scripts.screen_new_issuers
  python -m scripts.screen_new_issuers --market us
  python -m scripts.screen_new_issuers --out candidates.json
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_CASE_INDEX = _REPO_ROOT / "eval" / "results" / "case_index.json"

# seed_concept_tags.py의 priority 순서와 동일(위 docstring 참고).
_US_D_TAGS = [
    "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths",
    "LongTermDebtCurrent",
    "DebtCurrent",
]
_US_CASH_TAGS = ["CashAndCashEquivalentsAtCarryingValue"]
_KR_D_ACCOUNTS = ["유동성장기부채", "1년내상환예정장기차입금", "단기차입금"]
_KR_CASH_ACCOUNTS = ["현금및현금성자산"]

# app/orchestration/issuer_archetype.py::_CASH_RICH_RATIO_THRESHOLD와 동일.
_CASH_RICH_RATIO = 1.2

# 후보 풀 — 기존 66개사에 없는 발행사 중, 설비투자/차입이 실제로 의미 있는
# 업종(제조·화학·철강·에너지·유통·레저)에서 폭넓게 뽑았다. 스크리닝이
# 무료이므로 의도적으로 25개보다 많이 넣고 결과를 보고 고른다.
_US_POOL = [
    # 헬스케어/제약 — 차입 큰 편
    "BMY", "CVS", "HCA", "WBA", "CYH", "DVA", "VTRS",
    # 통신/미디어 — 고레버리지 대표 업종
    "WBD", "PARA", "TMUS",
    # 소비재/유통
    "HBI", "BBWI", "GPS", "AAP", "SJM", "CAG", "CPB", "GIS", "TAP", "KDP",
    # 산업재/운송
    "BA", "CMI", "PCAR", "R", "XPO", "LUV", "ALK", "JBLU",
    # 소재/화학
    "DOW", "LYB", "CE", "EMN", "ASH", "OLN", "HUN", "MOS", "CF",
    # 에너지/유틸리티
    "APA", "EQT", "AR", "NRG", "VST", "AES", "FE", "DTE",
    # 레저/리츠
    "MGM", "LVS", "WYNN", "CZR", "VNO", "SLG", "PK", "RHP",
]
# 한국 — 기존 8개사(롯데정밀화학·송원산업·성신양회·휴켐스·대한제강·
# 파트론·애경케미칼·국도화학)와 겹치지 않는 제조/화학/철강/건자재 중심.
_KR_POOL = [
    ("011170", "롯데케미칼"), ("010060", "OCI홀딩스"), ("002380", "KCC"),
    ("011790", "SKC"), ("014680", "한솔케미칼"), ("120110", "코오롱인더"),
    ("298000", "효성화학"), ("298050", "효성첨단소재"), ("009830", "한화솔루션"),
    ("004020", "현대제철"), ("103140", "풍산"), ("001230", "동국홀딩스"),
    ("093370", "후성"), ("008730", "율촌화학"), ("005420", "코스모화학"),
    ("006890", "태경케미컬"), ("014820", "동원시스템즈"), ("000880", "한화"),
    ("042670", "HD현대인프라코어"), ("010140", "삼성중공업"),
    ("009540", "HD한국조선해양"), ("002790", "아모레G"),
]


def _already_covered() -> set[str]:
    if not _CASE_INDEX.exists():
        return set()
    data = json.loads(_CASE_INDEX.read_text(encoding="utf-8"))
    return set(data.get("tickers", {}).keys())


def _classify(d_value: float | None, cash_value: float | None) -> str:
    if d_value is None or cash_value is None:
        return "데이터부족"
    if d_value <= 0:
        return "D없음(해당없음)"
    ratio = cash_value / d_value
    if ratio < 1.0:
        return "부족가능(최우선)"
    if ratio < _CASH_RICH_RATIO:
        return "경계"
    return "현금풍부"


def screen_us(as_of: date, exclude: set[str]) -> list[dict]:
    from app.ingestion.edgar_client import EdgarClient

    edgar = EdgarClient()
    rows = []
    for ticker in _US_POOL:
        if ticker in exclude:
            continue
        row: dict = {"market": "us", "ticker": ticker}
        try:
            cik = edgar.get_cik_for_ticker(ticker)
            filings = edgar.get_filings(cik, as_of, "10-K")
            if not filings:
                row["error"] = "10-K 없음"
                rows.append(row)
                continue
            filing = filings[0]
            row["filing"] = {"accession": filing.accession, "filed_at": filing.filed_at.isoformat()}
            for tag in _US_D_TAGS:
                fact = edgar.get_xbrl_concept_for_filing(cik, tag, filing)
                if fact is not None:
                    row["d_value"], row["d_tag"] = fact.value, tag
                    break
            for tag in _US_CASH_TAGS:
                fact = edgar.get_xbrl_concept_for_filing(cik, tag, filing)
                if fact is not None:
                    row["cash_value"], row["cash_tag"] = fact.value, tag
                    break
        except Exception as exc:  # noqa: BLE001 — 스크리닝은 보고만 하고 절대 중단하지 않는다
            row["error"] = f"{type(exc).__name__}: {exc}"
        row["bucket"] = _classify(row.get("d_value"), row.get("cash_value"))
        if row.get("d_value") and row.get("cash_value"):
            row["cash_over_d"] = round(row["cash_value"] / row["d_value"], 3)
        rows.append(row)
    return rows


def screen_kr(as_of: date, exclude: set[str]) -> list[dict]:
    from app.ingestion.opendart_client import (
        OpenDartClient,
        bsns_year_and_reprt_code_from_report_nm,
    )

    client = OpenDartClient()
    rows = []
    for stock_code, name in _KR_POOL:
        if stock_code in exclude:
            continue
        row: dict = {"market": "kr", "ticker": stock_code, "name": name}
        try:
            corp_code = client.get_corp_code_for_stock_code(stock_code)
            disclosures = client.get_disclosures(
                corp_code, as_of, bgn_de=date(as_of.year - 2, 1, 1), report_type="A"
            )
            annual = [d for d in disclosures if "사업보고서" in d.report_nm]
            if not annual:
                row["error"] = "사업보고서 없음"
                rows.append(row)
                continue
            disclosure = annual[0]
            bsns_year, reprt_code = bsns_year_and_reprt_code_from_report_nm(disclosure.report_nm)
            row["filing"] = {"rcept_no": disclosure.rcept_no, "report_nm": disclosure.report_nm}
            facts = client.get_account_facts(corp_code, bsns_year, reprt_code, None)
            by_name: dict[str, float] = {}
            for fact in facts:
                if fact.sj_div == "BS" and fact.account_nm not in by_name:
                    by_name[fact.account_nm] = fact.thstrm_amount
            for account in _KR_D_ACCOUNTS:
                if account in by_name:
                    row["d_value"], row["d_tag"] = by_name[account], account
                    break
            for account in _KR_CASH_ACCOUNTS:
                if account in by_name:
                    row["cash_value"], row["cash_tag"] = by_name[account], account
                    break
        except Exception as exc:  # noqa: BLE001 — 위와 동일
            row["error"] = f"{type(exc).__name__}: {exc}"
        row["bucket"] = _classify(row.get("d_value"), row.get("cash_value"))
        if row.get("d_value") and row.get("cash_value"):
            row["cash_over_d"] = round(row["cash_value"] / row["d_value"], 3)
        rows.append(row)
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market", choices=("us", "kr", "both"), default="both")
    parser.add_argument("--out", type=str, default=None, help="결과 JSON 저장 경로")
    args = parser.parse_args()

    as_of = date.today()
    exclude = _already_covered()
    rows: list[dict] = []
    if args.market in ("us", "both"):
        rows += screen_us(as_of, exclude)
    if args.market in ("kr", "both"):
        rows += screen_kr(as_of, exclude)

    buckets: dict[str, list[str]] = {}
    for row in rows:
        buckets.setdefault(row["bucket"], []).append(row["ticker"])

    report = {
        "as_of": as_of.isoformat(),
        "excluded_already_covered": len(exclude),
        "screened": len(rows),
        "buckets": {k: {"count": len(v), "tickers": v} for k, v in sorted(buckets.items())},
        "rows": rows,
    }
    if args.out:
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

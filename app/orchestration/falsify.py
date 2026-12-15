"""falsify_conclusion (Tool #9) helpers — Pillar C-2.

Finding the candidate filing is kept as a small, independently-testable
function: "the most recent form X filing strictly after the filing our
original figures came from, still filed on/before as_of" — as_of filtering
is inherited from EdgarClient.get_filings (already enforced there), so this
function cannot leak a look-ahead filing even if called carelessly.
"""

from __future__ import annotations

from datetime import date

from app.ingestion.edgar_client import EdgarClient, Filing
from app.ingestion.opendart_client import Disclosure, OpenDartClient


def find_latest_subsequent_filing(
    edgar: EdgarClient, cik: str, as_of: date, after_filed_at: date, form: str = "10-Q"
) -> Filing | None:
    """Most recent `form` filing with after_filed_at < filed_at <= as_of, or
    None if no such filing exists. `get_filings` already returns only
    filed_at <= as_of, sorted most-recent-first."""
    filings = edgar.get_filings(cik, as_of, form)
    for f in filings:
        if f.filed_at > after_filed_at:
            return f
    return None


def find_latest_subsequent_disclosure(
    dart: OpenDartClient, corp_code: str, as_of: date, after_rcept_dt: date, *, bgn_de: date,
    report_type: str = "A",
) -> Disclosure | None:
    """OpenDART 쪽 find_latest_subsequent_filing — EDGAR와 데이터소스가
    달라 같은 함수를 그대로 재사용할 수는 없지만, 같은 계약(after_rcept_dt
    보다 뒤, as_of 이전에 접수된 가장 최근 정기공시, 없으면 None)으로
    맞춘 병렬 구현. `get_disclosures`가 이미 as_of 이후를 걸러내고
    최신순으로 정렬해 반환하므로(look-ahead 차단은 거기서 보장됨), 여기서는
    그중 after_rcept_dt보다 뒤인 첫 번째만 고르면 된다."""
    disclosures = dart.get_disclosures(corp_code, as_of, bgn_de=bgn_de, report_type=report_type)
    for d in disclosures:
        if d.rcept_dt > after_rcept_dt:
            return d
    return None

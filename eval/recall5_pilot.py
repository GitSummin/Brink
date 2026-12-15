"""Recall@5 소규모 사전 등록 실행기 — eval/RECALL5_PILOT.md 참고.

8개 티커(RRX/DUK/CHTR/DIS/PFE/WMB/NEE/MAR)에 대해, discover_facilities의
일반 질의 + investigate()의 유동성 질의를 그대로 재사용해 병합 검색
결과를 구성하고, 사전 등록한 결정적 구절이 그 안에 리터럴로 존재하는지
확인한다(검색 전용, LLM 비용 없음). 적중한 건에만 extract_credit_facility를
실제로 호출해 추출 정확도를 별도로 집계한다(DIS는 XBRL 전용 사례로 분리,
MAR은 "미결 유지"가 정답).

실행: PYTHONPATH=<repo root> .venv/bin/python eval/recall5_pilot.py
"""

from __future__ import annotations

import json
import re
from datetime import date


def _normalize_ws(text: str) -> str:
    """HTML->text 변환이 non-breaking space(U+00A0) 등을 일반 공백으로
    정규화하지 않아, 결정적 구절의 리터럴 매칭이 깨지는 경우가 실제로
    있었다(PFE: 원문엔 있는데 literal substring만으론 못 찾음) — 공백
    종류와 무관하게 비교한다."""
    return re.sub(r"\s+", " ", text)

from app.extraction.extractor import extract_credit_facility
from app.ingestion.edgar_client import EdgarClient, Filing
from app.llm.client import get_llm_client
from app.orchestration.graph import (
    _FACILITY_DISCOVERY_QUERY,
    _INVESTIGATE_GENERIC_TOP_K,
    _INVESTIGATE_LIQUIDITY_QUERY,
    _INVESTIGATE_WINDOW_CHARS,
    _stitch_windows,
)
from app.retrieval.bm25_index import locate_sections

# investigate()가 실제로 쓰는 값 그대로 재사용 — 이 스크립트 자체에 별도
# 상수를 두면 graph.py의 상수를 바꿔도 이 평가가 갱신되지 않는 채 낡은
# 값으로 "검색 실패"를 계속 재현하는 silent bug가 된다(실제로 한 번
# 발생 — _INVESTIGATE_WINDOW_CHARS를 1500→4500으로 늘린 뒤에도 이 값을
# import하지 않고 하드코딩된 1500을 썼던 탓에 수정 효과가 전혀 반영되지
# 않은 결과를 "미해결"로 오판했었다).
TOP_K = _INVESTIGATE_GENERIC_TOP_K
WINDOW_CHARS = _INVESTIGATE_WINDOW_CHARS

# 사전 등록(eval/RECALL5_PILOT.md) — 실행 전 고정, 실행 중 바꾸지 않는다.
SAMPLE = [
    {
        "ticker": "RRX", "cik": "0000082811", "accession": "0000082811-26-000054",
        "primary_document": "rbc-20251231.htm",
        "decisive_phrase": "1,500.0 million of available borrowing capacity",
        "decisive_number": "1,500.0", "expected_usd_m": 1500.0, "xbrl_only": False,
    },
    {
        "ticker": "DUK", "cik": "0001326160", "accession": "0001326160-26-000014",
        "primary_document": "duk-20251231.htm",
        "decisive_phrase": "$7.8 billion available under its Master Credit Facility",
        "decisive_number": "7.8", "expected_usd_m": 7800.0, "xbrl_only": False,
    },
    {
        "ticker": "CHTR", "cik": "0001091667", "accession": "0001091667-26-000017",
        "primary_document": "chtr-20251231.htm",
        "decisive_phrase": "amount available under our credit facilities was approximately $4.4 billion",
        "decisive_number": "4.4", "expected_usd_m": 4400.0, "xbrl_only": False,
    },
    {
        "ticker": "DIS", "cik": "0001744489", "accession": "0001744489-25-000155",
        "primary_document": "dis-20250927.htm",
        "decisive_phrase": "LineOfCreditFacilityRemainingBorrowingCapacity",
        "decisive_number": None, "expected_usd_m": 12250.0, "xbrl_only": True,
    },
    {
        "ticker": "PFE", "cik": "0000078003", "accession": "0000078003-26-000026",
        "primary_document": "pfe-20251231.htm",
        # 원문에서 "$"와 "7.0"이 줄바꿈으로 분리돼 있어(소스 HTML 아티팩트),
        # 정규화 후에도 공백이 하나 더 들어간다 — "$" 뒤 공백을 명시해 둔다.
        "decisive_phrase": "$ 7.0 billion committed U.S. revolving credit facility",
        "decisive_number": "7.0", "expected_usd_m": 7000.0, "xbrl_only": False,
    },
    {
        "ticker": "WMB", "cik": "0000107263", "accession": "0000107263-26-000006",
        "primary_document": "wmb-20251231.htm",
        "decisive_phrase": "aggregate commitments available of $3.75 billion",
        "decisive_number": "3.75", "expected_usd_m": 3050.0, "xbrl_only": False,
    },
    {
        "ticker": "NEE", "cik": "0000753308", "accession": "0000753308-26-000015",
        "primary_document": "nee-20251231.htm",
        "decisive_phrase": "bilateral revolving credit facilities",
        "decisive_number": "2,400", "expected_usd_m": 13382.0, "xbrl_only": False,
    },
    {
        "ticker": "MAR", "cik": "0001048286", "accession": "0001048286-26-000007",
        "primary_document": "mar-20251231.htm",
        "decisive_phrase": "$4.5 billion multicurrency revolving credit agreement",
        "decisive_number": "4.5", "expected_usd_m": None, "xbrl_only": False,
    },
]


def main() -> None:
    edgar = EdgarClient()
    llm = get_llm_client()
    results = []

    for case in SAMPLE:
        ticker = case["ticker"]
        filing = Filing(
            accession=case["accession"], form="10-K", filed_at=date(2026, 1, 1),
            primary_document=case["primary_document"], cik=case["cik"],
        )
        document_text = edgar.get_filing_text(filing)

        if case["xbrl_only"]:
            results.append({
                "ticker": ticker, "recall_hit": None, "note": "XBRL 전용 — 원문 검색 대상 아님(분모 제외)",
            })
            continue

        facility_spans = locate_sections(document_text, _FACILITY_DISCOVERY_QUERY, top_k=TOP_K)
        liquidity_spans = locate_sections(document_text, _INVESTIGATE_LIQUIDITY_QUERY, top_k=TOP_K)
        spans = sorted(facility_spans + liquidity_spans, key=lambda s: s.char_offset_start)
        window_text, windows = _stitch_windows(document_text, spans, WINDOW_CHARS)

        hit = case["decisive_phrase"] in _normalize_ws(window_text)
        entry = {"ticker": ticker, "recall_hit": hit, "num_windows": len(windows)}

        if hit:
            fixture_key = None
            extraction, llm_response = extract_credit_facility(
                llm, window_text, fixture_key=fixture_key,
                target_facility_hint=None,
            )
            entry["extracted_available_amount"] = extraction.available_amount
            entry["extracted_value_status"] = extraction.value_status
            entry["extracted_facility_name"] = extraction.facility_name
            entry["cost_usd"] = llm_response.cost_usd
            if case["expected_usd_m"] is None:
                entry["extraction_correct"] = extraction.value_status == "unknown" or extraction.available_amount is None
                entry["note"] = "MAR: 미결 유지가 정답"
            else:
                got = extraction.available_amount
                entry["extraction_correct"] = (
                    got is not None and abs(got - case["expected_usd_m"]) <= max(abs(case["expected_usd_m"]), 1.0) * 0.005
                )
        results.append(entry)

    print(json.dumps(results, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()

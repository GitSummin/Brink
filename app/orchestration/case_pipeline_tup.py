"""Tupperware Brands(TUP) 전용 curated 단일 사례 파이프라인.

3번째 발행사 온보딩의 아키텍처 한계(graph.py/case_pipeline_kr.py는 발행사별로
하드코딩된 미확인 자원 목록·XBRL 태그를 쓴다)를 전면 해소하는 대신,
국도화학(case_pipeline_kr.py)·8-K 재생(replay_8k.py)과 같은 전략으로 "이
발행사의 이 사례 하나"를 위한 전용 모듈을 둔다 — 이 프로젝트가 이미 두 번
써 온 패턴이다.

실제 10-K 원문 대조로 발견한 것(2026-12-05): XBRL
`LineOfCreditFacilityRemainingBorrowingCapacity` 태그가 보고하는 $120.1M
"미사용 한도"는 원문에서 두 부분으로 나뉜다 — "$106.3 million under the
committed, secured Credit Agreement"와 "$13.8 million available under
various uncommitted lines around the world." 그런데 같은 10-K가 바로 이어서
"The Company had no availability to borrow further under its Revolver until
August 2, 2023"라고 명시한다 — 약정(Credit Agreement) 쪽 $106.3M은 코베넌트
위반으로 인출 자체가 막혀 있었다. XBRL 단일 집계값($120.1M)을 그대로
가용자원으로 쓰면 틀린다: 원문을 조사해 약정/비약정을 분리하고, 인출이
막힌 것으로 확인된 약정분은 제외해야 한다("근거 없으면 unknown, 조용히 안
채움" 원칙 — graph.py/case_pipeline_kr.py의 investigate()와 동일).

D=$709.8M(XBRL DebtCurrent)도 대조했다: 원문의 "$709.3 million of borrowings
under its Credit Agreement"(Term Loans $377.0M + Revolver $332.3M)와 다른
숫자인데, 차이($0.5M)는 같은 재무상태표 "Current debt and finance lease
obligations" 줄의 금융리스 현재분이다 — DebtCurrent가 Credit Agreement
차입금 외에 금융리스 현재분까지 포함하는, 더 포괄적인(그리고 올바른) 12개월
의무 합계라서 생기는 차이다. $709.8M을 그대로 쓰는 것이 맞다.

이 $709.8M이 "현재(current)"로 분류된 이유 자체도 특이하다: 원문의
Contractual Maturities 표는 이 금액 전체를 "2023 or on demand"로 표시한다
— 정상적인 상환 스케줄이 아니라 코베넌트 위반에 따른 상환청구(demand)
위험 때문에 현재로 재분류된 것이다. 숫자 자체(12개월 내 의무)는 맞지만,
"왜 현재인지"는 질적으로 다르다는 점을 근거에 남겨둔다.

**실제로 LLM 일반 추출을 먼저 시도했다가 바로잡은 과정도 기록**: 이
필링은 같은 "unused lines of credit" 패러그래프 근처에 서로 다른
시점(2022-12-31 / 2023-09-30 / 2023-08-02 Debt Restructuring 이후)의
가용액이 여러 개 섞여 있다("$120.1M"·"$16.3M"·"$21.0M" 등). 일반
`extract_credit_facility` LLM 호출을 그대로 썼더니 실제로 $21.0M(2023-08-02
이후, period_end와 무관한 후속 수치)을 집어 왔다 — 숫자 자체는 원문에
실재하므로 프롬프트 주입 가드는 이를 막지 못한다(가드는 "지어낸 값"만
막고, "시점이 다른 진짜 값"은 막는 설계가 아님). RRX 8-K 재생에서 "한
문장에 여러 시설이 있을 때 LLM이 엉뚱한 걸 고르는" 문제를 결정적
정규식으로 고정한 것과 동일한 조치를 여기도 적용한다 — "As of December
31, 2022"로 명시적으로 시점이 고정된 문장만 정규식으로 파싱하고, LLM은
그 정규식이 실패할 때만 폴백으로 쓴다(국도화학과 동일 아키텍처).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date

from app.extraction.extractor import extract_credit_facility
from app.extraction.guard import facility_identity_plausible, value_is_evidenced_in_text
from app.ingestion.edgar_client import EdgarClient, Filing, XbrlFact
from app.ledger.repo import insert_evidence_span
from app.llm.client import get_llm_client
from app.orchestration.concept_resolver import resolve_concept_tags
from app.orchestration.falsify import find_latest_subsequent_filing
from app.orchestration.investigation_policy import decide_continue_investigation
from app.retrieval.bm25_index import locate_sections
from app.solver.roll_forward_verification import verify_debt_rollforward

_CIK = "0001008654"  # Tupperware Brands Corp
_FILING_ACCESSION = "0001008654-23-000079"  # FY2022 10-K, filed 2023-10-13
_ORIGINAL_FILED_AT = date(2023, 10, 13)  # 위 10-K의 접수일 — falsify의 "이후" 기준점


def _resolve_d_and_cash(edgar: EdgarClient, filing: Filing) -> tuple[XbrlFact | None, XbrlFact | None]:
    """D·현금 태그를 concept_tag_candidates(고도화 1단계, 2026-12-10)에서
    confidence 순으로 시도한다 — 이 파일의 전용 _D_TAG="DebtCurrent" 하드코딩을
    걷어내고 공통경로(graph.py)와 같은 소스를 쓰게 한다. Tupperware는
    DebtCurrent가 그 목록의 세 번째 후보라 앞 두 후보는 404로 끝나지만
    (무료, 조사 아님), 그 대신 DebtCurrent를 쓰는 다른 신규 발행사가
    나타나면 전용 모듈 없이도 공통경로가 처리할 수 있다는 게 이 이전의
    요점이다 — 이 커레이티드 사례는 발행사·태그가 이미 확정돼 있으므로
    LLM 폴백(graph.py의 ingest() 참고)까지는 필요 없다."""
    d_fact = None
    for tag in resolve_concept_tags("d_current_debt", "us-gaap"):
        d_fact = edgar.get_xbrl_concept_for_filing(_CIK, tag, filing)
        if d_fact is not None:
            break
    cash_fact = None
    for tag in resolve_concept_tags("cash", "us-gaap"):
        cash_fact = edgar.get_xbrl_concept_for_filing(_CIK, tag, filing)
        if cash_fact is not None:
            break
    return d_fact, cash_fact
_FACILITY_QUERY = "unused lines of credit committed uncommitted Revolver availability"
_FACILITY_WINDOW_CHARS = 700  # 약정/비약정 분리 문장 + 인출제약 문장이 모두 들어가는 창
# LLM 폴백(고정 문장 정규식이 실패했을 때만)이 추적 대상과 다른 시설을
# 집어 오는 걸 거부 — 국도화학에서 실제로 발견된 버그(한국무역보험공사
# USD 수출보험계약을 "원화대출한도"로 잘못 집어 옴)의 Tupperware 쪽
# 일반화. 이 창(facility_window)엔 보통 한 시설만 들어오지만, 이 가드가
# 없었다는 것 자체가 이번에 발견한 공백(app.extraction.guard 참고).
_FACILITY_NAME_KEYWORDS = ("Revolver", "Revolving", "Credit Agreement")
_FALSIFY_SUBSEQUENT_FORM = "10-Q"

# 인출 제약 서술(두 필링 모두에서 확인) — "no availability to borrow
# further under its Revolver"(2022) / "...Revolver Facility"(2023, 약간
# 다른 표현) 둘 다 잡도록 "Revolver"까지만 요구.
_DRAW_RESTRICTED_RE = re.compile(r"no\s*\n?\s*availability to borrow further under its Revolver", re.IGNORECASE)

# 실제 2023 Q1/Q3 10-Q 원문으로 발견한 것(2026-12-06): 이 제약 서술은 문서
# 전체 어디서나 찾아지는 고정 문구가 아니라, "Between May and August 2023,
# the Company had no availability..."처럼 **유효 기간이 명시**돼 있을 때가
# 있다 — anchor_date(이 필링의 period_end)가 그 기간 밖이면 이 서술은 그
# 시점에는 적용되지 않는다(날짜 비교 없이 문서 전체에서 문구만 찾으면,
# "다른 시점 얘기인데 어쨘든 문서에 있으니 지금도 제약 중"이라고 과대
# 적용하는 오류가 생긴다 — tupperware_falsify_worsening_confirmed의 기존
# notes에 "이후 턴에서 정교화"로 남겨둔 지점). 유효기간이 명시돼 있으면
# anchor_date와 비교하고, 명시가 없으면(예: FY2022 10-K) 기존처럼 보수적으로
# "제약 중"으로 간주한다(날짜 미명시 쪽은 더 정교화할 근거가 아직 없음).
_DRAW_RESTRICTED_SCOPED_RE = re.compile(
    r"Between\s+(\w+)\s+and\s+(\w+)\s+(\d{4}),\s*the Company had\s*\n?\s*no\s*\n?\s*availability to borrow further under its Revolver",
    re.IGNORECASE,
)
_MONTH_NAME_TO_NUM = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}


def _is_draw_restricted_at(document_text: str, anchor_date: date) -> bool | None:
    """True=이 시점에 제약 적용(약정분 제외) / False=유효기간이 명시돼 있고
    이 시점은 그 밖(약정분도 포함) / None=제약 서술 자체를 못 찾음(근거
    없음 — 기존처럼 보수적으로 제외하되, 사유 문구는 다르게 남긴다)."""
    scoped_match = _DRAW_RESTRICTED_SCOPED_RE.search(document_text)
    if scoped_match is not None:
        start_month_name, end_month_name, year = scoped_match.groups()
        restriction_start = date(int(year), _MONTH_NAME_TO_NUM[start_month_name.lower()], 1)
        end_month = _MONTH_NAME_TO_NUM[end_month_name.lower()]
        restriction_end = (
            date(int(year), end_month + 1, 1) if end_month < 12 else date(int(year) + 1, 1, 1)
        )  # 명시된 끝 달의 말일까지 — exclusive 상한으로 계산
        return restriction_start <= anchor_date < restriction_end
    if _DRAW_RESTRICTED_RE.search(document_text) is not None:
        return True
    return None


def _build_unused_lines_pattern(anchor_date: date) -> re.Pattern:
    """특정 날짜(해당 필링의 period_end)에 명시적으로 고정된 문장만 파싱 —
    같은 문단에 다른 시점의 숫자(예: Debt Restructuring 이후 '$21.0
    million')가 섞여 있어도 걸리지 않는다(실제 LLM 호출에서 $21.0M을
    잘못 고른 사례를 재현·수정 — 모듈 docstring 참고). 두 필링에서 실제로
    관찰된 두 가지 표현("As of ..., the Company had"/"At ..., the Company
    had", "under the committed, secured ... Credit Agreement"/"of unused
    Revolver capacity")을 모두 받아들인다. "\xa0"(non-breaking space)로
    쓰여 있는 실제 HTML 변환 결과까지 \\s로 포괄."""
    month = anchor_date.strftime("%B")
    day = anchor_date.day
    year = anchor_date.year
    return re.compile(
        rf"(?:As of|At)\s+{month}\s*{day},\s*{year},?\s*the Company had\s*\$\s*([\d,.]+)\s*million of unused "
        rf"lines of credit,\s*including\s*\$\s*([\d,.]+)\s*million (?:of unused Revolver capacity|"
        rf"under the committed,?\s*secured [A-Za-z ]*Credit Agreement,?)\s*and\s*"
        rf"\$\s*([\d,.]+)\s*million available under various uncommitted lines",
        re.IGNORECASE,
    )


@dataclass
class ProvenanceItemTup:
    span_id: str
    description: str
    accession: str
    source: str  # "xbrl_tag" | "full_text"


@dataclass
class TraceStepTup:
    step: int
    stage: str
    description: str
    g_min: float | None = None
    g_max: float | None = None
    verdict: str | None = None
    evidence_span_ids: list[str] = field(default_factory=list)


@dataclass
class CaseResultTup:
    issuer_id: str
    ticker: str
    as_of: date
    tau: float
    filing_accession: str
    period_end: str
    d_value: float
    cash_value: float
    credit_line_total_xbrl: float | None  # XBRL 단일 집계값(참고용, R에 그대로 쓰지 않음)
    credit_line_available_evidenced: float | None  # 원문으로 "인출 제약 없음" 확인된 부분만
    g_min: float | None
    g_max: float | None
    verdict: str
    terminal_reason: str
    provenance: list[ProvenanceItemTup] = field(default_factory=list)
    trace: list[TraceStepTup] = field(default_factory=list)
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    model_id: str = ""
    roll_forward_verification: dict | None = None  # RRX(graph.py verify_roll_forward)와 동일한
    # 보조 체크 — 같은 issuer-agnostic 함수(verify_debt_rollforward)를 그대로 재사용한다.
    # 근거 로그 전용: 솔버 입력(d_value/cash_value/credit_line_*)이나 verdict는 바꾸지 않는다.


def _fmt(value: float | None) -> str:
    if value is None:
        return "미확인"
    return f"{value:,.1f}"


def _investigate_credit_line(
    edgar: EdgarClient, llm, filing: Filing, anchor_date: date, *,
    fixture_key: str | None, provenance: list[ProvenanceItemTup], _trace,
) -> tuple[float | None, str, object | None]:
    """원문에서 "약정/비약정 분리 + 인출 제약"을 직접 확인 — anchor_date에
    명시적으로 고정된 문장을 정규식으로 먼저 찾는다(같은 문단에 다른
    시점의 숫자가 섞여 있어도 걸리지 않도록, 모듈 docstring 참고). 정규식이
    실패할 때만 BM25+LLM 폴백으로 넘어간다(국도화학과 동일 아키텍처).
    run_tupperware_case(원 필링)와 run_tupperware_falsify(후속 필링) 양쪽에서
    공통으로 쓴다 — anchor_date만 다를 뿐 로직은 동일.

    Returns (credit_line_available_evidenced, terminal_reason, llm_response).
    """
    document_text = edgar.get_filing_text(filing)
    content_hash = hashlib.sha256(document_text.encode("utf-8")).hexdigest()
    credit_line_available_evidenced: float | None = None
    terminal_reason = "verdict_stable"
    llm_response = None
    unused_lines_re = _build_unused_lines_pattern(anchor_date)
    regex_match = unused_lines_re.search(document_text)

    if regex_match is not None:
        total_str, committed_str, uncommitted_str = regex_match.groups()
        uncommitted_amount = float(uncommitted_str.replace(",", ""))
        total_amount = float(total_str.replace(",", ""))
        draw_restricted = _is_draw_restricted_at(document_text, anchor_date)

        span_start = regex_match.start()
        span_end = min(regex_match.end() + 300, len(document_text))
        span_text = document_text[span_start:span_end]
        span_id = insert_evidence_span(
            issuer_id=_CIK, source_system="SEC_EDGAR", accession_number=filing.accession,
            form_type=filing.form, filed_at=filing.filed_at, document_path=edgar.document_url(filing),
            content_hash=content_hash, char_offset_start=span_start, char_offset_end=span_end,
            text_snippet=span_text, extraction_method="regex_row_parse",
        )
        provenance.append(ProvenanceItemTup(span_id=span_id, description=f"신용한도 약정/비약정 분리 원문({anchor_date} 고정 문장, 코드 계산)", accession=filing.accession, source="full_text"))

        if draw_restricted is False:
            credit_line_available_evidenced = total_amount
            reason = f"같은 공시가 이 시점({anchor_date})은 인출 제약의 명시된 유효기간 밖이라고 확인해 약정분도 포함"
            reflected = f"{total_str}(약정 {committed_str} + 비약정 {uncommitted_str}) 전액"
        else:
            credit_line_available_evidenced = uncommitted_amount
            reason = (
                "같은 공시가 '약정(Credit Agreement) 측은 인출 불가(no availability to borrow further)'를 명시해 약정분을 제외"
                if draw_restricted else "인출 제약 서술을 찾지 못해 약정분은 보수적으로 제외"
            )
            reflected = f"비약정 {uncommitted_str}만"
        _trace(
            "investigate",
            f"원문 코드 파싱({anchor_date}): 미사용 한도 {total_str}(약정 {committed_str} + 비약정 {uncommitted_str}) — "
            f"{reason}, {reflected} 가용자원으로 반영",
            evidence_span_ids=[span_id],
        )
    else:
        spans = locate_sections(document_text, _FACILITY_QUERY, top_k=1)
        if not spans:
            terminal_reason = "evidence_exhausted"
            _trace("investigate", "원문에서 신용한도 가용 여부 관련 근거를 찾지 못함 — 미확인으로 유지")
        else:
            best_span = spans[0]
            window_end = min(best_span.char_offset_start + _FACILITY_WINDOW_CHARS, len(document_text))
            facility_window = document_text[best_span.char_offset_start : window_end]
            span_id = insert_evidence_span(
                issuer_id=_CIK, source_system="SEC_EDGAR", accession_number=filing.accession,
                form_type=filing.form, filed_at=filing.filed_at, document_path=edgar.document_url(filing),
                content_hash=content_hash, char_offset_start=best_span.char_offset_start,
                char_offset_end=window_end, text_snippet=facility_window, extraction_method="full_text",
            )
            provenance.append(ProvenanceItemTup(span_id=span_id, description="신용한도 가용액 원문(LLM 폴백 — 고정 문장 정규식 실패)", accession=filing.accession, source="full_text"))

            extraction, llm_response = extract_credit_facility(llm, facility_window, fixture_key=fixture_key)
            injected = (
                extraction.value_status != "unknown" and extraction.available_amount is not None
                and not value_is_evidenced_in_text(extraction.available_amount, facility_window)
            )
            wrong_facility = not facility_identity_plausible(
                extraction.facility_name, extraction.currency,
                expected_currency="USD", name_keywords=_FACILITY_NAME_KEYWORDS,
            )
            if extraction.value_status == "unknown" or extraction.available_amount is None:
                terminal_reason = "evidence_exhausted"
                _trace("investigate", "조사했으나 가용액을 특정하지 못함(value_status=unknown) — 미확인 유지", evidence_span_ids=[span_id])
            elif injected:
                terminal_reason = "evidence_exhausted"
                _trace(
                    "investigate",
                    f"추출값 {extraction.available_amount:,.1f}이 원문 스팬에서 확인되지 않아 거부(프롬프트 주입 의심) — 미확인 유지",
                    evidence_span_ids=[span_id],
                )
            elif wrong_facility:
                terminal_reason = "evidence_exhausted"
                _trace(
                    "investigate",
                    f"추출된 약정('{extraction.facility_name}', 통화 {extraction.currency})이 추적 대상(Revolver/Credit Agreement)과"
                    " 다른 시설로 판단해 거부 — 통화·시설명 불일치, 미확인 유지",
                    evidence_span_ids=[span_id],
                )
            else:
                credit_line_available_evidenced = extraction.available_amount
                _trace(
                    "investigate",
                    f"LLM 폴백으로 가용액 {extraction.available_amount:,.1f} 확인(신뢰도 {extraction.confidence}) — "
                    "⚠ 고정 문장 정규식이 실패해 폴백 경로를 탔으므로, 시점 혼동 위험이 regex 경로보다 높음",
                    evidence_span_ids=[span_id],
                )

    return credit_line_available_evidenced, terminal_reason, llm_response


def run_tupperware_case(
    as_of: date, tau: float = 0.0, *, fixture_key: str | None = None, edgar_client: EdgarClient | None = None,
) -> CaseResultTup:
    edgar = edgar_client or EdgarClient()
    if fixture_key is not None:
        from app.llm.fixture_client import FixtureLLMClient

        llm = FixtureLLMClient()
    else:
        llm = get_llm_client()

    provenance: list[ProvenanceItemTup] = []
    trace: list[TraceStepTup] = []
    llm_response = None

    def _trace(stage: str, description: str, **kw) -> None:
        trace.append(TraceStepTup(step=len(trace) + 1, stage=stage, description=description, **kw))

    # --- 1. 수집 (ingest): D·현금은 둘 다 XBRL 구조화 태그 — 조사 불필요 ---
    # 2026-12-07 상세 점검으로 발견: 이 커레이티드 사례는 as_of를 자유
    # 입력으로 받는 공개 API(POST /api/cases/tup/run)로 재실행되는데, as_of가
    # 이 10-K 자신의 접수일(2023-10-13)보다 이르면 get_filings의 point-in-
    # time 필터가 이 accession 자체를 제외해 next()가 기본값 없이 바로
    # StopIteration으로 죽었다 — 이 함수 안의 다른 모든 실패(예: 바로 아래
    # XBRL 태그 누락)처럼 명확한 ValueError로 바꾼다(API 계층이 이미
    # ValueError를 422로 받아 처리하므로 그대로 안전해짐).
    filing = next(
        (f for f in edgar.get_filings(_CIK, as_of, "10-K") if f.accession == _FILING_ACCESSION), None,
    )
    if filing is None:
        raise ValueError(
            f"as_of({as_of})가 이 사례의 10-K 접수일(2023-10-13)보다 이릅니다 — "
            f"그 이전 시점에는 이 accession({_FILING_ACCESSION})이 조회되지 않습니다."
        )
    d_fact, cash_fact = _resolve_d_and_cash(edgar, filing)
    if d_fact is None or cash_fact is None:
        raise ValueError(f"필요한 XBRL 태그 누락: D={d_fact}, 현금={cash_fact}")

    def _fact_hash(tag: str, value: float) -> str:
        return hashlib.sha256(f"{tag}|{value}|{filing.accession}".encode("utf-8")).hexdigest()

    def _span_for_fact(tag: str, fact, description: str) -> str:
        span_id = insert_evidence_span(
            issuer_id=_CIK, source_system="SEC_EDGAR", accession_number=filing.accession,
            form_type=filing.form, filed_at=fact.filed_at, period_of_report=fact.period_end,
            document_path=edgar.document_url(filing), content_hash=_fact_hash(tag, fact.value),
            xbrl_tag=tag, extraction_method="xbrl_tag",
            text_snippet=f"{tag}={fact.value:,.0f} {fact.unit}",
        )
        provenance.append(ProvenanceItemTup(span_id=span_id, description=description, accession=filing.accession, source="xbrl_tag"))
        return span_id

    _span_for_fact(d_fact.tag, d_fact, "12개월 내 상환 의무(DebtCurrent, Credit Agreement 차입금+금융리스 현재분)")
    _span_for_fact(cash_fact.tag, cash_fact, "현금및현금성자산")

    d_value = d_fact.value / 1_000_000
    cash_value = cash_fact.value / 1_000_000
    period_end = cash_fact.period_end.isoformat()
    _trace("ingest", f"D={_fmt(d_value)}, 현금={_fmt(cash_value)} (XBRL 구조화 태그, 기준일 {period_end}) — 신용한도 가용 여부 아직 미확인")

    # --- 2. 조사: 원문에서 "약정/비약정 분리 + 인출 제약"을 직접 확인 ---
    anchor_date = cash_fact.period_end  # 이 필링 자신의 기준일
    credit_line_available_evidenced, terminal_reason, llm_response = _investigate_credit_line(
        edgar, llm, filing, anchor_date, fixture_key=fixture_key, provenance=provenance, _trace=_trace,
    )

    # --- 3. 산출 ---
    # 실제로 발견한 버그(2026-12-06): credit_line_available_evidenced가
    # None(근거 소진)일 때도 r_known에 0.0을 더해 unknowns=[]로 풀면, 그
    # 미확인 변수를 "확정적으로 $0"이라고 가정한 것과 같아져 g_min==g_max
    # (가짜 확정 포인트)가 나온다 — "근거 없으면 unknown(상한 없음)" 원칙을
    # RRX·국도화학과 다르게 어기고 있었다. 기존 테스트(test_tupperware_
    # falls_back_when_fixed_sentence_not_found_and_no_other_evidence)는
    # credit_line_available_evidenced is None만 확인하고 g_min/g_max는
    # 검증하지 않아 이 버그를 못 잡았다. RRX·국도화학과 같은 공통 함수
    # (investigation_policy.decide_continue_investigation)로 통일해 수정.
    resolved = {} if credit_line_available_evidenced is None else {"credit_line_availability": credit_line_available_evidenced}
    remaining = [] if credit_line_available_evidenced is not None else ["credit_line_availability"]
    decision = decide_continue_investigation(d_value, cash_value, resolved, remaining, tau)
    r_known_desc = _fmt(cash_value + credit_line_available_evidenced) if credit_line_available_evidenced is not None else "미확정(가용신용한도 미확인)"
    _trace(
        "terminal",
        f"최종 판정: {decision.verdict} (종료 사유: {terminal_reason}) — "
        f"R={r_known_desc}(현금 {_fmt(cash_value)} + 가용신용한도 {_fmt(credit_line_available_evidenced)})",
        g_min=decision.g_min, g_max=decision.g_max, verdict=decision.verdict,
    )

    # 부채 증감 검증 — RRX(graph.py:verify_roll_forward)와 같은 issuer-agnostic
    # 함수를 그대로 재사용한다(시장별 지원 확대, 2026-12-09). 근거 로그
    # 전용이라 위 decision/g_min/g_max/verdict는 전혀 바꾸지 않는다. graph.py
    # 와 동일하게 예외를 "검증 불가"로 흡수한다 — 이 보조 체크의 실패가
    # 핵심 판정 흐름(또는 이 함수를 부분 fake로 테스트하는 기존 코드)을
    # 절대 깨지 않아야 하기 때문.
    try:
        rf_result = verify_debt_rollforward(edgar, llm, _CIK, filing, fixture_key=fixture_key and f"{fixture_key}_rollforward")
        roll_forward_verification = {
            "classification": rf_result.classification, "epsilon": rf_result.epsilon,
            "pct_of_beginning": rf_result.pct_of_beginning, "debt_scope": rf_result.debt_scope,
            "source": rf_result.source, "reasons": rf_result.reasons,
            "basis": [{"label": b.label, "value": b.value, "period_end": b.period_end.isoformat() if b.period_end else None} for b in rf_result.basis],
            "tool_calls": 1, "llm_calls": rf_result.llm_calls, "cost_usd": rf_result.cost_usd,
        }
        rf_label = {"match": "일치", "mismatch": "불일치", "verification_impossible": "검증 불가"}[rf_result.classification]
        _trace("verify_roll_forward", f"부채 증감 검증[{rf_label}] 비교 범위: {rf_result.debt_scope}")
    except Exception as exc:  # noqa: BLE001 — 근거 로그 전용 보조 체크, 케이스 전체를 실패시키지 않음
        roll_forward_verification = {
            "classification": "verification_impossible", "epsilon": None, "pct_of_beginning": None,
            "debt_scope": "확인 안 됨", "source": "error", "reasons": [f"조회 오류로 검증 미완료: {exc}"], "basis": [],
            "tool_calls": 1, "llm_calls": 0, "cost_usd": 0.0,
        }
        _trace("verify_roll_forward", f"부채 증감 검증 조회 오류: {exc}")

    return CaseResultTup(
        issuer_id=_CIK, ticker="TUP", as_of=as_of, tau=tau, filing_accession=filing.accession,
        period_end=period_end, d_value=d_value, cash_value=cash_value,
        credit_line_total_xbrl=120.1, credit_line_available_evidenced=credit_line_available_evidenced,
        g_min=decision.g_min, g_max=decision.g_max, verdict=decision.verdict, terminal_reason=terminal_reason,
        provenance=provenance, trace=trace,
        cost_usd=llm_response.cost_usd if llm_response else 0.0,
        input_tokens=llm_response.input_tokens if llm_response else 0,
        output_tokens=llm_response.output_tokens if llm_response else 0,
        model_id=llm_response.model_id if llm_response else "",
        roll_forward_verification=roll_forward_verification,
    )


@dataclass
class FalsifyResultTup:
    falsification_status: str  # "passed" | "incomplete_evidence_error" (RRX의 graph.py falsify_conclusion과 동일 어휘)
    subsequent_filing_accession: str | None
    subsequent_filing_filed_at: str | None
    subsequent_filing_primary_document: str | None  # 원문 링크 구성용 — 프런트가 문서명을 하드코딩하지 않도록
    subsequent_period_end: str | None
    d_value: float | None
    cash_value: float | None
    credit_line_available_evidenced: float | None
    g_min: float | None
    g_max: float | None
    verdict: str | None
    trace: list[TraceStepTup] = field(default_factory=list)
    cost_usd: float = 0.0


def run_tupperware_falsify(
    case_result: CaseResultTup, as_of: date, *, fixture_key: str | None = None, edgar_client: EdgarClient | None = None,
) -> FalsifyResultTup:
    """falsify_conclusion(Pillar C-2)을 Tupperware에 연결 — RRX의
    graph.py와 **같은 공통 함수** `app.orchestration.falsify.
    find_latest_subsequent_filing`을 그대로 재사용한다(EDGAR 기반이라
    발행사별 수정이 전혀 필요 없었다). 찾은 후속 10-Q에 D/현금 XBRL +
    신용한도 원문 조사(_investigate_credit_line, run_tupperware_case와
    동일 함수)를 그대로 적용해 재계산한다.

    실제로 Q3 2023 10-Q(접수 2024-03-29, 세 분기치를 한꺼번에 지연 접수 —
    그 자체가 또 다른 distress 신호)가 존재함을 확인했다: D 709.8→773.4
    (악화), 현금 110.1→122.7, 신용한도 14.6(약정 13.6+비약정 1.0, 이번엔
    Forbearance Agreement가 '$36.4M까지는 인출 허용'이라고 명시해 약정분도
    포함) — G=585.9→636.1로 악화, 판정(부족확정)은 유지. "반증"이
    실제로는 "악화를 재확인"하는 방향으로 작동하는 real 사례다.

    ⚠ 개념적 차이 기록: RRX의 graph.py falsify_conclusion은 D·현금을 원
    필링 값으로 **고정**하고 리볼버 가용액 하나만 후속 필링에서 재확인한다
    ("같은 12개월 창에 대해 그 자원만 새 근거가 나왔는가"). 여기서는 D·
    현금도 후속 필링에서 **다시 조회**한다 — Tupperware의 DebtCurrent는
    RRX의 만기 스케줄 태그와 달리 매 결산일마다 코베넌트 상태에 따라
    재분류되는 동적인 수치라 원 필링 값을 그대로 고정하는 게 의미가 없기
    때문이다(실제로 D 자체가 709.8→773.4로 변했다). 그래서 이 함수는
    "같은 자원의 후속 근거 재확인"보다 "후속 시점 전체 재산출"에 가깝다
    — 재사용한 공통 함수(find_latest_subsequent_filing)는 같지만, 그
    위에서 하는 일의 범위는 RRX보다 넓다는 점을 남겨둔다."""
    edgar = edgar_client or EdgarClient()
    if fixture_key is not None:
        from app.llm.fixture_client import FixtureLLMClient

        llm = FixtureLLMClient()
    else:
        llm = get_llm_client()

    trace: list[TraceStepTup] = []

    def _trace(stage: str, description: str, **kw) -> None:
        trace.append(TraceStepTup(step=len(trace) + 1, stage=stage, description=description, **kw))

    try:
        candidate = find_latest_subsequent_filing(
            edgar, _CIK, as_of, _ORIGINAL_FILED_AT, form=_FALSIFY_SUBSEQUENT_FORM,
        )
    except Exception as exc:  # noqa: BLE001 — 조회 실패는 "미검증", 크래시 아님
        _trace("falsify_conclusion", f"조회 오류로 반증 탐색 미완료: {exc} (기존 잠정 판정 유지, 미검증 표시)")
        return FalsifyResultTup(
            falsification_status="incomplete_evidence_error",
            subsequent_filing_accession=None, subsequent_filing_filed_at=None,
            subsequent_filing_primary_document=None, subsequent_period_end=None,
            d_value=None, cash_value=None, credit_line_available_evidenced=None,
            g_min=None, g_max=None, verdict=None, trace=trace,
        )

    if candidate is None:
        _trace("falsify_conclusion", f"as_of({as_of}) 이전에 접수된 후속 {_FALSIFY_SUBSEQUENT_FORM} 없음 — 반증 대상 없이 판정 유지")
        return FalsifyResultTup(
            falsification_status="passed",
            subsequent_filing_accession=None, subsequent_filing_filed_at=None,
            subsequent_filing_primary_document=None, subsequent_period_end=None,
            d_value=None, cash_value=None, credit_line_available_evidenced=None,
            g_min=None, g_max=None, verdict=None, trace=trace,
        )

    d_fact, cash_fact = _resolve_d_and_cash(edgar, candidate)
    if d_fact is None or cash_fact is None:
        _trace("falsify_conclusion", f"'{candidate.form} {candidate.filed_at}'({candidate.accession}) 확인했으나 D/현금 XBRL을 찾지 못함 — 미검증 유지")
        return FalsifyResultTup(
            falsification_status="incomplete_evidence_error",
            subsequent_filing_accession=candidate.accession, subsequent_filing_filed_at=candidate.filed_at.isoformat(),
            subsequent_filing_primary_document=candidate.primary_document, subsequent_period_end=None,
            d_value=None, cash_value=None, credit_line_available_evidenced=None,
            g_min=None, g_max=None, verdict=None, trace=trace,
        )

    d_value = d_fact.value / 1_000_000
    cash_value = cash_fact.value / 1_000_000
    anchor_date = cash_fact.period_end
    _trace(
        "falsify_conclusion",
        f"'{candidate.form} {candidate.filed_at}'({candidate.accession}) 확인 — 기준일 {anchor_date}로 D={_fmt(d_value)}, 현금={_fmt(cash_value)} 재조회",
    )

    provenance: list[ProvenanceItemTup] = []
    credit_line_available_evidenced, _terminal_reason, llm_response = _investigate_credit_line(
        edgar, llm, candidate, anchor_date, fixture_key=fixture_key, provenance=provenance, _trace=_trace,
    )

    # 같은 공통 함수로 통일(위 run_tupperware_case와 동일한 버그·수정 — 모듈
    # docstring 참고): credit_line_available_evidenced가 None이면 미확인
    # 변수를 상한 없이 둔다(확정적 $0 가정 금지).
    resolved = {} if credit_line_available_evidenced is None else {"credit_line_availability": credit_line_available_evidenced}
    remaining = [] if credit_line_available_evidenced is not None else ["credit_line_availability"]
    decision = decide_continue_investigation(d_value, cash_value, resolved, remaining, case_result.tau)
    _trace(
        "falsify_conclusion",
        f"재계산: G_max {_fmt(case_result.g_max)} → {_fmt(decision.g_max)}, "
        f"판정 {case_result.verdict} → {decision.verdict}",
        g_min=decision.g_min, g_max=decision.g_max, verdict=decision.verdict,
    )

    return FalsifyResultTup(
        falsification_status="passed",
        subsequent_filing_accession=candidate.accession, subsequent_filing_filed_at=candidate.filed_at.isoformat(),
        subsequent_filing_primary_document=candidate.primary_document,
        subsequent_period_end=anchor_date.isoformat(), d_value=d_value, cash_value=cash_value,
        credit_line_available_evidenced=credit_line_available_evidenced,
        g_min=decision.g_min, g_max=decision.g_max, verdict=decision.verdict, trace=trace,
        cost_usd=llm_response.cost_usd if llm_response else 0.0,
    )


# --- 8-K 재생(Pillar C-3) — Debt Restructuring Agreement, 2023-08-02 체결 ---

_BEFORE_10Q_FILING = Filing(
    accession="0001008654-22-000059", form="10-Q", filed_at=date(2022, 11, 2),
    primary_document="tup-20220924.htm", cik=_CIK, report_date=date(2022, 9, 24),
)
_RESTRUCTURING_8K_FILING = Filing(
    accession="0001008654-23-000062", form="8-K", filed_at=date(2023, 8, 3),
    primary_document="tup-20230802.htm", cik=_CIK, report_date=date(2023, 8, 2),
)
_8K_EXTRACTION_QUERY = "Debt Restructuring Agreement revolving borrowing capacity Global Tranche Revolving Commitments"
_8K_WINDOW_CHARS = 900
# "즉시 가용액"과 "신규 약정 한도"는 이 8-K의 서로 다른 섹션(Introduction
# vs Item 1.01)에 2,600자 이상 떨어져 있어 한 BM25 창으로 둘 다 못 잡는다
# — 실제로 LLM 윈도우 추출이 가용액을 놓치는 것을 확인했다(모듈 docstring
# 참고). 가용액 쪽은 Introduction의 고정 문구를 정규식으로 직접 뽑는다.
_IMMEDIATE_ACCESS_RE = re.compile(
    r"immediate access to revolving borrowing capacity of approximately\s*\$\s*([\d.]+)\s*million", re.IGNORECASE,
)


@dataclass
class TupperwareReplay8KResult:
    """RRX의 replay_8k.py와 같은 "접수 전/후" 비교 패턴이지만, Tupperware는
    접수 전의 마지막 정기공시(2022년 Q3 10-Q, 접수 2022-11-02)와 이 8-K
    사이에 10개월의 지연접수 공백이 있어 **그 시점 D·현금을 재구성할 수
    없다**(아래 missing_inputs 참고) — 그래서 G 전체를 계산하지 않고,
    신용시설 조건 변화만 비교한다(사용자 요청)."""

    before_committed: float | None
    before_available: float | None  # 비약정 + 약정(제약 서술 없음 — 아래 참고)
    before_period_end: str
    before_accession: str
    before_filed_at: str
    after_committed: float | None  # Global Tranche Revolving Commitments
    after_available: float | None  # "immediate access to ... approximately $21 million" — 원문이 직접 명시한 가용액(가정 아님)
    after_accession: str
    after_filed_at: str
    other_terms_changed: list[str]  # 상환 일정·상각 등 — 가용액 비교와 별개로 원문이 명시한 변화
    missing_inputs: list[str]
    provenance: list[ProvenanceItemTup] = field(default_factory=list)
    trace: list[TraceStepTup] = field(default_factory=list)
    cost_usd: float = 0.0


def run_tupperware_8k_replay(*, fixture_key: str | None = None, edgar_client: EdgarClient | None = None) -> TupperwareReplay8KResult:
    """실제 재조정 공시(Debt Restructuring Agreement, 2023-08-02 체결, 8-K
    접수 2023-08-03) 전후를 비교한다.

    **접수 전**: 2022년 Q3 10-Q(접수 2022-11-02, 기준일 2022-09-24) — 이
    8-K 이전의 **마지막 정기공시**다. 원문: "$135.1(135.3) million of unused
    lines of credit, including $131.3 million under the committed, secured
    Credit Agreement, and $4.0 million available under various uncommitted
    lines" — 인출 제약 서술 없음(이 시점엔 아직 코베넌트 위반으로 인출이
    막히기 전).

    **접수 후**: 이 8-K 자체 — "Global Tranche Revolving Commitments in an
    aggregate amount equal to $38,375,527.10"(신규 약정 한도, 기존보다
    대폭 축소)과 "immediate access to revolving borrowing capacity of
    approximately $21 million"(원문이 **직접 명시한 가용액** — RRX의 8-K
    처럼 "약정액만 공시, 가용 여부 불명"이 아니라 이번엔 가용액 자체가
    원문에 있음). 상환 일정 연장(~$348M을 2027년으로 연장, PIK 이자)·상각
    감축(~$55M)도 같은 문단에 명시 — 신용시설 가용액과는 별개로 기록.

    **부족한 입력**: 2023년 Q1·Q2 10-Q가 지연 접수(2024년에야 제출)라, 이
    8-K 시점(2023-08) 자체의 D·현금은 재구성할 수 없다. 2022 Q3 10-Q의
    D=$13.0M·현금=$102.9M을 그대로 쓰면 틀린다 — 이 D는 아직 코베넌트
    위반에 따른 현재 재분류(나중에 D=$709.8M으로 급증) 전의 수치라 당시
    실제 위험을 심하게 과소평가한다. 그래서 G를 계산하지 않고 missing_inputs
    에 이 사실을 명시한다(사용자 요청: "입력이 부족하면 조건 변화까지만
    비교하고 부족한 입력을 기록")."""
    edgar = edgar_client or EdgarClient()
    if fixture_key is not None:
        from app.llm.fixture_client import FixtureLLMClient

        llm = FixtureLLMClient()
    else:
        llm = get_llm_client()

    provenance: list[ProvenanceItemTup] = []
    trace: list[TraceStepTup] = []

    def _trace(stage: str, description: str, **kw) -> None:
        trace.append(TraceStepTup(step=len(trace) + 1, stage=stage, description=description, **kw))

    # --- 접수 전: 마지막 정기공시(2022 Q3 10-Q)의 신용시설 조건 ---
    before_text = edgar.get_filing_text(_BEFORE_10Q_FILING)
    before_pattern = _build_unused_lines_pattern(_BEFORE_10Q_FILING.report_date)
    before_match = before_pattern.search(before_text)
    if before_match is None:
        raise ValueError("접수 전(2022 Q3 10-Q) 원문에서 신용한도 문장을 찾지 못함 — 고정 정규식 재확인 필요")
    before_total_str, before_committed_str, before_uncommitted_str = before_match.groups()
    before_committed = float(before_committed_str.replace(",", ""))
    before_uncommitted = float(before_uncommitted_str.replace(",", ""))
    before_available = before_committed + before_uncommitted  # 이 시점엔 인출 제약 서술 없음 — 약정분도 가용으로 봄
    before_span_start = before_match.start()
    before_span_end = min(before_match.end() + 50, len(before_text))
    before_span_id = insert_evidence_span(
        issuer_id=_CIK, source_system="SEC_EDGAR", accession_number=_BEFORE_10Q_FILING.accession,
        form_type=_BEFORE_10Q_FILING.form, filed_at=_BEFORE_10Q_FILING.filed_at,
        document_path=edgar.document_url(_BEFORE_10Q_FILING), content_hash=hashlib.sha256(before_text.encode()).hexdigest(),
        char_offset_start=before_span_start, char_offset_end=before_span_end,
        text_snippet=before_text[before_span_start:before_span_end], extraction_method="regex_row_parse",
    )
    provenance.append(ProvenanceItemTup(span_id=before_span_id, description="신용한도(접수 전, 2022 Q3 10-Q, 고정 문장)", accession=_BEFORE_10Q_FILING.accession, source="full_text"))
    _trace(
        "replay_8k",
        f"접수 전(2022 Q3 10-Q, {_BEFORE_10Q_FILING.filed_at}): 미사용 한도 {before_total_str}"
        f"(약정 {before_committed_str}+비약정 {before_uncommitted_str}) — 인출 제약 서술 없음",
        evidence_span_ids=[before_span_id],
    )

    # --- 접수 후: 이 8-K 자체 ---
    after_text = edgar.get_filing_text(_RESTRUCTURING_8K_FILING)
    content_hash = hashlib.sha256(after_text.encode()).hexdigest()
    spans = locate_sections(after_text, _8K_EXTRACTION_QUERY, top_k=1)
    if not spans:
        raise ValueError("접수 후(8-K) 원문에서 재조정 관련 근거를 찾지 못함")
    best_span = spans[0]
    window_end = min(best_span.char_offset_start + _8K_WINDOW_CHARS, len(after_text))
    after_window = after_text[best_span.char_offset_start:window_end]
    after_span_id = insert_evidence_span(
        issuer_id=_CIK, source_system="SEC_EDGAR", accession_number=_RESTRUCTURING_8K_FILING.accession,
        form_type=_RESTRUCTURING_8K_FILING.form, filed_at=_RESTRUCTURING_8K_FILING.filed_at,
        document_path=edgar.document_url(_RESTRUCTURING_8K_FILING), content_hash=content_hash,
        char_offset_start=best_span.char_offset_start, char_offset_end=window_end,
        text_snippet=after_window, extraction_method="full_text",
    )
    provenance.append(ProvenanceItemTup(span_id=after_span_id, description="재조정 조건(접수 후, 8-K 원문)", accession=_RESTRUCTURING_8K_FILING.accession, source="full_text"))

    extraction, llm_response = extract_credit_facility(llm, after_window, fixture_key=fixture_key)
    # LLM은 원문과 같은 스케일(원 달러, "$38,375,527.10")로 반환한다 —
    # before와 같은 백만달러 단위로 맞춘다(RRX의 replay_8k.py와 동일 관례).
    after_committed = extraction.committed_amount / 1_000_000 if extraction.committed_amount is not None else None
    if after_committed is not None and not value_is_evidenced_in_text(extraction.committed_amount, after_window):
        _trace("replay_8k", f"추출된 committed_amount={extraction.committed_amount:,.1f}이 원문 스팬에서 확인되지 않아 거부(프롬프트 주입 의심)")
        after_committed = None

    # 즉시 가용액은 LLM 윈도우가 아니라 Introduction의 고정 문구를 정규식으로
    # 직접 뽑는다(모듈 docstring의 실제 발견 — 두 수치가 섹션이 달라 한
    # 윈도우로 LLM이 못 찾았던 것을 재현·수정).
    access_match = _IMMEDIATE_ACCESS_RE.search(after_text)
    after_available = float(access_match.group(1)) if access_match else None
    if after_available is not None:
        access_span_start = access_match.start()
        access_span_end = min(access_match.end() + 20, len(after_text))
        access_span_id = insert_evidence_span(
            issuer_id=_CIK, source_system="SEC_EDGAR", accession_number=_RESTRUCTURING_8K_FILING.accession,
            form_type=_RESTRUCTURING_8K_FILING.form, filed_at=_RESTRUCTURING_8K_FILING.filed_at,
            document_path=edgar.document_url(_RESTRUCTURING_8K_FILING), content_hash=content_hash,
            char_offset_start=access_span_start, char_offset_end=access_span_end,
            text_snippet=after_text[access_span_start:access_span_end], extraction_method="regex_row_parse",
        )
        provenance.append(ProvenanceItemTup(span_id=access_span_id, description="즉시 가용액(접수 후, 8-K Introduction, 고정 문구)", accession=_RESTRUCTURING_8K_FILING.accession, source="full_text"))

    _trace(
        "replay_8k",
        f"접수 후(8-K, {_RESTRUCTURING_8K_FILING.filed_at}): 신규 약정 한도 {_fmt(after_committed)}, "
        f"즉시 가용액 {_fmt(after_available)}(원문이 직접 명시 — 가정 아님, Introduction 별도 문장)",
        evidence_span_ids=[after_span_id] + ([access_span_id] if after_available is not None else []),
    )

    other_terms_changed = [
        "상환 일정: 원금·재배분 이자 약 $348M을 FY2027로 연장(PIK 이자 적용)",
        "상각 감축: FY2025까지 상각 납부액 약 $55M 감소",
        "코베넌트 위반에 대한 포기(waiver) — Existing Credit Agreement의 기존 디폴트 사유 해소",
    ]
    missing_inputs = [
        "D(12개월 내 상환 의무)·현금 — 이 8-K 시점(2023-08) 자체의 값은 재구성 불가: "
        "2023 Q1·Q2 10-Q가 지연 접수(2024-03-29)라 이 시점엔 공개된 적이 없었음. "
        "2022 Q3 10-Q의 D=$13.0M·현금=$102.9M은 코베넌트 위반 재분류 이전 수치라 "
        "당시 실제 위험(이후 D=$709.8M으로 급증)을 심하게 과소평가하므로 사용하지 않음.",
    ]
    _trace("replay_8k", "G 미계산 — D·현금 입력 부족(위 missing_inputs). 신용시설 조건 변화만 비교.")

    return TupperwareReplay8KResult(
        before_committed=before_committed, before_available=before_available,
        before_period_end=_BEFORE_10Q_FILING.report_date.isoformat(), before_accession=_BEFORE_10Q_FILING.accession,
        before_filed_at=_BEFORE_10Q_FILING.filed_at.isoformat(),
        after_committed=after_committed, after_available=after_available,
        after_accession=_RESTRUCTURING_8K_FILING.accession, after_filed_at=_RESTRUCTURING_8K_FILING.filed_at.isoformat(),
        other_terms_changed=other_terms_changed, missing_inputs=missing_inputs,
        provenance=provenance, trace=trace, cost_usd=llm_response.cost_usd,
    )

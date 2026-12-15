"""Phase 2 investigation engine: 수집 → 검증 → (미결 시) 조사 대상 선택 →
조사 → 재계산 → 보고.

Still a plain Python function, not yet a LangGraph graph — the conditional
branching, budget gating, and per-step trace below are exactly the node/edge
contract the LangGraph StateGraph will wrap next (same stage functions, same
state shape); this file proves the loop logic end-to-end against live SEC
EDGAR data before adding that framework layer.

Scope decision (non-circular prior): the credit facility starts as a
genuinely UNBOUNDED unknown (`UnknownVar(upper=None)`), not a value defaulted
to 0 or capped at some number inferred from the answer we're about to find —
nothing in this filing's XBRL discloses a cap. `solve_bounds` reports the
honest result of that: g_min = -inf (no finite worst-case can be established
yet), g_max = a real finite number (assuming zero benefit from the
facility). Only once investigation produces a *validated* FinancialObject
(provenance-enforced, see extraction/schemas.py) does the facility's value
replace the unknown and get folded into R — never before.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date

from app.extraction.extractor import extract_credit_facility
from app.extraction.guard import value_is_evidenced_in_text
from app.extraction.schemas import FinancialObject
from app.ingestion.edgar_client import EdgarClient, XbrlFact
from app.ledger.repo import insert_evidence_span, insert_financial_object
from app.llm.client import get_llm_client
from app.orchestration.budget import BudgetState
from app.retrieval.bm25_index import locate_sections
from app.solver.constraints import check_measurement_basis
from app.solver.milp import UnknownVar, classify_verdict, solve_bounds

_MATURITY_TAG = "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths"
_BALANCE_SHEET_CURRENT_TAG = "LongTermDebtCurrent"
_CASH_TAG = "CashAndCashEquivalentsAtCarryingValue"
_FACILITY_QUERY = "revolving credit facility available borrowing capacity undrawn"
_FACILITY_UNKNOWN_NAME = "credit_facility_availability"


@dataclass
class ProvenanceItem:
    span_id: str
    description: str
    accession: str
    source: str  # "xbrl_tag" | "full_text"


@dataclass
class TraceStep:
    """One row of the execution log (사용자 요청: 조사 전후 범위와 선택한
    도구·근거를 실행 로그에 남길 것). Mirrors what the Phase 2+ SSE trace
    viewer will stream live."""

    step: int
    stage: str  # "ingest" | "check_constraints" | "initial_solve" | "rank_unknowns"
    #            | "investigate" | "recompute" | "terminal"
    description: str
    g_min: float | None = None
    g_max: float | None = None
    verdict: str | None = None
    evidence_span_ids: list[str] = field(default_factory=list)


@dataclass
class CaseResult:
    issuer_id: str
    ticker: str
    as_of: date
    tau: float
    filing_accession: str
    d_value: float
    r_known: float
    g_min: float | None
    g_max: float | None
    verdict: str
    terminal_reason: str  # "verdict_stable" | "evidence_exhausted" | "budget_exhausted" | "infeasible"
    constraint_flags: list[str]
    provenance: list[ProvenanceItem] = field(default_factory=list)
    trace: list[TraceStep] = field(default_factory=list)
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    model_id: str = ""
    budget_tool_calls_used: int = 0
    budget_llm_calls_used: int = 0
    budget_elapsed_s: float = 0.0


def _fmt_bound(value: float | None) -> str:
    """Display-only formatting for a g_min/g_max value embedded directly into
    a trace description STRING — ±inf and many-decimal floats otherwise leak
    into human-facing log text verbatim (e.g. "-628.8000000000002", "-inf").
    Formats only; never changes which value is computed."""
    if value is None:
        return "미확인"
    if value == float("-inf"):
        return "하한 미확정"
    if value == float("inf"):
        return "상한 미확정"
    return f"{value:,.1f}"


def _fact_hash(fact: XbrlFact) -> str:
    raw = f"{fact.tag}|{fact.value}|{fact.unit}|{fact.period_end}|{fact.accession}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def run_case(
    ticker: str,
    as_of: date,
    tau: float = 0.0,
    *,
    fixture_key: str | None = None,
    budget: BudgetState | None = None,
) -> CaseResult:
    edgar = EdgarClient()
    if fixture_key is not None:
        # Explicit fixture_key forces the recorded-response client regardless
        # of whether ANTHROPIC_API_KEY happens to be set in this environment —
        # otherwise a deterministic regression test (asserting an exact G,
        # token count, model_id) would silently start making real paid calls
        # the moment a key is added, which defeats the point of a fixture test.
        from app.llm.fixture_client import FixtureLLMClient

        llm = FixtureLLMClient()
    else:
        llm = get_llm_client()

    budget = budget or BudgetState()
    provenance: list[ProvenanceItem] = []
    constraint_flags: list[str] = []
    trace: list[TraceStep] = []
    llm_response = None  # may stay None if investigation never runs

    def _trace(stage: str, description: str, **kw) -> None:
        trace.append(TraceStep(step=len(trace) + 1, stage=stage, description=description, **kw))

    # --- 1. 수집 (ingest): point-in-time filing + XBRL facts ---
    budget.consume_tool_call()  # get_filings
    cik = edgar.get_cik_for_ticker(ticker)
    filings = edgar.get_filings(cik, as_of, "10-K")
    if not filings:
        # 2026-12-07 상세 점검으로 발견: 이 함수는 /api/cases/run(RRX 전용
        # 레거시 경로)에서 그대로 호출되는데, as_of가 그 발행사의 가장 이른
        # 10-K보다 앞서면 point-in-time 필터가 전부 걸러내 bare [0] 인덱싱이
        # IndexError로 죽었다 — graph.py의 ingest()에 적용한 것과 같은
        # 원칙(크래시 대신 명확한 사유)으로 고친다. 이 함수 자체는 "미실행"
        # 상태를 표현하는 전용 필드가 없는 더 단순한 과거 구현이라, 기존
        # 패턴(바로 아래 XBRL 누락과 동일)대로 ValueError로 명시한다 — API
        # 계층이 이미 ValueError를 422로 처리하므로 그대로 안전해진다.
        raise ValueError(f"'{ticker}'의 {as_of} 이전 10-K를 찾지 못함 — 지정한 공시 조회 기준일을 확인하세요")
    filing = filings[0]

    budget.consume_tool_call()  # get_xbrl_facts: maturity
    maturity_fact = edgar.get_xbrl_concept_for_filing(cik, _MATURITY_TAG, filing)
    budget.consume_tool_call()  # get_xbrl_facts: balance-sheet current tag
    balance_sheet_fact = edgar.get_xbrl_concept_for_filing(cik, _BALANCE_SHEET_CURRENT_TAG, filing)
    budget.consume_tool_call()  # get_xbrl_facts: cash
    cash_fact = edgar.get_xbrl_concept_for_filing(cik, _CASH_TAG, filing)
    if maturity_fact is None or cash_fact is None:
        raise ValueError(f"Required XBRL facts missing for {ticker} {filing.accession}")

    def _span_for_fact(fact: XbrlFact, description: str) -> str:
        span_id = insert_evidence_span(
            issuer_id=cik, source_system="SEC_EDGAR", accession_number=fact.accession,
            form_type=filing.form, filed_at=fact.filed_at, period_of_report=fact.period_end,
            document_path=edgar.document_url(filing), content_hash=_fact_hash(fact),
            xbrl_tag=fact.tag, extraction_method="xbrl_tag",
            text_snippet=f"{fact.tag}={fact.value:,.0f} {fact.unit}",
        )
        provenance.append(ProvenanceItem(span_id=span_id, description=description, accession=fact.accession, source="xbrl_tag"))
        return span_id

    _span_for_fact(maturity_fact, "12개월 내 상환 원금 (만기 스케줄 태그)")
    _span_for_fact(cash_fact, "현금성 자산")
    if balance_sheet_fact:
        _span_for_fact(balance_sheet_fact, "대차대조표 유동성 분류 태그 (비교용)")

    d_value = maturity_fact.value / 1_000_000
    cash_value = cash_fact.value / 1_000_000
    _trace("ingest", f"D(12개월 상환 의무)={d_value:,.1f}, 현금={cash_value:,.1f} — 신용시설 가용액은 아직 미확인")

    # --- 2. 검증 (check_constraints): 측정 대상 혼동 ---
    budget.consume_tool_call()  # check_constraints
    if balance_sheet_fact:
        flag = check_measurement_basis(maturity_fact.value, balance_sheet_fact.value)
        if flag:
            constraint_flags.append(flag.message)
            _trace("check_constraints", flag.message)

    # --- 3. 초기 산출 (solve_bounds): 신용시설을 '진짜' 미확인(상한 없음)으로 ---
    budget.consume_tool_call()  # solve_bounds (initial)
    facility_unknown = UnknownVar(name=_FACILITY_UNKNOWN_NAME, lower=0.0, upper=None)
    pre = solve_bounds(d_value=d_value, r_known=cash_value, unknowns=[facility_unknown])
    pre_verdict = classify_verdict(pre.g_min, pre.g_max, tau)
    _trace(
        "initial_solve",
        f"신용시설 가용액 미확인 상태로 범위 산출 (상한 미설정, 조작 없음)",
        g_min=pre.g_min, g_max=pre.g_max, verdict=pre_verdict,
    )

    final_verdict, final_g_min, final_g_max = pre_verdict, pre.g_min, pre.g_max
    r_known_final = cash_value
    terminal_reason = "verdict_stable"

    if pre_verdict != "undetermined":
        # 다른 발행사라면 신용시설을 보지 않고도 바로 확정될 수 있다 — 여기선
        # RRX 기준 해당 없음이지만 일반 경로로 남겨둔다.
        pass
    else:
        # --- 4. 조사 대상 선택 (rank_unknowns) ---
        budget.consume_tool_call()  # rank_unknowns
        _trace(
            "rank_unknowns",
            f"'{_FACILITY_UNKNOWN_NAME}' 선택 — 현재 범위 [{_fmt_bound(pre.g_min)}, {_fmt_bound(pre.g_max)}]가 τ={tau}를 포함해 "
            "이 변수의 해소가 판정을 반전시킬 수 있음 (현재 미확인 변수 1개뿐이라 순위는 자명)",
        )

        if budget.exceeded():
            terminal_reason = "budget_exhausted"
            _trace("terminal", "예산 소진 — 조사 실행 전에 중단, 미결 유지", verdict="undetermined")
        else:
            # --- 5. 조사 실행: locate_sections + extract_objects ---
            document_text = edgar.get_filing_text(filing)
            content_hash = hashlib.sha256(document_text.encode("utf-8")).hexdigest()
            budget.consume_tool_call()  # locate_sections
            spans = locate_sections(document_text, _FACILITY_QUERY, top_k=1)

            if not spans:
                terminal_reason = "evidence_exhausted"
                _trace("terminal", "공개 근거 소진 — 원문에서 신용시설 가용액을 찾지 못함, 미결 유지", verdict="undetermined")
            else:
                best_span = spans[0]
                facility_span_id = insert_evidence_span(
                    issuer_id=cik, source_system="SEC_EDGAR", accession_number=filing.accession,
                    form_type=filing.form, filed_at=filing.filed_at, document_path=edgar.document_url(filing),
                    content_hash=content_hash, char_offset_start=best_span.char_offset_start,
                    char_offset_end=best_span.char_offset_end, text_snippet=best_span.text,
                    extraction_method="full_text",
                )
                provenance.append(ProvenanceItem(span_id=facility_span_id, description="신용시설 가용액 (원문)", accession=filing.accession, source="full_text"))

                extraction, llm_response = extract_credit_facility(llm, best_span.text, fixture_key=fixture_key)
                budget.consume_llm_call(llm_response.cost_usd)  # extract_objects

                injected = extraction.value_status != "unknown" and extraction.available_amount is not None \
                    and not value_is_evidenced_in_text(extraction.available_amount, best_span.text)

                if extraction.value_status == "unknown" or extraction.available_amount is None:
                    terminal_reason = "evidence_exhausted"
                    _trace(
                        "investigate", "조사했으나 가용액을 특정하지 못함(value_status=unknown) — 미결 유지",
                        verdict="undetermined", evidence_span_ids=[facility_span_id],
                    )
                elif injected:
                    # 프롬프트 주입 방어 — graph.py investigate()와 동일 원칙.
                    terminal_reason = "evidence_exhausted"
                    _trace(
                        "investigate",
                        f"추출값 {extraction.available_amount:,.1f}이 원문 스팬에서 확인되지 않아 거부(프롬프트 주입 의심) — 미결 유지",
                        verdict="undetermined", evidence_span_ids=[facility_span_id],
                    )
                else:
                    # 가용액은 근거(span)가 검증된 FinancialObject로 저장된 뒤에만 R에 반영한다.
                    facility_object = FinancialObject(
                        object_type="credit_facility", issuer_id=cik, as_of=as_of.isoformat(),
                        fields=extraction.model_dump(exclude={"value_status", "confidence", "ambiguity", "currency"}),
                        currency=extraction.currency, period=cash_fact.period_end.isoformat(),
                        value_status=extraction.value_status, confidence=extraction.confidence,
                        span_ids=[facility_span_id], extracted_by=llm_response.model_id,
                    )
                    insert_financial_object(facility_object)
                    _trace(
                        "investigate",
                        f"원문 근거로 가용액 {extraction.available_amount:,.1f} 확인 (신뢰도 {extraction.confidence})",
                        evidence_span_ids=[facility_span_id],
                    )

                    # --- 6. 재계산 (solve_bounds): 더 이상 미확인 변수 없음 ---
                    budget.consume_tool_call()  # solve_bounds (recompute)
                    r_known_final = cash_value + extraction.available_amount
                    post = solve_bounds(d_value=d_value, r_known=r_known_final, unknowns=[])
                    final_verdict = classify_verdict(post.g_min, post.g_max, tau)
                    final_g_min, final_g_max = post.g_min, post.g_max
                    terminal_reason = "verdict_stable"
                    _trace(
                        "recompute", "가용액 반영 후 재계산 — 더 이상 미확인 변수 없음",
                        g_min=post.g_min, g_max=post.g_max, verdict=final_verdict,
                    )

    _trace("terminal", f"최종 판정: {final_verdict} (종료 사유: {terminal_reason})", g_min=final_g_min, g_max=final_g_max, verdict=final_verdict)

    return CaseResult(
        issuer_id=cik, ticker=ticker, as_of=as_of, tau=tau,
        filing_accession=filing.accession, d_value=d_value, r_known=r_known_final,
        g_min=final_g_min, g_max=final_g_max, verdict=final_verdict, terminal_reason=terminal_reason,
        constraint_flags=constraint_flags, provenance=provenance, trace=trace,
        cost_usd=llm_response.cost_usd if llm_response else 0.0,
        input_tokens=llm_response.input_tokens if llm_response else 0,
        output_tokens=llm_response.output_tokens if llm_response else 0,
        model_id=llm_response.model_id if llm_response else "",
        budget_tool_calls_used=budget.tool_calls_used,
        budget_llm_calls_used=budget.llm_calls_used,
        budget_elapsed_s=budget.elapsed_seconds(),
    )

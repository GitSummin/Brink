"""8-K replay demo (Pillar C-3 bonus) — "8-K 1건 재생" 1회 시연 (계획 §4/§7).

Curated, fixed scenario: Regal Rexnord's real 8-K filed 2025-11-25 (Item 1.01,
a Third Amended & Restated Credit Agreement) describes a new $1,500,000,000
revolving facility, replacing the prior revolving facility's $1,570.0M of
available borrowing capacity (disclosed in the Q3 2025 10-Q, filed
2025-10-30) — confirmed by reading both filings' actual text (see
docs/WALKTHROUGH.md). The 8-K does NOT change Regal Rexnord's scheduled 12-month
debt maturities (the Q3 10-Q already classifies the maturing 2026 Senior
Notes as non-current, citing existing refinancing capacity/intent, unaffected
by this facility swap) — it changes an AVAILABLE RESOURCE, not the 12-month
obligation. d_value, cash_value, every OTHER already-resolved resource, and
tau are held fixed throughout (see `fixed_inputs` in the result) — only the
revolver's value changes between the two solves.

Honesty constraint (tightened after review): the 8-K's own Item 1.01 text
states only the COMMITTED principal amount ($1,500,000,000) — it never says
the facility is undrawn/fully available at signing. Earlier versions of this
module silently treated committed-with-no-stated-draws as "available", which
violates this project's own "근거 없으면 unknown, 조용히 채우지 않음" rule.
Now: `after.available_amount` stays genuinely `None`/`"unknown"` when only
the committed limit is confirmed, and the $1,500.0M substitution is reported
separately as `after["scenario"]` — an explicitly labeled assumption, not a
verified "after" fact. (The FY2025 10-K, filed 2026-02-20, LATER confirms
$1,500.0M was indeed fully available as of 2025-12-31 — but that's evidence
from a subsequent filing, not from this 8-K itself, so it is not used here.)

Not wired into the generic as_of/ingest pipeline on purpose: this is a
one-time curated demo (same scope decision as quasi-debt's "공급망금융부터
시작" — see sweep_debt_like), not a generalized "replay any 8-K for any case"
engine. Re-ingesting a fresh 10-K/10-Q baseline at as_of dates bracketing
2025-11-25 would just pull Regal Rexnord's FY2024 10-K (filed 2025-02-21,
D=$5.0M) — a case where D is already covered by cash alone regardless of the
revolver, so the revolver's value would be moot to the verdict either way.
Piggy-backing on the caller's own already-resolved case (D=$1,124.1M,
cash=$521.7M, from the FY2025 10-K — whatever case the caller passes in) is
what makes the 8-K's actual effect on G visible.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date

from app.extraction.extractor import extract_credit_facility
from app.extraction.guard import value_is_evidenced_in_text
from app.extraction.schemas import FinancialObject
from app.ingestion.edgar_client import EdgarClient, Filing
from app.ledger.repo import insert_evidence_span, insert_financial_object
from app.llm.client import LLMClient
from app.retrieval.bm25_index import locate_sections
from app.solver.milp import UnknownVar, classify_verdict, solve_bounds

_CIK = "0000082811"  # Regal Rexnord — curated single-issuer scope, matches _ALLOWED_TICKERS={"RRX"}
REVOLVER_UNKNOWN_NAME = "revolving_facility_availability"  # must match app/orchestration/graph.py's unknown name

BEFORE_FILING = Filing(
    accession="0000082811-25-000215", form="10-Q", filed_at=date(2025, 10, 30),
    primary_document="rbc-20250930.htm", cik=_CIK,
)
AFTER_FILING = Filing(
    accession="0000082811-25-000220", form="8-K", filed_at=date(2025, 11, 25),
    primary_document="rrx-20251121.htm", cik=_CIK,
)

_BEFORE_QUERY = "revolving facility available borrowing capacity undrawn"
_AFTER_QUERY = "revolving line of credit aggregate principal amount Facilities"

# SEC's own standardized 8-K item taxonomy — items that touch debt/credit
# facilities. Checked against a candidate filing's own text (item headers
# always appear near the top) so "other filings in between" can be screened
# for relevance WITHOUT an extra LLM call.
_DEBT_RELEVANT_ITEM_RE = re.compile(r"Item\s+(1\.01|1\.02|2\.01|2\.03|2\.04|8\.01)")
_OTHER_FILING_FORMS = ("8-K", "10-Q", "10-K")


# Real-call finding: the 8-K's own paragraph lists TWO facilities in one
# sentence ("(i) a Delayed Draw Term Loan ... $850,000,000 ... and (ii) a
# revolving line of credit ... $1,500,000,000") — extract_credit_facility's
# schema returns only one, and a real call was observed to non-deterministically
# pick the Term Loan instead of the revolver. Same fix as the Korean
# pipeline's multi-facility table: a deterministic regex isolates the dollar
# figure tied specifically to "revolving", overriding the LLM's pick when it
# disagrees — the number itself is copied verbatim from the real text, not
# invented.
_REVOLVING_COMMITTED_RE = re.compile(
    r"revolving\s+(?:line of credit|facility|credit facility)[^.]*?\$\s*([\d,]{7,})", re.IGNORECASE,
)


def _parse_revolving_committed_amount(text: str) -> float | None:
    match = _REVOLVING_COMMITTED_RE.search(text)
    if not match:
        return None
    return float(match.group(1).replace(",", ""))


def _to_millions(value: float | None) -> float | None:
    """LLM-extracted facility amounts are normally already in millions (every
    other filing used in this project phrases amounts as "$X.X million"), but
    this specific 8-K spells the figure out in full digits ("$1,500,000,000")
    with no "million" word — the extractor reads it literally, so the raw
    figure comes back as 1,500,000,000.0. Formula: divide by 1,000,000 when
    the value is implausibly large for a single facility expressed in
    millions (threshold 100,000); otherwise the figure is already in
    millions and is passed through unchanged. This is pure unit arithmetic —
    not an assumption about the facility's status (see module docstring for
    the actual assumption, which is kept separate under `scenario`)."""
    if value is None:
        return None
    return value / 1_000_000 if value > 100_000 else value


@dataclass
class ReplaySide:
    label: str
    filing: Filing
    available_amount: float | None
    committed_amount: float | None
    value_status: str  # "disclosed" | "unknown"
    note: str
    span_id: str | None
    evidence_text: str | None
    llm_response: object | None = None  # LLMResponse | None — cost/token rollup by the caller


def _extract_side(
    edgar: EdgarClient, llm: LLMClient, filing: Filing, query: str, *, label: str, fixture_key: str | None,
) -> ReplaySide:
    document_text = edgar.get_filing_text(filing)
    spans = locate_sections(document_text, query, top_k=1)
    if not spans:
        return ReplaySide(
            label=label, filing=filing, available_amount=None, committed_amount=None, value_status="unknown",
            note="원문에서 신용시설 관련 근거를 찾지 못함", span_id=None, evidence_text=None,
        )

    best_span = spans[0]
    content_hash = hashlib.sha256(document_text.encode("utf-8")).hexdigest()
    span_id = insert_evidence_span(
        issuer_id=filing.cik, source_system="SEC_EDGAR", accession_number=filing.accession,
        form_type=filing.form, filed_at=filing.filed_at, document_path=edgar.document_url(filing),
        content_hash=content_hash, char_offset_start=best_span.char_offset_start,
        char_offset_end=best_span.char_offset_end, text_snippet=best_span.text,
        extraction_method="full_text",
    )

    extraction, llm_response = extract_credit_facility(llm, best_span.text, fixture_key=fixture_key)
    available = _to_millions(extraction.available_amount)
    committed = _to_millions(extraction.committed_amount)

    revolving_override = _parse_revolving_committed_amount(best_span.text)
    if revolving_override is not None:
        committed = _to_millions(revolving_override)

    rejected_as_unevidenced = available is not None and not value_is_evidenced_in_text(available, best_span.text)
    if rejected_as_unevidenced:
        # 프롬프트 주입 방어 — graph.py investigate()와 동일 원칙. 원문에
        # 실제로 없는 숫자는 '미확인'과 동일하게 취급한다.
        available = None

    if extraction.value_status == "unknown" or available is None:
        if rejected_as_unevidenced:
            note = "추출값이 원문 스팬에서 확인되지 않아 거부(프롬프트 주입 의심) — 실제 가용액은 미확인으로 유지"
        elif committed is not None:
            note = f"원문에 약정 한도(committed) {committed:,.1f}만 공시되어 있고 가용(undrawn) 금액은 직접 명시되지 않음 — 실제 가용액은 미확인으로 유지"
        else:
            note = "원문 근거는 찾았으나 금액을 특정하지 못함(value_status=unknown)"
        return ReplaySide(
            label=label, filing=filing, available_amount=None, committed_amount=committed, value_status="unknown",
            note=note, span_id=span_id, evidence_text=best_span.text, llm_response=llm_response,
        )

    return ReplaySide(
        label=label, filing=filing, available_amount=available, committed_amount=committed, value_status="disclosed",
        note="", span_id=span_id, evidence_text=best_span.text, llm_response=llm_response,
    )


def find_other_filings_between(
    edgar: EdgarClient, before_filed_at: date, after_filed_at: date, *, exclude_accessions: set[str],
) -> list[dict]:
    """Any OTHER filing received strictly between the two replay filings —
    screened for debt/credit relevance (8-K item number, or form type for
    10-Q/10-K which always carry financial statements) so a change can be
    attributed to the replayed 8-K specifically, and NOT to something else
    that happened to arrive in the same window."""
    candidates: list[Filing] = []
    for form in _OTHER_FILING_FORMS:
        for f in edgar.get_filings(_CIK, after_filed_at, form):
            if f.accession in exclude_accessions:
                continue
            if before_filed_at < f.filed_at < after_filed_at:
                candidates.append(f)
    candidates.sort(key=lambda f: f.filed_at)

    results = []
    for f in candidates:
        if f.form == "8-K":
            text = edgar.get_filing_text(f)
            debt_relevant = bool(_DEBT_RELEVANT_ITEM_RE.search(text[:3000]))
        else:
            debt_relevant = True  # 10-Q/10-K always carry full financial statements
        results.append({
            "accession": f.accession, "form": f.form, "filed_at": f.filed_at.isoformat(),
            "debt_relevant": debt_relevant,
        })
    return results


def _side_to_dict(side: ReplaySide, result, verdict) -> dict:
    return {
        "label": side.label, "accession": side.filing.accession, "form": side.filing.form,
        "filed_at": side.filing.filed_at.isoformat(),
        "available_amount": side.available_amount, "committed_amount": side.committed_amount,
        "value_status": side.value_status, "note": side.note,
        "evidence_text": side.evidence_text, "span_id": side.span_id,
        "g_min": result.g_min, "g_max": result.g_max, "verdict": verdict,
    }


def replay_8k_revolver(
    *, d_value: float, cash_value: float, other_resolved_resources: dict[str, float],
    unresolved_candidate_names: list[str], tau: float, llm: LLMClient,
    case_filing_accession: str | None = None, case_filing_filed_at: date | None = None,
    fixture_plan: dict[str, str] | None = None,
) -> dict:
    """Recomputes G/verdict twice (before/after the 8-K), holding d_value,
    cash_value, every OTHER already-resolved resource, and tau fixed — only
    the revolver's value changes between the two solves. `case_filing_*`
    identify the SAME filing d_value/cash_value themselves came from (for
    기준일 transparency in the result) — purely informational, not refetched."""
    edgar = EdgarClient()
    fixture_plan = fixture_plan or {}

    before = _extract_side(
        edgar, llm, BEFORE_FILING, _BEFORE_QUERY, label=f"접수 전 ({BEFORE_FILING.form} {BEFORE_FILING.filed_at})",
        fixture_key=fixture_plan.get("replay_before"),
    )
    after = _extract_side(
        edgar, llm, AFTER_FILING, _AFTER_QUERY, label=f"접수 후 ({AFTER_FILING.form} {AFTER_FILING.filed_at})",
        fixture_key=fixture_plan.get("replay_after"),
    )

    other_filings = find_other_filings_between(
        edgar, BEFORE_FILING.filed_at, AFTER_FILING.filed_at,
        exclude_accessions={BEFORE_FILING.accession, AFTER_FILING.accession},
    )

    other_sum = sum(other_resolved_resources.values())

    def _solve(available: float | None):
        unknowns = [UnknownVar(name=n, lower=0.0, upper=None) for n in unresolved_candidate_names]
        if available is None:
            unknowns = [UnknownVar(name=REVOLVER_UNKNOWN_NAME, lower=0.0, upper=None)] + unknowns
            r_known = cash_value + other_sum
        else:
            r_known = cash_value + other_sum + available
        result = solve_bounds(d_value=d_value, r_known=r_known, unknowns=unknowns)
        verdict = classify_verdict(result.g_min, result.g_max, tau)
        return result, verdict

    before_result, before_verdict = _solve(before.available_amount)
    after_result, after_verdict = _solve(after.available_amount)

    # Scenario: ONLY built when the "after" side has a confirmed committed
    # limit but no confirmed availability — explicitly labeled as an
    # assumption, never merged into the honest `after` fact above.
    scenario = None
    if after.available_amount is None and after.committed_amount is not None:
        scenario_result, scenario_verdict = _solve(after.committed_amount)
        scenario = {
            "assumption": (
                "검증된 사실 아님 — 원문에 약정 한도만 공시되고 인출 현황이 없어 실제 가용액은 "
                "미확인으로 유지했으나, '약정액 전액이 가용하다고 가정'했을 때의 결과를 가정 "
                "시나리오로 함께 제시함(신규 체결 공시 특성상 흔한 가정이지만, 이 8-K 원문 자체가 "
                "확인해주는 사실은 아님 — 후속 FY2025 10-K가 같은 금액을 실제 가용액으로 추후 확인함)"
            ),
            "available_amount_assumed": after.committed_amount,
            "g_min": scenario_result.g_min, "g_max": scenario_result.g_max, "verdict": scenario_verdict,
        }

    # Only record a FinancialObject for sides that produced a genuinely
    # DISCLOSED value — "근거 없으면 unknown, 조용히 안 채움" (same rule as
    # everywhere else); the scenario above is never persisted as a fact.
    for side in (before, after):
        if side.span_id and side.available_amount is not None:
            insert_financial_object(FinancialObject(
                object_type="credit_facility", issuer_id=_CIK, as_of=side.filing.filed_at.isoformat(),
                fields={"available_amount": side.available_amount, "label": side.label},
                currency="USD", period=side.filing.filed_at.isoformat(),
                value_status=side.value_status, confidence=0.9,
                span_ids=[side.span_id], extracted_by=(side.llm_response.model_id if side.llm_response else "n/a"),
            ))

    llm_calls_used = sum(1 for s in (before, after) if s.llm_response is not None)
    cost_usd = sum(s.llm_response.cost_usd for s in (before, after) if s.llm_response is not None)
    input_tokens = sum(s.llm_response.input_tokens for s in (before, after) if s.llm_response is not None)
    output_tokens = sum(s.llm_response.output_tokens for s in (before, after) if s.llm_response is not None)

    after_dict = _side_to_dict(after, after_result, after_verdict)
    after_dict["scenario"] = scenario

    return {
        "filing_replayed": {
            "accession": AFTER_FILING.accession, "form": AFTER_FILING.form,
            "filed_at": AFTER_FILING.filed_at.isoformat(), "primary_document": AFTER_FILING.primary_document,
        },
        "fixed_inputs": {
            "d_value": d_value, "cash_value": cash_value, "other_resolved_resources": other_resolved_resources,
            "accession": case_filing_accession, "as_of": case_filing_filed_at.isoformat() if case_filing_filed_at else None,
            "note": "D(12개월 상환 의무)·현금은 이 비교 전체에서 고정 — 8-K가 변경하는 항목이 아님(만기 스케줄 불변). 두 값 모두 이 케이스 원 10-K 기준(위 accession/as_of).",
        },
        "before": _side_to_dict(before, before_result, before_verdict),
        "after": after_dict,
        "verdict_changed": before_verdict != after_verdict,
        "other_filings_in_between": other_filings,
        "llm_calls_used": llm_calls_used, "cost_usd": cost_usd,
        "input_tokens": input_tokens, "output_tokens": output_tokens,
    }

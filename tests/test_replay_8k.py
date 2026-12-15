"""8-K replay demo (Pillar C-3 bonus, 1회 시연) — replay_8k.replay_8k_revolver.

Curated real scenario: Regal Rexnord's 2025-11-25 8-K (Item 1.01, new credit
agreement) replaces the Q3 2025 10-Q's disclosed $1,570.0M revolver
availability with a new $1,500,000,000 facility. D/cash/tau are held fixed
at the already-established RRX case's own values (D=1,124.1, cash=521.7) —
piggy-backing on the case where the revolver actually matters to the verdict
(see replay_8k.py's module docstring for why a from-scratch FY2024-baseline
ingest at these as_of dates would make the revolver moot either way).

Required paths:
1. Real EDGAR as_of exclusion: before the 8-K's own filed_at, it must not be
   reachable at all; on/after, it is.
2. Normal replay (fixture LLM, real EDGAR network for both filings' text and
   the "other filings in between" check): before/after values, G/verdict
   comparison, and the real intervening CEO-departure 8-K correctly flagged
   as NOT debt-relevant (so nothing is wrongly attributed to it).
3. Evidence-not-found: treated as a genuinely unresolved unknown, not a
   fabricated number.
4. "Other filings in between" debt-relevance detection, proven against a
   synthetic debt-relevant filing (the real window has none, so this proves
   the check isn't vacuously always-empty).
"""

from dataclasses import dataclass
from datetime import date

import pytest

from app.ingestion.edgar_client import EdgarClient, Filing
from app.llm.fixture_client import FixtureLLMClient
from app.orchestration.replay_8k import (
    AFTER_FILING,
    BEFORE_FILING,
    find_other_filings_between,
    replay_8k_revolver,
)

_FIXTURE_PLAN = {"replay_before": "rrx_8k_replay_before_10q", "replay_after": "rrx_8k_replay_after_8k"}


@pytest.mark.real_call
def test_8k_excluded_before_filed_included_after_real_edgar():
    edgar = EdgarClient()
    cik = edgar.get_cik_for_ticker("RRX")

    before = edgar.get_filings(cik, date(2025, 11, 24), "8-K")
    assert all(f.accession != AFTER_FILING.accession for f in before)

    after = edgar.get_filings(cik, date(2025, 11, 26), "8-K")
    assert after[0].accession == AFTER_FILING.accession
    assert after[0].filed_at == date(2025, 11, 25)


@pytest.mark.network
def test_replay_8k_revolver_normal_case():
    """Fixture LLM (no cost) + real EDGAR text/lookup for both filings and
    the between-filings check — this is the actual RRX scenario end to end."""
    llm = FixtureLLMClient()
    result = replay_8k_revolver(
        d_value=1124.1, cash_value=521.7, other_resolved_resources={},
        unresolved_candidate_names=["term_facility_availability"],
        tau=0.0, llm=llm, case_filing_accession="0000082811-26-000054",
        case_filing_filed_at=date(2026, 2, 20), fixture_plan=_FIXTURE_PLAN,
    )

    assert result["filing_replayed"]["accession"] == AFTER_FILING.accession

    # D·현금이 고정됐다는 점과 그 기준일(원 10-K)이 결과에 명시되는지.
    fixed = result["fixed_inputs"]
    assert fixed["d_value"] == 1124.1 and fixed["cash_value"] == 521.7
    assert fixed["accession"] == "0000082811-26-000054"
    assert fixed["as_of"] == "2026-02-20"

    before, after = result["before"], result["after"]
    assert before["available_amount"] == 1570.0
    assert before["value_status"] == "disclosed"
    assert before["accession"] == BEFORE_FILING.accession and before["filed_at"] == "2025-10-30"
    assert round(before["g_max"], 1) == -967.6  # 1124.1 - 521.7 - 1570.0
    assert before["g_min"] == float("-inf")  # term facility still unresolved
    assert before["verdict"] == "sufficiency_confirmed"

    # 8-K 원문은 약정 한도($1,500,000,000, raw dollar -> /1e6 정규화)만 공시 —
    # 인출 현황이 없어 가용액은 정직하게 미확인으로 유지(조작/가정 없음).
    assert after["available_amount"] is None
    assert after["committed_amount"] == 1500.0
    assert after["value_status"] == "unknown"
    assert after["accession"] == AFTER_FILING.accession and after["filed_at"] == "2025-11-25"
    # 리볼버·Term 둘 다 미확인 -> worst case 0 기여, G_max = D - 현금.
    assert round(after["g_max"], 1) == 602.4
    assert after["g_min"] == float("-inf")
    assert after["verdict"] == "undetermined"

    # 가정 시나리오(약정액 전액 가용 가정)는 별도 필드 — "after" 확정 사실과 분리.
    scenario = after["scenario"]
    assert scenario["available_amount_assumed"] == 1500.0
    assert round(scenario["g_max"], 1) == -897.6  # 1124.1 - 521.7 - 1500.0 — 메인 케이스 final_g_max와 일치
    assert scenario["verdict"] == "sufficiency_confirmed"
    assert "검증된 사실 아님" in scenario["assumption"]

    # 엄격하게(가정 없이) 보면 판정이 실제로 confirmed -> undetermined로 바뀜.
    assert result["verdict_changed"] is True

    # The real intervening 8-K (CEO departure, Item 5.02, filed 2025-10-31)
    # is found but correctly screened OUT as not debt-relevant — nothing
    # here should be attributed to it.
    others = result["other_filings_in_between"]
    assert any(f["accession"] == "0000950157-25-000898" and f["debt_relevant"] is False for f in others)
    assert all(f["debt_relevant"] is False for f in others)

    assert result["llm_calls_used"] == 2
    assert result["cost_usd"] == 0.0  # fixture


@pytest.mark.network
def test_replay_8k_corrects_llm_picking_wrong_facility_in_8k():
    """Real-call finding: the 8-K's Item 1.01 paragraph lists TWO facilities
    in one sentence, and a real Claude call was observed (via /docs) to
    sometimes pick the Term Loan ($850M) instead of the revolver ($1,500M).
    This fixture simulates exactly that wrong pick — the deterministic regex
    override must still produce the revolver's real figure regardless."""
    plan = {"replay_before": "rrx_8k_replay_before_10q", "replay_after": "rrx_8k_replay_after_wrong_facility"}
    llm = FixtureLLMClient()
    result = replay_8k_revolver(
        d_value=1124.1, cash_value=521.7, other_resolved_resources={},
        unresolved_candidate_names=["term_facility_availability"],
        tau=0.0, llm=llm, fixture_plan=plan,
    )

    after = result["after"]
    assert after["committed_amount"] == 1500.0  # corrected, not the LLM's 850.0
    scenario = after["scenario"]
    assert scenario["available_amount_assumed"] == 1500.0
    assert round(scenario["g_max"], 1) == -897.6


@pytest.mark.network
def test_replay_8k_evidence_not_found_stays_unknown_not_fabricated(monkeypatch):
    monkeypatch.setattr("app.orchestration.replay_8k.locate_sections", lambda *a, **kw: [])

    llm = FixtureLLMClient()
    result = replay_8k_revolver(
        d_value=1124.1, cash_value=521.7, other_resolved_resources={},
        unresolved_candidate_names=["term_facility_availability"],
        tau=0.0, llm=llm, fixture_plan=_FIXTURE_PLAN,
    )

    for side in (result["before"], result["after"]):
        assert side["available_amount"] is None
        assert side["value_status"] == "unknown"
        assert side["span_id"] is None
        # Revolver genuinely unresolved here too, same as term facility —
        # G_min stays honestly unbounded rather than any value being guessed.
        assert side["g_min"] == float("-inf")
        assert side["verdict"] == "undetermined"

    # No committed amount either here, so no assumption scenario is offered.
    assert result["after"]["scenario"] is None

    assert result["llm_calls_used"] == 0
    assert result["cost_usd"] == 0.0


@dataclass
class _FakeEdgar:
    extra_filings: list[Filing]
    debt_relevant_text: dict

    def get_filings(self, cik, as_of, form):
        return [f for f in self.extra_filings if f.form == form and f.filed_at <= as_of]

    def get_filing_text(self, filing):
        return self.debt_relevant_text.get(filing.accession, "")


def test_other_filings_between_flags_debt_relevant_synthetic():
    """The real window has no debt-relevant intervening filing (proven in the
    normal-case test above) — this proves the detection logic itself isn't
    vacuous by injecting one synthetic debt-relevant 8-K alongside a
    synthetic irrelevant one."""
    debt_relevant_8k = Filing(
        accession="SYNTH-DEBT", form="8-K", filed_at=date(2025, 11, 10), primary_document="x.htm", cik="0000082811",
    )
    irrelevant_8k = Filing(
        accession="SYNTH-IRRELEVANT", form="8-K", filed_at=date(2025, 11, 5), primary_document="y.htm", cik="0000082811",
    )
    fake_edgar = _FakeEdgar(
        extra_filings=[debt_relevant_8k, irrelevant_8k],
        debt_relevant_text={
            "SYNTH-DEBT": "Item 2.03 Creation of a Direct Financial Obligation...",
            "SYNTH-IRRELEVANT": "Item 7.01 Regulation FD Disclosure...",
        },
    )

    results = find_other_filings_between(
        fake_edgar, BEFORE_FILING.filed_at, AFTER_FILING.filed_at, exclude_accessions=set(),
    )

    by_accession = {r["accession"]: r for r in results}
    assert by_accession["SYNTH-DEBT"]["debt_relevant"] is True
    assert by_accession["SYNTH-IRRELEVANT"]["debt_relevant"] is False

"""Phase 1 regression test — real SEC EDGAR network calls, fixture LLM
response. Requires network access (EDGAR is public, no key). This is the
"recorded-response" smoke test the plan calls for: a reviewer with no
ANTHROPIC_API_KEY can still verify the full ingest→extract→solve→report path
end to end.
"""

from datetime import date

import pytest

from app.orchestration.case_pipeline import run_case


@pytest.mark.real_call
def test_run_case_raises_clear_error_when_as_of_predates_any_10k_real_edgar():
    """2026-12-07 상세 점검 중 real로 발견: 이 함수는 /api/cases/run(RRX
    전용 레거시 공개 경로)에서 그대로 호출되는데, as_of가 그 발행사의 가장
    이른 10-K보다 앞서면 point-in-time 필터가 전부 걸러내 `get_filings(...)
    [0]`이 bare IndexError로 죽었다(graph.py의 ingest()에서 이미 고친 것과
    같은 버그 클래스, 이 더 단순한 레거시 파이프라인에는 아직 적용 안 돼
    있었음). fixture_key 없이 호출해도 LLM에 도달하기 전에(파일링 조회가
    가장 첫 단계) 실패하므로 무료다."""
    with pytest.raises(ValueError, match="10-K를 찾지 못함"):
        run_case("RRX", date(1990, 1, 1), tau=0.0)


@pytest.mark.network
def test_regal_rexnord_fy2025_sufficiency_confirmed():
    result = run_case("RRX", date(2026, 12, 3), tau=0.0, fixture_key="rrx_fy2025_credit_facility")

    assert result.filing_accession == "0000082811-26-000054"
    # Real XBRL figures from the FY2025 10-K (millions USD).
    assert result.d_value == 1124.1
    assert result.r_known == 2021.7
    assert result.g_min is not None and result.g_max is not None
    assert round(result.g_min, 1) == -897.6
    assert result.g_min == result.g_max  # no unresolved unknowns in Phase 1
    assert result.verdict == "sufficiency_confirmed"

    # 측정 대상 혼동 flag: maturity-schedule tag (1,124.1) vs balance-sheet tag (24.1)
    assert any("측정" in f or "측정 대상" in f for f in result.constraint_flags)

    # Every reported number must trace to a real accession number.
    assert len(result.provenance) == 4
    for item in result.provenance:
        assert item.accession == "0000082811-26-000054"

    assert result.model_id == "fixture"
    assert result.cost_usd == 0.0

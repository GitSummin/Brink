"""issuer_archetype(고도화, 2026-12-14) — "비슷한 유형의 발행사는 비슷하게
다룬다"는 일반화 축. 1단계(무료, 현금/D 비율) 분류 임계값, 2단계(유료
이후, 시설 개수) 분류, repo 라운드트립, 아키타입 단위 조사 이력 집계가
올바른지 검증한다. 전부 무과금(순수 함수 또는 DB 직접 조회)."""

from __future__ import annotations

import uuid

from app.ledger import repo
from app.orchestration import issuer_archetype


def test_classify_tier1_cash_rich_at_and_above_threshold():
    archetype, basis = issuer_archetype.classify_tier1(d_value=100.0, cash_value=120.0)  # ratio == 1.2, 경계값
    assert archetype == issuer_archetype.CASH_RICH
    assert basis["cash_to_d_ratio"] == 1.2


def test_classify_tier1_needs_investigation_below_threshold():
    archetype, _basis = issuer_archetype.classify_tier1(d_value=100.0, cash_value=119.0)  # ratio == 1.19, 경계 바로 아래
    assert archetype == issuer_archetype.NEEDS_INVESTIGATION


def test_classify_tier1_handles_zero_d_value_as_cash_rich():
    """D=0이면 비율이 무한대 — 0으로 나누는 대신 즉시 현금풍부형으로
    분류한다(상환 의무가 아예 없으면 당연히 현금만으로 충분)."""
    archetype, basis = issuer_archetype.classify_tier1(d_value=0.0, cash_value=50.0)
    assert archetype == issuer_archetype.CASH_RICH
    assert basis["cash_to_d_ratio"] == float("inf")


def test_classify_tier2_single_vs_multi_facility():
    assert issuer_archetype.classify_tier2(1)[0] == issuer_archetype.SINGLE_FACILITY
    assert issuer_archetype.classify_tier2(0)[0] == issuer_archetype.SINGLE_FACILITY  # 호출부가 0건은 안 부르지만, 함수 자체는 방어적으로 단일 취급
    assert issuer_archetype.classify_tier2(2)[0] == issuer_archetype.MULTI_FACILITY
    assert issuer_archetype.classify_tier2(5)[0] == issuer_archetype.MULTI_FACILITY


def test_upsert_and_get_issuer_archetype_round_trip():
    ticker = f"TEST{uuid.uuid4().hex[:8].upper()}"
    repo.upsert_issuer_archetype(
        ticker=ticker, market="us-gaap", archetype=issuer_archetype.CASH_RICH, tier=1,
        basis={"cash_to_d_ratio": 3.5},
    )
    stored = repo.get_issuer_archetype(ticker, "us-gaap")
    assert stored["archetype"] == issuer_archetype.CASH_RICH
    assert stored["tier"] == 1

    # 2단계로 덮어쓰기 — 같은 (ticker, market)는 최신값만 유지(이력 누적 아님).
    repo.upsert_issuer_archetype(
        ticker=ticker, market="us-gaap", archetype=issuer_archetype.MULTI_FACILITY, tier=2,
        basis={"facility_count": 3},
    )
    updated = repo.get_issuer_archetype(ticker, "us-gaap")
    assert updated["archetype"] == issuer_archetype.MULTI_FACILITY
    assert updated["tier"] == 2


def test_get_issuer_archetype_returns_none_when_not_classified():
    assert repo.get_issuer_archetype(f"NOSUCH{uuid.uuid4().hex[:8]}", "us-gaap") is None


def test_get_investigation_outcome_stats_by_archetype_aggregates_correctly():
    """실제 운영 데이터(RRX 등)와 절대 안 겹치도록 테스트 전용 아키타입
    문자열을 쓴다 — 실측 집계가 테스트 때마다 달라지는 걸 피하려는
    목적(test_investigation_history.py의 test_type_{uuid} 관례와 동일)."""
    test_archetype = f"test_archetype_{uuid.uuid4().hex[:8]}"
    ticker_a, ticker_b = f"TESTA{uuid.uuid4().hex[:6]}", f"TESTB{uuid.uuid4().hex[:6]}"
    for ticker in (ticker_a, ticker_b):
        repo.upsert_issuer_archetype(ticker=ticker, market="us-gaap", archetype=test_archetype, tier=2, basis={})

    repo.insert_investigation_outcome(
        case_label=f"{ticker_a}@2026-01-01", ticker=ticker_a, cik=None,
        resource_type="revolving_facility", resource_name="revolving_facility_availability",
        rank_round=1, outcome="resolved", tool_calls=2, llm_calls=1, cost_usd=0.02,
        flipped_verdict=True, verdict_before="undetermined", verdict_after="sufficiency_confirmed",
    )
    repo.insert_investigation_outcome(
        case_label=f"{ticker_b}@2026-01-01", ticker=ticker_b, cik=None,
        resource_type="term_facility", resource_name="term_facility_availability",
        rank_round=1, outcome="resolved", tool_calls=4, llm_calls=1, cost_usd=0.04,
        flipped_verdict=False, verdict_before="undetermined", verdict_after="undetermined",
    )

    stats = repo.get_investigation_outcome_stats_by_archetype(test_archetype)
    assert stats["investigated_count"] == 2
    assert stats["flip_count"] == 1
    assert round(stats["avg_cost_usd"], 4) == 0.03


def test_get_investigation_outcome_stats_by_archetype_returns_none_for_unknown_archetype():
    assert repo.get_investigation_outcome_stats_by_archetype(f"no_such_archetype_{uuid.uuid4().hex[:8]}") is None

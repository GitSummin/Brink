"""concept_resolver(고도화 1단계, 2026-12-10) — 태그/계정명 해석이
concept_tag_candidates 테이블에서 confidence 순으로 나오는지, 전부
실패했을 때 LLM 폴백이 올바르게 동작하는지, 그리고 그 폴백 결과가
다음 조회부터 재사용되는지(= "학습"의 핵심)를 검증한다. 전부 무과금
(fixture 스텁 또는 DB 조회만)."""

from __future__ import annotations

import uuid

from app.ledger import repo
from app.llm.client import LLMResponse
from app.orchestration.concept_resolver import (
    INFERRED_CONFIDENCE,
    SEED_CONFIDENCE,
    propose_fallback_tag,
    record_inferred_tag,
    resolve_concept_tags,
)


# scripts/seed_concept_tags.py가 이미 실행돼 있다는 전제(이 프로젝트의
# 다른 테스트들도 — 예: test_account.py — 실제 DuckDB 파일에 직접
# 쓰고 읽는 것과 같은 관례, 별도 격리 DB 없음).
def test_resolve_concept_tags_returns_seeded_priority_order_for_d_current_debt():
    tags = resolve_concept_tags("d_current_debt", "us-gaap")
    # 만기 스케줄 -> 대차대조표 유동성 분류 -> DebtCurrent(Tupperware 전용에서
    # 흡수) 순서가 기존 하드코딩 폴백 체인과 동일해야 회귀가 없다.
    assert tags[:3] == [
        "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths",
        "LongTermDebtCurrent",
        "DebtCurrent",
    ]


def test_resolve_concept_tags_cash_us_gaap():
    # 정확히 1개만 있다고 단정하지 않는다 — 실제 분석에서 알려진 태그로
    # 못 찾은 발행사를 만나면 폴백 추론이 여기 새 행을 추가한다(2026-12-10
    # SBUX 실비용 검증으로 실제 확인된 동작, 학습이 의도대로 쌓인다는 뜻).
    # seed 태그가 항상 1순위라는 것만 고정한다.
    assert resolve_concept_tags("cash", "us-gaap")[0] == "CashAndCashEquivalentsAtCarryingValue"


def test_resolve_concept_tags_kr_dart_priority_order():
    tags = resolve_concept_tags("d_current_debt", "kr-dart")
    assert tags[:3] == ["유동성장기부채", "1년내상환예정장기차입금", "단기차입금"]


def test_resolve_concept_tags_empty_for_unknown_concept():
    assert resolve_concept_tags("no_such_concept_xyz", "us-gaap") == []


class _FakeLLM:
    """complete_with_tool만 흉내내는 최소 스텁 — rank_unknowns 테스트들이
    쓰는 monkeypatch 스텁과 같은 패턴(실제 FixtureLLMClient 파일을 새로
    만들지 않아도 됨)."""

    def __init__(self, parsed: dict | None):
        self._parsed = parsed

    def complete_with_tool(self, *, tier, system, user, tool, max_tokens=4096, fixture_key=None) -> LLMResponse:
        return LLMResponse(
            text=None, parsed=self._parsed, stop_reason="tool_use", model_id="test-stub",
            input_tokens=10, output_tokens=5, cost_usd=0.0, raw=None,
        )


def test_propose_fallback_tag_selects_match():
    llm = _FakeLLM({"found": True, "selected_tag": "SomeUnseenTag", "reason": "원문과 정확히 일치"})
    selected, reason, response = propose_fallback_tag(
        llm, concept_description="테스트 개념", candidates_pool=[("SomeUnseenTag", 123.4, "USD")],
    )
    assert selected == "SomeUnseenTag"
    assert reason == "원문과 정확히 일치"
    assert response.model_id == "test-stub"


def test_propose_fallback_tag_returns_none_when_not_found():
    llm = _FakeLLM({"found": False, "selected_tag": "", "reason": "해당하는 태그 없음"})
    selected, reason, _response = propose_fallback_tag(
        llm, concept_description="테스트 개념", candidates_pool=[("UnrelatedTag", 1.0, "USD")],
    )
    assert selected is None
    assert reason == "해당하는 태그 없음"


def test_propose_fallback_tag_raises_on_no_tool_call():
    llm = _FakeLLM(None)
    try:
        propose_fallback_tag(llm, concept_description="테스트 개념", candidates_pool=[("Tag", 1.0, "USD")])
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_record_inferred_tag_then_resolve_includes_it_at_lower_confidence():
    # 실제 concept 이름과 충돌하지 않도록 테스트 전용 concept을 쓴다(다른
    # 테스트 파일들처럼 이 저장소의 실제 DuckDB에 그대로 남는다 — 격리 DB
    # 없음, test_account.py의 관례와 동일).
    test_concept = f"test_concept_{uuid.uuid4().hex[:8]}"
    record_inferred_tag(test_concept, "us-gaap", "SomeInferredTag", origin="TESTCO@2026-01-01")

    candidates = repo.list_concept_tag_candidates(test_concept, "us-gaap")
    assert len(candidates) == 1
    assert candidates[0]["tag_or_account"] == "SomeInferredTag"
    assert candidates[0]["confidence"] == INFERRED_CONFIDENCE
    assert candidates[0]["source"] == "inferred:TESTCO@2026-01-01"
    assert INFERRED_CONFIDENCE < SEED_CONFIDENCE

    # 같은 태그를 다시 기록해도 중복으로 쌓이지 않는다(repo.insert_concept_tag_candidate의
    # exists 체크) — 같은 발행사를 여러 번 분석해도 테이블이 불어나지 않아야 함.
    record_inferred_tag(test_concept, "us-gaap", "SomeInferredTag", origin="TESTCO@2026-06-01")
    assert len(repo.list_concept_tag_candidates(test_concept, "us-gaap")) == 1


def test_seed_rows_rank_above_any_inferred_row_for_same_concept():
    """seed(confidence=1.0)가 inferred(0.6)보다 항상 먼저 와야 한다 —
    "검증된 것을 먼저, 추측한 것은 나중에" 순서 보장(설계 핵심)."""
    test_concept = f"test_concept_{uuid.uuid4().hex[:8]}"
    repo.insert_concept_tag_candidate(
        concept=test_concept, market="us-gaap", tag_or_account="KnownGoodTag",
        confidence=SEED_CONFIDENCE, source="seed", priority=0,
    )
    record_inferred_tag(test_concept, "us-gaap", "GuessedTag", origin="TESTCO@2026-01-01")

    tags = resolve_concept_tags(test_concept, "us-gaap")
    assert tags == ["KnownGoodTag", "GuessedTag"]

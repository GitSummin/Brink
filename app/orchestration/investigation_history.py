"""조사 이력 기반 우선순위(고도화 2단계, 2026-12-10).

기획서가 "Memory" 계층으로 약속한 조사비용(cj) 이력 갱신과 πj=ΔWj/cj
(비용가중 우선순위) 공식은 지금까지 구현돼 있지 않았다 — rank_unknowns
(app/orchestration/rank_unknowns.py)는 매 라운드 완전히 새로 판단하는
단발성 LLM 호출일 뿐, 어떤 수치 이력도 참조하지 않았다.

이 모듈은 investigation_outcomes 테이블(app/ledger/schema.sql)에 매 조사
라운드(성공=recompute까지 도달 / 실패=_fail_investigation으로 종료, 둘 다
graph.py에서 기록)가 어떤 자원 유형을 조사했고 비용이 얼마였으며 판정을
실제로 뒤집었는지 쓰고, rank_unknowns 노드가 이번 라운드 후보들의 과거
통계를 조회할 때 쓴다. concept_resolver.py와 동일한 역할 분리 — 이 모듈은
CaseState를 전혀 모르는 순수 함수만 두고, graph.py가 state에서 필요한
값을 뽑아 넘긴다.

LLM은 여전히 의사결정 루프 안에 남는다(로드맵 요구사항 — 완전 자동화는
아직 아님). 이 모듈은 그 LLM의 프롬프트에 넣을 숫자만 제공한다. 수백 건이
쌓여 통계적으로 유의미한 πj를 계산할 수 있게 되면(현재는 실제 유료 케이스가
1건뿐) priority_score를 그대로 의사결정에 쓰도록 전환할 수 있다 — 그
전환은 별도 단계이고, 지금은 쿼리/계산만 미리 준비해 둔다.
"""

from __future__ import annotations

from app.ledger import repo


def record_investigation_outcome(
    *,
    case_label: str,
    ticker: str,
    cik: str | None,
    resource_type: str,
    resource_name: str,
    rank_round: int,
    outcome: str,
    tool_calls: int,
    llm_calls: int,
    cost_usd: float,
    flipped_verdict: bool,
    verdict_before: str,
    verdict_after: str,
) -> str:
    """outcome: "resolved"(investigate 성공, recompute까지 도달) |
    "investigation_failed"(검색 누락·추출 실패·근거 불일치 등 —
    _fail_investigation으로 종료). 실패도 비용이 들었고 "판정을 못
    뒤집었다"는 유의미한 데이터이므로 둘 다 기록한다 — 성공만 기록하면
    자원 유형별 평균 비용·반전율이 생존자 편향으로 왜곡된다(추출이 자주
    실패하는 유형이 실제보다 싸고 결정력 있는 것처럼 보이게 됨)."""
    return repo.insert_investigation_outcome(
        case_label=case_label, ticker=ticker, cik=cik, resource_type=resource_type,
        resource_name=resource_name, rank_round=rank_round, outcome=outcome,
        tool_calls=tool_calls, llm_calls=llm_calls, cost_usd=cost_usd,
        flipped_verdict=flipped_verdict, verdict_before=verdict_before, verdict_after=verdict_after,
    )


def get_stats_for_resource_types(resource_types: list[str]) -> dict[str, dict]:
    """rank_unknowns 노드가 이번 라운드 후보들의 resource_type에 대해 과거
    통계를 조회할 때 쓴다. 이력이 없는 resource_type은 반환 dict에 키가
    없다 — 호출부가 "이 유형은 이력 없음"을 자연스럽게 구분.

    priority_score(πj 추정치)도 여기서 계산한다 — 어디서도 아직 이 값으로
    직접 의사결정을 하지 않는다(LLM이 계속 직접 선택하고, 이 값은 참고
    지표로만 프롬프트에 노출된다). avg_cost_usd가 0인(과거 전부 search-miss
    로 LLM 호출 없이 실패했거나, 아직 fixture/무료 실행뿐인) 유형은
    0으로 나누지 않고 None을 돌려준다."""
    stats = repo.get_investigation_outcome_stats(resource_types)
    for s in stats.values():
        flip_rate = s["flip_count"] / s["investigated_count"] if s["investigated_count"] else 0.0
        s["flip_rate"] = flip_rate
        s["priority_score"] = (flip_rate / s["avg_cost_usd"]) if s["avg_cost_usd"] > 0 else None
    return stats

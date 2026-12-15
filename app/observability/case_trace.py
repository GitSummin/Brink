"""_append_trace(app/orchestration/graph.py)의 트레이스 단계 1건을 영구
DuckDB 테이블(trace_events)에 기록하고, 설정돼 있으면 Langfuse에도 같은
내용을 이벤트로 보낸다(관측성 인프라, 2026-12-11).

DB 기록과 Langfuse 전송은 서로 독립적인 두 가지 안전장치다: Langfuse
클라이언트가 없어도(계정 미설정) DB 기록은 항상 일어난다 — 영구 트레이스
테이블 자체는 Langfuse 유무와 무관하게 그 자체로 가치가 있다. DB insert를
Langfuse 전송보다 먼저 실행하는 순서도 의도적이다 — Langfuse 쪽에서 예외가
나도 이미 끝난 DB insert는 영향받지 않는다.

concept_resolver.py·investigation_history.py와 동일한 역할 분리 — 이 모듈은
CaseState를 전혀 모르는 순수 함수만 두고, graph.py가 state에서 필요한 값을
뽑아 넘긴다."""

from __future__ import annotations

from datetime import date

from app.ledger import repo
from app.observability.langfuse_client import get_langfuse_client, trace_id_for_case


def record_trace_event(
    *,
    case_id: str,
    ticker: str,
    as_of: date | None,
    step: int,
    stage: str,
    description: str,
    g_min: float | None,
    g_max: float | None,
    verdict: str | None,
    evidence_span_ids: list[str],
) -> None:
    trace_id = trace_id_for_case(case_id)
    repo.insert_trace_event(
        case_id=case_id, ticker=ticker, as_of=as_of, step=step, stage=stage, description=description,
        g_min=g_min, g_max=g_max, verdict=verdict, evidence_span_ids=evidence_span_ids, trace_id=trace_id,
    )

    client = get_langfuse_client()
    if client is None:
        return
    client.create_event(
        trace_context={"trace_id": trace_id},
        name=stage,
        output={"description": description, "g_min": g_min, "g_max": g_max, "verdict": verdict},
        metadata={
            "case_id": case_id, "ticker": ticker, "as_of": str(as_of) if as_of else None,
            "step": step, "evidence_span_ids": evidence_span_ids,
        },
    )

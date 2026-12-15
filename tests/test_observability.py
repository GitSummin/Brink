"""Langfuse SDK 연동 + 영구 트레이스 테이블(관측성 인프라, 2026-12-11) 검증.
실제 Langfuse 네트워크 호출은 한 번도 일어나지 않는다(전부 fake 클라이언트
스텁 또는 monkeypatch)."""

from __future__ import annotations

import uuid
from datetime import date

from app.config import get_settings
from app.ledger import repo
from app.observability import case_trace, langfuse_client
from app.orchestration import graph as graph_module
from app.orchestration.graph import resume_case, start_case
import pytest


class _FakeLangfuseClient:
    def __init__(self):
        self.events: list[dict] = []

    def create_event(self, **kwargs):
        self.events.append(kwargs)


def _fresh_state(ticker: str = "TESTCO", case_id: str | None = None) -> dict:
    # fixture_plan 키 자체를 생략 — "실제 실행"으로 취급되게 한다
    # (test_investigation_history.py의 기존 단위 테스트들과 동일 관례).
    return {"ticker": ticker, "as_of": date(2026, 1, 1), "case_id": case_id or str(uuid.uuid4()), "trace": []}


# --- langfuse_client.py 단위 테스트 ------------------------------------------


def test_get_langfuse_client_is_none_when_keys_blank(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "langfuse_public_key", "")
    monkeypatch.setattr(settings, "langfuse_secret_key", "")
    langfuse_client.reset_langfuse_client_cache()
    try:
        assert langfuse_client.get_langfuse_client() is None
    finally:
        langfuse_client.reset_langfuse_client_cache()


def test_get_langfuse_client_converts_blank_host_to_none(monkeypatch):
    captured = []

    class _FakeSDKClient:
        def __init__(self, **kwargs):
            captured.append(kwargs)

    monkeypatch.setattr(langfuse_client, "Langfuse", _FakeSDKClient)
    settings = get_settings()
    monkeypatch.setattr(settings, "langfuse_public_key", "pk-test")
    monkeypatch.setattr(settings, "langfuse_secret_key", "sk-test")
    monkeypatch.setattr(settings, "langfuse_host", "")  # .env에 실제로 들어올 수 있는 상태
    langfuse_client.reset_langfuse_client_cache()
    try:
        client = langfuse_client.get_langfuse_client()
        assert client is not None
        assert captured[0]["host"] is None
    finally:
        langfuse_client.reset_langfuse_client_cache()


def test_trace_id_for_case_is_deterministic_per_case_id():
    t1 = langfuse_client.trace_id_for_case("case-abc")
    t2 = langfuse_client.trace_id_for_case("case-abc")
    t3 = langfuse_client.trace_id_for_case("case-xyz")
    assert t1 == t2
    assert t1 != t3
    assert len(t1) == 32


# --- case_trace.py + _append_trace 훅 통합 테스트 ---------------------------


def test_append_trace_writes_db_row_and_calls_langfuse(monkeypatch):
    fake = _FakeLangfuseClient()
    monkeypatch.setattr(case_trace, "get_langfuse_client", lambda: fake)
    state = _fresh_state()

    result = graph_module._append_trace(state, "ingest", "테스트 단계", g_min=-100.0, g_max=500.0, verdict="undetermined")

    assert result["trace"][0]["step"] == 1  # 기존 동작(메모리 trace) 변화 없음
    row = repo.get_connection().execute(
        "SELECT stage, step, description, g_min, g_max, verdict, case_id FROM trace_events WHERE case_id = ?",
        [state["case_id"]],
    ).fetchone()
    assert row == ("ingest", 1, "테스트 단계", -100.0, 500.0, "undetermined", state["case_id"])
    assert len(fake.events) == 1 and fake.events[0]["name"] == "ingest"


def test_append_trace_increments_step_and_round_trips_infinite_bound(monkeypatch):
    monkeypatch.setattr(case_trace, "get_langfuse_client", lambda: None)  # Langfuse 미설정 시나리오
    state = _fresh_state()
    state.update(graph_module._append_trace(state, "ingest", "1단계"))
    state.update(graph_module._append_trace(state, "verify_roll_forward", "2단계"))
    state.update(graph_module._append_trace(state, "initial_solve", "3단계", g_min=float("-inf"), g_max=602.4))

    rows = repo.get_connection().execute(
        "SELECT step, stage, g_min, g_max FROM trace_events WHERE case_id = ? ORDER BY step", [state["case_id"]],
    ).fetchall()
    assert [r[0] for r in rows] == [1, 2, 3]
    assert [r[1] for r in rows] == ["ingest", "verify_roll_forward", "initial_solve"]
    assert rows[2][2] == float("-inf") and rows[2][3] == 602.4


def test_append_trace_skips_db_and_langfuse_when_case_id_missing():
    """case_id가 없는 손으로 만든 state(test_investigation_history.py류의
    기존 단위 테스트들과 같은 모양)로 호출해도 예외 없이 조용히 건너뛴다."""
    state = {"ticker": "TESTCO", "as_of": date(2026, 1, 1), "trace": []}
    result = graph_module._append_trace(state, "ingest", "케이스ID 없는 상태")
    assert result["trace"][0]["step"] == 1


def test_append_trace_swallows_recording_exceptions(monkeypatch):
    def _boom(**kwargs):
        raise RuntimeError("시뮬레이션된 DB 장애")

    monkeypatch.setattr(graph_module.case_trace, "record_trace_event", _boom)
    state = _fresh_state()
    result = graph_module._append_trace(state, "ingest", "기록이 실패해도 트레이스는 정상 반환")
    assert result["trace"][0]["stage"] == "ingest"


@pytest.mark.network
def test_fixture_driven_full_case_does_not_write_to_trace_events(monkeypatch):
    monkeypatch.setattr("app.orchestration.graph.find_latest_subsequent_filing", lambda *a, **kw: None)
    fake = _FakeLangfuseClient()
    monkeypatch.setattr(case_trace, "get_langfuse_client", lambda: fake)

    before = repo.get_connection().execute("SELECT count(*) FROM trace_events").fetchone()[0]
    plan = {"rank_1": "rrx_rank_unknowns_round1", "extract_revolving_facility_availability": "rrx_fy2025_credit_facility"}
    r1 = start_case(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=plan)
    r2 = resume_case(r1.case_id, approved=True)
    assert r2.status == "done" and r2.state["final_verdict"] == "sufficiency_confirmed"
    assert len(r2.state["trace"]) > 1  # 메모리 trace는 정상 적재(가드는 DB/Langfuse만 막음)

    after = repo.get_connection().execute("SELECT count(*) FROM trace_events").fetchone()[0]
    assert after == before
    assert fake.events == []

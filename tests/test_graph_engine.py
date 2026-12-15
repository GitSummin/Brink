"""LangGraph StateGraph version of the investigation engine — now with TWO
genuine unknowns (2025 Revolving Facility $1,500M, 2025 Term Facility $850M,
both disclosed in the same real RRX FY2025 10-K, both undrawn as of the
balance-sheet date). Covers:

1. Early stop: investigating just the first (larger, LLM-prioritized) facility
   already confirms the verdict — the second facility is never investigated,
   proven via call counts and the trace, not just the final number.
2. The three scenarios already verified for the single-unknown version
   (evidence exhausted, budget exhausted, scope rejected).
3. HITL-specific: resuming after scope_approval, and *duplicate* resume/approve
   calls on the same case, must not repeat ingestion or any paid (LLM) call —
   checked via both the ledger row count and the cumulative budget counters.
4. Checkpoint persistence across a simulated process restart (drop the
   in-process compiled-graph singleton, reconnect to the same sqlite file).

All fixture-based (deterministic, free, no real Claude calls).
"""

from datetime import date

import pytest

from app.ledger.repo import get_connection
from app.orchestration import graph as graph_module
from app.orchestration.graph import resume_case, start_case


_EARLY_STOP_FIXTURE_PLAN = {
    "rank_1": "rrx_rank_unknowns_round1",  # picks revolving_facility_availability
    "extract_revolving_facility_availability": "rrx_fy2025_credit_facility",
    "dd_question": "rrx_dd_question_revolver",  # only used by the evidence-exhausted test below
    # No "extract_term_facility_availability" entry — if the engine ever
    # tried to investigate it, FixtureNotFound would raise and the test
    # would fail loudly rather than silently passing.
    # No "quasi_debt" entry either — include_quasi_debt defaults to False, so
    # sweep_debt_like never runs for these tests (see test_quasi_debt.py for
    # the dedicated, policy-enabled scenarios).
}


@pytest.fixture(autouse=True)
def _stub_falsify_lookup(monkeypatch):
    """falsify_conclusion makes a real EDGAR call by default; every test in
    this file *except* the dedicated falsify tests below just wants a fast,
    deterministic 'nothing subsequent to check' pass — those tests override
    this per-test (monkeypatch is function-scoped, so a later setattr in the
    test body simply takes over for the rest of that test)."""
    monkeypatch.setattr("app.orchestration.graph.find_latest_subsequent_filing", lambda *a, **kw: None)


def _fresh_ticker_case_kwargs(**overrides):
    kwargs = dict(ticker="RRX", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=_EARLY_STOP_FIXTURE_PLAN)
    kwargs.update(overrides)
    return kwargs


@pytest.mark.network
def test_success_path_investigates_only_the_decisive_facility():
    r1 = start_case(**_fresh_ticker_case_kwargs())
    assert r1.status == "pending_approval"
    assert r1.interrupt["ticker"] == "RRX"
    assert r1.interrupt["tau"] == 0.0

    r2 = resume_case(r1.case_id, approved=True)
    assert r2.status == "done"
    s = r2.state

    stages = [t["stage"] for t in s["trace"]]
    assert stages == [
        "ingest", "verify_roll_forward", "check_constraints", "initial_solve", "rank_unknowns", "investigate",
        "recompute", "falsify_conclusion", "terminal",
    ]

    initial = next(t for t in s["trace"] if t["stage"] == "initial_solve")
    assert initial["g_min"] == float("-inf")
    assert round(initial["g_max"], 1) == 602.4
    assert initial["verdict"] == "undetermined"

    rank_step = next(t for t in s["trace"] if t["stage"] == "rank_unknowns")
    assert "2025 Revolving Facility" in rank_step["description"]

    investigate_step = next(t for t in s["trace"] if t["stage"] == "investigate")
    assert "2025 Revolving Facility" in investigate_step["description"]
    assert "Term Facility" not in investigate_step["description"]

    recompute_step = next(t for t in s["trace"] if t["stage"] == "recompute")
    assert "추가 조사 불필요" in recompute_step["description"]  # remaining candidate explicitly not investigated

    # The second facility was never touched.
    assert s["investigated_names"] == ["revolving_facility_availability"]
    assert s["remaining_candidates"] == ["term_facility_availability"]
    assert "term_facility_availability" not in s["resolved_resources"]

    # Term facility stays genuinely unresolved (still an unbounded unknown),
    # so final_g_min is honestly still -inf — but final_g_max already clears
    # τ, which is sufficient to confirm the verdict regardless. This is the
    # mathematical reason the loop can stop here: the worst case already
    # passes, so nothing the second facility could reveal would change the
    # verdict (it can only move G further negative, never worse).
    assert s["final_g_min"] == float("-inf")
    assert round(s["final_g_max"], 1) == -897.6
    assert s["final_verdict"] == "sufficiency_confirmed"
    assert s["terminal_reason"] == "verdict_stable"
    assert s["falsification_status"] == "passed"

    # 10 tool calls (get_filings + 3×xbrl + check_constraints + solve×2 +
    # rank_unknowns + locate_sections + falsify's get_filings), 2 LLM calls
    # (rank_unknowns + extract — falsify's own lookup is stubbed to "nothing
    # subsequent found" in this test, so it costs a tool call but no LLM call).
    # verify_roll_forward appears in the trace but deliberately does NOT touch
    # tool_calls_used/llm_calls_used/cost_usd_used — see its own docstring
    # (graph.py) for why: this auxiliary check must not shrink the core
    # investigation loop's affordable budget.
    assert s["tool_calls_used"] == 10
    assert s["llm_calls_used"] == 2


@pytest.mark.network
def test_duplicate_approve_does_not_repeat_ingestion_or_paid_calls():
    conn = get_connection()
    before = conn.execute(
        "SELECT count(*) FROM evidence_spans WHERE accession_number = '0000082811-26-000054'"
    ).fetchone()[0]

    r1 = start_case(**_fresh_ticker_case_kwargs())
    assert r1.status == "pending_approval"

    r2 = resume_case(r1.case_id, approved=True)
    assert r2.status == "done"
    assert r2.state["tool_calls_used"] == 10
    assert r2.state["llm_calls_used"] == 2
    cost_after_first_approve = r2.state["cost_usd_used"]

    after = conn.execute(
        "SELECT count(*) FROM evidence_spans WHERE accession_number = '0000082811-26-000054'"
    ).fetchone()[0]
    assert after - before == 4  # exactly one ingest's worth of spans + 1 investigate span

    # Simulate a duplicate /approve request (e.g. a retried HTTP call) landing
    # on the same already-finished case_id — twice, for good measure.
    for _ in range(2):
        r_dup = resume_case(r1.case_id, approved=True)
        assert r_dup.status == "done"
        assert r_dup.state["tool_calls_used"] == 10
        assert r_dup.state["llm_calls_used"] == 2
        assert r_dup.state["cost_usd_used"] == cost_after_first_approve  # unchanged — no new paid calls
        after_dup = conn.execute(
            "SELECT count(*) FROM evidence_spans WHERE accession_number = '0000082811-26-000054'"
        ).fetchone()[0]
        assert after_dup == after  # unchanged — no new ledger rows


@pytest.mark.network
def test_pending_case_survives_simulated_process_restart():
    """No prior test covered checkpoint persistence across a process restart.
    Simulates one by dropping the in-process compiled-graph singleton (not the
    on-disk sqlite file) and reconnecting, exactly like a fresh process would."""
    r1 = start_case(**_fresh_ticker_case_kwargs())
    assert r1.status == "pending_approval"
    case_id_before_restart = r1.case_id

    graph_module.reset_compiled_graph_cache()  # drop in-memory graph object; sqlite file untouched

    # A "new process" picks up the same on-disk checkpoint file and resumes
    # using the case_id from before the restart — same case_id, not a new one.
    r2 = resume_case(case_id_before_restart, approved=True)
    assert r2.status == "done"
    assert r2.state["final_verdict"] == "sufficiency_confirmed"
    assert r2.state["tool_calls_used"] == 10


def test_scope_rejected_runs_nothing():
    r1 = start_case(**_fresh_ticker_case_kwargs())
    r2 = resume_case(r1.case_id, approved=False)
    assert r2.status == "done"
    assert r2.state["terminal_reason"] == "scope_rejected"
    assert r2.state.get("tool_calls_used", 0) == 0  # ingest never ran


@pytest.mark.network
def test_initial_solve_confirmed_without_investigation_then_falsified_safely():
    """Regression: a case already confirmed right after initial_solve (zero
    unknowns need investigating) used to route straight into
    falsify_conclusion, which unconditionally reads state["final_verdict"]/
    "final_g_min"/"final_g_max" — keys only recompute() ever wrote. That
    crashed with a real KeyError the first time this path was exercised for
    real: RRX's FY2024 10-K (filed 2025-02-21), D=$5.0M, cash=$393.5M — cash
    alone already covers D regardless of what the credit facility turns out
    to be, so investigation never runs at all. Real EDGAR ingest, no LLM call
    anywhere on this path (nothing to extract, and the autouse falsify stub
    short-circuits before any filing lookup)."""
    r1 = start_case(ticker="RRX", as_of=date(2025, 3, 1), tau=0.0, fixture_plan={})
    assert r1.status == "pending_approval"

    r2 = resume_case(r1.case_id, approved=True)
    assert r2.status == "done"
    s = r2.state

    assert s["pre_verdict"] == "sufficiency_confirmed"
    assert round(s["pre_g_max"], 1) == -388.5

    stages = [t["stage"] for t in s["trace"]]
    assert "rank_unknowns" not in stages and "investigate" not in stages  # never needed
    assert "recompute" in stages  # the fix: always set final_* before falsify_conclusion

    assert s["final_verdict"] == "sufficiency_confirmed"
    assert round(s["final_g_max"], 1) == -388.5
    assert s["final_g_min"] == float("-inf")  # 신용시설이 여전히 상한 없는 미확인 — 최선 시나리오는 무한
    assert s["falsification_status"] == "passed"  # stubbed lookup — no subsequent filing to falsify against
    assert s["cost_usd_used"] == 0.0  # LLM 호출 전혀 없음


@pytest.mark.network
def test_evidence_not_found_ends_undetermined(monkeypatch):
    """2026-12-06 수정 이후: 첫 후보(리볼빙) 조사가 근거를 찾지 못해도
    남은 후보(텀 시설)가 있고 예산이 남아 있으면 바로 끝내지 않고 재시도
    한다(_investigate_failure_outcome) — 이 테스트는 "재시도까지 했는데도
    두 후보 다 근거를 못 찾는" 진짜 전수 소진 시나리오다. 한 후보만
    실패하고 다른 후보가 남아 있는데도 즉시 끝나버리는(재시도하지 않는)
    옛 동작은 바로 아래 test_first_candidate_failure_retries_second_
    candidate_then_recomputes가 대신 검증한다."""
    monkeypatch.setattr("app.orchestration.graph.locate_sections", lambda *a, **kw: [])

    plan = {**_EARLY_STOP_FIXTURE_PLAN, "rank_2": "rrx_rank_unknowns_round2", "dd_question": "rrx_dd_question_term_fully_exhausted"}
    r1 = start_case(**_fresh_ticker_case_kwargs(fixture_plan=plan))
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    assert s["terminal_reason"] == "evidence_exhausted"
    assert s["final_verdict"] == "undetermined"
    # rank_unknowns×2(라운드1·2) + dd_question phrasing ran; extract_objects
    # never reached either round (locate_sections returned nothing both times).
    assert s.get("llm_calls_used", 0) == 3
    stages = [t["stage"] for t in s["trace"]]
    assert "recompute" not in stages
    assert stages.count("rank_unknowns") == 2  # 재시도로 두 번째 후보까지 조사
    assert stages.count("investigate") == 2
    assert "draft_dd_question" in stages

    q = s["dd_question"]
    assert q["computable"] is True
    # 재시도로 두 후보 다 소진됐으므로, 마지막으로 조사된(텀 시설)이 질의 대상.
    assert q["decisive_variable"] == "term_facility_availability"
    # breakeven = D - cash - τ = 1124.1 - 521.7 - 0 (끝까지 아무것도 확정되지 않음)
    assert round(q["breakeven_value"], 1) == 602.4
    assert "602.4" in q["question_text"]
    assert q["required_data"]  # non-empty — what to go get, per the user's request
    # 더 조사할 후보가 하나도 남지 않았으므로(두 후보 다 소진), 이번에는
    # if_no가 결론적(부족확정 가능성 명시)이어야 한다 — 바로 위 docstring이
    # 설명하는 대로, 이 지점에서 더 조사할 데가 없다는 뜻이기 때문이다.
    assert "부족확정으로 귀결" in q["if_no"]
    # D and cash both come from the same original 10-K — no date mixing here.
    assert {b["accession"] for b in q["basis"]} == {"0000082811-26-000054"}


@pytest.mark.network
def test_first_candidate_failure_retries_second_candidate_then_recomputes(monkeypatch):
    """사용자 지침(2026-12-06, NDSN real 실행에서 재현된 버그 수정) —
    첫 후보에서 근거를 찾지 못해도 판정을 바꿀 수 있는 다른 후보가 있고
    예산이 남으면 다음 후보를 조사해야 한다. 특정 티커 전용 분기가
    아니라 공통 규칙(_investigate_failure_outcome)으로 고정한다 — RRX의
    기존 2-후보 curated 시나리오로 검증하지만, 같은 코드 경로가 NDSN
    같은 신규 발행사 공통 경로에도 그대로 적용된다."""
    def _locate_sections_fail_only_for_revolver(document_text, query, top_k=1):
        if "Revolving" in query or "2025 Revolving" in query:
            return []
        from app.retrieval.bm25_index import locate_sections as real_locate_sections
        return real_locate_sections(document_text, query, top_k=top_k)

    monkeypatch.setattr("app.orchestration.graph.locate_sections", _locate_sections_fail_only_for_revolver)

    plan = {
        "rank_1": "rrx_rank_unknowns_round1",  # picks revolving_facility_availability first
        "rank_2": "rrx_rank_unknowns_round2",  # picks term_facility_availability next
        "extract_term_facility_availability": "rrx_fy2025_term_facility",
        # term 발췌 창에 revolving 키워드가 근접 등장(실제 RRX 10-K 원문,
        # 고도화 3단계 keyword_collision 트리거) — 850.0이 실제로 맞는
        # 값이므로 합의 fixture로 통과.
        "cross_check_term_facility_availability": "synthetic_cross_check_agree",
    }
    r1 = start_case(**_fresh_ticker_case_kwargs(fixture_plan=plan))
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    stages = [t["stage"] for t in s["trace"]]
    investigate_steps = [t for t in s["trace"] if t["stage"] == "investigate"]
    assert len(investigate_steps) == 2
    assert "[검색 누락]" in investigate_steps[0]["description"]
    assert "2025 Revolving Facility" in investigate_steps[0]["description"]
    assert "[근거검증 통과]" in investigate_steps[1]["description"]
    assert "2025 Term Facility" in investigate_steps[1]["description"]

    # The failed candidate never got resolved; the retried one did.
    assert "revolving_facility_availability" not in s["resolved_resources"]
    assert s["resolved_resources"]["term_facility_availability"] == 850.0
    assert "recompute" in stages  # the retry's success reached recompute, not draft_dd_question
    assert "draft_dd_question" not in stages


@pytest.mark.network
def test_budget_exhausted_stops_before_investigating():
    r1 = start_case(**_fresh_ticker_case_kwargs(max_tool_calls=5))
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    assert s["terminal_reason"] == "budget_exhausted"
    assert s["final_verdict"] == "undetermined"
    stages = [t["stage"] for t in s["trace"]]
    assert "investigate" not in stages
    assert "recompute" not in stages


def test_recompute_loops_back_when_first_facility_alone_is_not_enough():
    """Direct unit test of recompute()/route_after_recompute() on a synthetic
    state (no graph execution, no network calls) with an inflated D so that
    resolving only the revolving facility ($1,500M) is genuinely insufficient —
    proves the loop CAN continue to a second round when actually needed, not
    only that it always stops early. Complements the real-RRX early-stop test
    above, which can't exercise this branch (resolving the first facility
    there is already enough)."""
    from app.orchestration.graph import _RRX_CURATED_CANDIDATES, recompute, route_after_recompute

    state_after_round1 = {
        "d_value": 3000.0, "cash_value": 521.7, "tau": 0.0,
        "resolved_resources": {"revolving_facility_availability": 1500.0},
        "remaining_candidates": ["term_facility_availability"],
        "credit_facility_candidates": _RRX_CURATED_CANDIDATES,
        "tool_calls_used": 9, "llm_calls_used": 2, "cost_usd_used": 0.01,
        "max_tool_calls": 12, "max_llm_calls": 6, "max_cost_usd": 3.0,
        "trace": [],
    }
    update1 = recompute(state_after_round1)
    assert update1["final_verdict"] == "undetermined"  # 3000 - 521.7 - 1500 = 978.3 > 0, still a shortfall on worst case... but best case (term facility fully available) could still close it
    state_after_round1.update(update1)
    assert route_after_recompute(state_after_round1) == "rank_unknowns"  # loops back — budget allows it, candidate remains

    state_after_round2 = dict(state_after_round1)
    state_after_round2["resolved_resources"] = {
        "revolving_facility_availability": 1500.0, "term_facility_availability": 850.0,
    }
    state_after_round2["remaining_candidates"] = []
    update2 = recompute(state_after_round2)
    state_after_round2.update(update2)
    # 3000 - (521.7 + 1500 + 850) = 128.3 > 0 → shortfall even with both resolved
    assert round(update2["final_g_min"], 1) == round(update2["final_g_max"], 1) == 128.3
    assert update2["final_verdict"] == "shortfall_confirmed"
    # No candidates left, so this doesn't loop back to rank_unknowns — but it
    # does still owe one falsify_conclusion pass before finalizing (falsify
    # hasn't run yet in this synthetic state, so falsification_status is
    # still its default "not_run").
    assert route_after_recompute(state_after_round2) == "falsify_conclusion"


# ── 2026-12-14: 미확인 자원의 상한(공시된 약정한도) 반영 ──────────────
#
# 이전에는 모든 호출부가 UnknownVar(upper=None)을 넘겨 G_min이 항상 -inf였고,
# classify_verdict가 `g_min > tau`일 때만 부족확정을 내므로 **미확인이 남아
# 있는 한 부족확정이 구조적으로 불가능**했다(저장된 부족확정 3건이 전부
# 미확인 0건인 것이 그 증거). 충족확정은 g_max로 조기에 나는데 부족확정만
# 전수 소진을 요구하는, 신용위험 도구로서 거꾸로인 비대칭이었다.

def test_unknowns_for_uses_disclosed_cap_when_available():
    """candidate_upper_bounds에 기록된 약정한도가 UnknownVar.upper로
    들어가고, 없는 자원은 기존대로 upper=None(진짜 무한)이어야 한다."""
    from app.orchestration.graph import _unknowns_for

    state = {"candidate_upper_bounds": {"a": 1500.0}}
    a, b = _unknowns_for(state, ["a", "b"])
    assert (a.name, a.lower, a.upper) == ("a", 0.0, 1500.0)
    assert (b.name, b.lower, b.upper) == ("b", 0.0, None)

    # 기록이 아예 없는 과거 체크포인트에서도 안전해야 한다.
    assert _unknowns_for({}, ["a"])[0].upper is None


def test_disclosed_caps_make_shortfall_confirmable_without_exhausting_candidates():
    """핵심 회귀 방지 — '공시된 한도를 전부 당겨 써도 모자란다'는 추론이
    실제로 부족확정을 만들어내는지. 한도가 충분하면 여전히 미확정이어야
    한다(상한을 넣었다고 무조건 확정이 나면 안 된다)."""
    from app.orchestration.graph import _unknowns_for
    from app.solver.milp import classify_verdict, solve_bounds

    # D=1000, 현금=200 -> 미확인이 전부 0이면 부족 800
    def verdict(bounds):
        unknowns = _unknowns_for({"candidate_upper_bounds": bounds}, ["a", "b"])
        r = solve_bounds(d_value=1000.0, r_known=200.0, unknowns=unknowns)
        return classify_verdict(r.g_min, r.g_max, 0.0), r

    # 상한 없음(기존 동작) — 하한이 -inf라 확정 불가
    v, r = verdict({})
    assert v == "undetermined" and r.g_min == float("-inf")

    # 한도 합계 250 < 부족 800 -> 전부 당겨 써도 모자람 -> 부족확정
    v, r = verdict({"a": 100.0, "b": 150.0})
    assert v == "shortfall_confirmed"
    assert r.g_min == 550.0 and r.g_max == 800.0

    # 한도 합계 900 > 부족 800 -> 덮을 수도 있으므로 미확정 유지
    v, _ = verdict({"a": 400.0, "b": 500.0})
    assert v == "undetermined"


def test_terminal_recomputes_with_disclosed_caps_when_all_candidates_failed():
    """실측으로 발견한 공백(GT·애경케미칼·MAR에서 재현) — 후보를 전부
    조사했는데 전부 실패하면 remaining_candidates가 비고, 그 경로는
    recompute를 거치지 않고 draft_dd_question -> terminal로 간다.
    draft_dd_question_node는 범위를 재계산하지 않으므로 초기 산출값
    (G_min=-inf)이 그대로 남아, 조사 중 기록한 약정한도 상한이 **쓰이지
    않았다**. finalize()에서 확정되지 않은 **전체 후보**를 대상으로 다시
    계산해야 한다(remaining = '아직 조사 안 한 것'이지 '모르는 것'이 아님).
    """
    from app.orchestration.graph import _resolve_with_disclosed_caps_at_terminal

    base = {
        "d_value": 1000.0, "cash_value": 200.0, "tau": 0.0,
        "resolved_resources": {},
        "credit_facility_candidates": [{"name": "a", "label": "A"}, {"name": "b", "label": "B"}],
        "remaining_candidates": [],  # 전부 조사했고 전부 실패한 상태
    }

    # 기록된 상한이 없으면 아무것도 하지 않는다(기존 동작 보존).
    assert _resolve_with_disclosed_caps_at_terminal(base) is None
    assert _resolve_with_disclosed_caps_at_terminal({**base, "candidate_upper_bounds": {}}) is None

    # 한도 합계 250 < 부족 800 -> 전부 당겨 써도 모자람 -> 부족확정
    g_min, g_max, verdict = _resolve_with_disclosed_caps_at_terminal(
        {**base, "candidate_upper_bounds": {"a": 100.0, "b": 150.0}}
    )
    assert (g_min, g_max, verdict) == (550.0, 800.0, "shortfall_confirmed")

    # 이미 확정된 자원은 미확인에서 빠지고 r_known으로 들어간다.
    g_min2, g_max2, _ = _resolve_with_disclosed_caps_at_terminal({
        **base, "resolved_resources": {"a": 300.0}, "candidate_upper_bounds": {"b": 150.0},
    })
    assert g_max2 == 1000.0 - (200.0 + 300.0)      # 500 — b가 0일 때
    assert g_min2 == 1000.0 - (200.0 + 300.0 + 150.0)  # 350 — b를 한도까지 썼을 때


def test_disclosed_upper_bound_rejects_unconverted_billion_literal():
    """환산되지 않은 "billion" 값을 상한으로 받지 않는다 (DEFECT_LOG.md D-145).

    2026-12-11 선검증에서 CHTR이 미결 -> 부족확정으로 뒤집혔고, 그게 거짓
    확정이었다. 원문은 "borrowing capacity of $2.0 billion"인데 파이프라인
    기준 단위(백만 달러)로 2.0이 그대로 상한이 됐다 — 실제로는 2,000.0이다.

    상한이 1/1000로 작게 잡히면 G_min이 그만큼 커져서 "한도를 전부 끌어
    써도 모자란다"는 결론을 **근거 없이** 만들어낸다. 가용액 추출이 틀리면
    미결로 떨어지지만, 상한이 틀리면 틀린 **확정**이 나온다 — 이 프로젝트가
    가장 피해야 하는 실패 방식이다.
    """
    from types import SimpleNamespace

    from app.orchestration.graph import _disclosed_upper_bound_from_failed_extraction

    window = (
        "The EIP Financing Facility was increased to a borrowing capacity of "
        "$2.0 billion in November 2025. The carrying value of borrowings was "
        "$1.4 billion as of December 31, 2025."
    )
    extraction = SimpleNamespace(
        committed_amount=2.0,          # 모델이 billion을 그대로 반환
        facility_name="EIP Financing Facility",
        currency="USD",
    )
    bound = _disclosed_upper_bound_from_failed_extraction(
        {"d_value": 1055.0, "cash_value": 477.0},
        extraction,
        candidate={"label": "EIP Financing Facility", "name_keywords": ("EIP Financing Facility",)},
        window_text=window,
        document_text=window,
        adapter=SimpleNamespace(market="us-gaap", source_system="SEC_EDGAR"),
        is_curated=False,
    )
    assert bound is None, (
        f"환산 안 된 billion 값({extraction.committed_amount})이 상한으로 통과했다 "
        f"-> {bound}. 이러면 거짓 부족확정이 난다."
    )

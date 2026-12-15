"""후보 순서 비결정성 회귀 — 사용자 지침(2026-12-07): "동일 공시 입력으로
리볼버 우선, 첫 후보 실패, $35M 후보 우선 경로를 각각 확인해주세요."

NDSN(Nordson, 공통 EDGAR 경로 — RRX처럼 curated 후보 목록이 없는 발행사)의
real 10-K(accession 0000072331-25-000144)를 그대로 쓰되, 후보 순위·추출
LLM 응답만 고정 fixture로 바꿔 세 가지 조사 순서를 결정적으로 재현한다.
EdgarClient/locate_sections는 전부 real(무료, 결정적) — fixture는 discover_
facilities/rank_unknowns/extract_credit_facility 세 LLM 호출 지점에만 적용.

세 시설의 실제 원문 사실(전부 real 10-K로 확인, 2026-12-06~07):
- 364-Day Term Loan Facility: 2023년 ARAG 인수 브릿지론, 원문이 "was
  subsequently paid off in September 2023"라고 명시 — 더 이상 존재하지
  않는 죽은 시설. _excerpt_states_facility_terminated 코드 백스톱(2026-12-07
  신설)이 추출 시도 자체를 막아야 한다.
- Term Loan Facility: 약정 $300,000천, 인출 $265,000천, 가용 $35,000천
  =$35.0M. 원문: "We were in compliance with all covenants ... and the
  amount we could borrow would not have been limited by any debt
  covenants" — 코베넌트 제약 없이 실제로 인출 가능. 만기 2026-06(필링
  기준일 2025-10-31 기준 아직 유효).
- Revolving Facility: 약정(2024-06 증액 후) $922,500천, 인출 $135,000천,
  가용 $787,500천=$787.5M. 만기 2028-06.

D=315.0, 현금=108.442, 결손(τ=0 기준)=206.558 — $35.0M 단독으로는 결손을
못 넘기고(206.558-35.0=171.558>0), $787.5M 단독으로는 압도적으로 넘긴다
(206.558-787.5<0).
"""

from datetime import date

import pytest

from app.orchestration.graph import resume_case, start_case

_D_MINUS_CASH = 206.558  # D(315.0) - 현금(108.442), τ=0 기준 결손

_DISCOVERY_FIXTURE = "ndsn_discover_facilities_real"
_EXTRACT_TERM_LOAN = "ndsn_extract_term_loan_facility_real"
_EXTRACT_REVOLVING = "ndsn_extract_revolving_facility_real"
_RANK_364DAY = "ndsn_rank_picks_364day_term_loan"
_RANK_TERM_LOAN = "ndsn_rank_picks_term_loan_facility"
_RANK_REVOLVING = "ndsn_rank_picks_revolving_facility"


def _ndsn_case_kwargs(fixture_plan: dict[str, str], **overrides):
    kwargs = dict(
        ticker="NDSN", as_of=date(2026, 12, 3), tau=0.0, fixture_plan=fixture_plan,
        # 여러 라운드의 investigate()를 거치므로 기본 예산(12 tool / 6 llm)보다
        # 넉넉하게 잡는다 — 여기서 확인하려는 건 "조사가 이어지는가"이지
        # "기본 예산 안에서 끝나는가"가 아니다.
        max_tool_calls=20, max_llm_calls=12,
    )
    kwargs.update(overrides)
    return kwargs


@pytest.fixture(autouse=True)
def _stub_falsify_lookup(monkeypatch):
    """falsify_conclusion의 실제 후속 10-Q 조회(네트워크)는 이 비결정성
    질문과 무관하므로 분리한다 — test_graph_engine.py의 기존 패턴과 동일."""
    monkeypatch.setattr("app.orchestration.graph.find_latest_subsequent_filing", lambda *a, **kw: None)


@pytest.mark.network
def test_revolver_first_resolves_sufficiency_in_one_round():
    """리볼버(787.5M)를 바로 선택하면 1회 조사만으로 확정돼야 한다 —
    저장된 eval/results/new_issuer_pilot/NDSN.json의 real 실행과 교차검증."""
    plan = {
        "discover_facilities": _DISCOVERY_FIXTURE,
        "rank_1": _RANK_REVOLVING,
        "extract_revolving_facility_2": _EXTRACT_REVOLVING,
        # NDSN 발췌 창에 다른 시설 키워드가 근접 등장(고도화 3단계
        # keyword_collision 트리거) — 787.5가 실제로 맞는 값이므로 합의
        # fixture로 통과.
        "cross_check_revolving_facility_2": "synthetic_cross_check_agree",
    }
    r1 = start_case(**_ndsn_case_kwargs(plan))
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    assert s["final_verdict"] == "sufficiency_confirmed"
    assert s["terminal_reason"] == "verdict_stable"
    assert s["resolved_resources"] == {"revolving_facility_2": 787.5}
    assert round(s["final_g_max"], 1) == round(_D_MINUS_CASH - 787.5, 1)
    investigate_steps = [t for t in s["trace"] if t["stage"] == "investigate"]
    assert len(investigate_steps) == 1  # 추가 조사 없이 1회로 종료


@pytest.mark.network
def test_dead_facility_first_is_rejected_then_retries_to_sufficiency():
    """첫 후보(364-Day Term Loan, 이미 2023년에 상환된 시설)가 실패하면
    즉시 다음 후보(Term Loan Facility, $35M — 단독으로는 결손을 못 넘김)로
    넘어가고, 그마저 부족하면 다시 다음 후보(Revolving, $787.5M)로 이어져
    최종적으로 올바르게 확정돼야 한다 — "첫 후보 실패 후 유효 후보로
    넘어가는 경로"(사용자 지침)를 NDSN 자신의 real 데이터로 고정."""
    plan = {
        "discover_facilities": _DISCOVERY_FIXTURE,
        "rank_1": _RANK_364DAY,
        "rank_2": _RANK_TERM_LOAN,
        "rank_3": _RANK_REVOLVING,
        "extract_term_loan_facility_1": _EXTRACT_TERM_LOAN,
        "extract_revolving_facility_2": _EXTRACT_REVOLVING,
        # NDSN 발췌 창에 다른 시설 키워드가 근접 등장(고도화 3단계
        # keyword_collision 트리거) — 각 값이 실제로 맞으므로 합의 fixture로 통과.
        "cross_check_term_loan_facility_1": "synthetic_cross_check_agree",
        "cross_check_revolving_facility_2": "synthetic_cross_check_agree",
        # 364_day_term_loan_facility_0에 대한 extract fixture는 의도적으로
        # 없음 — _excerpt_states_facility_terminated 코드 백스톱이 LLM
        # 호출 자체를 막아야 하므로, 혹시라도 그 가드가 뚫려 real 추출을
        # 시도하면 FixtureNotFound로 이 테스트가 시끄럽게 실패한다.
    }
    r1 = start_case(**_ndsn_case_kwargs(plan))
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    investigate_steps = [t for t in s["trace"] if t["stage"] == "investigate"]
    assert len(investigate_steps) == 3
    assert "[시설 상환·종료 확인됨]" in investigate_steps[0]["description"]
    assert "364-Day Term Loan Facility" in investigate_steps[0]["description"]
    assert "[근거검증 통과]" in investigate_steps[1]["description"]
    assert "Term Loan Facility" in investigate_steps[1]["description"]
    assert "[근거검증 통과]" in investigate_steps[2]["description"]
    assert "Revolving Facility" in investigate_steps[2]["description"]

    # 실패한 첫 후보는 끝내 resolved로 남지 않는다 — 두 유효 후보만 반영.
    assert "364_day_term_loan_facility_0" not in s["resolved_resources"]
    assert s["resolved_resources"]["term_loan_facility_1"] == 35.0
    assert s["resolved_resources"]["revolving_facility_2"] == 787.5
    assert s["final_verdict"] == "sufficiency_confirmed"
    assert s["terminal_reason"] == "verdict_stable"


@pytest.mark.network
def test_35m_facility_alone_does_not_prematurely_confirm_sufficiency():
    """사용자 지침: "$35M만 채택한 시점에는 상한이 약 +171.6M이므로
    충족확정으로 조기 종료하지 않아야 합니다. 이후 판정을 바꿀 후보가
    남아 있고 예산이 충분하면 조사가 이어지는지 확인해주세요." Term Loan
    Facility($35M)를 첫 후보로(실패 경로 없이) 바로 선택했을 때, 그 한
    번의 조사만으로는 판정이 끝나지 않고 다음 후보(Revolving)로 반드시
    이어지는지 직접 확인한다."""
    plan = {
        "discover_facilities": _DISCOVERY_FIXTURE,
        "rank_1": _RANK_TERM_LOAN,
        "rank_2": _RANK_REVOLVING,
        "extract_term_loan_facility_1": _EXTRACT_TERM_LOAN,
        "extract_revolving_facility_2": _EXTRACT_REVOLVING,
        # NDSN 발췌 창에 다른 시설 키워드가 근접 등장(고도화 3단계
        # keyword_collision 트리거) — 각 값이 실제로 맞으므로 합의 fixture로 통과.
        "cross_check_term_loan_facility_1": "synthetic_cross_check_agree",
        "cross_check_revolving_facility_2": "synthetic_cross_check_agree",
    }
    r1 = start_case(**_ndsn_case_kwargs(plan))
    r2 = resume_case(r1.case_id, approved=True)
    s = r2.state

    # Term Loan 단독 조사 직후의 recompute 단계를 trace에서 직접 확인 —
    # g_max가 양수(미결)로 남아 조사를 중단하지 않았어야 한다.
    recompute_steps = [t for t in s["trace"] if t["stage"] == "recompute"]
    assert len(recompute_steps) >= 1
    first_recompute = recompute_steps[0]
    assert round(first_recompute["g_max"], 1) == round(_D_MINUS_CASH - 35.0, 1) == 171.6
    assert first_recompute["g_max"] > 0  # τ=0 초과 — 아직 미결, 조기 종료 금지
    assert first_recompute["verdict"] != "sufficiency_confirmed"

    investigate_steps = [t for t in s["trace"] if t["stage"] == "investigate"]
    assert len(investigate_steps) == 2  # Term Loan만으로 멈추지 않고 Revolving까지 이어짐
    assert s["resolved_resources"]["term_loan_facility_1"] == 35.0
    assert s["resolved_resources"]["revolving_facility_2"] == 787.5
    assert s["final_verdict"] == "sufficiency_confirmed"
    assert round(s["final_g_max"], 1) == round(_D_MINUS_CASH - 35.0 - 787.5, 1)

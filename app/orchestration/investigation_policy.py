"""investigation_policy — "조사를 더 해야 하는가?"를 세 발행사 파이프라인이
공통으로 쓰는 하나의 규칙으로 답한다.

이 질문은 두 개의 서로 다른 결정과 구분해야 한다(사용자 요청 — "추가 변수
조사를 멈추는 판단과 후속 공시에서 반대 근거를 확인하는 절차는 구분"):

1. **이 결정(여기)** — 지금 조회 중인 공시 안에서, 아직 안 조사한 미확인
   변수를 "가장 보수적으로"(상한 없음) 가정해도 판정이 이미 확정되면, 그
   변수는 조사하지 않고 멈춘다. 판정을 절대 바꿀 수 없는 조사는 하지 않는
   것 — 비용을 아끼는 동시에, "조사했다"는 사실 자체가 판정에 영향을 줄
   근거가 못 된다는 걸 분명히 한다.
2. **falsify_conclusion(별도 단계)** — 이미 확정된 판정을 내놓기 전에,
   이번과는 다른(보통 더 나중에 접수된) 공시를 찾아 그 공시가 반대 근거를
   담고 있는지 확인한다. 1번은 "이 공시 안에서 더 볼 게 있는가"이고,
   falsify_conclusion은 "다른 공시가 이미 내린 결론을 뒤집는가"다 — 같은
   "그만 봐도 되는가"처럼 보이지만 시점과 대상이 다른 별개의 결정이다.

세 파이프라인(RRX의 `graph.py`, 국도화학의 `case_pipeline_kr.py`,
Tupperware의 `case_pipeline_tup.py`) 모두 이 함수로 재계산한다. 국도화학·
Tupperware는 미확인 변수가 원래 1개뿐이라 이 분기가 거의 항상 자명하게
끝나지만("더 이상 미확인 변수 없음"), 같은 함수를 쓰는 것 자체가 — 미확인
변수가 여러 개로 늘어나도 같은 규칙이 그대로 적용된다는 — 일관성의 증거다.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.solver.milp import BranchGroup, UnknownVar, classify_verdict, solve_bounds


@dataclass
class InvestigationDecision:
    g_min: float
    g_max: float
    verdict: str
    should_continue: bool  # True면 remaining_names 중 하나를 더 조사해야 함(어느 것을 고를지는 이 함수의 범위 밖)
    reason: str  # 트레이스에 그대로 쓸 수 있는 한국어 사유


def decide_continue_investigation(
    d_value: float, cash_value: float, resolved: dict[str, float],
    remaining_names: list[str], tau: float, *, remaining_labels: dict[str, str] | None = None,
    resolved_branch_groups: list[BranchGroup] | None = None,
) -> InvestigationDecision:
    """남은 미확인 변수 전부를 "상한 없음"(가장 보수적인 가정)으로 두고
    재계산한다. 그래도 판정이 확정(미결이 아님)이면 그 변수들은 더 조사할
    필요가 없다 — 어떤 실제 값이 나오든 판정을 바꿀 수 없기 때문이다.
    아직 미결이면 remaining_names 중 하나를 더 조사해야 한다는 뜻이다
    (어느 걸 고를지는 `rank_unknowns`의 몫).

    resolved_branch_groups: "조사는 끝났지만 원문 해석이 갈리는" 자원(예:
    extract_credit_facility가 ambiguity.is_ambiguous=true로 반환하고, 그
    분기가 available_amount 자체에 영향을 주는 경우) — `resolved`(단일
    점값으로 확정된 자원)와는 다르다. 이런 자원은 resolved dict에 넣지
    않고 이 파라미터로 따로 전달한다 — solve_bounds가 Σb_k=1 제약으로
    두 분기 중 "확정 안 됐지만 둘 중 하나"를 범위에 그대로 반영한다(어느
    분기가 맞는지 추정하지 않음, classify_verdict의 최악/최선 케이스
    철학과 동일 원칙)."""
    labels = remaining_labels or {}
    unknowns = [UnknownVar(name=n, lower=0.0, upper=None) for n in remaining_names]
    result = solve_bounds(
        d_value=d_value, r_known=cash_value + sum(resolved.values()), unknowns=unknowns,
        branch_groups=resolved_branch_groups,
    )
    verdict = classify_verdict(result.g_min, result.g_max, tau)

    if verdict != "undetermined" or not remaining_names:
        if remaining_names:
            names = ", ".join(labels.get(n, n) for n in remaining_names)
            reason = f"남은 미확인({names})을 가장 보수적으로 가정해도 판정이 이미 확정되어 추가 조사 불필요(조사 중단)"
        else:
            reason = "더 이상 미확인 변수 없음"
        return InvestigationDecision(result.g_min, result.g_max, verdict, should_continue=False, reason=reason)

    names = ", ".join(labels.get(n, n) for n in remaining_names)
    reason = f"아직 미결 — 남은 미확인({names}) 중 하나를 더 조사해야 판정을 확정할 수 있음"
    return InvestigationDecision(result.g_min, result.g_max, verdict, should_continue=True, reason=reason)

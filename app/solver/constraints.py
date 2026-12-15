"""check_constraints (Tool #5) — Phase 1 scope: two concrete, real checks.

1. Measurement-basis mismatch (기획서 "측정 대상 혼동" 실패 유형): the
   maturity-schedule tag (contractually due within 12 months) and the
   balance-sheet current-liability tag (GAAP classification, can differ under
   ASC 470 refinancing/demand provisions) are NOT the same thing and must
   never be silently conflated — flagged whenever they diverge by more than
   the plan's own 5% materiality threshold (used throughout the proposal's
   own disclosure survey).
2. Debt roll-forward identity (Pillar C-1): beginning + issuances - repayments
   + other - ending = ε; |ε| beyond materiality is a candidate omitted/
   unexplained liability, not silently absorbed.
"""

from __future__ import annotations

from dataclasses import dataclass

MATERIALITY_PCT = 0.05


@dataclass
class ConstraintFlag:
    code: str
    message: str
    severity: str  # "info" | "warning"


def check_measurement_basis(maturity_tag_value: float, balance_sheet_tag_value: float) -> ConstraintFlag | None:
    base = max(abs(maturity_tag_value), abs(balance_sheet_tag_value), 1.0)
    pct_diff = abs(maturity_tag_value - balance_sheet_tag_value) / base
    if pct_diff <= MATERIALITY_PCT:
        return None
    return ConstraintFlag(
        code="measurement_basis_mismatch",
        message=(
            f"만기 스케줄 태그(1년 내 계약상 상환 원금)={maturity_tag_value:,.1f}와 "
            f"대차대조표 유동성 분류 태그={balance_sheet_tag_value:,.1f}가 "
            f"{pct_diff:.1%} 차이 — 두 수치는 서로 다른 측정 대상(계약 만기 vs GAAP 유동부채 분류)이므로 "
            "만기 스케줄 태그를 D(12개월 상환 의무)로 채택하고 이 불일치를 근거에 남긴다."
        ),
        severity="info" if pct_diff < 10 * MATERIALITY_PCT else "warning",
    )


def check_roll_forward(
    beginning_balance: float,
    issuances: float,
    repayments: float,
    ending_balance: float,
    other_adjustments: float = 0.0,
) -> tuple[float, ConstraintFlag | None]:
    """Returns (epsilon, flag). epsilon = ending - (beginning + issuances -
    repayments + other) — the unexplained residual the plan's Bt identity
    attributes to `ε` rather than silently zeroing out."""
    implied_ending = beginning_balance + issuances - repayments + other_adjustments
    epsilon = ending_balance - implied_ending
    base = max(abs(beginning_balance), 1.0)
    pct = abs(epsilon) / base
    if pct <= MATERIALITY_PCT:
        return epsilon, None
    return epsilon, ConstraintFlag(
        code="roll_forward_residual",
        message=(
            f"부채 증감 항등식 잔차 ε={epsilon:,.1f} (기초 대비 {pct:.1%}) — "
            "공급망금융·SPV 보증 등 누락 부채 가능성, 추가 조사 필요."
        ),
        severity="warning",
    )

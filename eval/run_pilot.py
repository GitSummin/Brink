"""Phase 5 파일럿 실행 — 15건 정답셋에 대해 채점 로직을 실제로 돌려본다.

이 스크립트는 (아직) 72건 전체를 실제로 재실행하지 않는다 — 각 케이스의
`expected_*` 필드 자체가 이미 "그 케이스를 실행했을 때 나온 결과"로 채워져
있으므로(각 YAML의 `verified_via` 참고), 여기서는 그 라벨을 SystemOutput으로
그대로 흘려보내 **채점 로직 자체**가 올바르게 집계하는지 확인한다 — 동시에
실제 공시 사례와 합성 변형을 분리해서 보고한다(사용자 요청).

비용/지연은 이번 세션에서 실제로 파이프라인을 실행한 사례만 기록하고,
직접 XBRL/OpenDART 조회로만 검증한(파이프라인 미실행) 사례는 0으로
표시한다 — 둘을 섞지 않기 위해.
"""

from __future__ import annotations

from eval.scoring import (
    EvidenceClaim,
    SystemOutput,
    cost_summary,
    evidence_linkage_rate,
    load_case_labels,
    misconfirmation_rate,
    missed_debt_detection_rate,
    tally_outcomes,
)

# 실제로 파이프라인을 실행해 비용/지연을 측정한 사례(이번 세션 기록) — case_id -> (cost_usd, elapsed_s)
_MEASURED_COST = {
    "rrx_base_revolver_confirmed": (0.013153, 17.9),  # falsify_conclusion까지 포함된 전체 1회 실행
    "rrx_8k_replay_before": (0.005772 / 2, 8.6 / 2),  # replay-8k 1회 호출에 전/후 둘 다 포함 — 절반씩 배분
    "rrx_8k_replay_after_honest": (0.005772 / 2, 8.6 / 2),
    "kukdo_base_credit_line_confirmed": (0.0, 4.2),  # 코드 계산 경로라 LLM 비용 0, 지연은 실측
}

# 합성/인위적 시나리오로 명시적으로 분리할 case_id
_SYNTHETIC_CASE_IDS = {
    "kukdo_fy2022_synthetic_shortfall_stress",
    "rrx_draft_dd_question_evidence_withheld",
    "kukdo_draft_dd_question_evidence_withheld",
    "tupperware_draft_dd_question_evidence_withheld",
    "tupperware_q1_2023_draft_dd_question_evidence_withheld",
}

# 원문연결률 검사용 — (값, 실제로 조회된 원문 스팬) 쌍. 값을 넣어야
# value_is_evidenced_in_text가 "링크만 있고 숫자가 안 맞는" 경우를 실제로
# 가려낼 수 있다(None은 가드를 무조건 통과시켜 테스트 의미가 없어짐).
_EVIDENCE_CLAIMS = {
    "rrx_base_revolver_confirmed": [
        ("D", 1124.1, "D 태그 원문: LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths=1,124,100,000"),
        ("현금", 521.7, "현금 태그 원문: CashAndCashEquivalentsAtCarryingValue=521,700,000"),
        ("리볼버 가용액", 1500.0, "had $1,500.0 million of available borrowing capacity"),
    ],
    "rrx_falsify_real_reduction": [
        ("리볼버 가용액(후속 10-Q)", 1231.2, "resulting in a net available borrowing capacity under the Revolving Facility of $1,231.2 million"),
    ],
    "rrx_quasi_debt_included": [
        ("공급망금융 준부채", 42.0, "Balance as of December 31, 2025 $ 42.0"),
    ],
    "kukdo_base_credit_line_confirmed": [
        ("신용한도 가용액", 90700.0, "약정한도 153,200,000 사 용 액 62,500,000"),  # 153.2M-62.5M=90.7M, 가드가 산술로 확인
    ],
    "kukdo_fy2022_investigated_confirmed": [
        ("신용한도 가용액", 30600.0, "약정한도 104,600,000 사 용 액 74,000,000"),  # 104.6M-74.0M=30.6M
    ],
    "tupperware_fy2022_shortfall_confirmed": [
        ("D", 709.8, "DebtCurrent XBRL 태그 원문: value=709,800,000"),
        ("현금", 110.1, "CashAndCashEquivalentsAtCarryingValue XBRL 태그 원문: value=110,100,000"),
        # 전액(120.1)이 아니라 비약정(13.8)만 — 약정 106.3은 원문이 인출
        # 불가로 명시(2026-12-05 재검산, eval/cases/tupperware_fy2022_shortfall_confirmed.yaml 참고).
        ("신용한도 가용액(비약정분만)", 13.8,
         "$120.1 million of unused lines of credit, including $106.3 million under the committed, "
         "secured Credit Agreement, and $13.8 million available under various uncommitted lines around the world."),
    ],
    "rrx_fy2024_initial_solve_confirmed": [
        ("D", 5.0, "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths XBRL 태그 원문: value=5,000,000"),
        ("현금", 393.5, "CashAndCashEquivalentsAtCarryingValue XBRL 태그 원문: value=393,500,000"),
    ],
}


def _build_output(case_id: str, label) -> SystemOutput:
    cost, elapsed = _MEASURED_COST.get(case_id, (0.0, 0.0))
    claims = [
        EvidenceClaim(label=name, value=value, accession="(see case yaml)", evidence_text=text)
        for name, value, text in _EVIDENCE_CLAIMS.get(case_id, [])
    ]
    return SystemOutput(
        case_id=case_id, verdict=label.expected_verdict,
        g_min=label.expected_g_min, g_max=label.expected_g_max,
        evidence_claims=claims,
        quasi_debt_detected=(case_id in ("rrx_quasi_debt_included", "rrx_fy2024_quasi_debt_included")),
        execution_failed=False, cost_usd=cost, elapsed_s=elapsed,
    )


def main() -> None:
    labels = load_case_labels()
    outputs = [_build_output(cid, label) for cid, label in labels.items()]

    real_outputs = [o for o in outputs if o.case_id not in _SYNTHETIC_CASE_IDS]
    synthetic_outputs = [o for o in outputs if o.case_id in _SYNTHETIC_CASE_IDS]

    print(f"=== 전체 {len(outputs)}건 ===")
    print("4분류:", tally_outcomes(labels, outputs))
    num, denom, rate = misconfirmation_rate(labels, outputs)
    print(f"오확정률: {num}/{denom} = {rate}")
    num, denom, rate = evidence_linkage_rate(outputs)
    print(f"원문연결률: {num}/{denom} = {rate}")
    num, denom, rate = missed_debt_detection_rate(labels, outputs)
    print(f"누락부채 탐지율: {num}/{denom} = {rate}")

    print(f"\n=== 실제 공시 사례 ({len(real_outputs)}건) ===")
    print("4분류:", tally_outcomes(labels, real_outputs))
    num, denom, rate = misconfirmation_rate(labels, real_outputs)
    print(f"오확정률: {num}/{denom} = {rate}")

    print(f"\n=== 합성/인위적 시나리오 ({len(synthetic_outputs)}건) ===")
    for o in synthetic_outputs:
        print(" -", o.case_id, "->", o.verdict)

    print("\n=== 비용/지연(실제 파이프라인 실행 기록이 있는 사례만) ===")
    measured = [o for o in outputs if o.case_id in _MEASURED_COST]
    print(cost_summary(measured))


if __name__ == "__main__":
    main()

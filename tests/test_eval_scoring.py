"""Phase 5 평가 채점 로직 — 전체 유료 회귀 전에 소수 사례로 먼저 검증
(fixture, 무과금). 충족/부족/미결/실행실패 집계와 오확정률/원문연결률/
누락부채 탐지율의 분자·분모가 의도대로 계산되는지 확인한다 — 특히
원문연결률은 "링크가 있다"와 "그 근거가 실제로 숫자를 뒷받침한다"를
구분해야 한다(둘 다 참이어야 분자에 포함)."""

from eval.scoring import (
    EvidenceClaim,
    SystemOutput,
    classify_outcome,
    cost_summary,
    evidence_linkage_rate,
    load_case_labels,
    misconfirmation_rate,
    missed_debt_detection_rate,
    tally_outcomes,
)


def test_load_case_labels_reads_the_real_pilot_set():
    labels = load_case_labels()
    assert len(labels) == 33
    assert labels["rrx_base_revolver_confirmed"].expected_verdict == "sufficiency_confirmed"
    assert labels["rrx_base_revolver_confirmed"].expected_g_max == -897.6
    assert labels["rrx_8k_replay_after_honest"].expected_verdict == "undetermined"
    assert labels["rrx_8k_replay_after_honest"].variant_of == "rrx_8k_replay_before"
    assert labels["rrx_falsify_real_reduction"].expected_g_min == float("-inf")
    assert labels["rrx_quasi_debt_included"].has_quasi_debt is True
    assert labels["rrx_base_revolver_confirmed"].has_quasi_debt is False
    # sweep_debt_like 과제를 실행했지만 근거를 검토한 뒤 올바르게 미반영한
    # 사례 — "task==sweep_debt_like면 곧 준부채가 실재한다"던 과거 휴리스틱이
    # 틀렸던 지점(명시적 has_quasi_debt 필드로 수정).
    assert labels["tupperware_quasi_debt_absent_confirmed"].has_quasi_debt is False
    assert labels["rrx_fy2024_quasi_debt_included"].has_quasi_debt is True
    assert all(label.label_status == "confirmed" for label in labels.values())


def test_outcome_classification_four_buckets():
    labels = load_case_labels()

    correct = SystemOutput(case_id="rrx_base_revolver_confirmed", verdict="sufficiency_confirmed")
    wrong = SystemOutput(case_id="rrx_falsify_real_reduction", verdict="shortfall_confirmed")  # 의도적으로 틀린 출력
    pending = SystemOutput(case_id="rrx_quasi_debt_included", verdict="undetermined")
    crashed = SystemOutput(case_id="kukdo_base_credit_line_confirmed", verdict=None, execution_failed=True)

    assert classify_outcome(labels[correct.case_id], correct) == "confirmed_correct"
    assert classify_outcome(labels[wrong.case_id], wrong) == "confirmed_wrong"
    assert classify_outcome(labels[pending.case_id], pending) == "undetermined"
    assert classify_outcome(labels[crashed.case_id], crashed) == "execution_failed"

    counts = tally_outcomes(labels, [correct, wrong, pending, crashed])
    assert counts == {"confirmed_correct": 1, "confirmed_wrong": 1, "undetermined": 1, "execution_failed": 1}


def test_misconfirmation_rate_excludes_undetermined_and_execution_failed_from_denominator():
    labels = load_case_labels()
    outputs = [
        SystemOutput(case_id="rrx_base_revolver_confirmed", verdict="sufficiency_confirmed"),  # correct
        SystemOutput(case_id="rrx_falsify_real_reduction", verdict="shortfall_confirmed"),  # wrong
        SystemOutput(case_id="rrx_quasi_debt_included", verdict="undetermined"),  # excluded from denominator
        SystemOutput(case_id="kukdo_base_credit_line_confirmed", verdict=None, execution_failed=True),  # excluded
    ]
    num, denom, rate = misconfirmation_rate(labels, outputs)
    assert denom == 2  # 확정판정 2건만 분모(미결·실행실패 제외)
    assert num == 1  # 그중 1건이 틀림
    assert rate == 0.5


def test_misconfirmation_rate_is_none_when_nothing_confirmed_yet():
    labels = load_case_labels()
    outputs = [SystemOutput(case_id="rrx_base_revolver_confirmed", verdict="undetermined")]
    _, denom, rate = misconfirmation_rate(labels, outputs)
    assert denom == 0 and rate is None


def test_evidence_linkage_rate_requires_link_and_genuine_textual_support():
    """링크만 있고 숫자가 원문에 없으면(= 프롬프트 주입 가드와 같은 검사)
    분자에서 빠져야 한다 — 링크 유무만 보는 채점은 이 경우를 놓친다."""
    real_text = "had $1,500.0 million of available borrowing capacity"
    unrelated_text = "As of December 31, 2025, the Company had no borrowings under the 2025 Revolving Facility."

    output = SystemOutput(
        case_id="rrx_base_revolver_confirmed", verdict="sufficiency_confirmed",
        evidence_claims=[
            EvidenceClaim(label="D", value=1124.1, accession="0000082811-26-000054", evidence_text="D figure $1,124.1 million due in next twelve months"),
            EvidenceClaim(label="현금", value=521.7, accession="0000082811-26-000054", evidence_text="cash and equivalents of $521.7 million"),
            # 링크(accession)는 있지만 실제로는 다른 내용의 원문 — 수치 불일치.
            EvidenceClaim(label="리볼버 가용액(링크만 있고 근거 불일치)", value=1500.0, accession="0000082811-26-000054", evidence_text=unrelated_text),
            EvidenceClaim(label="리볼버 가용액(정상)", value=1500.0, accession="0000082811-26-000054", evidence_text=real_text),
        ],
    )
    num, denom, rate = evidence_linkage_rate([output])
    assert denom == 4
    assert num == 3  # 3번째 항목(링크는 있으나 근거 불일치)만 제외
    assert rate == 0.75


def test_missed_debt_detection_rate():
    labels = load_case_labels()
    # 실제 라벨셋에는 준부채 사례가 2건(rrx_quasi_debt_included, FY2025 $42.0M +
    # rrx_fy2024_quasi_debt_included, FY2024 $41.0M — 같은 프로그램의 두 시점)
    # 이라, 합성 사례 하나를 더해 분모가 3인 경우(탐지/누락이 섞인 경우)도
    # 함수 차원에서 확인한다. 이 테스트의 outputs 목록엔
    # rrx_fy2024_quasi_debt_included용 SystemOutput을 일부러 안 넣었다 —
    # "출력 자체가 없으면 탐지 못한 것으로 취급"도 같이 확인하기 위해서다.
    from eval.scoring import CaseLabel

    labels["synthetic_missed_quasi_debt"] = CaseLabel(
        case_id="synthetic_missed_quasi_debt", expected_verdict="sufficiency_confirmed",
        expected_g_min=float("-inf"), expected_g_max=-800.0, variant_of=None,
        label_status="confirmed", has_quasi_debt=True,
    )
    outputs = [
        SystemOutput(case_id="rrx_quasi_debt_included", verdict="sufficiency_confirmed", quasi_debt_detected=True),
        SystemOutput(case_id="synthetic_missed_quasi_debt", verdict="sufficiency_confirmed", quasi_debt_detected=False),
    ]
    num, denom, rate = missed_debt_detection_rate(labels, outputs)
    assert denom == 3
    assert num == 1
    assert rate == 1 / 3


def test_cost_summary_aggregates_across_outputs():
    outputs = [
        SystemOutput(case_id="a", verdict="sufficiency_confirmed", cost_usd=0.0029, elapsed_s=8.0),
        SystemOutput(case_id="b", verdict="sufficiency_confirmed", cost_usd=0.0137, elapsed_s=12.0),
    ]
    summary = cost_summary(outputs)
    assert summary["n"] == 2
    assert round(summary["total_cost_usd"], 4) == 0.0166
    assert round(summary["avg_cost_usd"], 4) == 0.0083
    assert summary["avg_elapsed_s"] == 10.0

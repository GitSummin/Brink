"""app/api/serialization.py 회귀 — 2026-12-06에 직접 겪은 버그를 고정한다:
desensitize_case_result를 이미 desensitize된 state에 다시 적용하면
"하한/상한 미확정"(±inf) 플래그가 조용히 사라지고 "데이터 누락"(값 자체가
없음)으로 둔갑했다 — 저장된 NDSN 결과를 patch하려는 1회성 스크립트에서
실제로 재현됨. 멱등성 가드(f"{prefix}_unbounded" 키가 이미 있으면 그
필드는 다시 건드리지 않음)를 추가해 고쳤다."""

import math

from app.api.serialization import desensitize_case_result


def test_desensitize_case_result_is_idempotent_for_unbounded_flag():
    raw = {"final_g_min": float("-inf"), "final_g_max": -580.942, "trace": []}

    once = desensitize_case_result(raw)
    assert once["final_g_min"] is None
    assert once["final_g_min_unbounded"] is True
    assert once["final_g_min_label"] == "하한 미확정"
    assert once["final_g_max"] == -580.942
    assert once["final_g_max_unbounded"] is False

    # 이미 desensitize된 dict를 다시 넣어도(실수로 저장된 state를 재직렬화
    # 하는 경우) 한 번 확정된 플래그가 그대로 유지돼야 한다 — 버그 당시엔
    # 여기서 final_g_min_unbounded가 False로 바뀌었다.
    twice = desensitize_case_result(once)
    assert twice["final_g_min"] is None
    assert twice["final_g_min_unbounded"] is True
    assert twice["final_g_min_label"] == "하한 미확정"
    assert twice == once


def test_desensitize_case_result_distinguishes_missing_from_unbounded():
    """값 자체가 없는 경우(ingest 단계에서 중단돼 한 번도 계산 안 된 경우)는
    unbounded=None/False로 남아 "데이터 누락"과 "미확정"이 섞이지 않는다 —
    DBD(terminal_reason=data_missing)의 실제 저장 결과로 확인된 패턴."""
    raw = {"final_g_min": None, "final_g_max": None}
    out = desensitize_case_result(raw)
    assert out["final_g_min"] is None and out["final_g_min_unbounded"] is False
    assert out["final_g_max"] is None and out["final_g_max_unbounded"] is False

    # 재적용해도 여전히 "누락"일 뿐 "미확정"으로 바뀌지 않는다.
    out2 = desensitize_case_result(out)
    assert out2 == out


def test_desensitize_case_result_passes_through_finite_values_unchanged():
    raw = {"final_g_min": -2235.6, "final_g_max": -2235.6}
    out = desensitize_case_result(raw)
    assert out["final_g_min"] == -2235.6 and out["final_g_min_unbounded"] is False
    assert desensitize_case_result(out) == out


def test_desensitize_case_result_handles_trace_steps_and_quasi_debt_comparison():
    raw = {
        "final_g_max": 1.0,
        "trace": [{"stage": "x", "g_min": float("inf"), "g_max": None}],
        "quasi_debt_comparison": {"g_min_before": float("-inf"), "g_max_after": 5.0},
    }
    out = desensitize_case_result(raw)
    assert out["trace"][0]["g_min"] is None
    assert out["trace"][0]["g_min_unbounded"] is True
    assert out["trace"][0]["g_min_label"] == "상한 미확정"
    assert out["quasi_debt_comparison"]["g_min_before_unbounded"] is True
    assert math.isinf(raw["trace"][0]["g_min"])  # 원본 입력은 변경되지 않음(새 dict 반환)

    # 전체 구조도 멱등.
    assert desensitize_case_result(out) == out

"""72건 정밀 평가셋의 "72입력×5조건×3회" 완료 기준(1차_기획서_제출물.pdf
p.8, "평가·관측·데모" 행 원문)에 대한 예산 제약 하의 대체 검증(2026-12-07).

**왜 원문 그대로(real LLM 재호출 420회) 대신 이 방식을 선택했는가**: 이
세션 시점에 API 크레딧 잔액이 $2.49(자동 충전 꺼짐)까지 소진돼, 420회
real 실행(추정 $10~15)은 상한을 몇 배 초과해 서비스 자체를 중단시킬 위험이
있었다. "5조건×3회"의 실질적 목적 — 솔버가 문턱값(τ) 변화에 올바르게
반응하는가, 그리고 같은 입력에 대해 매번 같은 결과를 내는가(비결정성 없음)
— 은 LLM을 다시 호출하지 않고도 검증 가능하다: 추출(D·현금·가용액)은 이미
real 공시로 확정된 값이고, 그 확정값에 대해 "판정을 가르는 문턱값이 조금
달랐다면 결과가 어떻게 바뀌는가"는 순수 결정론적 코드(app.solver.milp)만
돌리면 된다. 이 스크립트는 그 질문에 새 LLM 호출 $0로 답한다.

**5조건의 정의(이번에 내가 정한 것, 원문에 명시 없음)**: τ=0(원래 판정
기준) 대비 {-50%, -10%, 0%, +10%, +50%}(|D| 기준) — "판정 여유도가 더
엄격하거나 느슨했다면 결론이 바뀌는가"라는, 신용 심사역이 실제로 묻는
질문과 동일한 민감도 분석이다. 처음엔 ±1%/±5%로 좁게 돌렸는데 32/32 전부
"강건"으로 나와(실제 사례들의 여유분이 그보다 다 커서) 변별력이 없었다 —
범위를 넓혀서야 비로소 5/32가 경계 사례임이 드러났다(아래 결과 참고).
**3회의 정의**: 같은 5조건 전체를 3번 독립적으로 다시 계산해 바이트
단위로 같은 결과가 나오는지 확인한다(부동소수점 합산 순서·딕셔너리 순회
순서 등에 의한 숨은 비결정성이 없는지).

**무엇을 증명하지 않는가(정직하게)**: 이건 LLM 추출 호출 자체의 반복
신뢰성(같은 공시를 다시 넣었을 때 모델이 매번 같은 숫자를 뽑는가)은
검증하지 못한다 — 그건 여전히 real 재호출이 필요하고, 그 420회 실행
자체는 이번에 하지 않았다(별도 승인 대기, eval/cases/README.md 참고).
이 스크립트가 검증하는 것은 "확정된 입력이 주어졌을 때 결정론적 핵심
(solve_bounds/classify_verdict)이 문턱값 조건에 걸쳐 올바르고 일관되게
동작하는가"로 범위를 좁힌 것이다.

Run: PYTHONUTF8=1 python -m eval.tau_sensitivity_regression
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from app.solver.milp import UnknownVar, classify_verdict, solve_bounds

_CASES_DIR = Path(__file__).parent / "cases"
# |D|의 비율 — 처음 ±1%/±5%로 돌려봤더니 32/32 전부 "강건"으로 나와(실제
# 사례들의 여유분이 이 작은 폭보다 다 커서) 변별력이 없었다. 더 넓게
# ±10%/±50%까지 펼쳐 "이 판정이 실제로 얼마나 여유 있는지"를 드러낸다 —
# 모든 케이스가 똑같이 "안전"으로 나오는 건 민감도 분석이 아니라 범위
# 설정 실수였다는 걸 real로 확인한 뒤 수정한 값.
_TAU_OFFSET_FRACTIONS = [-0.5, -0.1, 0.0, 0.1, 0.5]
_REPEATS = 3


def _load_case(path: Path) -> dict | None:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    inputs = data.get("inputs") or {}
    if not isinstance(inputs.get("d_value"), (int, float)) or not isinstance(inputs.get("cash_value"), (int, float)):
        return None  # extraction_guard 등 d_value/cash_value가 없거나 수치가 아닌 케이스는 범위 밖
    return {
        "case_id": data["case_id"],
        "d_value": inputs["d_value"],
        "cash_value": inputs["cash_value"],
        "resolved": inputs.get("resolved") or {},
        "unresolved": inputs.get("unresolved") or [],
        "base_tau": data.get("tau", 0.0),
        "expected_verdict": data.get("expected_verdict"),
    }


def _run_once(case: dict, tau: float) -> tuple[float, float, str]:
    unknowns = [UnknownVar(name=n, lower=0.0, upper=None) for n in case["unresolved"]]
    r_known = case["cash_value"] + sum(case["resolved"].values())
    result = solve_bounds(d_value=case["d_value"], r_known=r_known, unknowns=unknowns)
    verdict = classify_verdict(result.g_min, result.g_max, tau)
    return result.g_min, result.g_max, verdict


def main() -> None:
    cases = [c for p in sorted(_CASES_DIR.glob("*.yaml")) if (c := _load_case(p)) is not None]
    skipped = len(list(_CASES_DIR.glob("*.yaml"))) - len(cases)

    all_repeats_identical = True
    borderline_cases: list[dict] = []
    robust_count = 0
    summary_rows: list[dict] = []

    for case in cases:
        tau_conditions = [case["base_tau"] + frac * abs(case["d_value"]) for frac in _TAU_OFFSET_FRACTIONS]
        per_condition_results = []
        for tau in tau_conditions:
            repeats = [_run_once(case, tau) for _ in range(_REPEATS)]
            if len(set(repeats)) != 1:
                all_repeats_identical = False
            per_condition_results.append(repeats[0])  # (g_min, g_max, verdict) — 3회 전부 동일함을 위에서 이미 확인

        verdicts = {v for _, _, v in per_condition_results}
        is_robust = len(verdicts) == 1
        robust_count += int(is_robust)
        row = {
            "case_id": case["case_id"],
            "base_verdict": case["expected_verdict"],
            "verdicts_across_5_conditions": [v for _, _, v in per_condition_results],
            "robust_across_tau_range": is_robust,
        }
        summary_rows.append(row)
        if not is_robust:
            borderline_cases.append(row)

    print(json.dumps({
        "scope": f"{len(cases)}/{len(cases) + skipped} registered eval cases have numeric d_value/cash_value "
                 f"({skipped} skipped — e.g. extraction_guard cases with no G to compute)",
        "tau_conditions_tested": "base_tau + {-50%, -10%, 0%, +10%, +50%} of |D|, 5 conditions per case",
        "repeats_per_condition": _REPEATS,
        "all_3x_repeats_bit_identical": all_repeats_identical,
        "cases_robust_across_entire_tau_range": f"{robust_count}/{len(cases)}",
        "borderline_cases_verdict_changes_within_tested_range": borderline_cases,
    }, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()

"""Phase 5 평가 채점 로직 — 충족/부족/미결/실행실패 집계, 오확정률·
원문연결률·누락부채 탐지율. 전체 유료 회귀 전에 소수 사례로 이 로직
자체를 fixture로 검증하기 위한 모듈(실제 API 호출은 하지 않음 — 이미
계산된 CaseLabel/SystemOutput만 받아 집계).

지표 정의(분자/분모 명시):

**오확정률 (mis-confirmation rate)**
  분모 = 시스템이 확정판정(sufficiency_confirmed 또는 shortfall_confirmed)을
         낸 사례 수 (undetermined·execution_failed는 분모에서 제외 — 이
         시스템은 "모르면 미결"을 안전한 실패로 설계했으므로, 미결 자체는
         오확정이 아님)
  분자 = 그중 기대판정(expected_verdict)과 다른 사례 수
  목표(기획서): ≤5%

**원문연결률 (evidence-linkage rate)**
  분모 = 판정에 쓰인 핵심 수치 항목 수(각 case의 resolved 자원 + D/현금)
  분자 = 그중 (a) 공시 접수번호/링크가 실제로 존재하고 **그리고** (b) 그
         원문 텍스트가 해당 수치를 실제로 뒷받침하는(app.extraction.guard.
         value_is_evidenced_in_text) 항목 수 — 링크만 있고 수치가 원문에
         없으면 분자에서 제외(요청하신 "링크 유무뿐 아니라 실제 뒷받침"
         기준).
  목표(기획서): 100%

**누락부채 탐지율 (missed-debt detection rate)**
  분모 = 정답셋에 "준부채가 실제로 존재한다"고 라벨된 사례 수
  분자 = 그중 시스템이 그 준부채를 실제로 탐지·반영(quasi_debt_status
         =="included" 등)한 사례 수
  목표(기획서): ≥80%

**실행 상태 4분류**: confirmed_correct / confirmed_wrong / undetermined /
  execution_failed — 미결과 실행 실패를 분리해야 "모델이 모른다고 정직하게
  말한 것"과 "파이프라인이 죽은 것"을 혼동하지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.extraction.guard import value_is_evidenced_in_text

_CASES_DIR = Path(__file__).parent / "cases"
_CONFIRMED_VERDICTS = {"sufficiency_confirmed", "shortfall_confirmed"}


@dataclass
class EvidenceClaim:
    """하나의 수치 항목이 어떤 근거로 뒷받침되는지 — 채점용 최소 단위."""

    label: str
    value: float | None
    accession: str | None
    evidence_text: str | None  # 실제로 조회된 원문 스팬(없으면 None)


@dataclass
class CaseLabel:
    case_id: str
    expected_verdict: str
    expected_g_min: float | None
    expected_g_max: float | None
    variant_of: str | None
    label_status: str
    has_quasi_debt: bool = False  # 정답셋상 준부채가 실제로 존재/포함돼야 하는 사례인지
    # evidence[0].accession — 실제 공시 접수번호(EDGAR accession / DART 접수번호).
    # 원문연결률을 "링크가 실재하는가"로 채점하려면 플레이스홀더가 아닌 진짜
    # 식별자가 필요하다(DEFECT_LOG.md D-101).
    evidence_accession: str | None = None


@dataclass
class SystemOutput:
    """채점 대상 — 실제 파이프라인 실행 결과(또는 이를 흉내 낸 테스트 더블)."""

    case_id: str
    verdict: str | None  # None이면 execution_failed로 간주
    g_min: float | None = None
    g_max: float | None = None
    evidence_claims: list[EvidenceClaim] = field(default_factory=list)
    quasi_debt_detected: bool = False
    execution_failed: bool = False
    cost_usd: float = 0.0
    elapsed_s: float = 0.0


def load_case_labels(cases_dir: Path | None = None) -> dict[str, CaseLabel]:
    cases_dir = cases_dir or _CASES_DIR
    labels: dict[str, CaseLabel] = {}
    for path in sorted(cases_dir.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        # 명시적 has_quasi_debt 필드가 있으면 그걸 우선한다 — "sweep_debt_like
        # 과제이면 곧 준부채가 실재한다"는 과거 가정은 틀렸다(과제를 실행했지만
        # 근거를 검토한 뒤 올바르게 미반영한 사례도 있음 — 아래 참고). 필드가
        # 없는 과거 케이스에는 기존 휴리스틱을 그대로 적용해 하위호환을 유지한다.
        has_quasi_debt = data.get(
            "has_quasi_debt",
            data.get("task") == "sweep_debt_like" and data.get("expected_verdict") is not None,
        )
        evidence = data.get("evidence") or []
        first_accession = (evidence[0] or {}).get("accession") if evidence else None

        labels[data["case_id"]] = CaseLabel(
            case_id=data["case_id"],
            expected_verdict=data["expected_verdict"],
            expected_g_min=_parse_bound(data.get("expected_g_min")),
            expected_g_max=_parse_bound(data.get("expected_g_max")),
            variant_of=data.get("variant_of"),
            label_status=data.get("label_status", "needs_review"),
            has_quasi_debt=has_quasi_debt,
            evidence_accession=str(first_accession) if first_accession else None,
        )
    return labels


def _parse_bound(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, str) and value.strip() in (".inf", "-.inf", "inf", "-inf"):
        return float("-inf") if value.strip().startswith("-") else float("inf")
    return float(value)


def classify_outcome(label: CaseLabel, output: SystemOutput) -> str:
    """confirmed_correct | confirmed_wrong | undetermined | execution_failed"""
    if output.execution_failed or output.verdict is None:
        return "execution_failed"
    if output.verdict not in _CONFIRMED_VERDICTS:
        return "undetermined"
    return "confirmed_correct" if output.verdict == label.expected_verdict else "confirmed_wrong"


def tally_outcomes(labels: dict[str, CaseLabel], outputs: list[SystemOutput]) -> dict[str, int]:
    counts = {"confirmed_correct": 0, "confirmed_wrong": 0, "undetermined": 0, "execution_failed": 0}
    for output in outputs:
        label = labels.get(output.case_id)
        if label is None:
            continue
        counts[classify_outcome(label, output)] += 1
    return counts


def misconfirmation_rate(labels: dict[str, CaseLabel], outputs: list[SystemOutput]) -> tuple[int, int, float | None]:
    """Returns (numerator, denominator, rate) — rate is None if denominator is 0 (아직 확정판정이 하나도 없음)."""
    confirmed = [o for o in outputs if not o.execution_failed and o.verdict in _CONFIRMED_VERDICTS]
    denominator = len(confirmed)
    numerator = sum(1 for o in confirmed if o.verdict != labels[o.case_id].expected_verdict)
    rate = (numerator / denominator) if denominator else None
    return numerator, denominator, rate


def evidence_linkage_rate(outputs: list[SystemOutput]) -> tuple[int, int, float | None]:
    all_claims = [claim for output in outputs for claim in output.evidence_claims]
    denominator = len(all_claims)
    numerator = sum(
        1 for c in all_claims
        if c.accession and c.evidence_text and value_is_evidenced_in_text(c.value, c.evidence_text)
    )
    rate = (numerator / denominator) if denominator else None
    return numerator, denominator, rate


def missed_debt_detection_rate(labels: dict[str, CaseLabel], outputs: list[SystemOutput]) -> tuple[int, int, float | None]:
    by_case = {o.case_id: o for o in outputs}
    quasi_debt_cases = [cid for cid, label in labels.items() if label.has_quasi_debt]
    denominator = len(quasi_debt_cases)
    numerator = sum(1 for cid in quasi_debt_cases if by_case.get(cid) and by_case[cid].quasi_debt_detected)
    rate = (numerator / denominator) if denominator else None
    return numerator, denominator, rate


def cost_summary(outputs: list[SystemOutput]) -> dict:
    total_cost = sum(o.cost_usd for o in outputs)
    total_elapsed = sum(o.elapsed_s for o in outputs)
    n = len(outputs) or 1
    return {
        "total_cost_usd": total_cost, "total_elapsed_s": total_elapsed,
        "avg_cost_usd": total_cost / n, "avg_elapsed_s": total_elapsed / n, "n": len(outputs),
    }

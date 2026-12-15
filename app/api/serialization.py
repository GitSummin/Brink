"""JSON-safe case-result serialization.

±inf is a real, honest solver output (a genuinely unbounded unknown — see
app/solver/milp.py) but `-Infinity`/`Infinity` are not valid JSON tokens;
strict parsers (e.g. JavaScript's `JSON.parse`) reject them. This module
replaces ±inf with `null` plus an explicit flag/label — "하한 미확정"(lower
bound undetermined) / "상한 미확정"(upper bound undetermined) — distinct from
a genuinely infeasible case (`null` with no such flag) or a normal finite
value. Applied to both the legacy single-pass engine's CaseResult and the
LangGraph engine's state dict — they share the same field names (`g_min`,
`g_max`, and each `trace[].g_min/.g_max`).
"""

from __future__ import annotations

import math
from typing import Any

_LOWER_UNDETERMINED_LABEL = "하한 미확정"
_UPPER_UNDETERMINED_LABEL = "상한 미확정"


def _bound_fields(prefix: str, value: float | None) -> dict[str, Any]:
    if value is None:
        return {prefix: None, f"{prefix}_unbounded": False, f"{prefix}_label": None}
    if isinstance(value, float) and math.isinf(value):
        label = _LOWER_UNDETERMINED_LABEL if value < 0 else _UPPER_UNDETERMINED_LABEL
        return {prefix: None, f"{prefix}_unbounded": True, f"{prefix}_label": label}
    return {prefix: value, f"{prefix}_unbounded": False, f"{prefix}_label": None}


# Both engines' field names: legacy CaseResult/TraceStep use bare g_min/g_max;
# the graph engine's top-level state uses pre_g_min/pre_g_max (before
# investigation) and final_g_min/final_g_max (after) — all three prefixes are
# checked on every dict so either engine's output comes out consistent.
_BOUND_PREFIXES = ["g_min", "g_max", "pre_g_min", "pre_g_max", "final_g_min", "final_g_max"]

# sweep_debt_like's before/after comparison nests g_min_before/g_max_before/
# g_min_after/g_max_after inside quasi_debt_comparison — same ±inf risk as
# the top-level/trace bound fields above, so it needs the same treatment.
_QUASI_DEBT_COMPARISON_BOUND_PREFIXES = ["g_min_before", "g_max_before", "g_min_after", "g_max_after"]


def desensitize_range(d: dict) -> dict:
    """Rewrites known g_min/g_max-shaped keys on a flat dict into JSON-safe
    bound fields (returns a new dict). No-op for keys that aren't present.

    Idempotency guard (2026-12-06): this function is NOT safe to apply twice
    naively — a ±inf bound only looks like ±inf on the FIRST pass; after
    desensitizing, the bound is `None` with the "unbounded" fact moved into
    a sibling `{prefix}_unbounded` flag. A second pass would see a plain
    `None` and conclude "never computed" (unbounded=False), silently
    discarding the flag — confirmed by hand while trying to patch a single
    trace step onto an already-saved (already-desensitized) case result. If
    the sibling flag key is already present, this is already-desensitized
    output — leave that field exactly as-is instead of reprocessing it."""
    out = dict(d)
    for prefix in _BOUND_PREFIXES:
        if prefix in out and f"{prefix}_unbounded" not in out:
            out.update(_bound_fields(prefix, out[prefix]))
    return out


def desensitize_case_result(d: dict) -> dict:
    """Applies desensitize_range to the top-level result and every trace step."""
    out = desensitize_range(d)
    if "trace" in out and isinstance(out["trace"], list):
        out["trace"] = [desensitize_range(step) for step in out["trace"]]
    if isinstance(out.get("quasi_debt_comparison"), dict):
        comparison = dict(out["quasi_debt_comparison"])
        for prefix in _QUASI_DEBT_COMPARISON_BOUND_PREFIXES:
            if prefix in comparison and f"{prefix}_unbounded" not in comparison:
                comparison.update(_bound_fields(prefix, comparison[prefix]))
        out["quasi_debt_comparison"] = comparison
    if isinstance(out.get("short_term_included_scenario"), dict):
        out["short_term_included_scenario"] = desensitize_range(out["short_term_included_scenario"])
    if isinstance(out.get("guarantee_scenario"), dict):
        guarantee_scenario = dict(out["guarantee_scenario"])
        if isinstance(guarantee_scenario.get("included_scenario"), dict):
            guarantee_scenario["included_scenario"] = desensitize_range(guarantee_scenario["included_scenario"])
        out["guarantee_scenario"] = guarantee_scenario
    return out

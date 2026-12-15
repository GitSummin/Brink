"""solve_bounds (Tool #6) — §2.4 of the plan.

G(z) = D - R_known - Σ(coefficient_i · z_i), solved via SciPy HiGHS for both
min and max over the box constraints. `upper=None` means a genuinely unbounded
unknown (Phase 2: a resource not yet investigated, with no disclosed cap) —
this is handled as an LP-unbounded result (g_min = -inf), not fabricated from
information only available after investigation. A solve failure on
contradictory constraints is reported as status='infeasible' — solve_bounds
never patches a number into existence either way.

Phase 3 (2026-12-09): optional `branch_groups` adds interpretation-branch
binaries (b_{j,k}, Σ_k b_{j,k}=1 per group) via `scipy.optimize.milp` — each
group is a disclosure that reads in exactly one of several ways, each way
contributing a *disclosed* (never fabricated, never probability-weighted)
number to R if chosen. Calling with `branch_groups=None`/`[]` (the default)
takes the exact pre-existing `linprog`-only code path below, byte-for-byte —
this upgrade adds a capability, it does not change any existing caller's
result."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, linprog, milp

_LP_OPTIMAL = 0
_LP_INFEASIBLE = 2
_LP_UNBOUNDED = 3

_MILP_OPTIMAL = 0
_MILP_INFEASIBLE = 2


@dataclass
class UnknownVar:
    name: str
    lower: float
    upper: float | None  # None = no disclosed/known cap (genuinely unbounded)
    contributes_to_r: float = 1.0  # R(z) = Σ contributes_to_r_i · z_i


@dataclass
class InterpretationBranch:
    branch_id: str
    resolved_value: float  # this branch's own disclosed contribution to R if chosen — never a fabricated guess


@dataclass
class BranchGroup:
    """One disclosure with ≥2 mutually exclusive readings — "we don't know
    which, but it's exactly one of these" (never a probability-weighted
    average of them; see classify_verdict's own G_min/G_max worst-/best-case
    philosophy, which this extends rather than replaces)."""

    name: str
    branches: list[InterpretationBranch]


@dataclass
class SolveResult:
    g_min: float | None  # may be -inf (unbounded best case), never fabricated
    g_max: float | None  # may be +inf (unbounded worst case)
    status: str  # "optimal" | "infeasible"
    g_min_assignment: dict[str, float] = field(default_factory=dict)
    g_max_assignment: dict[str, float] = field(default_factory=dict)


def _solve_milp_direction(
    d_value: float, r_known: float, unknowns: list[UnknownVar], branch_groups: list[BranchGroup], *, maximize_r: bool,
) -> tuple[float, dict[str, float]] | None:
    """Returns (g, assignment) for one direction, or None if infeasible.
    Raises nothing — unboundedness is signaled by returning ±inf directly
    (caller doesn't need to distinguish, same contract as the LP path)."""
    n_z = len(unknowns)
    group_sizes = [len(g.branches) for g in branch_groups]
    n_b = sum(group_sizes)

    z_coef = [u.contributes_to_r for u in unknowns]
    b_coef = [br.resolved_value for g in branch_groups for br in g.branches]
    sign = -1.0 if maximize_r else 1.0  # maximize R == minimize -R
    c = [sign * c for c in z_coef] + [sign * c for c in b_coef]

    lb = [u.lower for u in unknowns] + [0.0] * n_b
    ub = [u.upper if u.upper is not None else np.inf for u in unknowns] + [1.0] * n_b
    integrality = [0] * n_z + [1] * n_b

    constraints = []
    offset = n_z
    for size in group_sizes:
        row = [0.0] * (n_z + n_b)
        for i in range(offset, offset + size):
            row[i] = 1.0
        constraints.append(LinearConstraint([row], lb=[1.0], ub=[1.0]))
        offset += size

    res = milp(c=c, integrality=integrality, bounds=Bounds(lb, ub), constraints=constraints)

    if res.status == _MILP_INFEASIBLE:
        return None
    if res.status != _MILP_OPTIMAL:
        # HiGHS doesn't always distinguish unbounded from infeasible for MIP
        # (status 3/4, "unbounded or infeasible") — in this formulation the
        # binary part is always feasible by construction (Σb=1 over ≥1
        # branch, standard [0,1] bounds), so ambiguous non-optimal status can
        # only arise from a genuinely unbounded continuous unknown.
        if any(u.upper is None for u in unknowns):
            return (float("-inf") if maximize_r else float("inf")), {}
        return None

    g = d_value - r_known - (sign * res.fun)
    assignment: dict[str, float] = {u.name: v for u, v in zip(unknowns, res.x[:n_z])}
    offset = n_z
    for group, size in zip(branch_groups, group_sizes):
        chosen = res.x[offset : offset + size]
        idx = int(np.argmax(chosen))  # the one at (near) 1.0
        assignment[group.name] = group.branches[idx].resolved_value
        offset += size
    return g, assignment


def solve_bounds(
    d_value: float, r_known: float, unknowns: list[UnknownVar], branch_groups: list[BranchGroup] | None = None,
) -> SolveResult:
    if not unknowns and not branch_groups:
        g = d_value - r_known
        return SolveResult(g_min=g, g_max=g, status="optimal")

    if branch_groups:
        # A group with zero branches means "no permissible interpretation
        # exists" (e.g. every disclosed reading was ruled out by a later
        # cross-check) — Σ(empty)=1 is unsatisfiable by definition, and
        # scipy.optimize.milp rejects a fully-empty problem outright rather
        # than reporting it as infeasible, so this is checked directly.
        if any(not g.branches for g in branch_groups):
            return SolveResult(g_min=None, g_max=None, status="infeasible")
        min_result = _solve_milp_direction(d_value, r_known, unknowns, branch_groups, maximize_r=True)
        max_result = _solve_milp_direction(d_value, r_known, unknowns, branch_groups, maximize_r=False)
        if min_result is None or max_result is None:
            return SolveResult(g_min=None, g_max=None, status="infeasible")
        g_min, g_min_assignment = min_result
        g_max, g_max_assignment = max_result
        return SolveResult(
            g_min=g_min, g_max=g_max, status="optimal",
            g_min_assignment=g_min_assignment, g_max_assignment=g_max_assignment,
        )

    bounds = [(u.lower, u.upper) for u in unknowns]
    coef = [u.contributes_to_r for u in unknowns]

    # G_min: maximize R(z) i.e. minimize -Σcoef·z — unbounded above if an
    # unknown has no disclosed cap, which legitimately means "no finite
    # worst-case lower bound can be established from current evidence."
    res_min = linprog(c=[-c for c in coef], bounds=bounds, method="highs")
    # G_max: minimize R(z) i.e. minimize Σcoef·z — bounded below by each
    # unknown's lower bound (typically 0), so this side is normally finite.
    res_max = linprog(c=coef, bounds=bounds, method="highs")

    if res_min.status == _LP_INFEASIBLE or res_max.status == _LP_INFEASIBLE:
        return SolveResult(g_min=None, g_max=None, status="infeasible")

    if res_min.status == _LP_UNBOUNDED:
        g_min, g_min_assignment = float("-inf"), {}
    elif res_min.status == _LP_OPTIMAL:
        g_min = d_value - r_known - (-res_min.fun)
        g_min_assignment = {u.name: v for u, v in zip(unknowns, res_min.x)}
    else:
        return SolveResult(g_min=None, g_max=None, status="infeasible")

    if res_max.status == _LP_UNBOUNDED:
        g_max, g_max_assignment = float("inf"), {}
    elif res_max.status == _LP_OPTIMAL:
        g_max = d_value - r_known - res_max.fun
        g_max_assignment = {u.name: v for u, v in zip(unknowns, res_max.x)}
    else:
        return SolveResult(g_min=None, g_max=None, status="infeasible")

    return SolveResult(
        g_min=g_min, g_max=g_max, status="optimal",
        g_min_assignment=g_min_assignment, g_max_assignment=g_max_assignment,
    )


def classify_verdict(g_min: float | None, g_max: float | None, tau: float) -> str:
    if g_min is None or g_max is None:
        return "infeasible"
    if g_min > tau:
        return "shortfall_confirmed"
    if g_max <= tau:
        return "sufficiency_confirmed"
    return "undetermined"

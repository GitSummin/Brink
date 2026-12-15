"""app/solver/milp.py — interpretation-branch binaries (Phase 3, 2026-12-09).

No test_solver*.py existed before this file even though ~26 other test files
hardcode exact solve_bounds() outputs (test_case_pipeline_tup.py,
test_replay_8k.py, test_graph_engine.py, etc.) — this file is the first
dedicated coverage of the solver itself, split into: (1) the pre-existing
continuous-only path stays byte-identical when branch_groups is omitted,
and (2) the three scenarios the branch extension must handle correctly:
verdict stable across interpretations, verdict undetermined because of
interpretation ambiguity, and no permissible interpretation at all."""

from app.solver.milp import BranchGroup, InterpretationBranch, UnknownVar, classify_verdict, solve_bounds


def test_backward_compatible_point_value_unchanged():
    """No unknowns, no branch_groups — single point, exactly as before."""
    r = solve_bounds(d_value=100.0, r_known=40.0, unknowns=[])
    assert r.g_min == r.g_max == 60.0
    assert r.status == "optimal"


def test_backward_compatible_continuous_unknown_unchanged():
    """Real RRX 8-K replay numbers (tests/test_replay_8k.py) — confirms the
    branch_groups=None default path is untouched by this extension."""
    r = solve_bounds(d_value=1124.1, r_known=521.7, unknowns=[UnknownVar("term_facility_availability", 0.0, None)])
    assert r.g_min == float("-inf")
    assert round(r.g_max, 1) == 602.4


def test_branch_verdict_stable_regardless_of_interpretation():
    """Both candidate readings land on the same side of tau — the verdict
    doesn't depend on which interpretation is correct, it's confirmed either
    way (narrower than a continuous unknown would have given: no branch
    could ever push G down to 0 or below)."""
    r = solve_bounds(
        d_value=100.0, r_known=0.0, unknowns=[],
        branch_groups=[BranchGroup("interp", [InterpretationBranch("low", 10.0), InterpretationBranch("high", 20.0)])],
    )
    assert r.g_min == 80.0 and r.g_max == 90.0
    assert classify_verdict(r.g_min, r.g_max, tau=0.0) == "shortfall_confirmed"
    # Never a probability-weighted average of the two branches (e.g. 15.0) —
    # the range covers both genuine extremes, honestly.
    assert r.g_min_assignment["interp"] == 20.0  # g_min = maximize R -> picks the larger branch
    assert r.g_max_assignment["interp"] == 10.0  # g_max = minimize R -> picks the smaller branch


def test_branch_verdict_becomes_undetermined_from_interpretation_ambiguity():
    """The two readings disagree about which side of tau G falls on — this
    is exactly what 'undetermined' is for: not enough evidence to rule out
    either interpretation, not a blended guess."""
    r = solve_bounds(
        d_value=100.0, r_known=0.0, unknowns=[],
        branch_groups=[BranchGroup("interp", [InterpretationBranch("low", 0.0), InterpretationBranch("high", 150.0)])],
    )
    assert r.g_min == -50.0 and r.g_max == 100.0
    assert classify_verdict(r.g_min, r.g_max, tau=0.0) == "undetermined"


def test_branch_no_permissible_interpretation_is_infeasible():
    """A group with zero branches — every disclosed reading has been ruled
    out (e.g. by a later cross-check) — must never silently resolve to a
    fabricated number; it's a distinct, honest 'infeasible' outcome."""
    r = solve_bounds(d_value=100.0, r_known=0.0, unknowns=[], branch_groups=[BranchGroup("interp", [])])
    assert r.status == "infeasible"
    assert r.g_min is None and r.g_max is None
    assert classify_verdict(r.g_min, r.g_max, tau=0.0) == "infeasible"


def test_branch_combined_with_separately_unbounded_continuous_unknown():
    """When a branch group co-occurs with an UNRELATED fully-unbounded
    continuous unknown (RRX's real 8-K replay shape: the revolver could be
    modeled as a 2-branch choice while term_facility_availability is still a
    separate unresolved unknown with no disclosed cap), G_min stays -inf —
    the other unknown's unboundedness isn't fixed by resolving this one
    disclosure's ambiguity. G_max is unaffected either way (both the branch
    floor and the continuous floor are already 0)."""
    r = solve_bounds(
        d_value=1124.1, r_known=521.7, unknowns=[UnknownVar("term_facility_availability", 0.0, None)],
        branch_groups=[BranchGroup(
            "revolver_interpretation",
            [InterpretationBranch("unavailable", 0.0), InterpretationBranch("available", 1500.0)],
        )],
    )
    assert r.g_min == float("-inf")
    assert round(r.g_max, 1) == 602.4
    assert classify_verdict(r.g_min, r.g_max, tau=0.0) == "undetermined"


def test_branch_group_isolated_from_other_unknown_does_tighten_g_min():
    """Contrast case for the test above: with NO other unbounded unknown in
    play, the same 2-branch revolver choice alone does tighten G_min away
    from -inf to the branch-constrained worst case — proving the extension
    has real effect once it's the only source of uncertainty."""
    r = solve_bounds(
        d_value=1124.1, r_known=521.7, unknowns=[],
        branch_groups=[BranchGroup(
            "revolver_interpretation",
            [InterpretationBranch("unavailable", 0.0), InterpretationBranch("available", 1500.0)],
        )],
    )
    assert round(r.g_min, 1) == -897.6  # 1124.1 - 521.7 - 1500.0 (best case: fully available)
    assert round(r.g_max, 1) == 602.4  # 1124.1 - 521.7 - 0.0 (worst case: unavailable)
    assert classify_verdict(r.g_min, r.g_max, tau=0.0) == "undetermined"

"""The dispatch table is the single answer to "what can be evaluated, by what, and what cannot".

These tests pin the two things that make it trustworthy: every channel carries the measurement
that justifies routing to it, and an atom with no channel is reported as a gap WITH its reason
rather than being quietly counted as evaluable.
"""
from app.services.lean_assertion.dispatch import ROUTING, classify


def test_every_route_carries_a_measured_basis():
    for shape, (channel, basis, evaluable) in ROUTING.items():
        assert channel, shape
        assert basis, f"{shape} has no basis for its route"
        assert isinstance(evaluable, bool)


def test_a_gap_is_reported_with_its_reason_not_counted_as_evaluable():
    rows = [
        {"atom_id": "a1", "channel": "state", "why": "exported fields cover it"},
        {"atom_id": "a2", "channel": "artifact_gap", "why": "the artifact does not export lives"},
        {"atom_id": "a3", "channel": "transition_gap",
         "why": "the atom IS the transition; jumping would destroy it"},
    ]
    plan = classify({}, rows, task="T999")
    assert plan.atoms == 3
    assert plan.evaluable() == 1
    # `state` routes to the agent with a HOST-evaluated predicate: the scripted state route
    # produced 0 decisive verdicts on 12 atoms across four providers, so it is no longer the
    # default -- but it stays reachable for a binding a fixed plan expresses better.
    assert plan.buckets == {"state_agent": ["a1"]}
    # Both gaps keep a reason, because the reason is what an author must act on.
    assert "does not export lives" in " ".join(plan.gaps)
    assert any("IS the transition" in reason for reason in plan.gaps)


def test_the_scripted_state_route_stays_reachable_but_is_not_the_default():
    assert ROUTING["state"][0] == "state_agent"
    assert ROUTING["state_scripted"][0] == "state"
    plan = classify({}, [{"atom_id": "a1", "channel": "state_scripted", "why": "binding"}])
    assert plan.buckets == {"state": ["a1"]}


def test_an_unknown_shape_falls_back_to_a_gap_not_a_guess():
    plan = classify({}, [{"atom_id": "a1", "channel": "something_new", "why": "?"}], task="T")
    assert plan.evaluable() == 0 and plan.atoms == 1


def test_coverage_is_zero_not_a_crash_for_a_task_with_no_evaluable_atom():
    plan = classify({}, [{"atom_id": "a1", "channel": "unwired", "why": "video"}], task="T")
    assert plan.summary()["coverage"] == 0.0


def test_independent_runs_of_one_atom_are_fused_not_averaged():
    """Measured on T023: two runs returned PASS and FAIL on the same atom and target.

    Publishing either alone would be a coin flip. Disagreement becomes UNKNOWN with a named
    reason, which is what the scene pipeline's repeat machinery already does.
    """
    from app.services.lean_assertion.dispatch import fuse

    assert fuse(["PASS", "PASS"])["status"] == "PASS"
    assert fuse(["FAIL", "FAIL"])["status"] == "FAIL"
    disagree = fuse(["PASS", "FAIL"])
    assert disagree["status"] == "UNKNOWN"
    assert disagree["unknown_reason"] == "repeat_disagreement"
    # One decisive run beside an undecided one in a 2-run repeat lacks strict majority -> UNKNOWN.
    mixed = fuse(["PASS", "UNKNOWN"])
    assert mixed["status"] == "UNKNOWN" and mixed["unknown_reason"] == "repeat_incomplete" and mixed["incomplete_runs"] == 1
    # Strict majority (2 of 3) still decides while disclosing the incomplete slot.
    maj = fuse(["PASS", "PASS", "UNKNOWN"])
    assert maj["status"] == "PASS" and maj["incomplete_runs"] == 1
    assert fuse(["UNKNOWN", "UNKNOWN"])["unknown_reason"] == "no_decisive_run"

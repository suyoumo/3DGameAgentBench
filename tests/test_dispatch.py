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
    assert plan.buckets == {"state": ["a1"]}
    # Both gaps keep a reason, because the reason is what an author must act on.
    assert "does not export lives" in " ".join(plan.gaps)
    assert any("IS the transition" in reason for reason in plan.gaps)


def test_an_unknown_shape_falls_back_to_a_gap_not_a_guess():
    plan = classify({}, [{"atom_id": "a1", "channel": "something_new", "why": "?"}], task="T")
    assert plan.evaluable() == 0 and plan.atoms == 1


def test_coverage_is_zero_not_a_crash_for_a_task_with_no_evaluable_atom():
    plan = classify({}, [{"atom_id": "a1", "channel": "unwired", "why": "video"}], task="T")
    assert plan.summary()["coverage"] == 0.0

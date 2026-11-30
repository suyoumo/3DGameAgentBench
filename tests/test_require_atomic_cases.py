import pytest

from app.services.atomic_scene import require_atomic_cases
from app.services.scene_harness import BUILD_PROMPT


def spec(atoms):
    return {"detailed_rubrics": {"rubrics": [{"criterion_id": "C1", "atoms": atoms}]}}


def atom(cases=None):
    return {"id": "C1.a1", "contract": {"cases": cases}}


def test_a_specification_without_atoms_is_refused():
    with pytest.raises(ValueError, match="no atomic cases"):
        require_atomic_cases(spec([]))


def test_atoms_without_cases_still_yield_the_default_case():
    rows = require_atomic_cases(spec([atom()]))
    assert rows[0]["atom_id"] == "C1.a1" and rows[0]["case_id"] == "default"


def test_the_plan_prompt_forbids_reload_as_independent_trials():
    assert "never supplies a second independent" in BUILD_PROMPT


def test_the_plan_prompt_states_the_action_cap():
    assert "at most 60 actions" in BUILD_PROMPT


def test_a_plan_that_binds_no_atoms_is_caught():
    from app.services.atomic_scene import unbound_cases
    from app.services.scene_harness import Plan

    specification = spec([atom()])
    plan = Plan.model_validate({"version": 1, "summary": "s", "scenarios": [{
        "id": "ready", "criterion_id": "C1", "goal": "g", "tests": "t",
        "forbidden": ["writes"], "source_evidence": ["doc"],
        "atomic_checks": [{"atom_id": "C1.a1", "case_id": "default"}]}]})
    assert unbound_cases(plan, specification) == []


def test_a_plan_missing_one_case_reports_it():
    from app.services.atomic_scene import unbound_cases
    from app.services.scene_harness import Plan

    specification = spec([atom()])
    plan = Plan.model_validate({"version": 1, "summary": "s", "scenarios": [{
        "id": "ready", "criterion_id": "C1", "goal": "g", "tests": "t",
        "forbidden": ["writes"], "source_evidence": ["doc"], "atomic_checks": []}]})
    assert unbound_cases(plan, specification) == [("C1.a1", "default")]


def test_the_plan_prompt_requires_binding_every_atomic_case():
    assert "must be bound by exactly one scenario" in BUILD_PROMPT


def test_the_plan_prompt_routes_by_evidence_kind():
    assert "ROUTING BY EVIDENCE KIND" in BUILD_PROMPT
    assert 'acquisition_mode="source"' in BUILD_PROMPT


def test_unbound_case_rows_uses_the_request_cases():
    from app.services.atomic_scene import unbound_case_rows
    from app.services.scene_harness import Plan
    plan = Plan.model_validate({"version": 1, "summary": "s", "scenarios": [{
        "id": "ready", "criterion_id": "C1", "goal": "g", "tests": "t",
        "forbidden": ["writes"], "source_evidence": ["doc"], "atomic_checks": []}]})
    rows = [{"atom_id": "C1.a1", "case_id": "default"}]
    assert unbound_case_rows(plan, rows) == [("C1.a1", "default")]


def test_the_plan_prompt_prefers_adaptive_for_navigation():
    assert "needs navigation" in BUILD_PROMPT


def test_partial_binding_is_not_a_whole_run_refusal():
    """A plan that binds SOME cases must keep the judgments it can produce.

    Measured need: refusing the whole plan would throw away every judgment it could have made,
    which is exactly the failure mode this project exists to remove -- "every scoring point must
    come back with a result". Only a plan that binds NOTHING is refused before capture (it would
    spend 10-20 minutes producing no judgment at all).

    The pure functions are unchanged; what changed is the caller's reaction to them.
    """
    import inspect

    from app.services import scene_harness

    source = inspect.getsource(scene_harness.execute_plan)
    # The refusal must be guarded by "nothing bound", not by "anything unbound".
    assert "plan binds no atomic case" in source
    assert "does not bind" not in source or source.count("does not bind") == 0, (
        "a plan that binds some cases must not be refused outright")

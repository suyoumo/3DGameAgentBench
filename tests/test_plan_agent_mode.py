import pytest

from app.services.scene_harness import Plan


def test_a_plan_accepts_an_agent_scenario_with_atomic_checks():
    plan = Plan.model_validate({"version": 1, "summary": "s", "scenarios": [{
        "id": "agent-shot", "criterion_id": "C1", "goal": "see the title card",
        "tests": "observe", "forbidden": ["writes"], "source_evidence": ["doc"],
        "acquisition_mode": "agent",
        "atomic_checks": [{"atom_id": "C1.a1", "case_id": "default"}]}]})
    assert plan.scenarios[0].acquisition_mode == "agent"


def test_an_agent_scenario_without_atomic_checks_is_refused():
    with pytest.raises(Exception, match="agent acquisition requires explicit atomic_checks"):
        Plan.model_validate({"version": 1, "summary": "s", "scenarios": [{
            "id": "agent-shot", "criterion_id": "C1", "goal": "g", "tests": "t",
            "forbidden": ["writes"], "source_evidence": ["doc"],
            "acquisition_mode": "agent", "atomic_checks": []}]})

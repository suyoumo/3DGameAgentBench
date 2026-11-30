import pytest

from app.services.scene_harness import InvalidAttempt, Plan


def scenario(ident):
    return {"id": ident, "criterion_id": "C1", "goal": "reach the state",
            "tests": "open and observe", "forbidden": ["writes"], "source_evidence": ["doc"]}


def test_duplicate_scenario_ids_are_named():
    plan = Plan.model_validate({"version": 1, "summary": "s",
                                "scenarios": [scenario("ready"), scenario("ready")]})
    with pytest.raises(InvalidAttempt, match="duplicate scenario IDs: ready"):
        plan.check_coverage([{"id": "C1"}])


def test_an_unsupported_version_says_so():
    plan = Plan.model_validate({"version": 7, "summary": "s", "scenarios": [scenario("ready")]})
    with pytest.raises(InvalidAttempt, match="unsupported plan version: 7"):
        plan.check_coverage([{"id": "C1"}])

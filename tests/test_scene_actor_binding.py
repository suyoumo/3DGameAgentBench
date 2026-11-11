"""Host actor selection is checked before paying for independent Plan review."""
import asyncio
from copy import deepcopy
import json
from unittest.mock import AsyncMock

import pytest

from app.services import scene_harness as scene


HARNESS = "deepseek-api+MiniMax-M3.1-Flash"


def candidate(harness=HARNESS):
    return {"summary": "Observe the existing game", "scenarios": [{
        "id": "look", "criterion_id": "C1", "goal": "Observe native motion",
        "tests": "Inspect the rendered game after native inputs",
        "forbidden": ["write game state"], "source_evidence": ["index.html"],
        "acquisition_mode": "adaptive", "adaptive_policy": {"harness_id": harness},
    }]}


@pytest.mark.parametrize("actual", [
    "deepseek-api+MiniMax-MiniMax-3.1-Flash",
    "deepseek-api+MiniMax-MiniFlash",
    "deepseek-api+MiniMax-M3.5-Flash",
    "deepseek-api+MiniMax-MiniMax-Flash",
    "codex+gpt-6.1-sol",
])
def test_new_scene_binds_host_actor_before_review_and_retains_builder_answer(tmp_path, actual):
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("<html>original game</html>")
    raw = candidate(actual)
    before = deepcopy(raw)
    calls = []

    async def model(work, prompt, name, harness, timeout):
        calls.append(name)
        if name == "build":
            # The model's original answer remains separate from the derived Plan.
            (work / "build.json").write_text(json.dumps(raw))
            return raw
        assert name == "review"
        saved = json.loads((work / "plan.json").read_text())
        assert saved["scenarios"][0]["adaptive_policy"]["harness_id"] == HARNESS
        return {"approved": False, "issues": ["Stop fixture before capture"]}

    with pytest.raises(scene.InvalidAttempt, match="Stop fixture before capture"):
        asyncio.run(scene.evaluate_scenes(
            source=source, entry="index.html", criteria=[{"id": "C1"}], prompt="Observe motion",
            destination=tmp_path / "evaluation", harness_id="judge-is-separate",
            progress_harness=HARNESS, model_call=model, max_attempts=1))
    assert calls == ["build", "review"]
    work = next((tmp_path / "evaluation").glob("attempt-*"))
    assert json.loads((work / "build.json").read_text()) == raw == before
    assert json.loads((work / "actor-binding.json").read_text())["changes"] == [{
        "scenario_id": "look", "builder_harness": actual, "host_harness": HARNESS,
    }]
    assert (source / "index.html").read_text() == "<html>original game</html>"


def test_bound_schema_is_request_specific_without_changing_legacy_schema():
    original = scene.Plan.model_json_schema()
    request = {"progress_harness": HARNESS, "judge_harness": "unrelated-judge"}
    bound = scene.plan_schema_for_request(request)
    field = bound["$defs"]["AdaptivePolicy"]["properties"]["harness_id"]
    assert field["const"] == HARNESS
    assert "harness_id" in bound["$defs"]["AdaptivePolicy"]["required"]
    assert "default" not in field
    field.pop("const")
    assert bound == original == scene.Plan.model_json_schema()
    other = scene.plan_schema_for_request({"progress_harness": "codex+gpt-6.1-sol"})
    assert other["$defs"]["AdaptivePolicy"]["properties"]["harness_id"]["const"] == "codex+gpt-6.1-sol"


@pytest.mark.parametrize("material", [{}, {"progress_harness": ""}, {"progress_harness": None}])
def test_new_schema_requires_an_explicit_host_actor(material):
    with pytest.raises(scene.InvalidAttempt, match="explicit request.progress_harness"):
        scene.plan_schema_for_request(material)


def test_matching_actor_preserves_candidate_and_plan_and_separate_judge():
    raw = candidate()
    before = deepcopy(raw)
    plan = scene.Plan.model_validate(raw)
    serialized = plan.model_dump()
    scene.validate_plan_actor_binding(plan, {"progress_harness": HARNESS, "judge_harness": "other-model"})
    assert raw == before and plan.model_dump() == serialized
    assert scene.Plan.model_validate(serialized).model_dump() == serialized


def test_matching_but_unsupported_host_actor_is_rejected_locally():
    plan = scene.Plan.model_validate(candidate("unsupported-host-adapter"))
    with pytest.raises(scene.InvalidAttempt, match="explicit supported model harness"):
        scene.validate_plan_actor_binding(plan, {"progress_harness": "unsupported-host-adapter"})


def test_fixed_plan_requires_no_adaptive_actor():
    raw = candidate()
    raw["scenarios"][0].pop("adaptive_policy")
    raw["scenarios"][0].pop("acquisition_mode")
    raw["scenarios"][0]["actions"] = [{"kind": "wait", "ms": 1}]
    plan = scene.Plan.model_validate(raw)
    before = plan.model_dump()
    scene.validate_plan_actor_binding(plan, {})
    assert plan.model_dump() == before


def test_matching_actor_reaches_review_with_bound_schema_and_unchanged_plan(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("<html>original game</html>")
    raw = candidate()
    calls = []

    async def model(work, prompt, name, harness, timeout):
        calls.append(name)
        assert harness == HARNESS
        schema = json.loads((work / "schema.json").read_text())
        assert schema["$defs"]["AdaptivePolicy"]["properties"]["harness_id"]["const"] == HARNESS
        if name == "build":
            return raw
        assert name == "review"
        assert json.loads((work / "plan.json").read_text()) == scene.Plan.model_validate(raw).model_dump()
        return {"approved": False, "issues": ["Stop the offline fixture before capture"]}

    with pytest.raises(scene.InvalidAttempt, match="Stop the offline fixture"):
        asyncio.run(scene.evaluate_scenes(
            source=source, entry="index.html", criteria=[{"id": "C1"}], prompt="Observe motion",
            destination=tmp_path / "evaluation", harness_id="judge-is-separate",
            progress_harness=HARNESS, model_call=model, max_attempts=1))
    assert calls == ["build", "review"]


def test_legal_recovery_does_not_rebuild_schema_plan_or_acquisition(tmp_path, monkeypatch):
    from test_atomic_scene import criteria, specification

    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("<html>original game</html>")
    old = tmp_path / "old"
    old.mkdir()
    (old / "game").mkdir()
    (old / "game/index.html").write_bytes((source / "index.html").read_bytes())
    saved_plan = scene.Plan.model_validate(candidate())
    (old / "plan.json").write_text(json.dumps(saved_plan.model_dump()))
    (old / "schema.json").write_text(json.dumps(scene.Plan.model_json_schema()))
    before = {path.relative_to(old): path.read_bytes() for path in old.rglob("*") if path.is_file()}
    spec = specification()
    model = AsyncMock(side_effect=AssertionError("Recovery must not build or review"))
    judge = AsyncMock(return_value=([], {"recovered": True}))
    monkeypatch.setattr("app.services.scene_recovery.prepare_recovery", lambda *a, **k: (old, saved_plan))
    monkeypatch.setattr(scene, "_judge_scene_attempt", judge)
    monkeypatch.setattr(scene, "plan_schema_for_request",
                        lambda request: pytest.fail("Recovery must retain its historical schema"))
    monkeypatch.setattr(scene, "validate_plan_actor_binding",
                        lambda *a: pytest.fail("Recovery must retain its historical Plan identity"))
    monkeypatch.setattr(scene, "execute_plan", AsyncMock(side_effect=AssertionError("No recapture")))
    assert asyncio.run(scene.evaluate_scenes.__wrapped__(
        source=source, entry="index.html", criteria=criteria(spec), prompt=spec["input"]["task_prompt"],
        destination=tmp_path / "recovery", harness_id=HARNESS, progress_harness=HARNESS,
        rubric_specification=spec, recovery_from=old, model_call=model)) == ([], {"recovered": True})
    model.assert_not_called()
    scene.execute_plan.assert_not_called()
    judge.assert_awaited_once()
    assert {name: (old / name).read_bytes() for name in before} == before

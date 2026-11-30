"""Actor key guard (evaluation policy actor_key_guard): unlisted keys are rejected before dispatch."""
import json

import pytest

from app.services import evaluation_policy
from app.services.scene_adaptive import AdaptivePolicy, validate_adaptive_capture
from app.services.scene_harness import (
    InvalidAttempt, plan_schema_for_request, validate_captured_runtime, validate_plan_game_keys,
)
from test_scene_adaptive import HARNESS, fixture, offline_model_transport, plan, run  # noqa: F401

KEYS = ["w", "a", "s", "d", "Enter"]


def test_group_one_tasks_enable_the_guard_and_other_tasks_keep_their_settings():
    for task in ("T003", "T010", "T011", "T016", "T017", "T020", "T021", "T025", "T062"):
        assert evaluation_policy.resolve(task)["settings"]["actor_key_guard"] is True, task
    other = evaluation_policy.resolve("T089")
    # actor_key_guard=False equals the behaviour before the flag existed, so a bound
    # policy omits it; read the effective value the way the harness does.
    effective = {**{k: v for k, v in evaluation_policy.ADDED.items()
                    if k not in other["settings"]}, **other["settings"]}
    assert other["name"] == "shared-trigger-scope" and effective["actor_key_guard"] is False
    assert evaluation_policy.resolve("T025")["name"] == "shared-trigger-scope"
    assert evaluation_policy.LEGACY["actor_key_guard"] is False


def test_a_policy_without_game_keys_serializes_exactly_as_before():
    policy = AdaptivePolicy(harness_id=HARNESS)
    assert "game_keys" not in policy.model_dump()
    assert AdaptivePolicy(harness_id=HARNESS, game_keys=["W", "enter"]).model_dump()["game_keys"] == ["W", "Enter"]


@pytest.mark.parametrize("keys", [[], ["Shift+K"], ["w", "w"], [""]])
def test_game_keys_are_distinct_single_keys(keys):
    with pytest.raises(ValueError):
        AdaptivePolicy(harness_id=HARNESS, game_keys=keys)


def request(enabled):
    settings = dict(evaluation_policy.LEGACY, actor_key_guard=enabled)
    return {"progress_harness": HARNESS,
            "evaluation_policy": {"schema": evaluation_policy.SCHEMA, "name": "t", "settings": settings}}


def test_the_schema_shows_game_keys_only_under_the_guard():
    assert "game_keys" in plan_schema_for_request(request(True))["$defs"]["AdaptivePolicy"]["properties"]
    assert "game_keys" not in plan_schema_for_request(request(False))["$defs"]["AdaptivePolicy"]["properties"]


def test_the_guard_requires_keys_on_adaptive_scenes_and_forbids_them_otherwise():
    bare, listed = plan(), plan(adaptive_policy={"harness_id": HARNESS, "game_keys": KEYS})
    with pytest.raises(InvalidAttempt, match="requires adaptive_policy.game_keys"):
        validate_plan_game_keys(bare, True)
    validate_plan_game_keys(listed, True)
    validate_plan_game_keys(bare, False)
    with pytest.raises(InvalidAttempt, match="only under the actor_key_guard policy"):
        validate_plan_game_keys(listed, False)


def test_an_unlisted_key_is_rejected_before_dispatch_and_the_actor_re_decides(tmp_path):
    game, work = fixture(tmp_path)
    candidate = plan(adaptive_policy={"harness_id": HARNESS, "max_decisions": 3, "game_keys": KEYS})
    calls = []

    async def actor(directory, *args, **kwargs):
        request = json.loads((directory / "request.json").read_text())
        calls.append(request)
        assert request["native_action_protocol"]["game_keys"]["keys"] == KEYS
        if len(calls) == 1:
            # ArrowUp is not bound; the listed W before it must not run either.
            return {"decision": "act", "actions": [{"kind": "press", "key": "W"},
                                                   {"kind": "hold", "key": "ArrowUp", "ms": 300}]}
        if len(calls) == 2:
            error = request["previous_rejection"]["error"]
            assert "ArrowUp" in error and "game_keys" in error
            assert request["executed_actions"] == []
            return {"decision": "act", "actions": [{"kind": "press", "key": "W"},
                                                   {"kind": "press", "key": "enter"}]}
        return {"decision": "stop"}

    runtime = run(game, work, candidate, actor)
    validate_captured_runtime(candidate, runtime, work)
    validate_adaptive_capture(candidate, runtime, work)
    assert runtime[0]["events"][-1]["state"]["count"] == 2
    records = [json.loads((work / ref["path"]).read_text())
               for ref in runtime[0]["acquisition"]["decisions"]]
    assert [r["status"] for r in records] == ["rejected", "completed", "completed"]


def test_a_chord_needs_every_key_listed(tmp_path):
    game, work = fixture(tmp_path)
    candidate = plan(adaptive_policy={"harness_id": HARNESS, "max_decisions": 2, "game_keys": ["k", "Shift"]})
    calls = []

    async def actor(directory, *args, **kwargs):
        calls.append(json.loads((directory / "request.json").read_text()))
        if len(calls) == 1:
            return {"decision": "act", "actions": [{"kind": "press", "key": "Control+K"}]}
        return {"decision": "act", "actions": [{"kind": "press", "key": "Shift+K"}]}

    runtime = run(game, work, candidate, actor)
    validate_adaptive_capture(candidate, runtime, work)
    records = [json.loads((work / ref["path"]).read_text())
               for ref in runtime[0]["acquisition"]["decisions"]]
    assert [r["status"] for r in records] == ["rejected", "completed"]
    assert "Control" in records[0]["validation_error"]


def test_a_held_key_needs_to_be_listed_too(tmp_path):
    # With adaptive_held_keys, key_down and key_up dispatch keys as well: the guard checks them.
    game, work = fixture(tmp_path)
    request = json.loads((work / "request.json").read_text())
    request["evaluation_policy"] = {"settings": {"adaptive_held_keys": True}}
    (work / "request.json").write_text(json.dumps(request))
    candidate = plan(adaptive_policy={"harness_id": HARNESS, "max_decisions": 2, "game_keys": ["d", "k"]})
    calls = []

    async def actor(directory, *args, **kwargs):
        calls.append(json.loads((directory / "request.json").read_text()))
        if len(calls) == 1:
            return {"decision": "act", "actions": [{"kind": "key_down", "key": "ArrowRight"},
                                                   {"kind": "press", "key": "k"},
                                                   {"kind": "key_up", "key": "ArrowRight"}]}
        return {"decision": "act", "actions": [{"kind": "key_down", "key": "d"}, {"kind": "press", "key": "k"},
                                               {"kind": "key_up", "key": "d"}]}

    runtime = run(game, work, candidate, actor)
    validate_adaptive_capture(candidate, runtime, work)
    records = [json.loads((work / ref["path"]).read_text())
               for ref in runtime[0]["acquisition"]["decisions"]]
    assert [r["status"] for r in records] == ["rejected", "completed"]
    assert "ArrowRight" in records[0]["validation_error"]

"""Atomic plugin API/service tests use fixture games and stubbed evaluators only."""
import asyncio
import copy
import json

import pytest

from app.routers import folder_eval_router
from app.services import scene_evaluation
from app.services.start_mapping import case_items
from test_folder_eval import built, client, frozen_payload, payload  # noqa: F401


def policy():
    return {"atom_id": "r1.a1", "case_id": "default", "allowed_controls": [],
            "protected_changes": ["bullets"], "requires_native_transition": True,
            "prior_epoch_upper": 0, "native_epoch_upper": 1, "history_refs": []}


def atomic_payload(built):
    body = frozen_payload(built)
    body.pop("scene_harness")
    body.update(scoring_mode="scene_harness", checkpoint_bindings={built[1]: {
        "job_id": "plugin-job", "attempt_id": "attempt-7", "case_policies": [policy()],
    }})
    return body


def result():
    return ([{"criterion_id": "r1", "passed": True, "evidence_type": "scene_harness",
              "scene_status": "PASS", "diagnostics": [{"id": "r1.a1", "status": "PASS"}],
              "judge_reasoning": "Fixture native shot observed"}],
            {"directory": "attempt-1-fixture", "attempt": 1})


def test_atomic_frozen_plugin_passes_exact_cases_and_preserves_policies(client, built, monkeypatch):
    api, _, _ = client
    body = atomic_payload(built)
    acquired, evaluated = [], []
    start = {"binding": {"binding_id": "fixture-binding"}, "package": None}
    record = {"status": "no_checkpoints", "job": "plugin-job", "attempt": "attempt-7"}

    async def acquire(**kwargs):
        acquired.append(kwargs)
        return copy.deepcopy(start), copy.deepcopy(record)

    async def evaluate(**kwargs):
        evaluated.append(kwargs)
        return result()

    monkeypatch.setattr(scene_evaluation, "acquire_plugin_starts", acquire)
    monkeypatch.setattr(scene_evaluation, "evaluate_scenes", evaluate)
    response = api.post("/api/folder-eval", json=body)
    assert response.status_code == 200, response.text
    task = api.get(f"/api/eval/{response.json()['id']}").json()
    assert task["status"] == "completed" and task["runs"][0]["score"] == 1
    assert acquired[0]["items"] == case_items(body["rubric_specification"])
    assert acquired[0]["harness"] == body["progress_harness"]
    assert acquired[0]["job_id"] == "plugin-job" and acquired[0]["attempt_id"] == "attempt-7"
    assert evaluated[0]["atomic_start_binding"] == start
    assert evaluated[0]["atomic_start_policies"] == [policy()]
    assert evaluated[0]["rubric_specification"] == body["rubric_specification"]
    metrics = task["runs"][0]["metrics"]
    assert metrics["checkpoint_binding"] == body["checkpoint_bindings"][built[1]]
    assert metrics["evaluation_attempt"]["start"] == record
    assert metrics["evaluation_attempt"]["directory"] == "attempt-1-fixture"


def test_explicit_unresolved_policy_limits_remain_null(client, built, monkeypatch):
    api, _, _ = client
    body = atomic_payload(built)
    expected = policy()
    expected.update(prior_epoch_upper=None, native_epoch_upper=None)
    body["checkpoint_bindings"][built[1]]["case_policies"] = [expected]

    async def acquire(**kwargs):
        return {"binding": {"binding_id": "fixture"}, "package": None}, {"status": "no_checkpoints"}

    async def evaluate(**kwargs):
        assert kwargs["atomic_start_policies"] == [expected]
        return result()

    monkeypatch.setattr(scene_evaluation, "acquire_plugin_starts", acquire)
    monkeypatch.setattr(scene_evaluation, "evaluate_scenes", evaluate)
    created = api.post("/api/folder-eval", json=body)
    assert created.status_code == 200
    task = api.get(f"/api/eval/{created.json()['id']}").json()
    assert task["runs"][0]["metrics"]["checkpoint_binding"]["case_policies"] == [expected]


@pytest.mark.parametrize("mutation", ["no_spec", "no_policy", "empty", "duplicate", "unknown", "unselected"])
def test_atomic_binding_rejects_missing_or_inexact_contract_policy_before_import(client, built, mutation):
    api, _, _ = client
    body = atomic_payload(built)
    binding = body["checkpoint_bindings"][built[1]]
    if mutation == "no_spec":
        body.pop("rubric_specification")
    elif mutation == "no_policy":
        binding.pop("case_policies")
    elif mutation == "empty":
        binding["case_policies"] = []
    elif mutation == "duplicate":
        binding["case_policies"].append(policy())
    elif mutation == "unknown":
        binding["case_policies"][0]["case_id"] = "other"
    else:
        body["checkpoint_bindings"] = {"other.html": binding}
    response = api.post("/api/folder-eval", json=body)
    assert response.status_code == 400, response.text
    assert api.get("/api/eval").json() == []


@pytest.mark.parametrize("mode", ["legacy", "checkpoint_judge"])
def test_atomic_policies_cannot_be_used_by_parent_or_legacy_evaluator(client, built, mode):
    api, _, _ = client
    response = api.post("/api/folder-eval", json={**payload(built), "scoring_mode": mode,
        "checkpoint_bindings": {built[1]: {"job_id": "j", "attempt_id": "a", "case_policies": [policy()]}}})
    assert response.status_code == (410 if mode == "checkpoint_judge" else 400)
    assert api.get("/api/eval").json() == []


def test_explicit_mapping_failure_never_judges_or_replaces_accepted_results(client, built, monkeypatch):
    api, _, _ = client
    calls = []

    async def acquire(**kwargs):
        return {"binding": {"binding_id": "accepted"}, "package": None}, {"status": "no_checkpoints"}

    async def evaluate(**kwargs):
        calls.append(kwargs)
        return result()

    monkeypatch.setattr(scene_evaluation, "acquire_plugin_starts", acquire)
    monkeypatch.setattr(scene_evaluation, "evaluate_scenes", evaluate)
    created = api.post("/api/folder-eval", json=atomic_payload(built))
    assert created.status_code == 200
    task_id = created.json()["id"]
    before = api.get(f"/api/eval/{task_id}").json()
    old_run = before["runs"][0]

    async def failure(**kwargs):
        return None, {"status": "mapping_failed", "error": "Source snapshot mismatch"}

    monkeypatch.setattr(scene_evaluation, "acquire_plugin_starts", failure)
    assert api.post(f"/api/eval/{task_id}/rejudge").status_code == 200
    after = api.get(f"/api/eval/{task_id}").json()
    new_run = after["runs"][0]
    assert len(calls) == 1
    assert after["status"] == before["status"] == "completed"
    assert new_run["score"] == old_run["score"]
    assert new_run["judge_results"] == old_run["judge_results"]
    assert new_run["metrics"]["scene_evidence"] == old_run["metrics"]["scene_evidence"]
    attempt = new_run["metrics"]["evaluation_attempt"]
    assert attempt["status"] == "failed"
    assert attempt["start"]["error"] == "Source snapshot mismatch"
    assert "Explicit atomic plugin mapping failed" in attempt["error"]


def test_first_atomic_mapping_failure_has_no_game_verdict(client, built, monkeypatch):
    api, _, _ = client

    async def acquire(**kwargs):
        return None, {"status": "mapping_failed", "error": "No evaluation mapping"}

    async def evaluate(**kwargs):
        pytest.fail("An explicit failed binding must not silently load a fresh game")

    monkeypatch.setattr(scene_evaluation, "acquire_plugin_starts", acquire)
    monkeypatch.setattr(scene_evaluation, "evaluate_scenes", evaluate)
    created = api.post("/api/folder-eval", json=atomic_payload(built))
    task = api.get(f"/api/eval/{created.json()['id']}").json()
    run = task["runs"][0]
    assert task["status"] == run["status"] == "unmeasurable"
    assert run["score"] is None and run["judge_results"] == []
    assert run["metrics"]["evaluation_attempt"]["start"]["status"] == "mapping_failed"


def test_atomic_recovery_never_acquires_another_plugin(client, built, monkeypatch, tmp_path):
    api, _, _ = client

    async def acquire(**kwargs):
        return {"binding": {"binding_id": "fixture"}, "package": None}, {"status": "no_checkpoints"}

    async def evaluate(**kwargs):
        return result()

    monkeypatch.setattr(scene_evaluation, "acquire_plugin_starts", acquire)
    monkeypatch.setattr(scene_evaluation, "evaluate_scenes", evaluate)
    created = api.post("/api/folder-eval", json=atomic_payload(built))
    task_id = created.json()["id"]
    saved = tmp_path / "saved-attempt"
    saved.mkdir()
    (saved / "atomic-start.json").write_text(json.dumps({
        "atomic_start_binding": {"binding": {"plugin_job": "plugin-job", "plugin_attempt": "attempt-7"},
                                 "package": None}, "atomic_start_policies": [policy()],
    }))
    calls = []

    async def forbidden(**kwargs):
        pytest.fail("Recovery must reuse saved plugin inputs instead of mapping again")

    async def recover(**kwargs):
        calls.append(kwargs)
        return result()

    async def emit(*args):
        pass

    monkeypatch.setattr(scene_evaluation, "acquire_plugin_starts", forbidden)
    monkeypatch.setattr(scene_evaluation, "evaluate_scenes", recover)
    asyncio.run(scene_evaluation.run_scene_judging(task_id, folder_eval_router.async_session, emit,
                                                 recovery_from=saved))
    assert calls[0]["recovery_from"] == saved
    assert calls[0]["atomic_start_binding"] is None
    assert calls[0]["atomic_start_policies"] == [policy()]


@pytest.mark.parametrize("change", ["missing", "job", "attempt"])
def test_atomic_recovery_refuses_missing_or_different_saved_plugin_before_judge(
        client, built, monkeypatch, tmp_path, change):
    api, _, _ = client

    async def acquire(**kwargs):
        return {"binding": {"binding_id": "fixture"}, "package": None}, {"status": "no_checkpoints"}

    async def evaluate(**kwargs):
        return result()

    monkeypatch.setattr(scene_evaluation, "acquire_plugin_starts", acquire)
    monkeypatch.setattr(scene_evaluation, "evaluate_scenes", evaluate)
    created = api.post("/api/folder-eval", json=atomic_payload(built))
    task_id = created.json()["id"]
    before = api.get(f"/api/eval/{task_id}").json()
    saved = tmp_path / "saved-attempt"
    saved.mkdir()
    if change != "missing":
        saved_binding = {"plugin_job": "plugin-job", "plugin_attempt": "attempt-7"}
        saved_binding["plugin_job" if change == "job" else "plugin_attempt"] = "different"
        (saved / "atomic-start.json").write_text(json.dumps({
            "atomic_start_binding": {"binding": saved_binding, "package": None},
            "atomic_start_policies": [policy()],
        }))

    async def forbidden(**kwargs):
        pytest.fail("A mismatched saved plugin must neither map nor judge")

    async def emit(*args):
        pass

    monkeypatch.setattr(scene_evaluation, "acquire_plugin_starts", forbidden)
    monkeypatch.setattr(scene_evaluation, "evaluate_scenes", forbidden)
    asyncio.run(scene_evaluation.run_scene_judging(task_id, folder_eval_router.async_session, emit,
                                                 recovery_from=saved))
    after = api.get(f"/api/eval/{task_id}").json()
    assert after["runs"][0]["score"] == before["runs"][0]["score"]
    assert after["runs"][0]["judge_results"] == before["runs"][0]["judge_results"]
    assert after["runs"][0]["metrics"]["scene_evidence"] == before["runs"][0]["metrics"]["scene_evidence"]
    attempt = after["runs"][0]["metrics"]["evaluation_attempt"]
    assert attempt["status"] == "failed"
    assert attempt["start"] == {"status": "no_checkpoints"}

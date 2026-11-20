"""The artifact driver reuses complete actor evidence without new model calls."""
import asyncio
from collections import deque
from copy import deepcopy
from io import BytesIO
import json
import urllib.request

import pytest

from app.services import scene_harness as harness
from app.services.scene_adaptive import PROMPT
from scripts import run_artifact_validation as driver
from test_artifact_validation import acquire, setup
from test_atomic_scene import candidate, specification
from test_scene_checkpoint import hashes


def test_driver_resumes_completed_adaptive_scene_and_preserves_full_capture_boundary(
        setup, tmp_path, monkeypatch):
    source, spec, raw, _, policy, calls, _ = setup
    spec.clear()
    spec.update(driver.project_parent(specification(cases=["first input", "second input"]), "C1", "a" * 64))
    raw.clear()
    raw.update(candidate(spec))
    first = raw["scenarios"][0]
    second = deepcopy(first)
    first.update(id="first", atomic_checks=first["atomic_checks"][:1], actions=[],
                 acquisition_mode="adaptive",
                 adaptive_policy={"harness_id": policy["harness"], "max_decisions": 2, "max_actions": 2})
    second.update(id="second", atomic_checks=second["atomic_checks"][1:],
                  actions=[{"kind": "press", "key": "b"}])
    raw["scenarios"] = [first, second]
    (source / "index.html").write_text("""<!doctype html><link rel="icon" href="data:,">
<pre id="state"></pre><script>window.__arena_state={keys:[]};
addEventListener("keydown",e=>{__arena_state.keys.push(e.key);
document.querySelector("#state").textContent=JSON.stringify(__arena_state);});</script>""")
    monkeypatch.setattr(driver, "execute_plan", harness.execute_plan)
    monkeypatch.setattr(driver, "validate_captured_runtime", harness.validate_captured_runtime)
    provider, actor_calls = urllib.request.urlopen, []
    replies = deque([{"decision": "act", "actions": [{"kind": "press", "key": "a"}]},
                     {"decision": "stop", "reason": "Native input observed"}])

    def wire(request, **kwargs):
        assert request.full_url.startswith("https://offline.invalid/")
        body = json.loads(request.data)
        prompt = body["messages"][1]["content"][0]["text"]
        if not prompt.startswith(PROMPT):
            return provider(request, **kwargs)
        actor_calls.append(body)
        return BytesIO(json.dumps({"model": body["model"], "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(replies.popleft())}}]}).encode())

    monkeypatch.setattr("urllib.request.urlopen", wire)
    perform = harness.perform_action

    async def interrupt(page, action, **kwargs):
        if action.key == "b":
            raise asyncio.CancelledError("Controlled interruption in the pending fixed scene")
        return await perform(page, action, **kwargs)

    work = tmp_path / "run"
    with monkeypatch.context() as patch:
        patch.setattr(harness, "perform_action", interrupt)
        with pytest.raises(asyncio.CancelledError):
            acquire(setup, work)
    assert len(calls) == len(actor_calls) == 2 and not replies
    first_run, = (work / "capture-runs").iterdir()
    before = hashes(first_run)
    assert (first_run / "completed/first.json").exists()
    assert not (work / "capture-completed.json").exists()
    assert not (work / "scene-assembly.json").exists()
    assert not (work / "slots").exists()

    def no_model(*args, **kwargs):
        pytest.fail("Resume must reuse build, review and the completed actor scene")

    monkeypatch.setattr("urllib.request.urlopen", no_model)
    assert acquire(setup, work) == work
    assert hashes(first_run) == before
    assert (work / "capture-completed.json").exists()
    assert [row["id"] for row in driver.read(work / "runtime.json")] == ["first", "second"]
    driver.verify_capture_receipt(work, driver.read(work / "capture-completed.json"))
    assert not (work / "slots").exists()  # Acquisition never dispatches judgment.


def test_stop_file_lets_inflight_scene_commit_and_resume_restarts_only_unstarted_actor(
        setup, tmp_path, monkeypatch):
    source, spec, raw, _, policy, calls, _ = setup
    spec.clear()
    spec.update(driver.project_parent(specification(cases=["first input", "second input"]), "C1", "a" * 64))
    raw.clear()
    raw.update(candidate(spec))
    first = raw["scenarios"][0]
    second = deepcopy(first)
    adaptive = {"acquisition_mode": "adaptive", "actions": [],
                "adaptive_policy": {"harness_id": policy["harness"], "max_decisions": 2, "max_actions": 2}}
    first.update(id="first", atomic_checks=first["atomic_checks"][:1], **deepcopy(adaptive))
    second.update(id="second", atomic_checks=second["atomic_checks"][1:], **deepcopy(adaptive))
    raw["scenarios"] = [first, second]
    (source / "index.html").write_text("""<!doctype html><link rel="icon" href="data:,">
<pre id="state"></pre><script>window.__arena_state={keys:[]};
addEventListener("keydown",e=>{__arena_state.keys.push(e.key);
document.querySelector("#state").textContent=JSON.stringify(__arena_state);});</script>""")
    monkeypatch.setattr(driver, "execute_plan", harness.execute_plan)
    monkeypatch.setattr(driver, "validate_captured_runtime", harness.validate_captured_runtime)
    provider, stop, actor_calls = urllib.request.urlopen, tmp_path / "STOP", []
    replies = deque([{"decision": "act", "actions": [{"kind": "press", "key": "a"}]},
                     {"decision": "stop", "reason": "Native input observed"}])

    def wire(request, **kwargs):
        body = json.loads(request.data)
        prompt = body["messages"][1]["content"][0]["text"]
        if not prompt.startswith(PROMPT):
            return provider(request, **kwargs)
        actor_calls.append(json.loads(prompt[prompt.index('{"request.json"'):])["request.json"]["scenario"]["id"])
        if len(actor_calls) == 1:
            stop.touch()  # The operator stops while the first scene is in flight.
        reply = replies.popleft()
        return BytesIO(json.dumps({"model": body["model"], "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(reply)}}]}).encode())

    monkeypatch.setattr("urllib.request.urlopen", wire)
    work = tmp_path / "run"
    with pytest.raises(driver.EvaluationInterrupted, match="Stop file"):
        asyncio.run(driver.acquire(work, spec, source, "index.html", policy, driver.Pool(10, stop)))
    # The in-flight scene finished and committed; the next scene sent nothing.
    assert actor_calls == ["first", "first"] and not replies
    interrupted, = (work / "capture-runs").iterdir()
    assert (interrupted / "completed/first.json").exists()
    assert not (interrupted / "completed/second.json").exists()
    assert driver.read(interrupted / "acquisition/second/0001/decision.json")["status"] == "failed"
    assert not (work / "acquisition-attempts").exists() and not (work / "candidate-failure.json").exists()
    before = hashes(interrupted)

    stop.unlink()
    replies.extend([{"decision": "act", "actions": [{"kind": "press", "key": "b"}]},
                    {"decision": "stop", "reason": "Native input observed"}])
    assert asyncio.run(driver.acquire(work, spec, source, "index.html", policy, driver.Pool(10))) == work
    assert len(calls) == 2 and actor_calls == ["first"] * 2 + ["second"] * 2
    assert hashes(interrupted) == before
    restarted, = (path for path in (work / "capture-runs").iterdir() if path != interrupted)
    label = driver.read(restarted / "run.json")
    assert label["scenario_ids"] == ["second"]
    assert [r["run_id"] for r in label["restarted_adaptive_scenes"]["second"]] == [interrupted.name]
    assert [s["run_id"] for s in driver.read(work / "scene-assembly.json")["scenes"]] == [
        interrupted.name, restarted.name]
    assert driver.read(work / "acquisition-attempts.json")["attempts"][0]["status"] == "completed"
    driver.verify_capture_receipt(work, driver.read(work / "capture-completed.json"))

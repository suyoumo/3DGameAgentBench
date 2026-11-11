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

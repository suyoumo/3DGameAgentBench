"""Complete adaptive scenes survive process boundaries without another actor call."""
import asyncio
from collections import Counter, deque
from contextlib import ExitStack
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest

from app.services import scene_harness as harness
from app.services.evaluation_copy import copy_evaluation_file
from app.services.scene_checkpoint import ContinuationRefused, SceneCheckpointStore, file_sha256
from test_atomic_scene import specification
from test_scene_checkpoint import fixture as fixed_fixture, hashes, read, store


ACTOR = "deepseek-api+checkpoint-test"
ACTOR_ENV = {
    "JUDGE_API_KEY": "offline-fixture", "JUDGE_USE_CURL": "0",
    "JUDGE_BASE_URL": "https://offline.invalid/v1", "JUDGE_API_PROTOCOL": "openai",
    "JUDGE_TRANSPORT": "offline", "JUDGE_REASONING_EFFORT": "high",
    "JUDGE_MAX_OUTPUT_TOKENS": "4096", "JUDGE_DISABLE_THINKING": "0",
}


@pytest.fixture(autouse=True)
def actor_environment(monkeypatch):
    for key, value in ACTOR_ENV.items():
        monkeypatch.setenv(key, value)


def fixture(work):
    plan = fixed_fixture(work)
    first = plan.scenarios[0].model_dump(mode="json")
    first.update(acquisition_mode="adaptive", actions=[],
                 atomic_checks=[{"atom_id": "C1.a1", "case_id": "default"}],
                 adaptive_policy={"harness_id": ACTOR, "max_decisions": 2, "max_actions": 2})
    plan.scenarios[0] = harness.Scenario.model_validate(first)
    harness.write_json(work / "plan.json", plan.model_dump(mode="json"))
    harness.write_json(work / "request.json", {
        "entry": "index.html", "criteria": [{"id": "C1", "description": "Original frozen contract"}],
        "rubric_specification": specification(), "progress_harness": ACTOR,
        "fixture_note": "原始 request 字节必须保留",
    })
    return plan


async def worker(work, mode):
    from playwright.async_api import Browser

    plan = harness.Plan.model_validate(read(work / "plan.json"))
    counts = Counter()
    replies = deque([{"decision": "act", "actions": [{"kind": "press", "key": "a"}]},
                     {"decision": "stop", "reason": "Native key recorded"}])
    action, new_context, commit = harness.perform_action, Browser.new_context, SceneCheckpointStore.commit

    def provider(request, **kwargs):
        assert request.full_url.startswith("https://offline.invalid/")
        counts["actor_calls"] += 1
        payload = json.loads(request.data)
        return BytesIO(json.dumps({"model": payload["model"], "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(replies.popleft())}}]}).encode())

    async def perform(page, value, **kwargs):
        if (mode == "interrupt-fixed" and value.key == "b"
                or mode == "interrupt-actor" and value.key == "a"):
            raise asyncio.CancelledError("Controlled interruption before native input")
        return await action(page, value, **kwargs)

    async def context(browser, **kwargs):
        counts["contexts"] += 1
        result = await new_context(browser, **kwargs)

        async def local_only(route):
            url = urlsplit(route.request.url)
            if url.scheme in {"data", "about"} or url.hostname in {"127.0.0.1", "localhost"}:
                await route.continue_()
            else:
                counts["external_requests"] += 1
                await route.abort()

        await result.route("**/*", local_only)
        return result

    def after_commit(checkpoints, scene, row):
        commit(checkpoints, scene, row)
        if mode == "after-all-commits" and scene.id == "second":
            raise asyncio.CancelledError("Controlled interruption after last scene receipt")

    error = None
    with ExitStack() as patches:
        patches.enter_context(patch("urllib.request.urlopen", provider))
        patches.enter_context(patch.object(harness, "perform_action", perform))
        patches.enter_context(patch.object(Browser, "new_context", context))
        patches.enter_context(patch.object(SceneCheckpointStore, "commit", after_commit))
        try:
            await harness.execute_plan(work / "game", "index.html", plan, work,
                                       record_video=True, scene_checkpoints=store(work))
        except (Exception, asyncio.CancelledError) as exc:
            error = {"type": type(exc).__name__, "message": str(exc)}
    print(json.dumps({"pid": os.getpid(), "counts": dict(counts), "error": error}), flush=True)


def run_worker(work, mode):
    repo = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), str(work), mode],
        cwd=repo, capture_output=True, text=True, timeout=60,
        env={**os.environ, **ACTOR_ENV, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(repo)})
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert report["counts"].get("external_requests", 0) == 0
    return report


@pytest.fixture(scope="module")
def resumed(tmp_path_factory):
    work = tmp_path_factory.mktemp("adaptive-checkpoint") / "capture"
    plan = fixture(work)
    first = run_worker(work, "interrupt-fixed")
    initial, = (work / "capture-runs").iterdir()
    before = hashes(initial)
    second = run_worker(work, "resume")
    return work, plan, first, second, initial, before


def test_cross_process_reuse_preserves_native_request_and_all_actor_receipts(resumed):
    work, plan, first, second, initial, before = resumed
    assert first["error"]["type"] == "CancelledError"
    assert first["counts"]["actor_calls"] == 2
    assert second["error"] is None and second["counts"].get("actor_calls", 0) == 0
    assert second["counts"]["contexts"] == 1 and first["pid"] != second["pid"]
    assert hashes(initial) == before
    assert (initial / "request.json").read_bytes() == (work / "request.json").read_bytes()
    decision_request = read(initial / "acquisition/first/0001/request.json")
    assert decision_request["parent_request_sha256"] == file_sha256(work / "request.json")
    assert decision_request["criteria"] == read(work / "request.json")["criteria"]
    assert len(decision_request["atomic_contracts"]) == 1
    receipt = read(initial / "completed/first.json")
    actor_files = {path.relative_to(initial).as_posix()
                   for path in (initial / "acquisition/first").rglob("*") if path.is_file()}
    assert actor_files == {name for name in receipt["evidence"] if name.startswith("acquisition/")}
    assert "request.json" in receipt["evidence"]
    for name in actor_files:
        assert file_sha256(work / name) == receipt["evidence"][name]["sha256"]
    runtime = read(work / "runtime.json")
    assert runtime[0] == read(initial / "rows/first.json")
    assert runtime[1]["events"][-1]["state"]["keys"] == ["b"]
    assert len({s["run_id"] for s in read(work / "scene-assembly.json")["scenes"]}) == 2
    harness.validate_captured_runtime(plan, runtime, work, True)


def test_complete_receipts_assemble_in_new_process_without_browser_or_actor(tmp_path):
    work = tmp_path / "capture"
    fixture(work)
    first = run_worker(work, "after-all-commits")
    assert first["error"]["type"] == "CancelledError"
    assert first["counts"]["actor_calls"] == 2
    runs_before = hashes(work / "capture-runs")
    second = run_worker(work, "resume")
    assert second["error"] is None and second["counts"] == {}
    assert hashes(work / "capture-runs") == runs_before


def test_legacy_actor_files_without_completion_identity_are_not_imported(tmp_path):
    work = tmp_path / "capture"
    plan = fixture(work)
    (work / "acquisition").mkdir()
    (work / "acquisition/retained.json").write_text("{}")
    with pytest.raises(ContinuationRefused, match="no scene completion identity"):
        store(work).prepare(work / "game", "index.html", plan, True)
    assert not (work / "scene-capture-identity.json").exists()
    assert not (work / "capture-runs").exists()


@pytest.mark.parametrize("change", [
    "parent-request", "run-request", "policy", "decision", "actor-request", "response",
    "actor-image", "raw-response", "invocation-request", "invocation-process",
    "extra-file", "missing-file", "symlink", "endpoint", "parameters", "assembled-extra-file",
])
def test_adaptive_tampering_refuses_before_browser_or_actor(resumed, tmp_path, monkeypatch, change):
    original, plan, _, _, initial, _ = resumed
    work = tmp_path / "capture"
    for source in original.rglob("*"):
        if source.is_file():
            target = work / source.relative_to(original)
            target.parent.mkdir(parents=True, exist_ok=True)
            copy_evaluation_file(source, target)
    run = work / "capture-runs" / initial.name
    actor = run / "acquisition/first"
    invocation, = (actor / "0001/invocations").iterdir()
    targets = {
        "parent-request": work / "request.json", "run-request": run / "request.json",
        "policy": actor / "policy.json", "decision": actor / "0001/decision.json",
        "actor-request": actor / "0001/request.json", "response": actor / "0001/response.json",
        "actor-image": actor / "0001/observation.png", "raw-response": invocation / "raw-response.txt",
        "invocation-request": invocation / "request.json", "invocation-process": invocation / "process.json",
        "extra-file": actor / "unbound.txt", "missing-file": invocation / "prompt.txt",
        "symlink": actor / "linked.png", "assembled-extra-file": work / "acquisition/unbound.txt",
    }
    if change == "endpoint":
        monkeypatch.setenv("JUDGE_BASE_URL", "https://changed.invalid/v1")
    elif change == "parameters":
        monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "8192")
    elif change == "missing-file":
        targets[change].unlink()
    elif change == "symlink":
        targets[change].symlink_to(actor / "0001/observation.png")
    else:
        target = targets[change]
        target.write_bytes((target.read_bytes() if target.exists() else b"") + b"\nchanged")

    def forbidden():
        pytest.fail("Invalid retained actor evidence must fail before opening a browser")

    monkeypatch.setattr("playwright.async_api.async_playwright", forbidden)
    with pytest.raises((ContinuationRefused, harness.InvalidAttempt)):
        asyncio.run(harness.execute_plan(work / "game", "index.html", plan, work,
                                         record_video=True, scene_checkpoints=store(work)))


@pytest.mark.parametrize("remove_actor_tree", [False, True])
def test_interrupted_actor_scene_restarts_whole_and_retains_paid_decisions(tmp_path, remove_actor_tree):
    work = tmp_path / "capture"
    plan = fixture(work)
    first = run_worker(work, "interrupt-actor")
    assert first["error"]["type"] == "CancelledError"
    assert first["counts"]["actor_calls"] == 1
    initial, = (work / "capture-runs").iterdir()
    assert not (initial / "completed/first.json").exists()
    if remove_actor_tree:
        import shutil
        shutil.rmtree(initial / "acquisition")
    before = hashes(initial)
    second = run_worker(work, "resume")
    assert second["error"] is None
    # A new browser session and actor allowance; nothing interrupted is continued.
    assert second["counts"]["actor_calls"] == 2 and second["counts"]["contexts"] == 2
    assert hashes(initial) == before
    restarted, = (path for path in (work / "capture-runs").iterdir() if path != initial)
    label = read(restarted / "run.json")["restarted_adaptive_scenes"]
    actor_records = {} if remove_actor_tree else {
        path.relative_to(initial / "acquisition/first").as_posix():
            {"size": path.stat().st_size, "sha256": file_sha256(path)}
        for path in (initial / "acquisition/first").rglob("*") if path.is_file()}
    assert label == {"first": [{"run_id": initial.name, "run_sha256": file_sha256(initial / "run.json"),
                                "acquisition": actor_records}]}
    assert {s["run_id"] for s in read(work / "scene-assembly.json")["scenes"]} == {restarted.name}
    assert hashes(work / "acquisition") == hashes(restarted / "acquisition")
    harness.validate_captured_runtime(plan, read(work / "runtime.json"), work, True)


if __name__ == "__main__":
    asyncio.run(worker(Path(sys.argv[1]), sys.argv[2]))

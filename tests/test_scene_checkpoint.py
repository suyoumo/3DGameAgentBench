"""Whole-scene recovery with real local Chromium; no model calls or live artifacts."""
import asyncio
from collections import Counter
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest

from app.services import scene_harness as harness
from app.services.scene_checkpoint import (
    ContinuationRefused, SceneCheckpointStore, file_sha256,
)


def read(path):
    return json.loads(path.read_text())


def hashes(root):
    return {path.relative_to(root).as_posix(): file_sha256(path)
            for path in root.rglob("*") if path.is_file()}


def store(work):
    # Synthetic verified-stage fixture, deliberately not an independent review.
    return SceneCheckpointStore(work, identity=lambda: {
        "build_receipt": file_sha256(work / "build-provenance.json"),
        "review_receipt": file_sha256(work / "review-provenance.json"),
        "runner": {"fixture": "local fixed-scene capture", "model_calls": 0},
    })


def fixture(work):
    work.mkdir()
    html = """<!doctype html><link rel="icon" href="data:,"><pre id="state"></pre><script>
window.__arena_state={keys:[],count:0};
const paint=()=>document.querySelector("#state").textContent=JSON.stringify(window.__arena_state);
addEventListener("keydown",e=>{if(e.key==="a"||e.key==="b"){
window.__arena_state.keys.push(e.key);window.__arena_state.count++;paint();}});
paint();
</script>"""
    for name in ("source", "game"):
        (work / name).mkdir()
        (work / name / "index.html").write_text(html)
    common = {"criterion_id": "C1", "goal": "Observe native input on a fresh page",
              "tests": "Retain complete evidence", "forbidden": ["modify tested state"],
              "source_evidence": ["index.html native keydown listener"]}
    plan = harness.Plan.model_validate({"summary": "Two independent browser contexts", "scenarios": [
        {**common, "id": "first", "sample_interval_ms": 50,
         "actions": [{"kind": "press", "key": "a"}, {"kind": "wait", "ms": 200}]},
        {**common, "id": "second", "depends_on": ["first"], "frame_state_paths": ["count"],
         "actions": [{"kind": "press", "key": "b"}, {"kind": "wait", "ms": 100}]},
    ]})
    for name, data in {
        "plan": plan.model_dump(mode="json"), "request": {"fixture": "synthetic"},
        "review": {"fixture_only": True, "approved": True},
        "interventions": [], "adapter-syntax": {"fixture_only": True},
        "build-provenance": {"fixture_only": True, "stage": "build"},
        "review-provenance": {"fixture_only": True, "stage": "review"},
    }.items():
        harness.write_json(work / f"{name}.json", data)
    return plan


async def worker(work, mode):
    from playwright.async_api import Browser

    plan = harness.Plan.model_validate(read(work / "plan.json"))
    counts = Counter()
    perform, new_context, close = harness.perform_action, Browser.new_context, Browser.close
    commit = SceneCheckpointStore.commit

    async def no_model(*args, **kwargs):
        counts["model_calls"] += 1
        raise AssertionError("No model is permitted")

    async def action(page, value, **kwargs):
        if mode == "interrupt" and value.kind == "press" and value.key == "b":
            raise asyncio.CancelledError("controlled host interruption before second input")
        counts["native_actions"] += 1
        return await perform(page, value, **kwargs)

    async def context(browser, **kwargs):
        counts["contexts"] += 1
        result = await new_context(browser, **kwargs)

        async def local_only(route):
            url = urlsplit(route.request.url)
            if url.scheme in {"data", "about"} or url.hostname in {"127.0.0.1", "localhost"}:
                await route.continue_()
            else:
                counts["blocked_external_requests"] += 1
                await route.abort()

        await result.route("**/*", local_only)
        return result

    def commit_boundary(checkpoints, scene, row):
        if scene.id == "first" and mode == "before-commit":
            raise asyncio.CancelledError("controlled interruption before commit")
        commit(checkpoints, scene, row)
        if scene.id == "first" and mode == "after-commit":
            raise asyncio.CancelledError("controlled interruption after commit")

    async def cleanup_failure(browser):
        await close(browser)
        raise RuntimeError("controlled host browser-close failure")

    error = None
    with ExitStack() as patches:
        patches.enter_context(patch.object(harness, "invoke_json", no_model))
        patches.enter_context(patch.object(harness, "perform_action", action))
        patches.enter_context(patch.object(Browser, "new_context", context))
        patches.enter_context(patch.object(SceneCheckpointStore, "commit", commit_boundary))
        if mode == "cleanup-failure":
            patches.enter_context(patch.object(Browser, "close", cleanup_failure))
        try:
            await harness.execute_plan(work / "game", "index.html", plan, work,
                                       record_video=True, scene_checkpoints=store(work))
        except (Exception, asyncio.CancelledError) as exc:
            error = {"type": type(exc).__name__, "message": str(exc)}
    report = {"pid": os.getpid(), "mode": mode, "counts": dict(counts), "error": error}
    print(json.dumps(report), flush=True)


def run_worker(work, mode):
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), str(work), mode],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=60,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])})
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_legacy_named_keys_capture_without_rewriting_reviewed_plan(tmp_path):
    work = tmp_path / "capture"
    fixture(work)
    raw = read(work / "plan.json")
    raw["scenarios"][0]["actions"][0]["key"] = "shift"
    raw["scenarios"][1]["actions"][0]["key"] = "control"
    harness.write_json(work / "plan.json", raw)
    before = (work / "plan.json").read_bytes()

    result = run_worker(work, "resume")

    assert result["error"] is None
    assert result["counts"]["contexts"] == 2
    assert result["counts"].get("model_calls", 0) == 0
    assert (work / "plan.json").read_bytes() == before
    identity = read(work / "scene-capture-identity.json")
    assert identity["inputs"]["plan.json"]["sha256"] == file_sha256(work / "plan.json")
    assert identity["plan"]["scenarios"][0]["actions"][0]["key"] == "Shift"
    assert identity["plan"]["scenarios"][1]["actions"][0]["key"] == "Control"


@pytest.mark.parametrize("change", ["character_case", "duration", "goal"])
def test_legacy_key_compatibility_still_rejects_changed_execution(tmp_path, change):
    work = tmp_path / "capture"
    fixture(work)
    raw = read(work / "plan.json")
    raw["scenarios"][1]["actions"][0]["key"] = "shift"
    harness.write_json(work / "plan.json", raw)
    execution = json.loads(json.dumps(raw))
    if change == "character_case":
        execution["scenarios"][0]["actions"][0]["key"] = "A"
    elif change == "duration":
        execution["scenarios"][0]["actions"][1]["ms"] += 1
    else:
        execution["scenarios"][0]["goal"] = "Changed observation"
    with pytest.raises(ContinuationRefused, match="Full frozen plan differs"):
        store(work).prepare(work / "game", "index.html",
                            harness.Plan.model_validate(execution), True)


@pytest.fixture(scope="module")
def resumed(tmp_path_factory):
    work = tmp_path_factory.mktemp("scene-checkpoint") / "capture"
    plan = fixture(work)
    first = run_worker(work, "interrupt")
    initial_run, = (work / "capture-runs").iterdir()
    before = hashes(initial_run)
    second = run_worker(work, "resume")
    return work, plan, first, second, initial_run.name, before


def test_real_two_process_resume_preserves_first_and_executes_only_second(resumed):
    work, plan, first, second, initial_id, before = resumed
    assert first["error"]["type"] == "CancelledError"
    assert first["counts"]["contexts"] == 2
    assert second["error"] is None
    assert second["counts"]["contexts"] == 1
    assert first["counts"]["native_actions"] == second["counts"]["native_actions"] == 2
    assert first["pid"] != second["pid"]
    assert first["counts"].get("model_calls", 0) == second["counts"].get("model_calls", 0) == 0
    initial = work / "capture-runs" / initial_id
    assert hashes(initial) == before
    assert (initial / "completed/first.json").exists()
    assert not (initial / "completed/second.json").exists()
    partial = read(initial / "runtime.json")
    assert partial[1]["error_collection"]["completed"] is False
    with pytest.raises(harness.InvalidAttempt, match="capture did not complete"):
        harness.validate_captured_runtime(plan, partial, initial, True)
    harness.validate_captured_scene(plan.scenarios[0], partial[0], initial, True)
    with pytest.raises(harness.InvalidAttempt, match="screenshot files"):
        harness.validate_captured_runtime(plan.model_copy(update={"scenarios": plan.scenarios[:1]}),
                                         partial[:1], initial, True)
    runtime, assembly = read(work / "runtime.json"), read(work / "scene-assembly.json")
    harness.validate_captured_runtime(plan, runtime, work, True)
    assert runtime[0] == read(initial / "rows/first.json") == partial[0]
    assert runtime[1]["events"][0]["state"] == {"keys": [], "count": 0}
    assert runtime[1]["events"][-1]["state"]["keys"] == ["b"]
    assert runtime[1]["depends_on"] == ["first"]
    assert len({origin["run_id"] for origin in assembly["scenes"]}) == 2
    for row, origin in zip(runtime, assembly["scenes"], strict=True):
        run = work / "capture-runs" / origin["run_id"]
        assert row == read(run / f"rows/{row['id']}.json")  # All raw clocks unchanged.
        receipt = read(work / origin["receipt"])
        for name, record in receipt["evidence"].items():
            assert file_sha256(work / name) == record["sha256"] == file_sha256(run / name)
    assert read(work / "plan.json") == plan.model_dump(mode="json")


@pytest.mark.parametrize("change", [
    "screenshot", "missing-screenshot", "video", "row", "run", "receipt", "request",
    "plan", "review", "source", "game", "interventions", "adapter-syntax",
    "candidate-plan", "blocked-adapter", "build-provenance", "review-provenance",
])
def test_tampering_or_identity_change_refuses_before_browser(resumed, tmp_path, monkeypatch, change):
    original, plan, _, _, initial_id, _ = resumed
    work = tmp_path / "capture"
    shutil.copytree(original, work)
    run = work / "capture-runs" / initial_id
    receipt = read(run / "completed/first.json")
    image = next(name for name in receipt["evidence"] if name.startswith("screenshots/"))
    if change in {"screenshot", "missing-screenshot"}:
        path = run / image
    elif change == "video":
        path = run / next(name for name in receipt["evidence"] if name.startswith("videos/"))
    elif change in {"row", "run", "receipt"}:
        path = run / {"row": "rows/first.json", "run": "run.json",
                      "receipt": "completed/first.json"}[change]
    elif change in {"source", "game"}:
        path = work / change / "index.html"
    else:
        path = work / f"{change}.json"
    if change == "missing-screenshot":
        path.unlink()
    elif change in {"run", "receipt"}:
        data = read(path)
        data["run_id"] = "changed"
        harness.write_json(path, data)
    else:
        path.write_bytes((path.read_bytes() if path.exists() else b"{}") + b"\nchanged")

    def forbidden():
        pytest.fail("Invalid retained evidence must be rejected before opening a browser")

    monkeypatch.setattr("playwright.async_api.async_playwright", forbidden)
    with pytest.raises((ContinuationRefused, harness.InvalidAttempt)):
        asyncio.run(harness.execute_plan(work / "game", "index.html", plan, work,
                                         scene_checkpoints=store(work)))


@pytest.mark.parametrize("boundary,expected_contexts", [("before-commit", 2), ("after-commit", 1)])
def test_only_atomic_commit_controls_reuse(tmp_path, boundary, expected_contexts):
    work = tmp_path / "capture"
    fixture(work)
    interrupted = run_worker(work, boundary)
    assert interrupted["error"]["type"] == "CancelledError"
    initial, = (work / "capture-runs").iterdir()
    assert (initial / "completed/first.json").exists() is (boundary == "after-commit")
    before = hashes(initial)
    resumed = run_worker(work, "resume")
    assert resumed["error"] is None
    assert resumed["counts"]["contexts"] == expected_contexts
    assert hashes(initial) == before


def test_run_cleanup_does_not_mutate_committed_rows_and_needs_no_new_browser(tmp_path):
    work = tmp_path / "capture"
    fixture(work)
    first = run_worker(work, "cleanup-failure")
    assert "controlled host browser-close failure" in first["error"]["message"]
    run, = (work / "capture-runs").iterdir()
    assert read(run / "cleanup.json")["cleanup_errors"]
    assert all("cleanup_errors" not in row for row in read(run / "runtime.json"))
    before = hashes(run)
    second = run_worker(work, "resume")
    assert second["error"] is None and second["counts"].get("contexts", 0) == 0
    assert hashes(run) == before


def test_no_receipt_no_import_and_no_partial_assembly(resumed, tmp_path):
    original, plan, _, _, initial_id, _ = resumed
    work = tmp_path / "partial"
    fixture(work)
    (work / "runtime.json").write_text("[]")
    with pytest.raises(ContinuationRefused, match="no scene completion identity"):
        store(work).prepare(work / "game", "index.html", plan, True)
    work = tmp_path / "with-receipt"
    shutil.copytree(original, work)
    for run in (work / "capture-runs").iterdir():
        if run.name != initial_id:
            shutil.rmtree(run)
    checkpoints = store(work)
    pending = checkpoints.prepare(work / "game", "index.html", plan, True)
    assert [scene.id for scene in pending] == ["second"]
    with pytest.raises(ContinuationRefused, match="Full plan is not complete"):
        checkpoints.assemble()


def test_scene_checkpoint_rejects_case_only_ids_before_capture(tmp_path, monkeypatch):
    work = tmp_path / "capture"
    plan = fixture(work)
    plan.scenarios[1].id = "FIRST"
    checkpoints = store(work)
    monkeypatch.setattr(checkpoints, "_current_identity", lambda: pytest.fail("Identity must not be created"))
    before = hashes(work)
    with pytest.raises(ContinuationRefused, match="unique.*case"):
        checkpoints.prepare(work / "game", "index.html", plan, False)
    assert hashes(work) == before
    assert not (work / "capture-runs").exists()


def test_plugin_capture_rejects_without_creating_run(tmp_path):
    work = tmp_path / "capture"
    plan = fixture(work)
    with pytest.raises(harness.InvalidAttempt, match="plugin"):
        asyncio.run(harness.execute_plan(work / "game", "index.html", plan, work,
                                         scene_checkpoints=store(work), atomic_plugin_context=object()))
    assert not (work / "capture-runs").exists()


def test_final_global_screenshot_validation_is_not_relaxed(resumed, tmp_path):
    original, plan, *_ = resumed
    work = tmp_path / "capture"
    shutil.copytree(original, work)
    (work / "screenshots/unreferenced.png").write_bytes(b"unselected failed-attempt image")
    checkpoints = store(work)
    assert checkpoints.prepare(work / "game", "index.html", plan, True) == []
    with pytest.raises(harness.InvalidAttempt, match="screenshot files"):
        checkpoints.assemble()


if __name__ == "__main__":
    asyncio.run(worker(Path(sys.argv[1]), sys.argv[2]))

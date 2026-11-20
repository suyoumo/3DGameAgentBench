"""Real runner/process interruption with local Chromium and synthetic provider wire."""
import asyncio
from collections import Counter
from contextlib import ExitStack
from copy import deepcopy
from io import BytesIO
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
from scripts import run_artifact_validation as driver
from test_atomic_scene import candidate, specification


def fixture(root):
    source = root / "source"
    source.mkdir()
    (source / "index.html").write_text("""<!doctype html><link rel="icon" href="data:,">
<pre id="state"></pre><script>
window.__arena_state={keys:[],count:0};
const paint=()=>document.querySelector("#state").textContent=JSON.stringify(window.__arena_state);
addEventListener("keydown",e=>{if(e.key==="a"||e.key==="b"){
window.__arena_state.keys.push(e.key);window.__arena_state.count++;paint();}});
paint();
</script>""")
    spec = driver.project_parent(specification(cases=["first input", "second input"]), "C1", "a" * 64)
    plan = candidate(spec)
    first = plan["scenarios"][0]
    second = deepcopy(first)
    first.update(id="first", atomic_checks=first["atomic_checks"][:1],
                 actions=[{"kind": "press", "key": "a"}, {"kind": "wait", "ms": 100}])
    second.update(id="second", atomic_checks=second["atomic_checks"][1:], depends_on=["first"],
                  frame_state_paths=["count"],
                  actions=[{"kind": "press", "key": "b"}, {"kind": "wait", "ms": 100}])
    plan["scenarios"].append(second)
    policy = {"concurrency": 1, "harness": "deepseek-api+offline-test", "max_attempts": 1,
              "timeout_seconds": 1, "base_url": "https://offline.invalid/v1",
              "api_protocol": "openai", "transport": "offline", "reasoning_effort": "high",
              "max_output_tokens": 4096}
    driver.write(root / "fixture.json", {"spec": spec, "plan": plan, "policy": policy})


async def worker(root, mode):
    from playwright.async_api import Browser
    from app.services import deepseek_judge

    inputs = driver.read(root / "fixture.json")
    work = root / ("migrated" if mode == "reuse" else "run")
    counts = Counter()
    perform, context, snapshot = harness.perform_action, Browser.new_context, driver.snapshot
    capture_receipt = driver.capture_receipt

    def provider(request, **kwargs):
        counts["provider_calls"] += 1
        if mode not in {"interrupt", "complete", "receipt-interrupt"}:
            raise AssertionError("Continuation must not create another provider invocation")
        prompt = json.loads(request.data)["messages"][1]["content"][0]["text"]
        reply = inputs["plan"] if prompt.startswith(driver.BUILD_PROMPT) else {
            "approved": True, "issues": [], "reasoning": "Synthetic offline review"}
        return BytesIO(json.dumps({"model": "offline-test", "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(reply)}}]}).encode())

    async def action(page, value, **kwargs):
        if mode == "interrupt" and value.kind == "press" and value.key == "b":
            raise asyncio.CancelledError("Host interruption before second scene input")
        counts["native_actions"] += 1
        if value.kind == "press":
            counts["key_" + value.key] += 1
        return await perform(page, value, **kwargs)

    async def new_context(browser, **kwargs):
        counts["contexts"] += 1
        if mode in {"refuse", "reuse"}:
            raise AssertionError("No browser is authorized for invalid or complete evidence")
        result = await context(browser, **kwargs)

        async def local_only(route):
            url = urlsplit(route.request.url)
            if url.scheme in {"data", "about"} or url.hostname in {"127.0.0.1", "localhost"}:
                await route.continue_()
            else:
                counts["external_requests_blocked"] += 1
                await route.abort()
        await result.route("**/*", local_only)
        return result

    def guarded_snapshot(source, paths, target):
        counts["snapshots"] += 1
        if mode in {"resume", "resume-budget", "refuse"}:
            raise AssertionError("Do not overwrite a retained candidate game")
        return snapshot(source, paths, target)

    def forbidden(*args, **kwargs):
        raise AssertionError("No live provider transport")

    def finish_capture(work, game_hashes):
        if mode == "receipt-interrupt":
            raise asyncio.CancelledError("Host interruption after assembly, before capture receipt")
        return capture_receipt(work, game_hashes)

    error = None
    environment = {
        "JUDGE_API_KEY": "synthetic-fixture-not-a-credential", "JUDGE_USE_CURL": "0",
        "JUDGE_BASE_URL": inputs["policy"]["base_url"], "JUDGE_API_PROTOCOL": "openai",
        "JUDGE_TRANSPORT": "offline", "JUDGE_REASONING_EFFORT": "high",
        "JUDGE_MAX_OUTPUT_TOKENS": "4096", "JUDGE_DISABLE_THINKING": "0",
    }
    with ExitStack() as patches:
        patches.enter_context(patch.dict(os.environ, environment))
        patches.enter_context(patch.object(deepseek_judge.urllib.request, "urlopen", provider))
        patches.enter_context(patch.object(deepseek_judge, "_curl_response", forbidden))
        patches.enter_context(patch.object(harness, "perform_action", action))
        patches.enter_context(patch.object(Browser, "new_context", new_context))
        patches.enter_context(patch.object(driver, "snapshot", guarded_snapshot))
        patches.enter_context(patch.object(driver, "capture_receipt", finish_capture))
        pool = driver.Pool(1, retry_infrastructure="unused-resume-budget" if mode == "resume-budget" else None)
        try:
            await driver.acquire(work, inputs["spec"], root / "source", "index.html", inputs["policy"],
                                 pool, reuse_from=root / "run" if mode == "reuse" else None)
        except (Exception, asyncio.CancelledError) as exc:
            error = {"type": type(exc).__name__, "message": str(exc)}
    print(json.dumps({"pid": os.getpid(), "mode": mode, "counts": dict(counts), "error": error}), flush=True)


def run_worker(root, mode):
    repo = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), str(root), mode],
        cwd=repo, capture_output=True, text=True, timeout=60,
        env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin", "PYTHONDONTWRITEBYTECODE": "1",
             "PYTHONPATH": os.pathsep.join(map(str, (repo, repo / "runtime_module", repo / "tests")))})
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def captures(tmp_path_factory):
    root = tmp_path_factory.mktemp("artifact-scene-resume")
    fixture(root)
    first = run_worker(root, "interrupt")
    assert first["error"]["type"] == "CancelledError", first
    assert first["counts"]["provider_calls"] == 2
    work = root / "run"
    partial = root / "saved-partial"
    shutil.copytree(work, partial)
    initial, = (work / "capture-runs").iterdir()
    before = driver.files(initial)
    second = run_worker(root, "resume-budget")
    assert second["error"] is None, second
    complete = root / "saved-complete"
    shutil.copytree(work, complete)
    return root, first, second, initial.name, before


def restore(captures, complete=False):
    root = captures[0]
    work = root / "run"
    shutil.rmtree(work)
    shutil.copytree(root / ("saved-complete" if complete else "saved-partial"), work)
    return root, work


def test_real_runner_two_process_resume_keeps_candidate_and_consumed_calls(captures):
    root, first, second, initial_id, before = captures
    _, work = restore(captures, complete=True)
    assert first["pid"] != second["pid"]
    assert first["counts"]["key_a"] == 1 and not first["counts"].get("key_b")
    assert second["counts"]["key_b"] == 1 and not second["counts"].get("key_a")
    assert second["counts"]["contexts"] == 1
    assert second["counts"].get("provider_calls", 0) == second["counts"].get("snapshots", 0) == 0
    assert driver.files(work / "capture-runs" / initial_id) == before
    assert len(list((work / "invocations").iterdir())) == 2
    assert not (work / "stage-retry-budgets").exists()
    ledger = driver.read(work / "acquisition-attempts.json")
    assert len(ledger["attempts"]) == 1 and ledger["selected_attempt"] == "."
    assert ledger["attempts"][0]["status"] == "completed"
    runtime = driver.read(work / "runtime.json")
    assert driver.read(work / "scene-assembly.json")["runtime"]["sha256"] == driver.file_sha256(
        work / "runtime.json")
    plan = harness.Plan.model_validate(driver.read(work / "plan.json"))
    harness.validate_captured_runtime(plan, runtime, work, True)
    assert runtime[0] == driver.read(work / "capture-runs" / initial_id / "rows/first.json")
    assert runtime[1]["events"][-1]["state"]["keys"] == ["b"]
    assert len({s["run_id"] for s in driver.read(work / "scene-assembly.json")["scenes"]}) == 2


@pytest.mark.parametrize("mode", ["complete", "receipt-interrupt"])
def test_assembled_runtime_bytes_survive_completion_and_receipt_gap(tmp_path, mode):
    fixture(tmp_path)
    report = run_worker(tmp_path, mode)
    work = tmp_path / "run"
    assert report["counts"]["provider_calls"] == 2
    assert report["counts"]["key_a"] == report["counts"]["key_b"] == 1
    runtime_hash = driver.file_sha256(work / "runtime.json")
    assert driver.read(work / "scene-assembly.json")["runtime"]["sha256"] == runtime_hash
    runs = driver.files(work / "capture-runs")
    if mode == "receipt-interrupt":
        assert report["error"]["type"] == "CancelledError", report
        assert not (work / "capture-completed.json").exists()
        ledger = driver.read(work / "acquisition-attempts.json")
        assert len(ledger["attempts"]) == 1 and ledger["attempts"][0]["status"] == "pending"
        report = run_worker(tmp_path, "resume-budget")
        assert not report["counts"], report
        assert driver.files(work / "capture-runs") == runs
        assert driver.file_sha256(work / "runtime.json") == runtime_hash
    assert report["error"] is None, report
    assert len(list((work / "invocations").iterdir())) == 2
    assert not (work / "stage-retry-budgets").exists()
    assert driver.read(work / "acquisition-attempts.json")["attempts"][0]["status"] == "completed"
    driver.verify_capture_receipt(work, driver.read(work / "capture-completed.json"))


@pytest.mark.parametrize("change", [
    "manifest", "missing-manifest", "game", "source", "interventions", "adapter-syntax",
    "build-wire", "review-wire", "plan", "candidate", "review", "policy", "screenshot",
    "receipt", "run", "receipt-shape", "run-shape", "runner-identity", "new-budget",
])
def test_partial_tamper_is_integrity_error_before_calls_browser_or_new_candidate(captures, change):
    root, work = restore(captures)
    initial, = (work / "capture-runs").iterdir()
    inputs = driver.read(root / "fixture.json")
    original_inputs = deepcopy(inputs)
    if change == "policy":
        inputs["policy"]["timeout_seconds"] += 1
        driver.write(root / "fixture.json", inputs)
    elif change == "missing-manifest":
        (work / "scene-capture-identity.json").unlink()
    else:
        if change in {"build-wire", "review-wire"}:
            stage = change.split("-")[0]
            process = driver.read(work / f"{stage}-1-process.json")
            path = work / process["invocation"] / "response-wire.bin"
        elif change in {"game", "source"}:
            path = work / change / "index.html"
        elif change == "screenshot":
            path = initial / driver.read(initial / "rows/first.json")["events"][0]["screenshot"]
        elif change in {"receipt", "receipt-shape"}:
            path = initial / "completed/first.json"
        elif change in {"run", "run-shape"}:
            path = initial / "run.json"
        elif change == "runner-identity":
            path = work / "build-identity.json"
        elif change == "new-budget":
            path = work / "stage-retry-budgets/build-unapproved.json"
            path.parent.mkdir(exist_ok=True)
        else:
            path = work / ("scene-capture-identity.json" if change == "manifest" else f"{change}.json")
        path.write_bytes(b"[]" if change.endswith("-shape") else
                         (path.read_bytes() if path.exists() else b"{}") + b"\nchanged")
    ledger_before = (work / "acquisition-attempts.json").read_bytes()
    invocation_before = driver.files(work / "invocations")
    try:
        report = run_worker(root, "refuse")
        assert report["error"]["type"] == "IntegrityError", report
        assert not report["counts"]
        assert (work / "acquisition-attempts.json").read_bytes() == ledger_before
        assert driver.files(work / "invocations") == invocation_before
        assert not (work / "acquisition-attempts").exists()
    finally:
        driver.write(root / "fixture.json", original_inputs)


def test_completed_capture_migration_copies_scene_receipts_and_observer(captures):
    root, work = restore(captures, complete=True)
    migrated = root / "migrated"
    if migrated.exists():
        shutil.rmtree(migrated)
    before = driver.files(work)
    report = run_worker(root, "reuse")
    assert report["error"] is None, report
    assert report["counts"].get("provider_calls", 0) == report["counts"].get("contexts", 0) == 0
    assert driver.files(work) == before
    copied = driver.read(migrated / "capture-reuse.json")["copied_files"]
    for name in ("scene-capture-identity.json", "scene-assembly.json", "frame-state-observer.js"):
        assert name in copied and (migrated / name).read_bytes() == (work / name).read_bytes()
    assert driver.files(migrated / "capture-runs") == driver.files(work / "capture-runs")
    assert any(name.endswith("/frame-state-observer.js") for name in copied)
    driver.verify_capture_receipt(migrated, driver.read(migrated / "capture-completed.json"))


@pytest.mark.parametrize("change", ["capture-run", "observer", "assembly", "extra-checkpoint-file"])
def test_completed_capture_protects_all_checkpoint_files(captures, change):
    root, work = restore(captures, complete=True)
    if change == "capture-run":
        path = next((work / "capture-runs").glob("*/run.json"))
    else:
        path = work / {"observer": "frame-state-observer.js", "assembly": "scene-assembly.json",
                       "extra-checkpoint-file": "capture-runs/untracked.json"}[change]
    path.write_bytes((path.read_bytes() if path.exists() else b"") + b"\nchanged")
    report = run_worker(root, "refuse")
    assert report["error"]["type"] == "IntegrityError", report
    assert not report["counts"]


def test_completed_receipt_hashes_only_referenced_files_once(tmp_path, monkeypatch):
    protected = [
        "capture-runs/run/completed/first.json", "scene-capture-identity.json",
        "scene-assembly.json", "frame-state-observer.js",
    ]
    for name in protected:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"evidence")
    unrelated = tmp_path / "judgment-invocations/later/response-wire.bin"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_bytes(b"later judgment is outside the completed capture")
    receipt = {"files": {name: driver.file_sha256(tmp_path / name) for name in protected}}
    original_read, reads = Path.read_bytes, Counter()

    def retained_bytes(path):
        assert path != unrelated, "Capture verification must not read later judgment archives"
        reads[path.relative_to(tmp_path).as_posix()] += 1
        return original_read(path)

    monkeypatch.setattr(Path, "read_bytes", retained_bytes)
    driver.verify_capture_receipt(tmp_path, receipt)
    assert reads == Counter({name: 1 for name in protected})


def test_legacy_partial_is_not_imported_and_failed_candidate_is_not_reopened(captures, monkeypatch):
    root, work = restore(captures)
    # Legacy captures kept partial evidence at the candidate root, not in capture-runs/.
    initial, = (work / "capture-runs").iterdir()
    shutil.copyfile(initial / "runtime.json", work / "runtime.json")
    shutil.rmtree(work / "capture-runs")
    (work / "scene-capture-identity.json").unlink()
    before = driver.files(work / "game")
    inputs = driver.read(root / "fixture.json")
    for key, value in {
        "JUDGE_BASE_URL": inputs["policy"]["base_url"], "JUDGE_API_PROTOCOL": "openai",
        "JUDGE_TRANSPORT": "offline", "JUDGE_REASONING_EFFORT": "high",
        "JUDGE_MAX_OUTPUT_TOKENS": "4096", "JUDGE_DISABLE_THINKING": "0",
    }.items():
        monkeypatch.setenv(key, value)
    # Exercise this original candidate directly: legacy evidence is not promoted.
    with pytest.raises(driver.CandidateFailure, match="Interrupted acquisition"):
        asyncio.run(driver._acquire_candidate(
            work, inputs["spec"], root / "source", "index.html", inputs["policy"], driver.Pool(1)))
    assert driver.files(work / "game") == before
    assert not (work / "scene-capture-identity.json").exists()
    ledger = driver.read(work / "acquisition-attempts.json")
    driver.write(work / "candidate-failure.json", {"error": "frozen prior failure"})
    ledger["attempts"][0].update(status="failed", terminal=True,
                                failure_sha256=driver.file_sha256(work / "candidate-failure.json"))
    driver.write(work / "acquisition-attempts.json", ledger)
    report = run_worker(root, "refuse")
    assert report["error"]["type"] == "LocalPreflightError"
    assert not report["counts"]
    assert driver.read(work / "acquisition-attempts.json") == ledger


if __name__ == "__main__":
    asyncio.run(worker(Path(sys.argv[1]), sys.argv[2]))

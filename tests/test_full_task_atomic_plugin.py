"""Optional host-bound starts through the real whole-task capture and resume path."""
import asyncio
from copy import deepcopy
from io import BytesIO
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services.progress_plugin import fingerprint
from scripts import run_full_task_evaluation as driver
from test_atomic_plugin_runtime import fixture as plugin_fixture
from test_atomic_scene import verdict
from test_full_task_resume import audited_empty_hidden


def inputs(tmp_path, plugin_fixture):
    source, spec, start, policies = plugin_fixture
    plan = {"summary": "native click after host preparation", "scenarios": [{
        "id": "shot", "criterion_id": "C1", "goal": "phase2 weapon ready", "tests": "projectile count",
        "forbidden": ["write count"], "source_evidence": ["index.html original click"],
        "boot_js": "!!window.game", "ready_js": "game.phase===2 && game.running",
        "observe_js": "({...game})", "actions": [{"kind": "click", "x": 400, "y": 300}],
        "atomic_checks": [{"atom_id": "C1.a1", "case_id": "default"}]}]}
    policies = deepcopy(policies)
    policies[0]["history_refs"][0]["path"] = "history.json"
    for name, value in {
        "spec.json": spec, "plan.json": plan, "review.json": {"approved": True, "issues": []},
        "atomic-start-input.json": {"atomic_start_binding": start, "atomic_start_policies": policies},
    }.items():
        driver.write(tmp_path / name, value)
    manifest = {
        "task": "plugin-fixture", "model": "synthetic", "final_checkpoint": 1,
        "policy": {"harness": "deepseek-api+gpt-test", "base_url": "https://offline.invalid/v1",
                   "api_protocol": "openai", "transport": "offline-fixture", "max_output_tokens": 4096,
                   "max_attempts": 1, "timeout_seconds": 10, "concurrency": 1, "record_video": False},
        "checkpoints": [{"checkpoint": 1, "source": str(source), "entry": "index.html",
                         **{key: str(tmp_path / f"{key if key != 'specification' else 'spec'}.json")
                            for key in ("specification", "plan", "review")},
                         "atomic_start": "atomic-start-input.json",
                         "hidden_empty_authoring": audited_empty_hidden(tmp_path, "plugin-fixture", spec)}],
    }
    path = tmp_path / "manifest.json"
    driver.write(path, manifest)
    return path, tmp_path / "output", spec


def offline_judge(monkeypatch, spec, *, invalid_first=False):
    calls = []
    monkeypatch.setenv("JUDGE_API_KEY", "offline-fixture")

    def reply(request, **kwargs):
        payload = json.loads(request.data)
        prompt = payload["messages"][-1]["content"]
        assert "preparation only, never evidence" in str(prompt)
        calls.append(payload)
        raw = verdict(spec)
        raw["scenarios"][0]["checks"][0]["evidence_refs"][0]["event_index"] = 2
        if invalid_first and len(calls) == 1:
            raw["scenarios"] = [None]
        document = {"id": "chatcmpl-" + uuid4().hex, "model": "gpt-test",
                    "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(raw)}}]}
        return BytesIO(json.dumps(document).encode())

    monkeypatch.setattr("urllib.request.urlopen", reply)
    monkeypatch.setattr("app.services.deepseek_judge._curl_response",
                        lambda url, body, key, timeout: reply(SimpleNamespace(data=body)).read())
    return calls


async def forbidden(*args, **kwargs):
    raise AssertionError("retained plugin captures must not execute or prepare again")


@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("no_node", [False, True])
def test_reviewed_until_js_requires_a_working_parser_before_freeze(tmp_path, plugin_fixture, monkeypatch,
                                                                  bound, no_node):
    manifest, output, _ = inputs(tmp_path, plugin_fixture)
    if not bound:
        document = driver.read(manifest)
        del document["checkpoints"][0]["atomic_start"]
        driver.write(manifest, document)
    path = tmp_path / "plan.json"
    plan = driver.read(path)
    plan["scenarios"][0]["actions"] = [{"kind": "wait", "ms": 100, "until_js": "return window.native.ready"}]
    driver.write(path, plan)
    if no_node:
        monkeypatch.setenv("PATH", str(tmp_path / "no-node"))
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    with pytest.raises(ValueError, match="Node.*required" if no_node else r"actions\[0\]\.until_js"):
        asyncio.run(driver.run(manifest, output, capture_only=True))
    assert not (output / "frozen-run.json").exists()


@pytest.mark.parametrize("origin", ["plugin", "plan"])
def test_bound_capture_rejects_malformed_insertions_before_browser(tmp_path, plugin_fixture, monkeypatch, origin):
    manifest, output, _ = inputs(tmp_path, plugin_fixture)
    bad = {"path": "index.html", "before": "/*plugin*/", "code": "const broken = ;",
           "rationale": "syntactically invalid probe"}
    if origin == "plugin":
        path = tmp_path / "atomic-start-input.json"
        saved = driver.read(path)
        package, binding = (saved["atomic_start_binding"][key] for key in ("package", "binding"))
        package["plan"]["insertions"].append(bad)
        package["plugin_id"] = fingerprint({k: v for k, v in package.items() if k != "plugin_id"})
        binding["plugin_id"] = package["plugin_id"]
        binding["binding_id"] = fingerprint({k: v for k, v in binding.items() if k != "binding_id"})
        driver.write(path, saved)
    else:
        path = tmp_path / "plan.json"
        driver.write(path, {**driver.read(path), "insertions": [bad]})
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    with pytest.raises(ValueError, match="adapter JavaScript syntax error in index.html"):
        asyncio.run(driver.run(manifest, output, capture_only=True))
    assert not (output / "cp1/capture-completed.json").exists()


def test_bound_insertions_require_parser_even_on_completed_capture(tmp_path, plugin_fixture, monkeypatch):
    manifest, output, _ = inputs(tmp_path, plugin_fixture)
    asyncio.run(driver.run(manifest, output, capture_only=True))
    work = output / "cp1"
    receipt = (work / "capture-completed.json").read_bytes()
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    monkeypatch.setattr(driver, "check_inserted_javascript",
                        lambda *args: {"status": "not_checked", "reason": "node unavailable", "files": []})
    with pytest.raises(ValueError, match="require a JavaScript syntax check"):
        asyncio.run(driver.run(manifest, output, capture_only=True))
    assert (work / "capture-completed.json").read_bytes() == receipt


def test_real_plugin_capture_then_judge_and_resume_without_browser_or_paid_calls(
        tmp_path, plugin_fixture, monkeypatch):
    manifest, output, spec = inputs(tmp_path, plugin_fixture)
    source_before = driver.files(plugin_fixture[0])
    result = asyncio.run(driver.run(manifest, output, capture_only=True))
    assert result["status"] == "CAPTURED"
    work = output / "cp1"
    assert driver.read(work / "adapter-syntax.json")["files"] == [
        {"path": "index.html", "status": "parsed", "script_count": 1}]
    runtime = driver.read(work / "runtime.json")[0]
    assert [event["state"]["count"] for event in runtime["events"]] == [0, 0, 1]
    assert runtime["plugin_preparation"]["status"] == "prepared"
    assert runtime["plugin_preparation"]["preparation_is_scoring_evidence"] is False
    assert driver.files(plugin_fixture[0]) == driver.files(work / "source") == source_before
    assert driver.files(work / "game") != source_before
    frozen = driver.read(output / "frozen-run.json")
    assert frozen["games"]["1"] == driver.files(work / "game")
    assert frozen["inputs"][str(tmp_path / "atomic-start-input.json")] == driver.file_sha256(
        tmp_path / "atomic-start-input.json")
    assert frozen["inputs"][str(tmp_path / "history.json")] == driver.file_sha256(tmp_path / "history.json")
    assert frozen["atomic_plugin_code"] == driver.atomic_plugin_code_hashes()
    receipt = (work / "capture-completed.json").read_bytes()
    ledger = (work / "atomic-plugin-epoch-ledger.json").read_bytes()
    assert len(json.loads(ledger)["allocations"]) == 1
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    monkeypatch.setattr("app.services.atomic_plugin_runtime.prepare_atomic_start", forbidden)
    asyncio.run(driver.run(manifest, output, capture_only=True))
    calls = offline_judge(monkeypatch, spec)
    original_invoke = driver.invoke_json
    scopes = []

    async def invoke(work, prompt, name, *args, **kwargs):
        scopes.append((kwargs["scenario_ids"], kwargs["atomic_scope"]))
        return await original_invoke(work, prompt, name, *args, **kwargs)

    monkeypatch.setattr(driver, "invoke_json", invoke)
    assert asyncio.run(driver.run(manifest, output))["status"] == "COMPLETED"
    assert scopes == [(["shot"], ("C1.a1", "default"))] * 2
    assert len(calls) == 2
    assert driver.read(work / "result.json")["results"][0]["passed"]
    original = {name: driver.files(work / name) for name in ("invocations", "slots")}
    assert asyncio.run(driver.run(manifest, output))["status"] == "COMPLETED"
    assert len(calls) == 2 and len(scopes) == 2
    assert original == {name: driver.files(work / name) for name in ("invocations", "slots")}
    assert (work / "capture-completed.json").read_bytes() == receipt
    assert (work / "atomic-plugin-epoch-ledger.json").read_bytes() == ledger


@pytest.mark.parametrize("defect,match", [
    ("scope", "different item list"), ("policies", "exactly the frozen cases"),
    ("native_transition", "native transition"), ("prepare", "prepare_js=null"),
    ("protected", "protected state"), ("source", "differs from the bound plugin"),
])
def test_bad_binding_or_permissions_fail_before_browser(tmp_path, plugin_fixture, monkeypatch, defect, match):
    manifest, output, _ = inputs(tmp_path, plugin_fixture)
    path = tmp_path / "atomic-start-input.json"
    saved = driver.read(path)
    if defect == "scope":
        binding = saved["atomic_start_binding"]["binding"]
        binding["items"][0]["case_id"] = "another-case"
        binding["binding_id"] = fingerprint({k: v for k, v in binding.items() if k != "binding_id"})
    elif defect == "policies":
        saved["atomic_start_policies"] = []
    elif defect == "native_transition":
        saved["atomic_start_policies"][0]["requires_native_transition"] = True
    elif defect == "protected":
        saved["atomic_start_policies"][0]["protected_changes"].append("game.phase")
    elif defect == "source":
        (plugin_fixture[0] / "index.html").write_text("<html>different source</html>")
    else:
        plan = driver.read(tmp_path / "plan.json")
        plan["scenarios"][0]["prepare_js"] = "game.count=1"
        driver.write(tmp_path / "plan.json", plan)
    driver.write(path, saved)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    with pytest.raises((ValueError, driver.InvalidAttempt), match=match):
        asyncio.run(driver.run(manifest, output, capture_only=True))
    assert not (output / "frozen-run.json").exists()


@pytest.mark.parametrize("defect", ["policy", "history", "binding", "capture", "ledger", "overlay", "game", "code"])
def test_changed_plugin_inputs_or_receipts_cannot_resume(
        tmp_path, plugin_fixture, monkeypatch, defect):
    manifest, output, spec = inputs(tmp_path, plugin_fixture)
    asyncio.run(driver.run(manifest, output, capture_only=True))
    work = output / "cp1"
    if defect == "history":
        (tmp_path / "history.json").write_text('{"previous_captures":1}')
    elif defect == "game":
        (work / "game/index.html").write_text("<html>changed overlay</html>")
    elif defect == "code":
        original = driver.atomic_plugin_code_hashes()
        monkeypatch.setattr(driver, "atomic_plugin_code_hashes", lambda: {**original, "changed": "code"})
    else:
        name = {"policy": str(tmp_path / "atomic-start-input.json"), "binding": str(work / "atomic-start.json"),
                "capture": str(work / "atomic-plugin-capture.json"),
                "ledger": str(work / "atomic-plugin-epoch-ledger.json"),
                "overlay": str(work / "atomic-plugin-overlay.json")}[defect]
        value = driver.read(name)
        if defect in {"policy", "binding"}:
            value["atomic_start_policies"][0]["native_epoch_upper"] = 2
        elif defect in {"capture", "ledger"}:
            value["allocations"] = []
        else:
            value["binding"]["plugin_id"] = "changed"
        driver.write(name, value)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    calls = offline_judge(monkeypatch, spec)
    with pytest.raises(ValueError):
        asyncio.run(driver.run(manifest, output))
    assert calls == [] and not list(work.glob("judgment-*-request.json"))


def test_plugin_rules_survive_judge_retry_and_preparation_is_not_pass_evidence(
        tmp_path, plugin_fixture, monkeypatch):
    manifest, output, spec = inputs(tmp_path, plugin_fixture)
    document = driver.read(manifest)
    document["policy"]["max_attempts"] = 2
    driver.write(manifest, document)
    calls = offline_judge(monkeypatch, spec, invalid_first=True)
    assert asyncio.run(driver.run(manifest, output))["status"] == "COMPLETED"
    assert len(calls) == 3
    work = output / "cp1"
    plan = driver.Plan.model_validate(driver.read(work / "plan.json"))
    raw = verdict(spec)  # Its event index 1 refers to the host-prepared state.
    with pytest.raises(driver.InvalidAttempt, match="No evidence from the original game"):
        driver.validate_single(raw, plan.scenarios[0], plan.scenarios[0].atomic_checks[0],
                               spec["detailed_rubrics"]["rubrics"][0]["atoms"][0],
                               driver.read(work / "runtime.json")[0], work)


@pytest.mark.parametrize("defect", ["request", "preparation", "ledger", "overlay"])
def test_direct_judge_verifies_plugin_receipts_before_dispatch(
        tmp_path, plugin_fixture, monkeypatch, defect):
    manifest, output, spec = inputs(tmp_path, plugin_fixture)
    asyncio.run(driver.run(manifest, output, capture_only=True))
    work = output / "cp1"
    name = {"request": "request.json", "preparation": "runtime.json",
            "ledger": "atomic-plugin-epoch-ledger.json", "overlay": "atomic-plugin-overlay.json"}[defect]
    value = driver.read(work / name)
    if defect == "request":
        value["atomic_plugin"]["case_starts"][0]["start"] = None
    elif defect == "preparation":
        value[0]["plugin_preparation"]["resume_settled"] = False
    elif defect == "ledger":
        value["allocations"] = []
    else:
        value["binding"]["plugin_id"] = "changed"
    driver.write(work / name, value)
    calls = offline_judge(monkeypatch, spec)
    with pytest.raises((ValueError, driver.InvalidAttempt)):
        asyncio.run(driver.judge_checkpoint(work, driver.read(output / "frozen-run.json"), asyncio.Semaphore(1)))
    assert calls == [] and not (work / "resume-identity.json").exists()


def test_plugin_preparation_failure_keeps_budget_and_never_produces_game_fail(
        tmp_path, plugin_fixture, monkeypatch):
    manifest, output, spec = inputs(tmp_path, plugin_fixture)
    path = tmp_path / "atomic-start-input.json"
    saved = driver.read(path)
    start = saved["atomic_start_binding"]
    start["package"]["plan"]["controls"][0]["ready_js"] = "false"
    start["package"]["plugin_id"] = fingerprint({k: v for k, v in start["package"].items() if k != "plugin_id"})
    start["binding"]["plugin_id"] = start["package"]["plugin_id"]
    start["binding"]["binding_id"] = fingerprint({k: v for k, v in start["binding"].items() if k != "binding_id"})
    driver.write(path, saved)
    calls = offline_judge(monkeypatch, spec)
    with pytest.raises(ValueError, match="did not reach"):
        asyncio.run(driver.run(manifest, output))
    work = output / "cp1"
    preparation = driver.read(work / "runtime.json")[0]["plugin_preparation"]
    assert preparation["failure_origin"] == "plugin_preparation" and preparation["game_verdict"] is None
    ledger = (work / "atomic-plugin-epoch-ledger.json").read_bytes()
    assert len(json.loads(ledger)["allocations"]) == 1
    assert calls == [] and not (work / "result.json").exists()
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    with pytest.raises(ValueError, match="Incomplete capture retained"):
        asyncio.run(driver.run(manifest, output))
    assert (work / "atomic-plugin-epoch-ledger.json").read_bytes() == ledger


def test_unbound_capture_keeps_original_identity_and_has_no_plugin_files(tmp_path, plugin_fixture):
    manifest, output, _ = inputs(tmp_path, plugin_fixture)
    document = driver.read(manifest)
    document["checkpoints"][0].pop("atomic_start")
    document["checkpoints"][0].pop("hidden_empty_authoring")  # Original manifest shape.
    driver.write(manifest, document)
    plan = driver.read(tmp_path / "plan.json")
    plan["scenarios"][0]["ready_js"] = "true"
    driver.write(tmp_path / "plan.json", plan)
    asyncio.run(driver.run(manifest, output, capture_only=True))
    work = output / "cp1"
    frozen = driver.read(output / "frozen-run.json")
    assert "games" not in frozen and "atomic_plugin_code" not in frozen
    assert len(frozen["inputs"]) == 3
    assert "atomic_plugin" not in driver.read(work / "request.json")
    assert not list(work.glob("atomic-*"))
    assert driver.files(work / "source") == driver.files(work / "game")

"""Optional atomic starts in artifact acquisition; only one test opens a browser."""
import asyncio
from copy import deepcopy
from io import BytesIO
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services import atomic_plugin_runtime
from app.services.atomic_plugin import project_atomic_start, validate_atomic_binding
from app.services.atomic_plugin_runtime import PluginEpochLedger
from app.services.scene_harness import Plan
from app.services.start_mapping import case_items, make_binding
from scripts import run_artifact_validation as driver
from scripts import run_full_task_evaluation as full
from test_atomic_plugin_runtime import fixture as plugin_fixture
from test_atomic_scene import candidate, specification, verdict


@pytest.fixture
def inputs(tmp_path, plugin_fixture, monkeypatch):
    source, spec, start, policies = plugin_fixture
    policy = {
        "concurrency": 1, "browser_concurrency": 1, "parent_concurrency": 1,
        "harness": "deepseek-api+gpt-test", "max_attempts": 1, "timeout_seconds": 10,
        "base_url": "https://offline.invalid/v1", "api_protocol": "openai",
        "transport": "offline", "reasoning_effort": "high", "max_output_tokens": 4096,
    }
    for key, value in {
        "JUDGE_API_KEY": "offline-fixture", "JUDGE_USE_CURL": "0",
        "JUDGE_BASE_URL": policy["base_url"], "JUDGE_API_PROTOCOL": "openai",
        "JUDGE_TRANSPORT": "offline", "JUDGE_REASONING_EFFORT": "high",
        "JUDGE_MAX_OUTPUT_TOKENS": "4096", "JUDGE_DISABLE_THINKING": "0",
    }.items():
        monkeypatch.setenv(key, value)
    plan = candidate(spec)
    plan["scenarios"][0].update(
        boot_js="!!window.game", ready_js="game.phase===2 && game.running",
        observe_js="({...game})", actions=[{"kind": "click", "x": 400, "y": 300}])
    saved = {"atomic_start_binding": start, "atomic_start_policies": policies}
    task = {"id": "T1", "source": str(source), "entry": "index.html", "parent_ids": ["C1"],
            "specification": str(tmp_path / "spec.json"),
            "atomic_start": str(tmp_path / "atomic-start-input.json")}
    manifest = tmp_path / "manifest.json"
    driver.write(tmp_path / "spec.json", spec)
    driver.write(tmp_path / "atomic-start-input.json", saved)
    driver.write(manifest, {"scope": "offline atomic plugin fixture", "policy": policy, "tasks": [task]})
    calls = []

    def provider(request, **kwargs):
        body = json.loads(request.data)
        prompt = body["messages"][1]["content"][0]["text"]
        judging = prompt.startswith(full.JUDGE_PROMPT)
        assert (full.ATOMIC_PLUGIN_JUDGE_RULES if judging else driver.ATOMIC_PLUGIN_PLAN_RULES) in prompt
        stage = "judgment" if judging else "build" if prompt.startswith(driver.BUILD_PROMPT) else "review"
        calls.append(stage)
        if judging:
            raw = verdict(spec)
            raw["scenarios"][0]["checks"][0]["evidence_refs"][0]["event_index"] = 2
        else:
            raw = plan if stage == "build" else {"approved": True, "issues": []}
        return BytesIO(json.dumps({
            "id": "chatcmpl-" + uuid4().hex, "model": "gpt-test",
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(raw)}}],
        }).encode())

    monkeypatch.setattr("urllib.request.urlopen", provider)
    monkeypatch.setattr("app.services.deepseek_judge._curl_response",
                        lambda url, body, key, timeout: provider(SimpleNamespace(data=body)).read())
    return SimpleNamespace(source=source, spec=spec, saved=saved, task=task,
                           manifest=manifest, policy=policy, plan=plan, calls=calls)


async def forbidden(*args, **kwargs):
    pytest.fail("Frozen or rejected plugin acquisition must not call a model or browser")


def prepare(inputs, output, **kwargs):
    asyncio.run(driver.run(inputs.manifest, output, prepare_only=True, **kwargs))
    return driver.read(output / "frozen-batch.json")


def run_parent(inputs, output, identity, **kwargs):
    return asyncio.run(driver.run_parent(
        inputs.task, "C1", output, inputs.policy,
        driver.Pool(1, browser_concurrency=1), identity, **kwargs))


def rebind(inputs, spec, starts):
    """Make an operator binding for all cases of a synthetic full specification."""
    original = inputs.saved["atomic_start_binding"]
    old = original["binding"]
    items = case_items(spec)
    binding = make_binding(
        {"id": old["plugin_job"], "request": {"source_sha256": old["source_sha256"],
                                            "entry": old["entry"]}},
        original["package"], old["plugin_attempt"], items, harness=old["harness"],
        prompt_sha256=old["prompt_sha256"],
        assignments=[{"item_id": item["id"], "start": start, "reason": "synthetic host mapping"}
                     for item, start in zip(items, starts, strict=True)])
    policies = [{**deepcopy(inputs.saved["atomic_start_policies"][0]),
                 "atom_id": item["atom_id"], "case_id": item["case_id"]} for item in items]
    return {"atomic_start_binding": {"binding": binding, "package": original["package"]},
            "atomic_start_policies": policies}


def full_specification():
    spec = specification(cases=["standing", "moving"], visual=True)
    sibling = json.loads(json.dumps(specification()).replace("C1", "C2"))
    for section in ("input", "detailed_rubrics", "semantic_review"):
        spec[section]["rubrics"].extend(sibling[section]["rubrics"])
    refs = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["source_refs"]
    refs.append({**refs[0], "criterion_id": "C2", "purpose": "definition"})
    return spec


def test_real_capture_prepares_once_preserves_source_and_reuses_without_browser(
        inputs, tmp_path, monkeypatch):
    # Keep the only browser run in a canonical scratch path. The separate
    # reviewed-bridge test covers temporary directories reached through symlinks.
    monkeypatch.setattr(driver.tempfile, "tempdir", str(tmp_path))
    output = tmp_path / "original"
    identity = prepare(inputs, output)
    assert identity["atomic_starts"] == {"T1": driver.file_sha256(inputs.task["atomic_start"])}
    assert not inputs.calls
    before = driver.files(inputs.source)
    preparations = []
    original_prepare = atomic_plugin_runtime.prepare_atomic_start

    async def prepare_spy(page, context, scenario, record, **kwargs):
        preparations.append(scenario.id)
        return await original_prepare(page, context, scenario, record, **kwargs)

    monkeypatch.setattr(atomic_plugin_runtime, "prepare_atomic_start", prepare_spy)
    result = run_parent(inputs, output, identity)
    assert result["status"] == "COMPLETED", result
    work = output / "T1" / "C1"
    runtime = driver.read(work / "runtime.json")[0]
    assert preparations == ["shot"] and inputs.calls == ["build", "review", "judgment", "judgment"]
    assert [event["state"]["count"] for event in runtime["events"]] == [0, 0, 1]
    assert runtime["events"][1]["state"] == {"phase": 2, "running": True, "count": 0}
    assert runtime["plugin_preparation"]["status"] == "prepared"
    assert runtime["plugin_preparation"]["preparation_is_scoring_evidence"] is False
    assert runtime["plugin_preparation"]["resume_input"] == "real browser button click"
    assert driver.files(inputs.source) == driver.files(work / "source") == before
    assert driver.files(work / "game") != before
    request = driver.read(work / "request.json")
    assert request["atomic_plugin"]["case_starts"] == [
        {"atom_id": "C1.a1", "case_id": "default", "start": "phase2"}]
    assert request["rubric_specification"]["detailed_rubrics"] == inputs.spec["detailed_rubrics"]
    assert driver.read(work / "atomic-plugin-overlay.json")["files"][0]["path"] == "index.html"
    receipt = (work / "capture-completed.json").read_bytes()
    ledger = (work / "atomic-plugin-epoch-ledger.json").read_bytes()
    assert len(json.loads(ledger)["allocations"]) == 1
    assert json.loads(ledger)["allocations"][0]["failed_capture_refund"] is False

    monkeypatch.setattr(driver, "invoke_json", forbidden)
    monkeypatch.setattr(full, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    monkeypatch.setattr(atomic_plugin_runtime, "prepare_atomic_start", forbidden)
    resumed = run_parent(inputs, output, identity)
    assert resumed["status"] == "COMPLETED", resumed
    assert (work / "capture-completed.json").read_bytes() == receipt
    assert (work / "atomic-plugin-epoch-ledger.json").read_bytes() == ledger
    original_files = driver.files(output)
    migrated_output = tmp_path / "migrated"
    migrated_identity = prepare(inputs, migrated_output, reuse_from=output)
    migrated = run_parent(inputs, migrated_output, migrated_identity, reuse_from=output)
    assert migrated["status"] == "COMPLETED", migrated
    reused = migrated_output / "T1" / "C1"
    assert driver.read(reused / "capture-reuse.json")["origin"] == str(work)
    assert driver.read(reused / "judgment-migration.json")["origin"] == str(work)
    assert driver.read(reused / "slots/0001-r1.json")["judgment_completed"] is True
    assert driver.read(reused / "slots/0001-r2.json")["judgment_completed"] is True
    assert (reused / "atomic-plugin-epoch-ledger.json").read_bytes() == ledger
    assert driver.files(reused / "game") == driver.files(work / "game")
    assert driver.files(output) == original_files
    assert inputs.calls == ["build", "review", "judgment", "judgment"] and preparations == ["shot"]


def test_plugin_reviewed_bridge_resolves_temporary_directory_symlinks(inputs, tmp_path, monkeypatch):
    scratch, alias = tmp_path / "scratch", tmp_path / "temporary-link"
    scratch.mkdir()
    alias.symlink_to(scratch, target_is_directory=True)
    monkeypatch.setattr(driver.tempfile, "tempdir", str(alias))
    context = validate_atomic_binding(inputs.saved["atomic_start_binding"], inputs.spec,
                                      inputs.source, "index.html", inputs.saved["atomic_start_policies"])
    before = driver.files(inputs.source)
    game_hashes, interventions = driver.reviewed_bridge(
        inputs.source, Plan.model_validate(inputs.plan), context)
    assert game_hashes != before and interventions == []
    assert driver.files(inputs.source) == before


@pytest.mark.parametrize("defect,match", [
    ("native_transition", "native transition"),
    ("protected_state", "protected state"),
])
def test_host_policy_rejects_before_model_or_browser(inputs, tmp_path, monkeypatch, defect, match):
    policy = inputs.saved["atomic_start_policies"][0]
    if defect == "native_transition":
        policy["requires_native_transition"] = True
    else:
        policy["protected_changes"].append("window.game.phase")
    driver.write(tmp_path / "atomic-start-input.json", inputs.saved)
    monkeypatch.setattr(driver, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    with pytest.raises(ValueError, match=match):
        prepare(inputs, tmp_path / "output")
    assert not inputs.calls


@pytest.mark.parametrize("defect,match", [
    ("incompatible_starts", "incompatible case starts"),
    ("generated_prepare", "prepare_js=null"),
])
def test_candidate_cannot_share_incompatible_starts_or_add_preparation(
        inputs, tmp_path, monkeypatch, defect, match):
    spec = specification(cases=["standing", "moving"])
    starts = ["phase2", None] if defect == "incompatible_starts" else ["phase2", "phase2"]
    saved = rebind(inputs, spec, starts)
    selected = driver.project_parent(spec, "C1", "a" * 64)
    projected = project_atomic_start(saved, spec, selected, inputs.source, "index.html")
    inputs.plan.clear()
    inputs.plan.update(candidate(selected))
    if defect == "generated_prepare":
        inputs.plan["scenarios"][0]["prepare_js"] = "progress.jump()"
    context = validate_atomic_binding(projected["atomic_start_binding"], selected, inputs.source,
                                      "index.html", projected["atomic_start_policies"])
    work = tmp_path / "candidate"
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    with pytest.raises(driver.CandidateFailure, match=match) as failure:
        asyncio.run(driver._acquire_candidate(
            work, selected, inputs.source, "index.html", inputs.policy,
            driver.Pool(1, browser_concurrency=1), atomic_start=projected,
            plugin_epoch_ledger=PluginEpochLedger(work, context)))
    assert failure.value.phase == "schema_or_coverage"
    assert inputs.calls == ["build"]
    assert not (work / "atomic-plugin-epoch-ledger.json").exists()
    assert not (work / "game").exists()


@pytest.mark.parametrize("changed,match", [
    ("history", "original history hash mismatch"),
    ("atomic_start", "Frozen batch inputs/code changed"),
])
def test_prepare_and_parent_reject_changed_frozen_inputs(
        inputs, tmp_path, monkeypatch, changed, match):
    output = tmp_path / "output"
    identity = prepare(inputs, output)
    if changed == "history":
        (tmp_path / "history.json").write_text('{"previous_captures":1}')
    else:
        inputs.saved["atomic_start_policies"][0]["native_epoch_upper"] = 2
        driver.write(tmp_path / "atomic-start-input.json", inputs.saved)
    monkeypatch.setattr(driver, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    with pytest.raises(ValueError, match=match):
        prepare(inputs, output)
    result = run_parent(inputs, output, identity)
    assert result["status"] == "PAUSED", result
    expected = "history hash mismatch" if changed == "history" else "Frozen progress plugin input changed"
    assert expected in result["error"]
    assert not inputs.calls


def test_parent_projection_preserves_all_original_contracts_and_permissions(inputs):
    original = full_specification()
    saved = rebind(inputs, original, ["phase2"] * len(case_items(original)))
    before = deepcopy((original, saved))
    selected = driver.project_parent(original, "C1", "a" * 64)
    projected = project_atomic_start(saved, original, selected, inputs.source, "index.html")
    original_items = [item for item in case_items(original) if item["criterion_id"] == "C1"]
    binding = projected["atomic_start_binding"]["binding"]
    assert binding["items"] == original_items and len(original_items) == 4
    assert binding["assignments"] == [
        row for row in saved["atomic_start_binding"]["binding"]["assignments"]
        if row["item_id"].startswith("C1.")]
    assert binding["projection"]["original_binding_id"] == saved["atomic_start_binding"]["binding"]["binding_id"]
    assert projected["atomic_start_binding"]["package"] == saved["atomic_start_binding"]["package"]
    assert selected["input"]["rubrics"] == original["input"]["rubrics"]
    assert selected["detailed_rubrics"]["rubrics"] == [original["detailed_rubrics"]["rubrics"][0]]
    expected = {item["case_id"] for item in original_items}
    assert {policy["case_id"] for policy in projected["atomic_start_policies"]} == expected
    originals = {(policy["atom_id"], policy["case_id"]): policy
                 for policy in saved["atomic_start_policies"]}
    for policy in projected["atomic_start_policies"]:
        original_policy = originals[policy["atom_id"], policy["case_id"]]
        assert {key: policy[key] for key in original_policy} == original_policy
    assert (original, saved) == before
    selected["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["expected"] = "at least one projectile"
    with pytest.raises(ValueError, match="changed an original case contract"):
        project_atomic_start(saved, original, selected, inputs.source, "index.html")


def test_projection_cannot_hide_an_invalid_unselected_parent(inputs, tmp_path, monkeypatch):
    spec = full_specification()
    saved = rebind(inputs, spec, ["phase2"] * len(case_items(spec)))
    driver.write(tmp_path / "spec.json", spec)
    driver.write(tmp_path / "atomic-start-input.json", saved)
    _, _, plugin_inputs = driver.load_atomic_start(
        tmp_path / "atomic-start-input.json", spec, inputs.source, "index.html")
    next(policy for policy in saved["atomic_start_policies"]
         if policy["atom_id"] == "C2.a1")["requires_native_transition"] = True
    driver.write(tmp_path / "atomic-start-input.json", saved)
    plugin_inputs[str(tmp_path / "atomic-start-input.json")] = driver.file_sha256(
        tmp_path / "atomic-start-input.json")
    identity = {
        "sources": {"T1": driver.digest_files(inputs.source)},
        "specifications": {"T1": driver.file_sha256(inputs.task["specification"])},
        "atomic_starts": {"T1": driver.file_sha256(inputs.task["atomic_start"])},
        "atomic_start_inputs": {"T1": plugin_inputs},
        "evaluator_code_sha256": driver.evaluator_fingerprint()[1],
    }
    monkeypatch.setattr(driver, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    result = run_parent(inputs, tmp_path / "output", identity)
    assert result["status"] == "PAUSED" and "native transition" in result["error"], result
    assert "C2.a1" in result["error"] and not inputs.calls


def test_migrating_consumed_plugin_budget_never_refunds_epochs(inputs, tmp_path):
    selected = driver.project_parent(inputs.spec, "C1", "a" * 64)
    saved = project_atomic_start(inputs.saved, inputs.spec, selected, inputs.source, "index.html")
    context = validate_atomic_binding(saved["atomic_start_binding"], selected, inputs.source,
                                      "index.html", saved["atomic_start_policies"])
    scenario = Plan.model_validate(inputs.plan).scenarios[0]
    origin, work = tmp_path / "failed-origin", tmp_path / "retry"
    ledger = PluginEpochLedger(origin, context)
    for _ in range(5):
        ledger.reserve(scenario)
    before = ledger.path.read_bytes()
    work.mkdir()
    driver.reuse_plugin_ledger(work, origin)
    imported = PluginEpochLedger(work, context)
    assert imported.path.read_bytes() == before
    with pytest.raises(ValueError, match="exceeds five epochs"):
        imported.reserve(scenario)
    driver.reuse_plugin_ledger(work, origin)
    assert imported.path.read_bytes() == ledger.path.read_bytes() == before
    assert all(row["failed_capture_refund"] is False for row in json.loads(before)["allocations"])
    assert not inputs.calls


def test_unbound_artifact_prepare_does_not_add_plugin_identity(inputs, tmp_path):
    document = driver.read(inputs.manifest)
    document["tasks"][0].pop("atomic_start")
    driver.write(inputs.manifest, document)
    identity = prepare(inputs, tmp_path / "unbound")
    assert "atomic_starts" not in identity
    assert "atomic_start_inputs" not in identity
    assert not inputs.calls


def test_relative_plugin_input_and_history_resolve_from_their_containing_files(
        inputs, tmp_path, monkeypatch):
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    driver.copy_evaluation_file(tmp_path / "history.json", plugin_dir / "history.json")
    saved = deepcopy(inputs.saved)
    saved["atomic_start_policies"][0]["history_refs"][0]["path"] = "history.json"
    plugin_file = plugin_dir / "atomic-start.json"
    driver.write(plugin_file, saved)
    document = driver.read(inputs.manifest)
    document["tasks"][0]["atomic_start"] = "plugins/atomic-start.json"
    driver.write(inputs.manifest, document)
    manifest_before = inputs.manifest.read_bytes()
    unrelated = tmp_path / "unrelated-cwd"
    unrelated.mkdir()
    monkeypatch.chdir(unrelated)
    monkeypatch.setattr(driver, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    output = tmp_path / "output"
    identity = prepare(inputs, output)
    assert identity["atomic_starts"] == {"T1": driver.file_sha256(plugin_file)}
    assert identity["atomic_start_inputs"] == {"T1": {
        str(plugin_file): driver.file_sha256(plugin_file),
        str(plugin_dir / "history.json"): driver.file_sha256(plugin_dir / "history.json"),
    }}
    assert inputs.manifest.read_bytes() == manifest_before
    assert driver.read(plugin_file) == saved
    assert prepare(inputs, output) == identity
    (plugin_dir / "history.json").write_text('{"previous_captures":1}')
    with pytest.raises(ValueError, match="history hash mismatch"):
        prepare(inputs, output)
    assert not inputs.calls

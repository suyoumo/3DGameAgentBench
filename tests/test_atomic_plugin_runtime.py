import asyncio
import copy
import hashlib
import json
import shutil

import pytest

from app.services.atomic_plugin import validate_atomic_binding
from app.services.atomic_plugin_runtime import PluginEpochLedger
from app.services.progress_contract import ProgressPlan
from app.services.progress_plugin import fingerprint, package_controls
from app.services.scene_harness import (
    InvalidAttempt, Plan, digest_files, evaluate_scenes, source_bundle, validate_captured_runtime,
)
from app.services.start_mapping import case_items, make_binding
from app.services.scene_recovery import validate_recovery
from test_atomic_scene import criteria, specification


@pytest.fixture
def fixture(tmp_path):
    source = tmp_path / "game"
    source.mkdir()
    (source / "index.html").write_text("""<html><body>Native game
        <script>
        window.game={phase:1,running:false,count:0};
        addEventListener('click',()=>{if(game.running)game.count++});
        /*plugin*/
        </script></body></html>""")
    history = tmp_path / "history.json"
    history.write_text('{"scope":"new synthetic fixture","previous_captures":0}')
    spec = specification()
    plan = ProgressPlan.model_validate({
        "summary": "prepare phase2, preserve projectile counter", "native_boot_js": "!!window.game",
        "passive_observe_js": "({...game})",
        "insertions": [{"path": "index.html", "before": "/*plugin*/",
                        "code": "window.progress={jump:()=>{game.phase=2},resume:()=>{game.running=true}};",
                        "rationale": "Expose lazy original-state preparation"}],
        "controls": [{"id": "phase2", "goal": "phase2", "changes": ["game.phase", "game.running"],
                      "source_evidence": ["index.html game phase"], "boot_js": "!!window.progress",
                      "prepare_js": "progress.jump()", "ready_js": "game.phase===2",
                      "observe_js": "({...game})", "resume_js": "progress.resume()",
                      "running_js": "game.running", "stable_js": "game.phase===2",
                      "smoke_actions": [{"kind": "click", "x": 400, "y": 300}]}]})
    package = package_controls(source, "index.html", plan, ["phase2"])
    items = case_items(spec)
    binding = make_binding({"id": "synthetic-plugin-job", "request": {
        "source_sha256": digest_files(source), "entry": "index.html"}}, package, "attempt-1", items,
        harness="fake-model", prompt_sha256="0" * 64,
        assignments=[{"item_id": items[0]["id"], "start": "phase2", "reason": "test at phase2"}])
    start = {"binding": binding, "package": package}
    policies = [{"atom_id": "C1.a1", "case_id": "default", "allowed_controls": ["phase2"],
                 "protected_changes": ["game.count"], "prior_epoch_upper": 0, "native_epoch_upper": 1,
                 "history_refs": [{"path": str(history), "sha256": hashlib.sha256(history.read_bytes()).hexdigest()}]}]
    return source, spec, start, policies


def model(*, failure=None, prepared_reference=False):
    calls = []

    async def invoke(work, prompt, name, harness, timeout):
        calls.append(name)
        if name == "build":
            assert json.loads((work / "request.json").read_text())["atomic_plugin"]["case_starts"][0]["start"] == "phase2"
            return {"summary": "real click after host checkpoint preparation", "scenarios": [{
                "id": "shot", "criterion_id": "C1", "goal": "phase2 weapon ready", "tests": "projectile count",
                "forbidden": ["write count"], "source_evidence": ["index.html original click"],
                "boot_js": "!!window.game", "observe_js": "({...game})",
                "actions": [{"kind": "click", "x": 400, "y": 300}],
                "atomic_checks": [{"atom_id": "C1.a1", "case_id": "default"}]}]}
        if name == "review":
            request = json.loads((work / "request.json").read_text())
            sources, omitted = source_bundle(work / "source", "index.html")
            material = {"request.json": request, "plan.json": json.loads((work / "plan.json").read_text()),
                        "source_files": sources, "omitted_source_files": omitted}
            (work / "review-request.json").write_text(json.dumps({"prompt": json.dumps(material)}))
            return {"approved": True, "issues": []}
        if failure is not None:
            raise failure
        runtime = json.loads((work / "runtime.json").read_text())
        assert runtime[0]["events"][0]["state"]["count"] == 0
        assert runtime[0]["events"][1]["state"] == {"phase": 2, "running": True, "count": 0}
        assert runtime[0]["events"][2]["state"]["count"] == 1
        return {"valid": True, "issues": [], "scenarios": [{"id": "shot", "checks": [{
            "atom_id": "C1.a1", "case_id": "default", "status": "PASS", "unknown_reason": None,
            "reasoning": "Original click creates one projectile after preparation",
            "evidence_refs": [{"kind": "state", "event_index": 1 if prepared_reference else 2}]}]}]}

    return invoke, calls


def run(fixture, destination, invoke, **kwargs):
    source, spec, start, policies = fixture
    return asyncio.run(evaluate_scenes(source=source, entry="index.html", criteria=criteria(spec),
        prompt=spec["input"]["task_prompt"], destination=destination, harness_id="fake-model",
        rubric_specification=spec, atomic_start_binding=start, atomic_start_policies=policies,
        record_video=False, model_call=invoke, max_attempts=1, **kwargs))


def test_atomic_plugin_browser_native_action_and_original_source_are_preserved(fixture, tmp_path):
    source = fixture[0]
    before = digest_files(source)
    invoke, calls = model()
    results, proof = run(fixture, tmp_path / "runs", invoke)
    assert results[0]["passed"] is True and calls == ["build", "review", "judgment", "judgment"]
    assert digest_files(source) == before
    work = tmp_path / "runs" / proof["directory"]
    runtime = json.loads((work / "runtime.json").read_text())
    validate_captured_runtime(Plan.model_validate(json.loads((work / "plan.json").read_text())),
                              runtime, work, False)
    assert runtime[0]["plugin_preparation"]["status"] == "prepared"
    assert runtime[0]["plugin_preparation"]["preparation_is_scoring_evidence"] is False
    assert proof["atomic_plugin"]["plugin_attempt"] == "attempt-1"
    allocations = json.loads((tmp_path / "runs/atomic-plugin-epoch-ledger.json").read_text())["allocations"]
    assert len(allocations) == 1 and allocations[0]["failed_capture_refund"] is False


def test_prepared_state_cannot_supply_atomic_PASS_evidence(fixture, tmp_path):
    invoke, _ = model(prepared_reference=True)
    with pytest.raises(InvalidAttempt, match="No evidence from the original game"):
        run(fixture, tmp_path / "runs", invoke)


def test_epoch_allocations_survive_retry_and_contract_version_change(fixture, tmp_path):
    source, spec, start, policies = fixture
    context = validate_atomic_binding(start, spec, source, "index.html", policies)
    scenario = Plan.model_validate({"summary": "test", "scenarios": [{
        "id": "shot", "criterion_id": "C1", "goal": "test", "tests": "test",
        "forbidden": ["write count"], "source_evidence": ["index.html"],
        "atomic_checks": [{"atom_id": "C1.a1", "case_id": "default"}]}]}).scenarios[0]
    ledger = PluginEpochLedger(tmp_path / "runs", context)
    for _ in range(5):
        ledger.reserve(scenario)
    with pytest.raises(ValueError, match="exceeds five epochs"):
        PluginEpochLedger(tmp_path / "runs", context).reserve(scenario)
    changed_spec = copy.deepcopy(spec)
    changed_spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["conditions"].append("same weapon identity")
    items = case_items(changed_spec)
    changed = make_binding({"id": "same-original-game", "request": {
        "source_sha256": digest_files(source), "entry": "index.html"}}, start["package"], "attempt-1", items,
        harness="fake-model", prompt_sha256="0" * 64,
        assignments=[{"item_id": items[0]["id"], "start": "phase2", "reason": "same original source"}])
    new_context = validate_atomic_binding({"binding": changed, "package": start["package"]}, changed_spec,
                                          source, "index.html", policies)
    with pytest.raises(ValueError, match="exceeds five epochs"):
        PluginEpochLedger(tmp_path / "runs", new_context).reserve(scenario)
    assert len(json.loads(ledger.path.read_text())["allocations"]) == 5


def test_plugin_arrival_failure_does_not_judge_or_refund_the_capture(fixture, tmp_path):
    source, spec, start, policies = fixture
    start = copy.deepcopy(start)
    start["package"]["plan"]["controls"][0]["ready_js"] = "false"
    manifest = {k: v for k, v in start["package"].items() if k != "plugin_id"}
    start["package"]["plugin_id"] = fingerprint(manifest)
    start["binding"]["plugin_id"] = start["package"]["plugin_id"]
    start["binding"]["binding_id"] = fingerprint({k: v for k, v in start["binding"].items() if k != "binding_id"})
    invoke, calls = model()
    with pytest.raises(InvalidAttempt, match="did not reach"):
        run((source, spec, start, policies), tmp_path / "runs", invoke)
    assert calls == ["build", "review"]
    work = next((tmp_path / "runs").glob("attempt-*"))
    runtime = json.loads((work / "runtime.json").read_text())
    assert runtime[0]["plugin_preparation"]["failure_origin"] == "plugin_preparation"
    assert runtime[0]["plugin_preparation"]["game_verdict"] is None
    assert not (work / "result.json").exists()
    assert len(json.loads((tmp_path / "runs/atomic-plugin-epoch-ledger.json").read_text())["allocations"]) == 1


def test_native_transition_case_rejects_jump_before_model_or_browser(fixture, tmp_path):
    source, spec, start, policies = fixture
    rules = copy.deepcopy(policies)
    rules[0]["requires_native_transition"] = True
    invoke, calls = model()
    with pytest.raises(InvalidAttempt, match="native transition"):
        run((source, spec, start, rules), tmp_path / "runs", invoke)
    assert calls == [] and not (tmp_path / "runs").exists()


def test_plugin_capture_recovery_rejudges_without_navigation_or_mapping(fixture, tmp_path, monkeypatch):
    invoke, _ = model(failure=InvalidAttempt("source/evidence bundle exceeds the model input character budget"))
    destination = tmp_path / "runs"
    with pytest.raises(InvalidAttempt):
        run(fixture, destination, invoke)
    original = next(destination.glob("attempt-*/runtime.json")).parent
    source, spec, _, policies = fixture
    invoke, calls = model()

    async def forbidden(*args, **kwargs):
        raise AssertionError("recovery must not execute the game again")

    monkeypatch.setattr("app.services.scene_harness.execute_plan", forbidden)
    results, proof = asyncio.run(evaluate_scenes(source=source, entry="index.html", criteria=criteria(spec),
        prompt=spec["input"]["task_prompt"], destination=destination, harness_id="fake-model",
        rubric_specification=spec, atomic_start_policies=policies, recovery_from=original,
        record_video=False, model_call=invoke))
    assert results[0]["passed"] and calls == ["judgment", "judgment"]
    assert proof["atomic_plugin"]["plugin_job"] == "synthetic-plugin-job"
    assert len(json.loads((destination / "atomic-plugin-epoch-ledger.json").read_text())["allocations"]) == 1


def test_changed_recovery_policy_is_rejected_before_judgment(fixture, tmp_path):
    source, spec, start, policies = fixture
    work = tmp_path / "old"
    work.mkdir()
    (work / "atomic-start.json").write_text(json.dumps({"atomic_start_binding": start,
                                                        "atomic_start_policies": policies}))
    changed = copy.deepcopy(policies)
    changed[0]["native_epoch_upper"] = 2
    invoke, calls = model()
    with pytest.raises(InvalidAttempt, match="policies changed"):
        asyncio.run(evaluate_scenes(source=source, entry="index.html", criteria=criteria(spec),
            prompt=spec["input"]["task_prompt"], destination=tmp_path / "runs", harness_id="fake-model",
            rubric_specification=spec, atomic_start_policies=changed, recovery_from=work, model_call=invoke))
    assert calls == []


def test_recovery_requires_exact_plugin_preparation_and_persistent_budget_receipt(fixture, tmp_path):
    invoke, _ = model(failure=InvalidAttempt("source/evidence bundle exceeds the model input character budget"))
    destination = tmp_path / "runs"
    with pytest.raises(InvalidAttempt):
        run(fixture, destination, invoke)
    original = next(destination.glob("attempt-*/runtime.json")).parent
    source, spec, _, _ = fixture
    options = dict(source=source, entry="index.html", criteria=criteria(spec),
                   prompt=spec["input"]["task_prompt"], rubric_specification=spec,
                   harness_id="fake-model", progress_harness="fake-model", record_video=False)
    validate_recovery(original, **options)
    for defect in ("missing_preparation", "null_start", "missing_allocations", "changed_changes",
                   "unsettled_resume", "resume_error", "missing_receipt", "receipt_allocations",
                   "ledger_missing_allocation"):
        copy = tmp_path / defect
        shutil.copytree(original, copy)
        runtime = json.loads((copy / "runtime.json").read_text())
        if defect == "missing_preparation":
            runtime[0].pop("plugin_preparation")
        elif defect == "null_start":
            runtime[0]["plugin_preparation"]["start"] = None
        elif defect == "missing_allocations":
            runtime[0].pop("plugin_epoch_allocations")
        elif defect == "changed_changes":
            runtime[0]["plugin_preparation"]["declared_changes"] = []
        elif defect == "unsettled_resume":
            runtime[0]["plugin_preparation"]["resume_settled"] = False
        elif defect == "resume_error":
            runtime[0]["plugin_preparation"]["resume"]["error"] = "resume failed"
        elif defect == "missing_receipt":
            (copy / "atomic-plugin-capture.json").unlink()
        else:
            receipt = json.loads((copy / "atomic-plugin-capture.json").read_text())
            if defect == "receipt_allocations":
                receipt["allocations"] = []
            else:
                # Preserve the real persistent ledger; alter only this copied capture's reference.
                ledger = tmp_path / "empty-ledger.json"
                contents = json.loads((destination / "atomic-plugin-epoch-ledger.json").read_text())
                contents["allocations"] = []
                ledger.write_text(json.dumps(contents))
                receipt["ledger_path"] = str(ledger)
            (copy / "atomic-plugin-capture.json").write_text(json.dumps(receipt))
        (copy / "runtime.json").write_text(json.dumps(runtime))
        with pytest.raises(InvalidAttempt, match="atomic plugin capture|plugin preparation"):
            validate_recovery(copy, **options)
    validate_recovery(original, **options)

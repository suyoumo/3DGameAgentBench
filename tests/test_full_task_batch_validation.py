"""Offline preparation for batch transport; the production scheduler stays single-case."""
import asyncio
from copy import deepcopy
from io import BytesIO
import json
from uuid import uuid4

import pytest

from scripts import run_full_task_evaluation as driver
from test_atomic_scene import failure_evidence, verdict
from test_full_task_evaluation import checkpoint


def context(tmp_path, *, split=False, errors=False):
    work, spec, frozen, _ = checkpoint(tmp_path)
    plan = driver.read(work / "plan.json")
    runtime = driver.read(work / "runtime.json")
    raw = verdict(spec)
    if split:
        first = plan["scenarios"][0]
        second = deepcopy(first)
        second.update(id="render", atomic_checks=first["atomic_checks"][1:])
        first["atomic_checks"] = first["atomic_checks"][:1]
        plan["scenarios"].append(second)
        runtime.append({**deepcopy(runtime[0]), "id": "render"})
        row = raw["scenarios"][0]
        raw["scenarios"].append({"id": "render", "checks": row["checks"][1:]})
        row["checks"] = row["checks"][:1]
    if errors:
        assert split
        runtime[0]["errors"] = ["Original game runtime error"]
        runtime[1]["console_errors"] = ["Original game console error"]
        for row, field in zip(raw["scenarios"], ("runtime_errors", "console_error_attributions"), strict=True):
            row[field] = [{"index": 0, "origin": "game", "reasoning": row["id"] + " own error",
                           "source_evidence": ["index.html:1"]}]
    driver.write(work / "plan.json", plan)
    driver.write(work / "runtime.json", runtime)
    plan = driver.Plan.model_validate(plan)
    atoms = {(row["atom_id"], row["case_id"]): row["atom"] for row in driver.atomic_cases(spec)}
    records = {row["id"]: row for row in runtime}
    members = [(scene, binding, atoms[binding.atom_id, binding.case_id], records[scene.id])
               for scene in plan.scenarios for binding in scene.atomic_checks]
    return work, spec, frozen, plan, runtime, raw, members


def test_original_check_lookup_uses_scenario_atom_and_case_without_copying():
    raw = {"valid": True, "scenarios": [
        {"id": "other", "checks": [{"atom_id": "a", "case_id": "right", "status": "FAIL"}]},
        {"id": "target", "checks": [
            {"atom_id": "a", "case_id": "left", "status": "FAIL"},
            {"atom_id": "b", "case_id": "right", "status": "UNKNOWN"},
            {"atom_id": "a", "case_id": "right", "status": "PASS"}]},
    ]}
    row, check = driver.find_original_check(raw, "target", "a", "right")
    assert row is raw["scenarios"][1]
    assert check is raw["scenarios"][1]["checks"][2]


@pytest.mark.parametrize("defect", ["missing_scene", "duplicate_scene", "missing_check", "duplicate_check"])
def test_original_check_lookup_rejects_missing_or_ambiguous_identity(defect):
    raw = {"scenarios": [{"id": "target", "checks": [{"atom_id": "a", "case_id": "right"}]}]}
    if defect == "missing_scene":
        raw["scenarios"][0]["id"] = "other"
    elif defect == "duplicate_scene":
        raw["scenarios"].append(deepcopy(raw["scenarios"][0]))
    elif defect == "missing_check":
        raw["scenarios"][0]["checks"][0]["case_id"] = "left"
    else:
        raw["scenarios"][0]["checks"].append(deepcopy(raw["scenarios"][0]["checks"][0]))
    with pytest.raises(driver.InvalidAttempt):
        driver.find_original_check(raw, "target", "a", "right")


@pytest.mark.parametrize("defect,accepted", [
    ("missing", ["C1.a2"]), ("duplicate", ["C1.a2"]), ("malformed", ["C1.a2"]),
    ("bad_status", ["C1.a2"]), ("bad_visual_evidence", ["C1.a1"]),
    ("extra_check", ["C1.a1", "C1.a2"]), ("extra_scene", ["C1.a1", "C1.a2"]),
])
def test_batch_reports_local_defects_and_retains_unique_valid_siblings(tmp_path, defect, accepted):
    work, _, _, _, _, raw, members = context(tmp_path)
    checks = raw["scenarios"][0]["checks"]
    if defect == "missing":
        checks.pop(0)
    elif defect == "duplicate":
        checks.append(deepcopy(checks[0]))
    elif defect == "malformed":
        checks[0] = None
    elif defect == "bad_status":
        checks[0]["status"] = []
    elif defect == "bad_visual_evidence":
        checks[1]["evidence_refs"] = [{"kind": "state", "event_index": 1}]
    elif defect == "extra_check":
        checks.append({**checks[0], "case_id": "unrequested"})
    else:
        raw["scenarios"].append({"id": "unrequested", "checks": []})
    original = deepcopy(raw)
    report = driver.validate_batch(raw, members, work)
    assert report["valid"] is False and report["errors"]
    assert [row["atom_id"] for row in report["accepted"]] == accepted
    assert report["missing"] == [
        [scene.id, binding.atom_id, binding.case_id]
        for scene, binding, _, _ in members if binding.atom_id not in accepted]
    assert raw == original


def test_parent_fail_does_not_short_circuit_sibling_validation(tmp_path):
    work, spec, _, _, _, raw, members = context(tmp_path)
    raw["status"] = raw["scenarios"][0]["status"] = "FAIL"
    raw["scenarios"][0]["checks"][0].update(status="FAIL", failure_evidence=failure_evidence(spec))
    original = deepcopy(raw)
    report = driver.validate_batch(raw, members, work)
    assert report["valid"] is True and report["errors"] == report["missing"] == []
    assert [row["status"] for row in report["accepted"]] == ["FAIL", "PASS"]
    assert raw == original


@pytest.mark.parametrize("defect", ["rejected", "non_object", "missing_scenarios"])
def test_invalid_envelope_cannot_admit_any_case(tmp_path, defect):
    work, _, _, _, _, raw, members = context(tmp_path)
    if defect == "rejected":
        raw["valid"] = False
    elif defect == "non_object":
        raw = []
    else:
        del raw["scenarios"]
    report = driver.validate_batch(raw, members, work)
    assert report["valid"] is False and report["accepted"] == []
    assert len(report["missing"]) == 2


@pytest.mark.parametrize("defect", [
    "duplicate_scene", "wrong_scene", "foreign_reference", "wrong_runtime", "missing_attribution",
])
def test_batch_keeps_runtime_evidence_and_attribution_in_the_exact_scene(tmp_path, defect):
    work, _, _, _, runtime, raw, members = context(tmp_path, split=True, errors=True)
    if defect == "duplicate_scene":
        raw["scenarios"].append(deepcopy(raw["scenarios"][0]))
    elif defect == "wrong_scene":
        raw["scenarios"][1]["checks"].append(raw["scenarios"][0]["checks"].pop())
    elif defect == "foreign_reference":
        runtime[1]["events"].append(deepcopy(runtime[1]["events"][1]))
        raw["scenarios"][0]["checks"][0]["evidence_refs"] = [{"kind": "state", "event_index": 2}]
    elif defect == "wrong_runtime":
        members[0] = (*members[0][:3], runtime[1])
    else:
        del raw["scenarios"][0]["runtime_errors"]
    report = driver.validate_batch(raw, members, work)
    assert report["valid"] is False
    assert [(row["scenario_id"], row["atom_id"]) for row in report["accepted"]] == [("render", "C1.a2")]
    assert report["missing"] == [["shot", "C1.a1", "default"]]


def test_batch_members_are_explicit_and_single_response_validation_stays_strict(tmp_path):
    work, _, _, _, _, raw, members = context(tmp_path)
    subset = members[1:]
    report = driver.validate_batch(raw, subset, work)
    assert report["valid"] is False  # The unrequested check is reported, never admitted.
    assert [row["atom_id"] for row in report["accepted"]] == ["C1.a2"]
    raw["scenarios"][0]["checks"] = raw["scenarios"][0]["checks"][1:]
    assert driver.validate_batch(raw, subset, work)["valid"] is True
    assert driver.validate_single(raw, *subset[0], work)["atom_id"] == "C1.a2"
    with pytest.raises(ValueError, match="duplicate"):
        driver.validate_batch(raw, subset * 2, work)
    with pytest.raises(driver.InvalidAttempt):
        driver.validate_single(verdict(driver.read(work / "request.json")["rubric_specification"]),
                               *members[0], work)


def native_batch_slots(monkeypatch, work, frozen, plan, raw, members):
    """Use two synthetic provider replies, retaining real native invocation archives."""
    calls, slots = [], []
    for key, value in {"JUDGE_API_KEY": "offline-fixture", "JUDGE_USE_CURL": "0",
                       "JUDGE_BASE_URL": "https://offline.invalid/v1"}.items():
        monkeypatch.setenv(key, value)

    def reply(request, **kwargs):
        calls.append(json.loads(request.data))
        provider = {"id": "chatcmpl-" + uuid4().hex, "model": "gpt-test",
                    "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(raw)}}]}
        return BytesIO(json.dumps(provider).encode())

    monkeypatch.setattr("urllib.request.urlopen", reply)
    for repeat in (1, 2):
        name = f"batch-r{repeat}"
        response = asyncio.run(driver.invoke_json(
            work, driver.JUDGE_PROMPT, name, frozen["manifest"]["policy"]["harness"], 1,
            scenario_ids=[scene.id for scene in plan.scenarios]))
        report = driver.validate_batch(response, members, work)
        assert report["valid"]
        driver.record_host_validation(work, response, valid=True, normalized=report)
        for check in report["accepted"]:
            slots.append({"scenario_id": check["scenario_id"], "atom_id": check["atom_id"],
                          "case_id": check["case_id"], "repeat": repeat, "verdict": check["status"],
                          "judgment_completed": True, "accepted_attempt": 1,
                          "first_attempt": {"valid": True, "verdict": check["status"]},
                          "judgment": f"{name}-parsed.json", "process": f"{name}-process.json"})
    assert len(calls) == 2
    return slots


@pytest.mark.parametrize("split", [False, True])
def test_result_fuses_exact_batch_members_and_keeps_original_native_calls(tmp_path, monkeypatch, split):
    work, spec, frozen, plan, runtime, raw, members = context(tmp_path, split=split, errors=split)
    raw["scenarios"][0]["checks"][0].update(status="FAIL", failure_evidence=failure_evidence(spec))
    raw["scenarios"].reverse()
    for row in raw["scenarios"]:
        row["checks"].reverse()
    slots = native_batch_slots(monkeypatch, work, frozen, plan, raw, members)
    originals = {name: digest for name, digest in driver.files(work).items()
                 if name.startswith(("invocations/", "batch-"))}
    driver.build_result(work, spec, plan, runtime, slots, frozen["manifest"]["policy"]["harness"])
    result = driver.read(work / "result.json")
    parent = result["results"][0]
    assert parent["scene_status"] == "FAIL"
    assert parent["required_case_count"] == parent["completed_case_count"] == 2
    assert [row["status"] for row in parent["diagnostics"]] == ["FAIL", "PASS"]
    assert result["repeat_summary"]["expected_judgments"] == result["repeat_summary"]["successful_judgments"] == 4
    assert len(list((work / "invocations").iterdir())) == 2
    assert all(driver.files(work)[name] == digest for name, digest in originals.items())
    if split:
        logic, visual = parent["diagnostics"]
        assert logic["runtime_errors"][0]["reasoning"] == "shot own error"
        assert visual["console_error_attributions"][0]["reasoning"] == "render own error"
        assert logic["evidence_refs"][0]["scenario_id"] == "shot"
        assert visual["evidence_refs"][0]["scenario_id"] == "render"


@pytest.mark.parametrize("alias", [False, True])
def test_same_native_invocation_cannot_count_as_two_completed_repeats(tmp_path, monkeypatch, alias):
    work, spec, frozen, plan, runtime, raw, members = context(tmp_path)
    slots = native_batch_slots(monkeypatch, work, frozen, plan, raw, members)
    first, second = [row for row in slots if row["atom_id"] == "C1.a1"]
    second["process"] = first["process"]
    if alias:
        driver.write(work / "same-invocation-process.json", driver.read(work / first["process"]))
        second["process"] = "same-invocation-process.json"
    originals = driver.files(work / "invocations")
    with pytest.raises(ValueError, match="independent repeats.*native invocation"):
        driver.build_result(work, spec, plan, runtime, slots, frozen["manifest"]["policy"]["harness"])
    assert driver.files(work / "invocations") == originals
    assert not (work / "result.json").exists()

"""Offline wire-to-release checks for the frozen whole-task driver."""
import asyncio
from copy import deepcopy
from io import BytesIO
import json
import shutil
from uuid import uuid4

import pytest

from app.services.evidence_contract import evaluator_fingerprint
from app.services.scene_harness import digest_files
from scripts import run_full_task_evaluation as driver
from scripts.release_readiness import evaluate
from test_atomic_scene import failure_evidence, verdict
from test_release_readiness import archived_release


def checkpoint(tmp_path, *, runtime_errors=False):
    base = tmp_path / "fixture"
    archived = archived_release(base, visual=True)
    run = archived["artifacts"]["checkpoints"][0]["candidate"]
    old, work = base / run["directory"], tmp_path / "run"
    work.mkdir()
    for name in ("source", "screenshots"):
        shutil.copytree(old / name, work / name)
    shutil.copytree(old / "source", work / "game")
    spec, plan, runtime = (driver.read(path) for path in
                           (base / "spec.json", old / "plan.json", old / "runtime.json"))
    if runtime_errors:
        runtime[0]["errors"] = ["Original game error"]
    for name, value in {
        "request.json": {"entry": "index.html", "checkpoint": 1, "rubric_specification": spec},
        "plan.json": plan, "runtime.json": runtime, "review.json": {}, "interventions.json": [],
    }.items():
        driver.write(work / name, value)
    frozen = {"manifest": {"policy": {"harness": "deepseek-api+gpt-test",
                                      "max_attempts": 1, "timeout_seconds": 1}},
              "evaluator_code_sha256": evaluator_fingerprint()[1],
              "sources": {"1": digest_files(work / "source")}}
    return work, spec, frozen, base / "spec.json"


def provider_replies(monkeypatch, spec, *, malformed_first=False, malformed_all=False, runtime_errors=False):
    calls = []
    for key, value in {"JUDGE_API_KEY": "offline-fixture", "JUDGE_USE_CURL": "0",
                       "JUDGE_BASE_URL": "https://offline.invalid/v1"}.items():
        monkeypatch.setenv(key, value)

    def reply(request, **kwargs):
        calls.append(json.loads(request.data))
        index = len(calls) - 1
        atom_index = index // 2
        raw = verdict(spec)
        check = raw["scenarios"][0]["checks"][atom_index]
        if index == 1 and not malformed_first:
            check.update(status="FAIL", failure_evidence=failure_evidence(spec, atom_index))
        raw["scenarios"][0]["checks"] = [check]
        if runtime_errors:
            raw["scenarios"][0]["runtime_errors"] = [{
                "index": 0, "origin": "game", "reasoning": f"Independent attribution {index}",
                "source_evidence": ["index.html:1"],
            }]
        if malformed_all or index == 0 and malformed_first:
            raw["scenarios"] = [None]
        provider = {"id": "chatcmpl-" + uuid4().hex, "model": "gpt-test",
                    "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(raw)}}]}
        return BytesIO(json.dumps(provider).encode())

    monkeypatch.setattr("urllib.request.urlopen", reply)
    return calls


def release(work, spec_path, slots):
    return evaluate({
        "task": "T001", "final_checkpoint": 1, "scope": {"kind": "task"},
        "artifacts": {"checkpoints": [{"checkpoint": 1, "specification": driver.reference(spec_path),
                     "candidate": {"id": "candidate", "model": "opus5.5", "directory": str(work),
                                   "files": driver.files(work),
                                   "repeats": [{"process": row["process"], "judgment": row["judgment"]}
                                               for row in slots if row["judgment_completed"]]}}]},
    }, base_dir=work.parent)


@pytest.mark.parametrize("runtime_errors", [False, True])
def test_independent_original_wire_replies_reach_release_and_resume_without_new_calls(
        tmp_path, monkeypatch, runtime_errors):
    work, spec, frozen, spec_path = checkpoint(tmp_path, runtime_errors=runtime_errors)
    calls = provider_replies(monkeypatch, spec, runtime_errors=runtime_errors)
    slots = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert len(calls) == 4 and all(row["judgment_completed"] for row in slots)
    assert [row["verdict"] for row in slots] == ["PASS", "FAIL", "PASS", "PASS"]
    report = release(work, spec_path, slots)
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["repeatability"]["flipped_pairs"] == 1
    assert report["candidate_score"] == 0 and report["formal_ranking"] is True
    assert report["candidate_score_available"] is True and report["candidate_score_exact"] is False
    original = {name: driver.files(work / name) for name in ("invocations", "slots")}
    again = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert again == slots and len(calls) == 4
    assert original == {name: driver.files(work / name) for name in ("invocations", "slots")}


def test_invalid_original_reply_leaves_missing_slot_and_still_judges_all_siblings(tmp_path, monkeypatch):
    work, spec, frozen, spec_path = checkpoint(tmp_path)
    calls = provider_replies(monkeypatch, spec, malformed_first=True)
    slots = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert len(calls) == 4 and [row["judgment_completed"] for row in slots] == [False, True, True, True]
    result = driver.read(work / "result.json")["results"][0]
    assert result["judgments_completed"] is False
    assert (result["required_case_count"], result["completed_case_count"]) == (2, 1)
    assert result["missing_case_ids"] == ["C1.a1/default"]
    assert result["diagnostics"][0]["evidence_contract"]["execution_status"] == "partial"
    report = release(work, spec_path, slots)
    assert report["status"] == "REVIEW_REQUIRED" and report["result_status"] == "INCOMPLETE"
    original = deepcopy(slots)
    assert asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1))) == original
    assert len(calls) == 4


@pytest.mark.parametrize("host_validation_saved", [False, True])
def test_resume_recovers_completed_wire_before_slot_commit(tmp_path, monkeypatch, host_validation_saved):
    work, spec, frozen, spec_path = checkpoint(tmp_path)
    calls = provider_replies(monkeypatch, spec)
    slots = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    (work / "slots/0001-r1.json").unlink()
    invocation = work / driver.read(work / slots[0]["process"])["invocation"]
    if not host_validation_saved:
        (invocation / "host-validation.json").unlink()
    original = driver.files(work / "invocations")
    resumed = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert len(calls) == 4
    assert resumed[0]["judgment_completed"] is True
    assert resumed[0]["accepted_attempt"] == 1 and resumed[0]["verdict"] == slots[0]["verdict"]
    assert resumed[0]["process"] == slots[0]["process"] and resumed[0]["judgment"] == slots[0]["judgment"]
    assert resumed[1:] == slots[1:]
    retained = driver.files(work / "invocations")
    assert all(retained[name] == digest for name, digest in original.items())
    assert driver.read(invocation / "host-validation.json")["valid"] is True
    assert release(work, spec_path, resumed)["status"] == "READY"


def test_resume_cannot_replace_tampered_alias_or_spend_another_attempt(tmp_path, monkeypatch):
    work, spec, frozen, _ = checkpoint(tmp_path)
    calls = provider_replies(monkeypatch, spec)
    slots = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    (work / "slots/0001-r1.json").unlink()
    parsed = driver.read(work / slots[0]["judgment"])
    parsed["scenarios"][0]["checks"][0]["status"] = "FAIL"
    driver.write(work / slots[0]["judgment"], parsed)
    original = driver.files(work / "invocations")
    with pytest.raises(ValueError, match="Cached original response changed"):
        asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert len(calls) == 4 and driver.files(work / "invocations") == original
    assert not (work / "slots/0001-r1.json").exists()


def test_reviewed_game_copy_has_its_own_frozen_resume_identity(tmp_path, monkeypatch):
    work, spec, frozen, _ = checkpoint(tmp_path)
    calls = provider_replies(monkeypatch, spec)
    game_file = work / "game/index.html"
    game_file.write_text(game_file.read_text() + "\n<!-- reviewed inert bridge -->")
    with pytest.raises(ValueError, match="differs from frozen game"):
        asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert calls == []
    frozen["games"] = {"1": driver.files(work / "game")}
    slots = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert len(calls) == 4 and all(s["judgment_completed"] for s in slots)
    assert driver.read(work / "resume-identity.json")["game"] == frozen["games"]["1"]
    assert asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1))) == slots
    assert len(calls) == 4
    game_file.write_text(game_file.read_text() + "\n<!-- unreviewed change -->")
    with pytest.raises(ValueError, match="differs from frozen game"):
        asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert len(calls) == 4


def test_resume_keeps_rejected_attempt_and_does_not_reset_budget(tmp_path, monkeypatch):
    work, spec, frozen, _ = checkpoint(tmp_path)
    calls = provider_replies(monkeypatch, spec, malformed_first=True)
    asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    (work / "slots/0001-r1.json").unlink()
    original = driver.files(work / "invocations")
    resumed = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert len(calls) == 4 and resumed[0]["judgment_completed"] is False
    assert resumed[0]["accepted_attempt"] is None
    assert driver.files(work / "invocations") == original


@pytest.mark.parametrize("error_channel", ["runtime", "console"])
def test_all_missing_with_page_errors_still_writes_truthful_incomplete_result(
        tmp_path, monkeypatch, error_channel):
    work, spec, frozen, spec_path = checkpoint(tmp_path, runtime_errors=error_channel == "runtime")
    if error_channel == "console":
        runtime = driver.read(work / "runtime.json")
        runtime[0]["console_errors"] = ["Unattributed console error"]
        driver.write(work / "runtime.json", runtime)
    retained_runtime = (work / "runtime.json").read_bytes()
    calls = provider_replies(monkeypatch, spec, malformed_all=True)
    slots = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert len(calls) == 4 and all(not row["judgment_completed"] for row in slots)
    result = driver.read(work / "result.json")
    parent = result["results"][0]
    assert parent["scene_status"] == "UNKNOWN" and parent["judgments_completed"] is False
    assert (parent["required_case_count"], parent["completed_case_count"]) == (2, 0)
    assert parent["missing_case_ids"] == ["C1.a1/default", "C1.a2/default"]
    assert result["repeat_summary"]["missing_judgments"] == 4
    for row in parent["diagnostics"]:
        assert row["judgment_completed"] is False and row["unknown_reason"] == "missing_judgment"
        assert row["evidence_contract"]["admission_status"] == "diagnostic"
        assert row["unattributed_errors"][error_channel]
    fused = driver.read(work / "judgment.json")["scenarios"][0]
    assert not fused.get("runtime_errors") and not fused.get("console_error_attributions")
    assert (work / "runtime.json").read_bytes() == retained_runtime
    report = release(work, spec_path, slots)
    assert report["status"] == "REVIEW_REQUIRED" and report["result_status"] == "INCOMPLETE"
    assert asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1))) == slots
    assert len(calls) == 4


@pytest.mark.parametrize("defect", ["decisive", "evidence", "reason", "attribution", "provider_flag"])
def test_unjudged_host_path_cannot_admit_a_judgment_or_invent_error_attribution(tmp_path, defect):
    work, spec, _, _ = checkpoint(tmp_path, runtime_errors=True)
    plan = driver.Plan.model_validate(driver.read(work / "plan.json"))
    raw = verdict(spec)
    for check in raw["scenarios"][0]["checks"]:
        check.update(status="UNKNOWN", unknown_reason="missing_judgment", evidence_refs=[])
    check = raw["scenarios"][0]["checks"][0]
    if defect == "decisive":
        check["status"] = "PASS"
    elif defect == "evidence":
        check["evidence_refs"] = [{"kind": "state", "event_index": 1}]
    elif defect == "reason":
        check["unknown_reason"] = "insufficient_evidence"
    elif defect == "attribution":
        raw["scenarios"][0]["runtime_errors"] = [{
            "index": 0, "origin": "game", "reasoning": "Invented",
            "source_evidence": ["index.html:1"]}]
    else:
        raw["unjudged_scenarios"] = ["shot"]  # A provider cannot set the host argument.
    criteria = [{"id": row["id"], "description": row["text"]} for row in spec["input"]["rubrics"]]
    with pytest.raises(driver.InvalidAttempt):
        driver.aggregate_atomic(
            plan, raw, criteria, spec, driver.read(work / "runtime.json"), work,
            **({} if defect == "provider_flag" else {"unjudged_scenarios": ["shot"]}))


def test_unjudged_scene_preserves_later_own_judgment_and_prerequisite_exclusion(tmp_path):
    work, spec, frozen, _ = checkpoint(tmp_path, runtime_errors=True)
    plan = driver.read(work / "plan.json")
    first = plan["scenarios"][0]
    second = deepcopy(first)
    second.update(id="render", atomic_checks=first["atomic_checks"][1:])
    second["atomic_checks"][0]["prerequisites"] = [{"atom_id": "C1.a1", "case_id": "default"}]
    first["atomic_checks"] = first["atomic_checks"][:1]
    plan["scenarios"].append(second)
    runtime = driver.read(work / "runtime.json")
    runtime.append({**deepcopy(runtime[0]), "id": "render", "errors": []})
    driver.write(work / "plan.json", plan)
    driver.write(work / "runtime.json", runtime)
    slots = []
    for repeat in (1, 2):
        slots.append({"atom_id": "C1.a1", "case_id": "default", "repeat": repeat,
                      "verdict": "UNKNOWN", "judgment_completed": False})
        raw = verdict(spec)
        raw["scenarios"][0].update(id="render", checks=raw["scenarios"][0]["checks"][1:])
        path = f"render-{repeat}.json"
        driver.write(work / path, raw)
        slots.append({"atom_id": "C1.a2", "case_id": "default", "repeat": repeat,
                      "verdict": "PASS", "judgment_completed": True, "judgment": path})
    driver.build_result(work, spec, driver.Plan.model_validate(plan), runtime, slots,
                        frozen["manifest"]["policy"]["harness"])
    result = driver.read(work / "result.json")
    first, second = result["results"][0]["diagnostics"]
    assert first["status"] == "UNKNOWN" and first["judgment_completed"] is False
    assert first["unattributed_errors"]["runtime"] == ["Original game error"]
    assert second["status"] == "PASS" and second["judgment_completed"] is True
    assert second["score_status"] == "UNKNOWN" and second["score_exclusion_reason"] == "unmet_prerequisite"
    assert result["results"][0]["completed_case_count"] == 1
    assert result["repeat_summary"]["missing_judgments"] == 2


def test_complete_archive_source_inventory_reaches_release_and_is_checked_on_resume(tmp_path, monkeypatch):
    work, spec, frozen, spec_path = checkpoint(tmp_path)
    # Real game folders also contain non-web metadata; copytree retains it.
    for directory in ("source", "game"):
        (work / directory / "AGENTS.md").write_text("Original archive metadata.\n")
        (work / directory / "LICENSE").write_text("Original license.\n")
    frozen["sources"]["1"] = driver.files(work / "source")
    calls = provider_replies(monkeypatch, spec)
    slots = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert driver.read(work / "result.json")["source_sha256"] == driver.files(work / "source")
    report = release(work, spec_path, slots)
    assert report["status"] == "READY", report["failed_reasons"]
    assert len(calls) == 4
    assert asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1))) == slots
    assert len(calls) == 4
    (work / "source/LICENSE").write_text("Changed after capture.\n")
    with pytest.raises(ValueError, match="Frozen source changed"):
        asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert len(calls) == 4


def test_local_preflight_failure_is_recorded_once_and_siblings_continue(tmp_path, monkeypatch):
    work, _, frozen, spec_path = checkpoint(tmp_path)
    frozen["manifest"]["policy"]["max_attempts"] = 3
    invocations = []

    async def rejected(work, prompt, name, *args, **kwargs):
        invocations.append(name)
        raise driver.InvalidAttempt("source/evidence bundle exceeds the model input character budget")

    monkeypatch.setattr(driver, "invoke_json", rejected)
    slots = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert len(invocations) == 4
    assert all(not slot["judgment_completed"] for slot in slots)
    assert all("input character budget" in slot["preflight_error"] for slot in slots)
    assert not list(work.glob("*-request.json"))
    assert release(work, spec_path, slots)["result_status"] == "INCOMPLETE"
    assert asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1))) == slots
    assert len(invocations) == 4


def test_truncated_wire_stops_identical_retries_but_siblings_finish_and_resume_keeps_history(
        tmp_path, monkeypatch):
    import urllib.request

    work, spec, frozen, spec_path = checkpoint(tmp_path)
    frozen["manifest"]["policy"]["max_attempts"] = 3
    calls = provider_replies(monkeypatch, spec)
    original_reply = urllib.request.urlopen

    def reply(request, **kwargs):
        response = original_reply(request, **kwargs)
        if len(calls) != 1:
            return response
        payload = json.loads(response.read())
        payload["choices"][0].update(
            finish_reason="length", message={"content": "", "reasoning_content": "Incomplete reasoning"})
        payload["usage"] = {"prompt_tokens": 100, "completion_tokens": 32768, "total_tokens": 32868}
        return BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(urllib.request, "urlopen", reply)
    slots = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert len(calls) == 4
    assert [slot["judgment_completed"] for slot in slots] == [False, True, True, True]
    assert slots[0]["last_error_kind"] == "truncated"
    assert slots[0]["accepted_attempt"] is None
    assert not (work / "judgment-0001-r1-a2-request.json").exists()
    assert release(work, spec_path, slots)["result_status"] == "INCOMPLETE"
    retained = driver.files(work / "invocations")
    assert asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1))) == slots
    assert len(calls) == 4
    assert driver.files(work / "invocations") == retained

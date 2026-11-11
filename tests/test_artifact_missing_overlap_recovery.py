"""Same-candidate recovery reviews original claims and binds every withheld obligation."""
import asyncio
from copy import deepcopy

import pytest

from app.services.scene_advisory import prepare_missing_overlap_recovery, safe_subplan, validate_scene_audit
from app.services.scene_harness import InvalidAttempt, Plan
from scripts import run_artifact_validation as driver
from test_artifact_safe_subplan import acquire, advisory_checkpoint, advisory_setup
from test_artifact_validation import setup
from test_full_task_resume import judge, wire


def overlap(raw):
    raw["scenarios"][0].update(actions=[], missing_reason="Unverified builder claim")
    raw["unplannable"] = [{"atom_id": "C1.a1", "case_id": "case-1", "reason": "No route claimed"}]
    return raw


def recovery_fixture(setup, tmp_path):
    advisory_setup(setup, kind="measurement")
    overlap(setup[2])
    setup[3]["issues"] = []
    parent = tmp_path / "original"
    with pytest.raises(InvalidAttempt, match="budget exhausted"):
        acquire(setup, parent)
    assert len(setup[-2]) == 3 and not setup[-1]
    assert all(call.startswith(driver.BUILD_PROMPT) for call in setup[-2])
    origin = driver.attempt_directory(parent, 3)
    request = driver.read(origin / "request.json")
    binding = prepare_missing_overlap_recovery(
        Plan.model_validate(setup[2]), request["criteria"], setup[1])
    return parent, origin, request, binding


def recover(setup, work, origin, request, binding):
    return asyncio.run(driver._acquire_candidate(
        work, setup[1], setup[0], "index.html", setup[4], driver.Pool(10),
        reuse_from=origin,
        request_extras={key: request[key] for key in ("previous_candidate", "repair_feedback")},
        retain_safe_subplan=True, missing_overlap_recovery=binding))


def test_original_candidate_is_reviewed_before_projection_without_new_build_or_budget(
        setup, tmp_path, monkeypatch):
    parent, origin, request, binding = recovery_fixture(setup, tmp_path)
    before = driver.files(parent)
    target = tmp_path / "recovered"
    work = driver.attempt_directory(target, 3)
    for index in range(1, 4):
        driver.attempt_directory(target, index).mkdir(parents=True, exist_ok=True)
        driver.copy_evaluation_file(
            driver.attempt_directory(parent, index) / "candidate-failure.json",
            driver.attempt_directory(target, index) / "candidate-failure.json")
    driver.copy_evaluation_file(parent / "acquisition-attempts.json", target / "acquisition-attempts.json")
    monkeypatch.setattr(driver, "BUILD_PROMPT", driver.BUILD_PROMPT + "\nCurrent build protocol.\n")
    monkeypatch.setattr(driver, "AUDIT_PROMPT", driver.AUDIT_PROMPT + "\nCurrent independent audit.\n")
    recover(setup, work, origin, request, binding)
    assert len(setup[-2]) == 4 and setup[-1] == [work]
    assert not list(work.glob("build-*-attempt.json")) and not (work / "stage-retry-budgets").exists()
    assert (work / "candidate.json").read_bytes() == (origin / "candidate.json").read_bytes()
    original = Plan.model_validate(driver.read(origin / "candidate.json")).model_dump(mode="json")
    identity = driver.read(work / "review-identity.json")
    assert identity["prompt"].startswith(driver.AUDIT_PROMPT)
    assert identity["inputs"]["plan.json"] == original
    assert len(original["scenarios"]) == 2 and len(original["unplannable"]) == 1
    assert [s["id"] for s in driver.read(work / "plan.json")["scenarios"]] == ["shot"]
    assert driver.read(work / "blocked-adapter.json")["missing_overlap_recovery"] == binding
    blocked = driver.advisory_blocked_cases(work)
    assert len(blocked) == 1 and blocked[0]["cause"] == "evaluator_error"
    assert driver.stage_history(work, "review")[1] == setup[3]
    assert driver.acquisition_history(target) == driver.acquisition_history(parent)
    recover(setup, work, origin, request, binding)
    assert len(setup[-2]) == 4 and setup[-1] == [work]
    assert driver.files(parent) == before


def test_bad_named_binding_stops_before_independent_review(setup, tmp_path):
    _, origin, request, binding = recovery_fixture(setup, tmp_path)
    binding["candidate_plan_sha256"] = "0" * 64
    with pytest.raises(driver.IntegrityError, match="differs from the original"):
        recover(setup, tmp_path / "recovered", origin, request, binding)
    assert len(setup[-2]) == 3 and not setup[-1]


def recovery_checkpoint(tmp_path):
    work, spec, frozen = advisory_checkpoint(tmp_path)
    original = Plan.model_validate(overlap(driver.read(work / "candidate-plan.json")))
    request = driver.read(work / "request.json")
    binding = prepare_missing_overlap_recovery(original, request["criteria"], spec)
    audit = validate_scene_audit(driver.read(work / "review.json"), original)
    safe, blocked = safe_subplan(original, audit, missing_overlap_recovery=binding)
    for name, value in {
        "candidate.json": original.model_dump(mode="json"),
        "candidate-plan.json": original.model_dump(mode="json"), "plan.json": safe.model_dump(mode="json"),
        "blocked-adapter.json": {"cause": "evaluator_error", "cases": blocked,
                                 "missing_overlap_recovery": binding},
    }.items():
        driver.write(work / name, value)
    return work, spec, frozen


def test_replayed_recovery_judges_only_safe_case_and_preserves_denominator(tmp_path, monkeypatch):
    work, spec, frozen = recovery_checkpoint(tmp_path)
    calls, _ = wire(monkeypatch, spec, {})
    slots = judge(work, frozen)
    assert len(slots) == len(calls) == 2
    result = driver.read(work / "result.json")["results"][0]
    assert (result["required_case_count"], result["completed_case_count"]) == (2, 1)
    blocked = [row for row in result["diagnostics"] if row["status"] == "BLOCKED_ADAPTER"]
    assert len(blocked) == 1 and blocked[0]["cause"] == "evaluator_error"
    assert blocked[0]["judgment_completed"] is False
    assert result["scene_status"] == "EVALUATION_BLOCKED"
    assert judge(work, frozen) == slots and len(calls) == 2


@pytest.mark.parametrize("change", ["missing", "hash", "scene", "ledger", "original", "audit"])
def test_replay_rejects_tampered_recovery_before_judgment(tmp_path, monkeypatch, change):
    work, spec, frozen = recovery_checkpoint(tmp_path)
    calls, _ = wire(monkeypatch, spec, {})
    ledger = deepcopy(driver.read(work / "blocked-adapter.json"))
    if change == "missing":
        ledger.pop("missing_overlap_recovery")
    elif change == "hash":
        ledger["missing_overlap_recovery"]["candidate_plan_sha256"] = "0" * 64
    elif change == "scene":
        ledger["missing_overlap_recovery"]["scenario_ids"] = ["shot"]
    elif change == "ledger":
        ledger["cases"] = []
    elif change == "original":
        raw = driver.read(work / "candidate-plan.json")
        raw["summary"] += " changed"
        driver.write(work / "candidate-plan.json", raw)
    else:
        audit = driver.read(work / "review.json")
        audit["checked_scenario_ids"] = ["shot"]
        driver.write(work / "review.json", audit)
    driver.write(work / "blocked-adapter.json", ledger)
    with pytest.raises((ValueError, InvalidAttempt)):
        judge(work, frozen)
    assert not calls

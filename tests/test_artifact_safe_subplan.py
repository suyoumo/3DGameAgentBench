"""Offline safe-subplan acquisition, accounting and immutable recovery checks."""
import asyncio
import shutil

import pytest

from app.services.scene_advisory import safe_subplan, validate_scene_audit
from app.services.scene_harness import InvalidAttempt, Plan
from app.services.scene_syntax import check_inserted_javascript
from scripts import run_artifact_validation as driver
from test_artifact_validation import setup
from test_full_task_evaluation import checkpoint
from test_full_task_resume import judge, wire
from test_scene_advisory import two_scene_spec


def advisory_setup(setup, *, kind="adapter", bridge="inert", dependency=False):
    source, spec, candidate, review, policy, calls, captures = setup
    original, plan = two_scene_spec()
    original = driver.project_parent(original, "C1", "a" * 64)
    spec.clear()
    spec.update(original)
    insertions = candidate["insertions"]
    candidate.clear()
    candidate.update(plan.model_dump(mode="json"))
    candidate["insertions"] = insertions
    candidate["scenarios"][1]["id"] = "shot"
    if dependency:
        candidate["scenarios"][1]["atomic_checks"][0]["prerequisites"] = [
            {"atom_id": "C1.a1", "case_id": "case-1"}]
    review.clear()
    review.update(checked_scenario_ids=["first", "shot"], bridge_safety=bridge,
                  bridge_reason="Inspected shared bridge",
                  issues=[{"kind": kind, "scenario_ids": ["first"],
                           "reason": "Wrong native target binding"}])
    return setup


def acquire(setup, work, **kwargs):
    return asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", setup[4],
                                      driver.Pool(10), **kwargs))


def test_first_candidate_captures_safe_sibling_and_retains_full_audit(setup, tmp_path):
    advisory_setup(setup)
    source = driver.files(setup[0])
    work = tmp_path / "run"
    selected = acquire(setup, work)
    assert selected == work
    assert len(setup[-2]) == 2 and setup[-1] == [selected]
    assert len(driver.read(selected / "candidate-plan.json")["scenarios"]) == 2
    assert [s["id"] for s in driver.read(selected / "plan.json")["scenarios"]] == ["shot"]
    assert len(driver.advisory_blocked_cases(selected)) == 1
    assert driver.read(selected / "review.json") == setup[3]
    assert len(driver.read(work / "acquisition-attempts.json")["attempts"]) == 1
    driver.verify_capture_receipt(selected, driver.read(selected / "capture-completed.json"))
    identity = driver.read(selected / "review-identity.json")
    assert identity["inputs"]["plan.json"] == driver.read(selected / "candidate-plan.json")
    assert driver.files(setup[0]) == source
    assert acquire(setup, work) == selected
    assert len(setup[-2]) == 2 and setup[-1] == [selected]


@pytest.mark.parametrize("bridge,dependency", [("unsafe", False), ("uncertain", False), ("inert", True)])
def test_global_bridge_and_necessary_dependency_never_execute(setup, tmp_path, bridge, dependency):
    advisory_setup(setup, bridge=bridge, dependency=dependency)
    selected = acquire(setup, tmp_path / "run")
    assert selected == tmp_path / "run/acquisition-attempts/003"
    assert len(setup[-2]) == 6
    plan = driver.read(selected / "plan.json")
    assert not plan["scenarios"] and not setup[-1]
    assert len(driver.advisory_blocked_cases(selected)) == 2
    assert driver.read(selected / "runtime.json") == []
    if bridge != "inert":
        assert not plan["insertions"]
        assert driver.files(selected / "game") == driver.files(selected / "source")


def test_safe_missing_hint_alone_does_not_skip_bounded_repairs(setup, tmp_path):
    advisory_setup(setup)
    setup[2]["scenarios"][1].update(actions=[], missing_reason="No source implementation")
    selected = acquire(setup, tmp_path / "run")
    assert selected == tmp_path / "run/acquisition-attempts/003"
    assert len(setup[-2]) == 6
    assert len(driver.advisory_blocked_cases(selected)) == 1
    assert driver.read(selected / "plan.json")["scenarios"][0]["missing_reason"]


@pytest.mark.parametrize("kind", ["measurement", "specification"])
def test_non_adapter_findings_keep_every_scene(setup, tmp_path, kind):
    advisory_setup(setup, kind=kind)
    selected = acquire(setup, tmp_path / "run")
    assert len(driver.read(selected / "plan.json")["scenarios"]) == 2
    assert driver.advisory_blocked_cases(selected) == []
    assert len(setup[-2]) == 2 and setup[-1] == [selected]


def advisory_checkpoint(tmp_path, *, bridge="inert"):
    work, _, frozen, spec_path = checkpoint(tmp_path)
    spec, original = two_scene_spec()
    raw = original.model_dump(mode="json")
    raw["scenarios"][1]["id"] = "shot"
    original = Plan.model_validate(raw)
    audit = validate_scene_audit({
        "checked_scenario_ids": ["first", "shot"], "bridge_safety": bridge,
        "bridge_reason": "Inspected shared bridge", "issues": [
            {"kind": "adapter", "scenario_ids": ["first"], "reason": "Wrong target"}]}, original)
    safe, blocked = safe_subplan(original, audit)
    request = driver.read(work / "request.json")
    request.update(rubric_specification=spec,
                   criteria=[{"id": "C1", "description": spec["input"]["rubrics"][0]["text"], "weight": 3}])
    for name, value in {
        "request.json": request, "candidate.json": original.model_dump(mode="json"),
        "candidate-plan.json": original.model_dump(mode="json"), "plan.json": safe.model_dump(mode="json"),
        "review.json": audit.model_dump(mode="json"),
        "blocked-adapter.json": {"cause": "evaluator_error", "cases": blocked},
    }.items():
        driver.write(work / name, value)
    if not safe.scenarios:
        driver.write(work / "runtime.json", [])
    return work, spec, frozen


@pytest.mark.parametrize("bridge", ["inert", "unsafe", "uncertain"])
def test_blocked_cases_keep_denominator_and_are_never_judged(tmp_path, monkeypatch, bridge):
    work, spec, frozen = advisory_checkpoint(tmp_path, bridge=bridge)
    calls, _ = wire(monkeypatch, spec, {})
    slots = judge(work, frozen)
    expected = 2 if bridge == "inert" else 0
    assert len(calls) == len(slots) == expected
    assert all(s["judgment_completed"] for s in slots)
    result = driver.read(work / "result.json")["results"][0]
    assert result["required_case_count"] == 2
    assert result["completed_case_count"] == expected // 2
    assert result["judgments_completed"] is False
    blocked = [d for d in result["diagnostics"] if d["status"] == "BLOCKED_ADAPTER"]
    assert len(blocked) == 2 - expected // 2
    assert all(d["cause"] == "evaluator_error" and not d["judgment_completed"] for d in blocked)
    assert result["scene_status"] == "EVALUATION_BLOCKED"
    assert result["evidence_type"] == "adapter_withheld"
    status = driver.read(work / "resume-status.json")
    assert status["status"] == "NEEDS_ATTENTION"
    identity = driver.read(work / "resume-identity.json")
    assert all(name in identity["inputs"] for name in ("candidate-plan.json", "blocked-adapter.json"))
    assert judge(work, frozen) == slots
    assert len(calls) == expected


@pytest.mark.parametrize("changed", [
    "candidate-plan.json", "candidate.json", "blocked-adapter.json", "plan.json", "review.json", "missing_pair",
])
def test_judgment_resume_rejects_changed_projection_before_calls(tmp_path, monkeypatch, changed):
    work, spec, frozen = advisory_checkpoint(tmp_path)
    calls, _ = wire(monkeypatch, spec, {})
    judge(work, frozen)
    if changed == "missing_pair":
        (work / "blocked-adapter.json").unlink()
    else:
        value = driver.read(work / changed)
        if changed in {"candidate-plan.json", "candidate.json", "plan.json"}:
            value["scenarios"][0]["goal"] += " altered"
        elif changed == "blocked-adapter.json":
            value["cases"][0]["reason"] += " altered"
        else:
            value["issues"][0]["reason"] += " altered"
        driver.write(work / changed, value)
    with pytest.raises((ValueError, InvalidAttempt)):
        judge(work, frozen)
    assert len(calls) == 2


@pytest.mark.parametrize("legacy_repairs", [False, True])
def test_capture_reuse_binds_original_plan_and_ledger_without_new_calls(
        setup, tmp_path, monkeypatch, legacy_repairs):
    advisory_setup(setup)
    origin = tmp_path / "original"
    if legacy_repairs:
        actual_safe = driver.safe_subplan
        projections = 0

        def legacy_projection(*args, **kwargs):
            nonlocal projections
            projections += 1
            if projections < 3:
                raise InvalidAttempt("Advisory adapter repair required")
            return actual_safe(*args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(driver, "safe_subplan", legacy_projection)
            old = acquire(setup, origin)
        assert old == origin / "acquisition-attempts/003"
    else:
        old = acquire(setup, origin)
        assert old == origin
    driver.verify_capture_receipt(old, driver.read(old / "capture-completed.json"))
    before = driver.files(origin)

    async def forbidden(*args, **kwargs):
        pytest.fail("Verified safe capture must be reused without API or browser calls")

    monkeypatch.setattr(driver, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    work = acquire(setup, tmp_path / "reused", reuse_from=origin)
    assert driver.advisory_input_hashes(work) == driver.advisory_input_hashes(old)
    assert driver.read(work / "capture-reuse.json")["origin"] == str(old.resolve())
    assert driver.files(origin) == before
    assert driver.read(work / "review-identity.json")["inputs"]["plan.json"] == driver.read(
        work / "candidate-plan.json")
    driver.verify_capture_receipt(work, driver.read(work / "capture-completed.json"))
    assert len(setup[-2]) == (6 if legacy_repairs else 2) and setup[-1] == [old]


@pytest.mark.parametrize("kind", ["adapter", "measurement"])
def test_completed_archive_keeps_original_prompts_after_protocol_change(setup, tmp_path, monkeypatch, kind):
    advisory_setup(setup, kind=kind)
    origin = tmp_path / "original"
    selected = acquire(setup, origin)
    old_identities = {stage: driver.read(selected / f"{stage}-identity.json") for stage in ("build", "review")}
    if kind == "measurement":
        # This is also the legacy advisory capture format: no filtered plan or
        # blocked-case ledger exists when the complete reviewed plan is safe.
        assert driver.advisory_input_hashes(selected) == {}
    before = driver.files(origin)
    monkeypatch.setattr(driver, "BUILD_PROMPT", driver.BUILD_PROMPT + "\nUpdated builder protocol.\n")
    monkeypatch.setattr(driver, "AUDIT_PROMPT", driver.AUDIT_PROMPT + "\nUpdated audit protocol.\n")

    async def forbidden(*args, **kwargs):
        pytest.fail("Protocol retention may reuse only verified original responses")

    monkeypatch.setattr(driver, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    target = tmp_path / "migrated"
    work = acquire(setup, target, reuse_from=origin)
    for stage, original in old_identities.items():
        identity = driver.read(work / f"{stage}-identity.json")
        receipt = driver.read(work / f"{stage}-protocol-reuse.json")
        assert identity["prompt"] == original["prompt"]
        assert receipt["retained_prompt_sha256"] != receipt["current_prompt_sha256"]
        assert receipt["original_identity_sha256"] == driver.file_sha256(selected / f"{stage}-identity.json")
        assert driver.stage_history(work, stage)[1] is not None
    assert acquire(setup, target) == work
    assert driver.files(origin) == before
    assert len(setup[-2]) == 2 and setup[-1] == [selected]


def test_incomplete_archive_cannot_adopt_old_prompt_to_dispatch(setup, tmp_path, monkeypatch):
    origin = tmp_path / "incomplete"
    acquire(setup, origin)
    # Retained build/review responses alone do not grant protocol migration to
    # an arbitrary failed or interrupted capture.
    (origin / "capture-completed.json").unlink()
    (origin / "acquisition-attempts.json").unlink()
    monkeypatch.setattr(driver, "BUILD_PROMPT", driver.BUILD_PROMPT + "\nUpdated builder protocol.\n")

    async def forbidden(*args, **kwargs):
        pytest.fail("Old partial work cannot dispatch using a retained planning protocol")

    monkeypatch.setattr(driver, "invoke_json", forbidden)
    with pytest.raises(driver.IntegrityError, match="prompt"):
        acquire(setup, tmp_path / "rejected", reuse_from=origin)
    assert len(setup[-2]) == 2


def test_old_exhausted_last_candidate_recovers_only_from_retained_responses(setup, tmp_path, monkeypatch):
    advisory_setup(setup)
    actual_safe = driver.safe_subplan

    def legacy_rejection(*args):
        raise InvalidAttempt("Advisory adapter rejection; partial safe-subplan judging is not supported")

    monkeypatch.setattr(driver, "safe_subplan", legacy_rejection)
    origin = tmp_path / "legacy"
    with pytest.raises(InvalidAttempt, match="budget exhausted"):
        acquire(setup, origin)
    assert len(setup[-2]) == 6 and not setup[-1]
    before = driver.files(origin)
    monkeypatch.setattr(driver, "safe_subplan", actual_safe)
    monkeypatch.setattr(driver, "BUILD_PROMPT", driver.BUILD_PROMPT + "\nUpdated builder protocol.\n")
    monkeypatch.setattr(driver, "AUDIT_PROMPT", driver.AUDIT_PROMPT + "\nUpdated audit protocol.\n")

    async def forbidden(*args, **kwargs):
        pytest.fail("Exhausted candidate recovery must not replenish provider budget")

    monkeypatch.setattr(driver, "invoke_json", forbidden)
    work = acquire(setup, tmp_path / "recovered", reuse_from=origin)
    assert len(driver.advisory_blocked_cases(work)) == 1
    ledger = driver.read(tmp_path / "recovered/acquisition-attempts.json")
    assert len(ledger["attempts"]) == 3 and ledger["attempts"][-1]["status"] == "completed"
    assert len(setup[-2]) == 6 and setup[-1] == [work]
    assert driver.files(origin) == before
    assert (work / "build-protocol-reuse.json").exists()
    assert (work / "review-protocol-reuse.json").exists()


@pytest.mark.parametrize("defect", ["anchor", "syntax", "path"])
def test_invalid_local_adapter_consumes_candidate_before_paid_review(setup, tmp_path, monkeypatch, defect):
    source, _, plan, _, _, calls, captures = setup
    original = driver.files(source)
    if defect == "anchor":
        plan["insertions"][0]["before"] = "missing insertion anchor"
    elif defect == "path":
        plan["insertions"][0]["path"] = "../outside.js"
    else:
        if not shutil.which("node"):
            pytest.skip("Node parser unavailable")
        plan["insertions"][0]["code"] = "const broken = ;"
    monkeypatch.setattr(driver, "check_inserted_javascript", check_inserted_javascript)
    work = tmp_path / "run"
    with pytest.raises(InvalidAttempt, match="budget exhausted"):
        acquire(setup, work)
    assert len(calls) == 3 and all(call.startswith(driver.BUILD_PROMPT) for call in calls)
    assert not captures and driver.files(source) == original
    ledger = driver.read(work / "acquisition-attempts.json")
    assert len(ledger["attempts"]) == 3
    for index in range(1, 4):
        candidate_work = driver.attempt_directory(work, index)
        assert driver.read(candidate_work / "candidate-failure.json")["phase"] in {
            "adapter", "schema_or_coverage"}
        assert not (candidate_work / "review-identity.json").exists()


def test_local_preflight_and_final_capture_both_parse_without_executing(setup, tmp_path, monkeypatch):
    if not shutil.which("node"):
        pytest.skip("Node parser unavailable")
    source, _, plan, _, _, _, captures = setup
    marker = tmp_path / "must-not-exist"
    plan["insertions"][0]["code"] = f"require('node:fs').writeFileSync({str(marker)!r}, 'executed');"
    monkeypatch.setattr(driver, "check_inserted_javascript", check_inserted_javascript)
    work = acquire(setup, tmp_path / "run")
    assert not marker.exists()
    assert captures == [work]
    assert driver.read(work / "adapter-preflight.json")["status"] == "checked"
    assert driver.read(work / "adapter-syntax.json")["status"] == "checked"

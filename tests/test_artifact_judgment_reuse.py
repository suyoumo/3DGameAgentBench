"""Migration keeps real provider receipts and does not refill attempts."""
from copy import deepcopy
import hashlib
import shutil

import pytest

from app.services.atomic_scene import (
    BUILD_RULES, EVIDENCE_CAPABILITIES, JUDGE_PROMPT, JUDGE_PROMPT_VERSIONS,
    LEGACY_JUDGE_PROMPT, REVIEW_RULES,
)
from scripts import artifact_judgment_reuse as reuse
from scripts import run_full_task_evaluation as driver
from test_full_task_evaluation import checkpoint, provider_replies
from test_full_task_resume import judge, wire


def destination(tmp_path, origin):
    work = tmp_path / "migrated"
    work.mkdir()
    for name in ("source", "game", "screenshots"):
        shutil.copytree(origin / name, work / name)
    for name in ("request.json", "plan.json", "runtime.json", "review.json", "interventions.json"):
        shutil.copyfile(origin / name, work / name)
    return work


def safe_subplan_destination(tmp_path, origin):
    work = destination(tmp_path, origin)
    for name in ("candidate.json", "candidate-plan.json", "blocked-adapter.json"):
        shutil.copyfile(origin / name, work / name)
    return work


PREBUILT_INPUTS = (
    "candidate.json", "prebuilt-candidate.json",
    "prebuilt-provenance/000-provenance.json", "judgment-gate.json",
)


def add_prebuilt_identity_inputs(work):
    driver.write(work / "candidate.json", driver.read(work / "plan.json"))
    driver.write(work / "prebuilt-candidate.json", {"schema": "artifact-prebuilt-candidate/v1"})
    driver.write(work / "prebuilt-provenance/000-provenance.json", {"builder": "offline-prebuilt"})
    driver.write(work / "judgment-gate.json", {"ready": True})


def prebuilt_destination(tmp_path, origin):
    work = destination(tmp_path, origin)
    for name in PREBUILT_INPUTS:
        target = work / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(origin / name, target)
    return work


@pytest.mark.parametrize("prebuilt", [False, True])
def test_prebuilt_identity_fields_migrate_without_new_calls(tmp_path, monkeypatch, prebuilt):
    old, spec, frozen, _ = checkpoint(tmp_path)
    if prebuilt:
        add_prebuilt_identity_inputs(old)
    calls = provider_replies(monkeypatch, spec)
    slots = judge(old, frozen)
    work = prebuilt_destination(tmp_path, old) if prebuilt else destination(tmp_path, old)
    receipt = reuse.migrate_judgments(work, old, frozen)
    inputs = receipt["current_identity"]["inputs"]
    if prebuilt:
        assert {name: inputs[name] for name in PREBUILT_INPUTS} == {
            name: driver.file_sha256(old / name) for name in PREBUILT_INPUTS}
    else:
        assert not set(PREBUILT_INPUTS) & inputs.keys()
    assert judge(work, frozen) == slots
    assert len(calls) == 4
    assert not (work / "build-identity.json").exists()


@pytest.mark.parametrize("changed", PREBUILT_INPUTS)
def test_prebuilt_input_change_is_rejected_before_import(tmp_path, monkeypatch, changed):
    old, spec, frozen, _ = checkpoint(tmp_path)
    add_prebuilt_identity_inputs(old)
    calls = provider_replies(monkeypatch, spec)
    judge(old, frozen)
    work = prebuilt_destination(tmp_path, old)
    value = driver.read(work / changed)
    value["changed"] = True
    driver.write(work / changed, value)
    with pytest.raises(ValueError, match="Judgment migration changed evidence or judge conditions"):
        reuse.migrate_judgments(work, old, frozen)
    assert len(calls) == 4
    assert not (work / "judgment-migration.json").exists()
    assert not (work / "resume-identity.json").exists()


@pytest.mark.parametrize("bound", [False, True])
def test_actor_binding_identity_migrates_without_new_calls(tmp_path, monkeypatch, bound):
    old, spec, frozen, _ = checkpoint(tmp_path)
    if bound:
        driver.write(old / "actor-binding.json", {"changes": [{"host_harness": "gpt-test"}]})
    calls = provider_replies(monkeypatch, spec)
    slots = judge(old, frozen)
    work = destination(tmp_path, old)
    if bound:
        shutil.copyfile(old / "actor-binding.json", work / "actor-binding.json")
    receipt = reuse.migrate_judgments(work, old, frozen)
    expected = driver.file_sha256(old / "actor-binding.json") if bound else None
    assert receipt["current_identity"]["inputs"].get("actor-binding.json") == expected
    assert judge(work, frozen) == slots
    assert len(calls) == 4


def test_actor_binding_change_is_rejected_before_import(tmp_path, monkeypatch):
    old, spec, frozen, _ = checkpoint(tmp_path)
    driver.write(old / "actor-binding.json", {"changes": [{"host_harness": "gpt-test"}]})
    calls = provider_replies(monkeypatch, spec)
    judge(old, frozen)
    work = destination(tmp_path, old)
    shutil.copyfile(old / "actor-binding.json", work / "actor-binding.json")
    driver.write(work / "actor-binding.json", {"changes": [{"host_harness": "changed"}]})
    with pytest.raises(ValueError, match="Judgment migration changed evidence or judge conditions"):
        reuse.migrate_judgments(work, old, frozen)
    assert len(calls) == 4
    assert not (work / "judgment-migration.json").exists()
    assert not (work / "resume-identity.json").exists()


def test_static_temporal_prompt_keeps_exact_legacy_protocol_and_shared_boundary():
    assert hashlib.sha256(LEGACY_JUDGE_PROMPT.encode()).hexdigest() == (
        "43326d3442f2dbea47849a2c29e96a14daba760dd894395366d9ee08f25ef06c")
    assert len(JUDGE_PROMPT_VERSIONS) == 3
    assert JUDGE_PROMPT_VERSIONS[0] == JUDGE_PROMPT
    assert hashlib.sha256(JUDGE_PROMPT_VERSIONS[1].encode()).hexdigest() == (
        "557ee67b6f73fe786c6b62de022db6b176fd1eb1bf2cf7c70cccb3132f0dea62")
    assert JUDGE_PROMPT_VERSIONS[-1] == LEGACY_JUDGE_PROMPT
    assert JUDGE_PROMPT != LEGACY_JUDGE_PROMPT
    for prompt in (BUILD_RULES, REVIEW_RULES, JUDGE_PROMPT):
        assert EVIDENCE_CAPABILITIES in prompt
        assert "with a source/code-only selected evidence route" in prompt
        assert "static_fact cannot override text requiring actual runtime behavior" in prompt
        assert "Source-only checks must be non-temporal" not in prompt
    assert "For a runtime temporal/throughout PASS" in JUDGE_PROMPT
    assert "For runtime evidence obligations, when atom.template.throughout" in JUDGE_PROMPT
    # The terminal-outcome FAIL rule belongs to the current prompt only: adding it to the shared
    # body would silently rewrite both frozen historical versions.
    assert "A frozen contract that requires a terminal outcome" in JUDGE_PROMPT
    for historical in JUDGE_PROMPT_VERSIONS[1:]:
        assert "A frozen contract that requires a terminal outcome" not in historical


@pytest.mark.parametrize("prompt", JUDGE_PROMPT_VERSIONS, ids=("current", "pre_case_polarity", "legacy"))
def test_exact_current_and_legacy_judge_protocols_migrate_without_new_calls(
        tmp_path, monkeypatch, prompt):
    old, spec, frozen, _ = checkpoint(tmp_path)
    monkeypatch.setattr(driver, "JUDGE_PROMPT", prompt)
    calls = provider_replies(monkeypatch, spec)
    slots = judge(old, frozen)
    original = driver.files(old)
    work = destination(tmp_path, old)
    monkeypatch.setattr(driver, "JUDGE_PROMPT", JUDGE_PROMPT)
    receipt = reuse.migrate_judgments(work, old, frozen)
    assert receipt["copied_files"]
    assert judge(work, frozen) == slots
    assert len(calls) == 4
    assert driver.files(old) == original


@pytest.mark.parametrize("prompt", [
    LEGACY_JUDGE_PROMPT.replace("not edit files or execute tests.", "edit files and execute tests."),
    LEGACY_JUDGE_PROMPT.split("\n", 1)[0] + "\nArbitrary replacement instructions.\n",
])
def test_valid_receipts_with_unrecognized_prompt_versions_cannot_migrate(
        tmp_path, monkeypatch, prompt):
    old, spec, frozen, _ = checkpoint(tmp_path)
    monkeypatch.setattr(driver, "JUDGE_PROMPT", prompt)
    calls = provider_replies(monkeypatch, spec)
    judge(old, frozen)
    work = destination(tmp_path, old)
    with pytest.raises(ValueError, match="prompt or aliases changed"):
        reuse.migrate_judgments(work, old, frozen)
    assert len(calls) == 4
    assert not (work / "judgment-migration.json").exists()


def test_safe_subplan_votes_migrate_with_original_plan_and_full_denominator(tmp_path, monkeypatch):
    from test_artifact_safe_subplan import advisory_checkpoint

    old, spec, frozen = advisory_checkpoint(tmp_path)
    calls, _ = wire(monkeypatch, spec, {})
    slots = judge(old, frozen)
    before = driver.files(old)
    work = safe_subplan_destination(tmp_path, old)
    receipt = reuse.migrate_judgments(work, old, frozen)
    for name in ("candidate-plan.json", "blocked-adapter.json"):
        assert receipt["current_identity"]["inputs"][name] == driver.file_sha256(old / name)
    assert judge(work, frozen) == slots
    assert len(calls) == 2 and len(slots) == 2
    result = driver.read(work / "result.json")["results"][0]
    assert (result["required_case_count"], result["completed_case_count"]) == (2, 1)
    assert result["judgments_completed"] is False
    assert result["scene_status"] == "EVALUATION_BLOCKED"
    assert driver.read(work / "resume-status.json")["status"] == "NEEDS_ATTENTION"
    assert driver.files(old) == before


@pytest.mark.parametrize("name", ["candidate-plan.json", "blocked-adapter.json"])
def test_safe_subplan_migration_rejects_changed_projection_before_import(tmp_path, monkeypatch, name):
    from test_artifact_safe_subplan import advisory_checkpoint

    old, spec, frozen = advisory_checkpoint(tmp_path)
    calls, _ = wire(monkeypatch, spec, {})
    judge(old, frozen)
    work = safe_subplan_destination(tmp_path, old)
    changed = driver.read(work / name)
    if name == "candidate-plan.json":
        changed["scenarios"][0]["goal"] += " changed"
    else:
        changed["cases"][0]["reason"] += " changed"
    driver.write(work / name, changed)
    with pytest.raises(ValueError, match="advisory|Advisory"):
        reuse.migrate_judgments(work, old, frozen)
    assert len(calls) == 2
    assert not (work / "judgment-migration.json").exists()
    assert not (work / "resume-identity.json").exists()


def test_migrated_completed_votes_revalidate_with_no_new_api_calls(tmp_path, monkeypatch):
    old, spec, frozen, _ = checkpoint(tmp_path)
    calls = provider_replies(monkeypatch, spec)
    slots = judge(old, frozen)
    original = driver.files(old)
    work = destination(tmp_path, old)
    current = deepcopy(frozen)
    current["evaluator_code_sha256"] = "b" * 64
    monkeypatch.setattr(driver, "evaluator_fingerprint", lambda: ({}, "b" * 64))
    receipt = reuse.migrate_judgments(work, old, current)
    assert receipt["original_identity"]["evaluator"] != receipt["current_identity"]["evaluator"]
    assert judge(work, current) == slots
    assert len(calls) == 4
    assert reuse.migrate_judgments(work, old, current) == receipt
    assert driver.files(old) == original


def test_migration_keeps_failed_attempts_and_explicit_retry_only(tmp_path, monkeypatch):
    old, spec, frozen, _ = checkpoint(tmp_path)
    calls = provider_replies(monkeypatch, spec, malformed_first=True)
    slots = judge(old, frozen)
    assert not slots[0]["judgment_completed"]
    work = destination(tmp_path, old)
    reuse.migrate_judgments(work, old, frozen)
    assert judge(work, frozen) == slots
    assert len(calls) == 4
    assert driver.read(work / "slots/0001-r1.json")["attempt_limit"] == 1
    assert (work / "judgment-0001-r1-a1-request.json").read_bytes() == (
        old / "judgment-0001-r1-a1-request.json").read_bytes()


@pytest.mark.parametrize("recovered", [False, True])
def test_recursive_migration_keeps_receipts_budgets_and_origin_history(
        tmp_path, monkeypatch, recovered):
    origin, spec, frozen, _ = checkpoint(tmp_path)
    outcomes = {"judgment-0001-r1-a1": "NOT_A_STATUS"}
    if not recovered:
        outcomes["judgment-0001-r1-a2"] = "NOT_A_STATUS"
    calls, _ = wire(monkeypatch, spec, outcomes)
    assert not judge(origin, frozen)[0]["judgment_completed"]
    slots = judge(origin, frozen, retry_failed="bounded", extra_attempts=1)
    assert slots[0]["judgment_completed"] is recovered
    assert slots[0]["attempt_limit"] == 2
    assert len(calls) == 5
    copied = None
    for version in ("b", "c"):
        before = driver.files(origin)
        generation = tmp_path / version
        generation.mkdir()
        work = destination(generation, origin)
        current = deepcopy(frozen)
        current["evaluator_code_sha256"] = version * 64
        monkeypatch.setattr(driver, "evaluator_fingerprint", lambda: ({}, version * 64))
        receipt = reuse.migrate_judgments(work, origin, current)
        assert receipt["origin"] == str(origin.resolve())
        assert "judgment-migration-pending.json" not in receipt["copied_files"]
        assert "judgment-migration.json" not in receipt["copied_files"]
        if copied is None:
            copied = receipt["copied_files"]
            assert any(name.startswith("slot-history/") for name in copied)
            assert "retry-budgets/bounded.json" in copied
        else:
            assert receipt["copied_files"] == copied
        assert judge(work, current, retry_failed="bounded", extra_attempts=1) == slots
        assert len(calls) == 5
        assert all(driver.file_sha256(work / name) == digest for name, digest in copied.items())
        assert driver.read(work / "judgment-migration-pending.json") == receipt
        assert reuse.migrate_judgments(work, origin, current) == receipt
        assert driver.files(origin) == before
        origin = work


@pytest.mark.parametrize("changed", ["source", "screenshots", "request", "parsed", "parameters"])
def test_migration_rejects_changed_evidence_and_judge_before_import(
        tmp_path, monkeypatch, changed):
    old, spec, frozen, _ = checkpoint(tmp_path)
    calls = provider_replies(monkeypatch, spec)
    judge(old, frozen)
    work = destination(tmp_path, old)
    if changed in {"source", "screenshots"}:
        path = next(p for p in (work / changed).rglob("*") if p.is_file())
        path.write_bytes(path.read_bytes() + b"changed")
    elif changed == "request":
        value = driver.read(work / "request.json")
        value["changed"] = True
        driver.write(work / "request.json", value)
    elif changed == "parsed":
        value = driver.read(old / "judgment-0001-r1-a1-parsed.json")
        value["changed"] = True
        driver.write(old / "judgment-0001-r1-a1-parsed.json", value)
    else:
        monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "12345")
    with pytest.raises(ValueError):
        reuse.migrate_judgments(work, old, frozen)
    assert len(calls) == 4
    assert not (work / "judgment-migration.json").exists()
    assert not (work / "resume-identity.json").exists()


def test_orphaned_successful_response_is_recovered_without_resending(tmp_path, monkeypatch):
    old, spec, frozen, _ = checkpoint(tmp_path)
    calls = provider_replies(monkeypatch, spec)
    slots = judge(old, frozen)
    (old / "slots/0001-r1.json").unlink()
    work = destination(tmp_path, old)
    reuse.migrate_judgments(work, old, frozen)
    recovered = judge(work, frozen)
    assert recovered[0]["verdict"] == slots[0]["verdict"]
    assert recovered[0]["judgment_completed"]
    assert len(calls) == 4


def test_local_only_preflight_reopens_after_code_fix_without_refunding_sent_attempts(
        tmp_path, monkeypatch):
    old, spec, frozen, _ = checkpoint(tmp_path)
    calls = provider_replies(monkeypatch, spec)
    original_invoke = driver.invoke_json

    async def oversized(*args, **kwargs):
        raise driver.InvalidAttempt("source/evidence exceeds input budget")

    monkeypatch.setattr(driver, "invoke_json", oversized)
    assert all(s.get("preflight_error") for s in judge(old, frozen))
    assert not calls
    work = destination(tmp_path, old)
    current = deepcopy(frozen)
    current["evaluator_code_sha256"] = "b" * 64
    monkeypatch.setattr(driver, "evaluator_fingerprint", lambda: ({}, "b" * 64))
    receipt = reuse.migrate_judgments(work, old, current)
    assert len(receipt["reopened_unsent_preflights"]) == 4
    monkeypatch.setattr(driver, "invoke_json", original_invoke)
    assert all(s["judgment_completed"] for s in judge(work, current))
    assert len(calls) == 4
    assert reuse.migrate_judgments(work, old, current) == receipt
    assert driver.read(old / "slots/0001-r1.json").get("preflight_error")

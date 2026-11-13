from copy import deepcopy
import json
import shutil

import pytest

from scripts.artifact_stage_retry import stage_attempt_limits


@pytest.fixture
def stage(tmp_path):
    identity = {"policy": {"max_attempts": 3, "concurrency": 10, "reasoning_effort": "high"},
                "prompt": "build", "parameters": {"max_tokens": 32768},
                "inputs": {"request.json": {"task": "T1"}}, "source": {"index.html": "frozen"}}
    checked = []

    def allowance(work=tmp_path, current=identity, **kwargs):
        return stage_attempt_limits(work, "build", current, verify_attempt=checked.append, **kwargs)

    return tmp_path, identity, checked, allowance


def test_named_stage_recovery_survives_scheduler_migration_without_refilling(stage, tmp_path):
    work, identity, checked, allowance = stage
    (work / "build-3-process.json").write_text(json.dumps({"status": "failed", "error_kind": "service"}))
    assert allowance(session="network-restored") == 6
    assert allowance(session="network-restored") == 6
    changed = deepcopy(identity)
    changed["policy"].update(concurrency=40, parent_concurrency=20, requests_per_minute=120)
    migrated = tmp_path / "migrated"
    migrated.mkdir()
    shutil.copytree(work / "stage-retry-budgets", migrated / "stage-retry-budgets")
    shutil.copyfile(work / "build-3-process.json", migrated / "build-3-process.json")
    assert allowance(migrated, changed, session="network-restored") == 6
    assert checked and set(checked) == {"build-3"}
    assert allowance(migrated, changed) == 6


def test_zero_extra_attempts_without_session_preserves_existing_allowance(stage):
    work, _, checked, allowance = stage
    assert allowance(extra_attempts=0) == 3
    assert not (work / "stage-retry-budgets").exists()
    (work / "build-3-process.json").write_text(json.dumps({"status": "failed", "error_kind": "service"}))
    assert allowance(session="network-restored") == 6
    assert allowance(extra_attempts=0) == 6
    assert checked == ["build-3", "build-3"]


def test_zero_extra_attempts_cannot_create_a_recovery_session(stage):
    work, _, _, allowance = stage
    with pytest.raises(ValueError, match="retry allowance"):
        allowance(session="network-restored", extra_attempts=0)
    assert not (work / "stage-retry-budgets").exists()


@pytest.mark.parametrize("process", [None, {"status": "completed"}, {
    "status": "failed", "error_kind": "truncated"}, {"status": "failed", "error": "Invalid JSON"}])
def test_stage_recovery_does_not_refill_success_unsent_or_semantic_failures(stage, process):
    work, _, _, allowance = stage
    if process:
        (work / "build-3-process.json").write_text(json.dumps(process))
    assert allowance(session="only-network") == 3
    # Re-entering the same named session cannot silently add an allowance later.
    (work / "build-4-process.json").write_text(json.dumps({"status": "failed", "error_kind": "service"}))
    assert allowance(session="only-network") == 3


def test_recovery_rechecks_failure_and_rejects_changed_receipt_identity(stage):
    work, _, _, allowance = stage
    path = work / "build-3-process.json"
    path.write_text(json.dumps({"status": "failed", "error_kind": "service"}))
    assert allowance(session="network") == 6
    receipt = work / "stage-retry-budgets/build-network.json"
    original = receipt.read_text()
    data = json.loads(original)
    data["session"] = "renamed"
    receipt.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="receipt"):
        allowance(session="network")
    receipt.write_text(original)
    path.write_text(json.dumps({"status": "completed"}))
    with pytest.raises(ValueError, match="evidence changed"):
        allowance(session="network")


def test_non_reused_running_attempt_does_not_receive_recovery(stage):
    work, _, _, allowance = stage
    (work / "build-3-process.json").write_text(json.dumps({"status": "running"}))
    assert allowance(session="orphan-recovery") == 3
    receipt = json.loads((work / "stage-retry-budgets/build-orphan-recovery.json").read_text())
    assert receipt["failed_process"] is None and receipt["interrupted_reused_call"] is None
    assert allowance() == 3


def test_verified_interrupted_reuse_is_repeatable_and_hash_bound(stage):
    import hashlib

    work, _, _, allowance = stage
    process = work / "build-3-process.json"
    reuse = work / "build-reuse.json"
    process.write_text(json.dumps({"status": "running"}))
    reuse.write_text(json.dumps({"schema": "artifact-stage-reuse/v2"}))

    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def verify_reuse():
        return [{"files": {"build-3-process.json": digest(process), "build-reuse.json": digest(reuse)}}]

    assert allowance(verify_reuse=verify_reuse) == 3
    assert not (work / "stage-retry-budgets").exists()
    assert allowance(session="interrupted-reuse", verify_reuse=verify_reuse) == 6
    receipt = json.loads((work / "stage-retry-budgets/build-interrupted-reuse.json").read_text())
    evidence = receipt["interrupted_reused_call"]
    assert evidence == {"name": "build-3", "sha256": digest(process),
                        "stage_reuse_sha256": digest(reuse)}
    assert allowance(session="interrupted-reuse", verify_reuse=verify_reuse) == 6
    reuse.write_text(json.dumps({"schema": "artifact-stage-reuse/v2", "tampered": True}))
    with pytest.raises(ValueError, match="interruption evidence changed"):
        allowance(session="interrupted-reuse", verify_reuse=verify_reuse)


def test_named_stage_recovery_allows_only_32k_to_64k_token_migration(stage, tmp_path):
    work, identity, checked, allowance = stage
    identity["policy"]["max_output_tokens"] = 32768
    (work / "build-3-process.json").write_text(json.dumps({"status": "failed", "error_kind": "service"}))
    assert allowance(session="network-restored") == 6
    changed = deepcopy(identity)
    changed["policy"]["max_output_tokens"] = 65536
    changed["parameters"]["max_tokens"] = 65536
    migrated = tmp_path / "migrated"
    migrated.mkdir()
    shutil.copytree(work / "stage-retry-budgets", migrated / "stage-retry-budgets")
    shutil.copyfile(work / "build-3-process.json", migrated / "build-3-process.json")
    assert allowance(migrated, changed, session="network-restored") == 6
    assert checked and set(checked) == {"build-3"}
    assert allowance(migrated, changed) == 6
    changed["parameters"]["max_tokens"] = 32769
    with pytest.raises(ValueError, match="different inputs or budget"):
        allowance(migrated, changed, session="network-restored")

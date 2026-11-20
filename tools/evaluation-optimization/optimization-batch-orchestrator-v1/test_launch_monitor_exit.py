"""Offline coverage for observed exits and unobserved launcher lifetimes."""

import subprocess
from types import SimpleNamespace

import pytest

import batch_orchestrator as batch


@pytest.mark.parametrize("outcome", ["timeout", "claim_only", "reserved", "reserved_exit_zero"])
def test_launch_exit_is_remembered_across_monitors(tmp_path, monkeypatch, outcome):
    profile = tmp_path / "profiles/profile.json"
    batch.atomic_write_json(profile, {"output_name": "formal"})
    claim = profile.with_name("launch-claim.json")
    guard = profile.with_name("launch-state.json")

    def monitor(name, *extra):
        return batch.Orchestrator(batch.build_parser().parse_args([
            "--root", str(tmp_path), "--output-dir", str(tmp_path / name),
            "--profile", str(profile), "--spec-dir", str(tmp_path), "--game-dir", str(tmp_path),
            "--steps", "09_launch_monitor", *extra,
        ]))

    def offline_tool(*_args, **_kwargs):
        return {"returncode": 0, "stdout": "", "stderr": ""}

    starts = []
    exit_code = 0 if outcome == "reserved_exit_zero" else 7

    def spawn(command, **kwargs):
        starts.append(command)
        assert len(starts) == 1
        batch.atomic_write_json(claim, {"status": "RESERVED_NO_REFUND"})
        if outcome != "claim_only":
            batch.atomic_write_json(guard, {"status": "RESERVED_NO_REFUND"})

        def wait(timeout):
            if outcome == "timeout":
                raise subprocess.TimeoutExpired(command, timeout)
            return exit_code

        return SimpleNamespace(wait=wait)

    monkeypatch.setattr(batch.Orchestrator, "run_tool", offline_tool)
    monkeypatch.setattr(batch.subprocess, "Popen", spawn)
    initial = monitor("first-monitor")
    intent = initial._dispatch_intent(tmp_path / "formal")
    step = "09_launch_monitor"
    original_guard = None if outcome == "claim_only" else {"status": "RESERVED_NO_REFUND"}

    if outcome == "timeout":
        assert initial.run() == 0
        assert initial.state["batch_status"] == "WAITING_FOR_RECEIPT"
        assert "observed_exit" not in batch.read_json(intent)
        other = monitor("other-monitor")
        assert other.run() == 0
        assert other.state["batch_status"] == "WAITING_FOR_RECEIPT"
    else:
        reason = "launcher_exited_after_claim_without_receipt"
        assert initial.run() == 2
        saved = batch.read_json(intent)
        assert saved["profile"] == str(profile)
        assert saved["profile_sha256"] == batch.sha256_file(profile)
        assert saved["output"] == str(tmp_path / "formal")
        assert saved["observed_exit"]["exit_code"] == exit_code

        for session in (initial, monitor("first-monitor", "--resume"),
                        monitor("first-monitor", "--resume", "--force-rerun", step),
                        monitor("other-monitor")):
            if session is not initial:
                assert session.run() == 2
            assert session.state["batch_status"] == "PAUSED"
            error = session.state["steps"][step]["error"]
            assert error["reason"] == reason
            assert error["details"]["exit_code"] == exit_code
            assert error["details"]["console"] == str(initial.logs_dir / f"{step}.console.log")
            assert error["details"]["dispatch_intent"] == str(intent)
        assert batch.read_json(intent) == saved

    assert len(starts) == 1
    assert (batch.read_json(guard) if guard.exists() else None) == original_guard

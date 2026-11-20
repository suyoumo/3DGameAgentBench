"""A dry run may reference a real launch profile but must not alter its inputs."""

import json
from pathlib import Path

import pytest

from test_batch_orchestrator import load_state, make_synthetic_batch, run_orch, write_json


def snapshot(directory):
    return {
        path.relative_to(directory): (path.stat().st_mtime_ns, None if path.is_dir() else path.read_bytes())
        for path in directory.rglob("*")
    }


@pytest.mark.parametrize("approved", [True, False, None])
def test_dry_run_does_not_touch_or_use_real_launch_receipts(tmp_path, approved):
    inputs = tmp_path / "inputs"
    data = make_synthetic_batch(inputs)
    profile_dir = inputs / "formal-launch"
    profile = profile_dir / "launch-profile.json"
    write_json(profile, {"schema": "hardbench37-launcher-profile/v1",
                         "extension_id": "formal", "output_name": "formal-output"})
    write_json(profile_dir / "launch-state.json", {"status": "RESERVED_NO_REFUND"})
    write_json(profile_dir / "launch-claim.json", {"status": "RESERVED_NO_REFUND"})
    write_json(inputs / "formal-output.dispatch.json", {"mode": "formal"})
    write_json(inputs / "formal-output" / "validation-status.json", {"status": "RUNNING"})
    if approved is not None:
        write_json(profile_dir / "main-acceptance.json", {"accepted": approved, "accepted_by": "Real MAIN"})
        write_json(profile_dir / "main-acceptance.template.json", {"accepted": False, "extension_id": "formal"})
    before = snapshot(inputs)
    out = tmp_path / "simulation"
    common = ["--root", inputs, "--output-dir", out, "--dry-run",
              "--steps", "08_main_acceptance,09_launch_monitor"]
    command = [*common, "--profile", profile, "--spec-dir", data["spec_dir"],
               "--game-dir", data["game_dir"], "--judge-config", data["judge_config"]]
    first = run_orch(command)
    assert snapshot(inputs) == before
    assert first.returncode == 0, first.stderr
    assert load_state(out)["batch_status"] == "AWAITING_MAIN"
    assert (out / "profiles" / "main-acceptance.template.json").is_file()
    assert not (out / "profiles" / "launch-state.json").exists()

    resumed = run_orch([*common, "--resume", "--auto-accept"])
    assert snapshot(inputs) == before
    assert resumed.returncode == 0, resumed.stderr
    steps = load_state(out)["steps"]
    for step in ("08_main_acceptance", "09_launch_monitor"):
        assert steps[step]["status"] == "MOCK"
        assert all(Path(path).is_relative_to(out) for path in steps[step]["artifacts"])
    assert steps["08_main_acceptance"]["result"]["outcome"] == "auto_accepted"
    assert steps["09_launch_monitor"]["result"]["guard_terminal"] == "COMPLETED_NO_RELAUNCH"
    for filename in ("main-acceptance.json", "launch-state.json"):
        assert json.loads((out / "profiles" / filename).read_text(encoding="utf-8"))["simulated"] is True


@pytest.mark.parametrize("step", ["06_launcher_instantiate", "08_main_acceptance", "09_launch_monitor"])
def test_dry_run_rejects_output_profiles_alias_of_real_directory(tmp_path, step):
    inputs = tmp_path / "inputs"
    data = make_synthetic_batch(inputs)
    profile = inputs / "formal-launch" / "launch-profile.json"
    write_json(profile, {"output_name": "formal-output"})
    write_json(profile.with_name("launch-state.json"), {"status": "RESERVED_NO_REFUND"})
    before = snapshot(inputs)
    out = tmp_path / "simulation"
    out.mkdir()
    (out / "profiles").symlink_to(profile.parent, target_is_directory=True)

    proc = run_orch(["--root", inputs, "--output-dir", out, "--dry-run", "--auto-accept",
                     "--steps", step, "--profile", profile, "--spec-dir", data["spec_dir"],
                     "--game-dir", data["game_dir"]])

    assert proc.returncode == 2, proc.stderr
    assert snapshot(inputs) == before
    assert load_state(out)["steps"][step]["error"]["reason"] == "dry_run_profiles_overlap_real_profile"

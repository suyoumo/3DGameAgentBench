"""Offline coverage for selecting audit code independently of frozen tools."""

import hashlib
import json

import pytest

from batch_orchestrator import ROOT, STEP_IDS, Orchestrator, StepFailure, build_parser, sha256_file

AUDIT_PATH = "optimization-audit-generalize-v1/audit_goal_progress_v2.py"


@pytest.fixture
def orchestrator(tmp_path):
    corpus = tmp_path / "corpus"
    stale_audit = corpus / AUDIT_PATH
    stale_audit.parent.mkdir(parents=True)
    stale_audit.write_text("import argparse\nargparse.ArgumentParser().parse_args()\n")
    profile = tmp_path / "profile.json"
    profile.write_text("{}")
    batch = Orchestrator(build_parser().parse_args([
        "--root", str(corpus), "--output-dir", str(tmp_path / "batch"),
        "--profile", str(profile), "--spec-dir", str(corpus), "--game-dir", str(corpus),
    ]))
    batch.state = batch.fresh_state()
    return batch


@pytest.mark.parametrize("has_parser", [True, False])
def test_preflight_uses_checkout_audit_and_corpus_launcher(orchestrator, tmp_path, monkeypatch, has_parser):
    corpus = orchestrator.root
    launcher = corpus / "optimization-launcher-baseline-v1/launch_template.py"
    launcher.parent.mkdir()
    launcher.write_text("import sys\nassert sys.argv[-1] == '--check'\nprint('frozen launcher')\n")

    parser_path = corpus / "actor-png-v62/app/services/model_json_envelope.py"
    parser_source = b"raise RuntimeError('preflight must not execute the pinned parser')\n"
    if has_parser:
        parser_path.parent.mkdir(parents=True)
        parser_path.write_bytes(parser_source)
    plan = json.loads((ROOT / AUDIT_PATH).with_name("audit-layer-plan-hardbench37-v1.json").read_text())
    plan.update(root=str(corpus), base_outputs=[],
                layers=[{**layer, "outputs": [], "entries": []} for layer in plan["layers"]],
                extra_roots=[{**item, "root": str(corpus / item["name"])} for item in plan["extra_roots"]],
                continuation_parser={"path": str(parser_path.relative_to(corpus)),
                                     "sha256": hashlib.sha256(parser_source).hexdigest()})
    plan_path = tmp_path / "layer-plan.json"
    plan_path.write_text(json.dumps(plan))
    monkeypatch.setenv("HARDBENCH_AUDIT_LAYER_PLAN", str(plan_path))
    monkeypatch.setenv("HARDBENCH_AUDIT_ROOT", str(tmp_path / "wrong-root"))

    step = "06_launcher_instantiate"
    entry = orchestrator.state["steps"][step]
    if has_parser:
        assert orchestrator.step_06_launcher_instantiate(entry) == "PASS"
        assert entry["result"]["check_summary"].strip() == "frozen launcher"
        assert str(launcher) in entry["cmd"]
    else:
        with pytest.raises(StepFailure) as error:
            orchestrator.step_06_launcher_instantiate(entry)
        assert error.value.reason == "audit_layer_plan_preflight_failed"
        assert str(parser_path) in error.value.details["stderr_tail"]
        assert not (orchestrator.logs_dir / f"{step}.console.log").exists()

    audit_log = (orchestrator.logs_dir / "06_audit_preflight.console.log").read_text()
    assert f"{ROOT / AUDIT_PATH} --check-layer-plan" in audit_log
    assert orchestrator.tools.actor_merge_dir == corpus / "optimization-actor-merge-v1"
    assert not (corpus / "goal-progress.json").exists()


def test_diagnostic_and_publication_use_checkout_audit(orchestrator, monkeypatch):
    corpus = orchestrator.root
    output = corpus / "output-fixture"
    manifest = corpus / "manifest.json"
    steps = orchestrator.state["steps"]
    for step in STEP_IDS[:13]:
        steps[step]["status"] = "PASS"
    refs = dict.fromkeys(("manifest", "profile", "frozen-batch.json", "progress.json",
                         "launch-state.json", "main-acceptance.json"), "fixture-pin")
    launch = {"mode": "REAL", "run_output": str(output), "manifest": str(manifest),
              "guard_terminal": "COMPLETED_NO_RELAUNCH", "guard_state": str(corpus / "launch-state.json"),
              "receipt_sha256": refs, "evidence_sha256": {}}
    steps["09_launch_monitor"]["result"] = launch
    steps["08_main_acceptance"]["result"] = {"acceptance_sha256": refs["main-acceptance.json"]}
    monkeypatch.setattr(orchestrator, "_launch_receipt", lambda: launch)

    orchestrator.artifacts_dir.mkdir()
    adjudication = orchestrator.artifacts_dir / "adjudication.json"
    adjudication.write_text(json.dumps({
        "batch_id": orchestrator.state["batch_id"], "dry_run": False,
        "decision": {"mode": "AUTO", "verdict": "COMPLETE"}, "facts": {"run_output": str(output)},
    }))
    steps["13_terminal_adjudication"]["result"] = {"report": str(adjudication)}
    config = orchestrator.artifacts_dir / "config.json"
    config.write_text("{}")
    steps["11_config_verify"]["result"] = {"report": str(config), "report_sha256": sha256_file(config)}
    orchestrator.state["final_verdict"] = "COMPLETE"
    commands = []

    def offline_tool(step, command, *, cwd, env_extra, **kwargs):
        assert command[1] == str(ROOT / AUDIT_PATH)
        assert str(cwd) == str(corpus)
        assert env_extra == {"HARDBENCH_AUDIT_ROOT": str(corpus)}
        commands.append(command[2])
        if step == "10_audit_refresh":
            assert command[2:6] == ["--diagnostic-batch", str(output), "--diagnostic-manifest", str(manifest)]
            (orchestrator.artifacts_dir / "diagnostic-goal-progress.json").write_text("{}")
            return {"returncode": 0, "stdout": "", "stderr": ""}
        assert step == "14_report"
        assert command[2:] == ["--require-approved-batch", str(output)]
        return {"returncode": 1, "stderr": "publication subprocess intentionally not run"}

    monkeypatch.setattr(orchestrator, "run_tool", offline_tool)
    assert orchestrator.step_10_audit_refresh(steps["10_audit_refresh"]) == "PASS"
    with pytest.raises(StepFailure, match="approved_publication_failed"):
        orchestrator.step_14_report(steps["14_report"])
    assert commands == ["--diagnostic-batch", "--require-approved-batch"]
    assert not (corpus / "goal-progress.json").exists()

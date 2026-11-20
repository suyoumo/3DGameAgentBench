"""Zero-network continuation against the frozen artifact and judgment drivers."""

import os
from pathlib import Path
import subprocess
import sys
import time

import pytest


HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
LAUNCHER_PATH = HERE.parent / "optimization-launcher-baseline-v1" / "launch_template.py"


@pytest.mark.parametrize("mode", ["preauthorized", "independent", "still_failing", "capture_drift",
                                 "ambiguous_send", "origin_drift"])
def test_frozen_actor_continuation(tmp_path, mode):
    actor = Path(os.environ.get("HARDBENCH_FROZEN_ACTOR", str(HERE.parent / "actor-evidence-v61")))
    if not (actor / "scripts/run_artifact_validation.py").is_file():
        pytest.skip("Set HARDBENCH_FROZEN_ACTOR to the read-only actor-evidence-v61 checkout")
    proc = subprocess.run([sys.executable, "-B", str(__file__), str(actor.resolve()), str(tmp_path.resolve()), mode],
                          cwd=actor, capture_output=True, text=True, timeout=90)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def exercise(actor, root, mode):
    import asyncio
    from contextvars import ContextVar
    from io import BytesIO
    import json
    from unittest.mock import patch
    import urllib.error

    sys.path.append(str(REPO / "tests"))
    from batch_orchestrator import Orchestrator, STEP_IDS, StepFailure, build_parser
    from launch_continuation import load_tool
    from launch_receipts import reconcile_launch

    launcher = load_tool(LAUNCHER_PATH, "test_frozen_launcher")
    launcher.ROOT, launcher.ACTOR = root, actor
    modules = launcher.load_runner()
    driver, full, scene = modules
    from app.services import deepseek_judge
    from test_atomic_scene import candidate, records, specification, verdict

    prep = root / "prepare"
    prep.mkdir()
    source = root / "source"
    source.mkdir()
    (source / "index.html").write_text("<html><script>window.count=0;</script></html>")
    spec = specification(cases=["standing", "moving"])
    spec_path = prep / "spec.json"
    driver.write(spec_path, spec)
    raw_plan = candidate(spec)
    plan_path, reviewed_path = prep / "plan.json", prep / "reviewed.json"
    driver.write(plan_path, raw_plan)
    policy = {"api_protocol": "openai", "transport": "offline-openai-chat", "reasoning_effort": "high",
              "harness": "deepseek-api+gpt-test", "base_url": "https://offline.invalid/v1",
              "max_output_tokens": 4096, "max_output_tokens_ceiling": 4096, "max_attempts": 1,
              "timeout_seconds": 1, "concurrency": 1, "browser_concurrency": 1,
              "parent_concurrency": 1, "requests_per_minute": None, "judgment_grouping": "single"}
    reviewed = driver.Plan.model_validate(raw_plan)
    driver.bind_plan_actor(reviewed, {"progress_harness": policy["harness"]})
    driver.write(reviewed_path, reviewed.model_dump(mode="json"))
    provenance = prep / "provenance.json"
    driver.write(provenance, {"fixture": True})
    manifest, registry = prep / "manifest.json", prep / "registry.json"
    driver.write(manifest, {"scope": "offline", "policy": policy, "tasks": [
        {"id": "T1", "parent_ids": ["C1"], "entry": "index.html", "source": str(source),
         "specification": str(spec_path)}]})
    driver.write(registry, {"candidates": [{
        "task_id": "T1", "parent_id": "C1", "plan_path": str(plan_path),
        "plan_sha256": launcher.sha(plan_path), "expected_reviewed_plan_sha256": launcher.sha(reviewed_path),
        "source_index_sha256": launcher.sha(source / "index.html"), "recovery_id": "offline",
        "provenance_files": {str(provenance): launcher.sha(provenance)}, "judgment_gate": None,
    }]})
    origin_profile = prep / "profile.json"
    origin_output = root / "output-original"
    profile_doc = {
        "schema": launcher.PROFILE_SCHEMA, "extension_id": "fixture", "output_name": origin_output.name,
        "policy": policy, "identity": {"policy_mode": "fresh", "manifest": str(manifest), "registry": str(registry)},
        "concurrency": {"policy": 1, "effective_send_gate": 1},
        "parents": [{"task": "T1", "parent": "C1", "fresh_review_calls": 1,
                     "scenarios_channels": {"shot": ["state"]}}],
        "allow_transient_continuation": mode != "independent",
    }
    launcher.write(origin_profile, profile_doc)
    origin_acceptance = prep / "main-acceptance.json"
    captures, calls = [], []
    active = ContextVar("call")
    original_invoke = driver.invoke_json

    async def invoke(work, prompt, name, *args, **kwargs):
        token = active.set((name, kwargs.get("atomic_scope")))
        try:
            return await original_invoke(work, prompt, name, *args, **kwargs)
        finally:
            active.reset(token)

    def offline_wire(*_args):
        name, atomic_scope = active.get()
        calls.append(name)
        if name == "review-1":
            response = {"approved": True, "issues": [], "reasoning": "fixture review"}
        elif name in {"judgment-0001-r2-a1", *(["judgment-0001-r2-a2"] if mode == "still_failing" else [])}:
            raise urllib.error.HTTPError(policy["base_url"], 503, "fixture service failure",
                                         {"Retry-After": "0"}, BytesIO(b'{"error":"unavailable"}'))
        else:
            response = verdict(spec)
            check = next(row for row in response["scenarios"][0]["checks"]
                         if (row["atom_id"], row["case_id"]) == atomic_scope)
            if name == "judgment-0001-r1-a1":
                check.update(status="UNKNOWN", unknown_reason="insufficient_evidence")
            response["scenarios"][0]["checks"] = [check]
        return json.dumps({"model": "gpt-test", "usage": {"prompt_tokens": 30, "completion_tokens": 20},
                           "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(response)}}]}).encode()

    async def capture(game, entry, plan, work, **_kwargs):
        captures.append(work)
        result = records()
        for event in result[0]["events"]:
            event.pop("screenshot", None)
        return result

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Offline test attempted real networking")

    def launch(path, acceptance):
        loaded = launcher.load_profile(path)
        launcher.validate_material(loaded)
        return asyncio.run(launcher.launch(loaded, modules, acceptance))

    with (patch.dict(os.environ, {"JUDGE_API_KEY": "offline-fixture",
                                 "PYTHONDONTWRITEBYTECODE": "1"}, clear=True),
          patch.object(deepseek_judge, "_curl_response", offline_wire),
          patch("socket.socket.connect", forbidden),
          patch.object(driver, "invoke_json", invoke),
          patch.object(driver, "execute_plan", capture),
          patch.object(driver, "validate_captured_runtime", lambda *_, **__: None),
          patch.object(launcher, "channel_report", lambda *args: ({}, None)),
          patch.object(launcher, "trigger_report", lambda *args: ({}, {}))):
        loaded = launcher.load_profile(origin_profile)
        launcher.validate_material(loaded)
        launcher.write(origin_acceptance, launcher.expected_acceptance(loaded))
        assert launch(origin_profile, origin_acceptance) == 0
        assert calls == ["review-1", "judgment-0001-r1-a1", "judgment-0001-r2-a1"]
        original = reconcile_launch(root, origin_profile, LAUNCHER_PATH)
        assert original["parents"][0]["unsent_slots"] == ["0002-r1", "0002-r2"]
        origin_work = origin_output / "T1/C1"
        vote = origin_work / "slots/0001-r1.json"
        assert driver.read(vote)["verdict"] == "UNKNOWN"
        origin_files = driver.files(origin_output)

        session = Orchestrator(build_parser().parse_args([
            "--root", str(root), "--output-dir", str(root / "monitor"), "--profile", str(origin_profile),
            "--spec-dir", str(root), "--game-dir", str(root), "--resume"]))
        session.tools.launch_template = LAUNCHER_PATH
        session.state = session.fresh_state()
        session.state["steps"]["08_main_acceptance"]["result"] = {"acceptance_sha256": launcher.sha(origin_acceptance)}
        entry = session.state["steps"]["09_launch_monitor"]
        entry["attempts"] = 2

        def template(_step, cmd, **_kwargs):
            path = Path(cmd[cmd.index("--profile") + 1])
            profile = launcher.load_profile(path)
            launcher.validate_material(profile)
            launcher.write(path.with_name("main-acceptance.template.json"), launcher.expected_acceptance(profile))
            return {"returncode": 0}

        with (patch.object(session, "run_tool", template),
              patch.object(session, "_start_launcher", lambda acceptance, path: launch(path, acceptance))):
            if mode == "capture_drift":
                (origin_work / "runtime.json").write_text("[]")
                with pytest.raises(ValueError, match="capture or judgment input changed"):
                    session.step_09_launch_monitor(entry)
                assert len(calls) == 3
                return
            if mode == "ambiguous_send":
                (origin_work / "judgment-0002-r1-a1-request.json").write_text("{}")
                assert session.step_09_launch_monitor(entry) == "WARN"
                assert "dispatch history" in entry["result"]["continuation_ineligible"]
                assert len(calls) == 3
                return
            status = session.step_09_launch_monitor(entry)
            if mode == "independent":
                assert status == "AWAITING_HUMAN" and len(calls) == 3
                gate = entry["result"]["continuation"]
                launcher.write(Path(gate["acceptance"]), launcher.read(gate["template"]))
                status = session.step_09_launch_monitor(entry)
            assert status == ("WARN" if mode == "still_failing" else "PASS")
            dispatches = ["judgment-0001-r2-a2"]
            if mode != "still_failing":
                dispatches += ["judgment-0002-r1-a1", "judgment-0002-r2-a1"]
            assert calls[3:] == dispatches
            assert session.step_09_launch_monitor(entry) == status
            assert calls[3:] == dispatches
            if mode == "origin_drift":
                original_receipt = origin_work / "capture-completed.json"
                original_receipt.write_bytes(original_receipt.read_bytes() + b" ")
                with pytest.raises(ValueError, match="single complete"):
                    reconcile_launch(root, Path(entry["result"]["continuation"]["profile"]), LAUNCHER_PATH)
                assert calls[3:] == dispatches
                return
        assert len(captures) == 1
        assert driver.files(origin_output) == origin_files
        result = entry["result"]
        continued = Path(result["run_output"]) / "T1/C1"
        assert (continued / "slots/0001-r1.json").read_bytes() == vote.read_bytes()
        assert full.files(continued / "retry-budgets").keys() == {"transient-continuation.json"}
        assert all((continued / name).is_file() for name in ("review.json", "capture-completed.json"))
        if mode != "preauthorized":
            return

        audit_path = HERE.parent / "optimization-audit-generalize-v1" / "audit_goal_progress_v2.py"
        plan = launcher.read(audit_path.with_name("audit-layer-plan-hardbench37-v1.json"))
        parser = actor / "app/services/model_json_envelope.py"
        plan["continuation_parser"] = {"path": str(parser), "sha256": launcher.sha(parser)}
        plan.update(root=str(root), base_outputs=[],
                    layers=[{**layer, "outputs": [], "entries": []} for layer in plan["layers"]],
                    extra_roots=[{**item, "root": str(root / item["name"])} for item in plan["extra_roots"]])
        plan_path = root / "offline-audit-plan.json"
        launcher.write(plan_path, plan)
        output = continued.parents[1]
        approval = output / "publication-approval.json"
        official = root / "goal-progress.json"
        previous = b'{ "schema": "hardbench37-goal-progress/v1" }\n'
        official.write_bytes(previous)
        session.tools.audit = audit_path
        session.tools.verify_configs = (
            HERE.parent / "optimization-config-verifier-v1" / "verify_configs.py")
        session.artifacts_dir.mkdir()
        steps = session.state["steps"]
        for step in STEP_IDS[:9]:
            steps[step]["status"] = "PASS"
        steps["01_intake_gate"]["result"] = {"worst_verdict": "ACQUIRABLE"}
        steps["12_attribution"]["status"] = "SKIP"

        diagnostic = steps["10_audit_refresh"]
        with patch.dict(os.environ, {"HARDBENCH_AUDIT_ROOT": str(root),
                                     "HARDBENCH_AUDIT_LAYER_PLAN": str(plan_path)}):
            audit = load_tool(audit_path, "frozen_continuation_test_audit")
            diagnostic["status"] = session.step_10_audit_refresh(diagnostic)
        assert diagnostic["status"] == "PASS"
        report = launcher.read(diagnostic["result"]["goal_progress"])
        assert report["audit_engine"]["mode"] == "diagnostic"
        assert report["resource_outputs"] == [str(output)]
        assert [row["status"] for row in report["parent_records"]] == ["COMPLETED"]
        assert audit.discover_unknown_batches()["eligible"] == []
        assert official.read_bytes() == previous and not approval.exists()

        config = steps["11_config_verify"]
        config["status"] = session.step_11_config_verify(config)
        assert config["status"] == "WARN" and config["result"]["exit_code"] == 1
        warnings = launcher.read(config["result"]["report"])
        assert warnings["stats"]["mode"] == "consistency-only"
        assert warnings["stats"]["warn_new"] == 5
        assert {row["code"] for row in warnings["findings"] if row["severity"] == "warn"} == {
            "SAMPLING_PARAM_SENT"}
        step = steps["13_terminal_adjudication"]
        step["status"] = session.step_13_terminal_adjudication(step)
        assert step["result"]["decision"]["reasons"] == ["config_verify_not_passed"]
        assert session.state["final_verdict"] == "NEEDS_HUMAN"
        with patch.object(session, "run_tool", side_effect=AssertionError("WARN attempted publication")):
            assert session._publish_approved() == {"status": "NOT_APPROVED"}
        assert official.read_bytes() == previous and not approval.exists()
        assert audit.discover_unknown_batches()["eligible"] == []

        # Pin the fixture contract, not the observed report or an exception list.
        expect = prep / "config-expectations.json"
        launcher.write(expect, {
            "schema": "config-verifier-expectations/v1",
            "workspaces": {output.name: {
                "endpoint_base_urls": [policy["base_url"]],
                "generation_parameters": {
                    "temperature": 0.0, "max_tokens": policy["max_output_tokens"],
                    "reasoning_effort": policy["reasoning_effort"],
                    "response_format": {"type": "json_object"}, "stream": False,
                },
            }},
        })
        session.judge_config["expect_matrix"] = str(expect)
        config["status"] = session.step_11_config_verify(config)
        assert config["status"] == "PASS" and config["result"]["exit_code"] == 0
        verified = launcher.read(config["result"]["report"])
        assert verified["stats"]["expect_matrix"] == str(expect)
        assert verified["stats"]["warn_new"] == verified["stats"]["warn_known"] == 0
        assert verified["workspaces"][0]["expect_applied"] is True
        step["status"] = session.step_13_terminal_adjudication(step)
        assert session.state["final_verdict"] == "COMPLETE"
        assert official.read_bytes() == previous and not approval.exists()

        def build_official_fixture(prepare_only, write, official_write, required, discovery):
            # Replace only the historical corpus reduction; use the actual
            # approval discovery, locked publication and atomic result write.
            assert not prepare_only and official_write and write == official
            assert required == output and official.read_bytes() == previous
            receipt = launcher.read(approval)
            assert receipt["config_report"] == config["result"]["report"]
            assert receipt["config_report_sha256"] == launcher.sha(receipt["config_report"])
            assert discovery["eligible"] == [(output, manifest)]
            old = {**audit.collect(origin_output, manifest)[0]["T1", "C1"], "status": "NEEDS_RETRY"}
            old_rows = {("T1", "C1"): old}
            published, *_ = audit._apply_discovered_batches(old_rows, set(old_rows), discovery, required)
            assert published == [(output, manifest)]
            resources = audit.resource_metrics([origin_output, output])["gpt-test"]
            assert resources["calls"] == len(calls) == 6
            assert resources["statuses"] == {"completed": 5, "failed": 1}
            audit.write_goal_progress(
                {"parent_records": list(old_rows.values()), "resources": resources}, write,
                official=official_write, before_replace=lambda: audit._recheck_publication(discovery, published))

        def publish(_step, cmd, **_kwargs):
            assert cmd[-2:] == ["--require-approved-batch", str(output)]
            with patch.object(audit, "_build_official_report", build_official_fixture):
                audit.main(require_approved_batch=cmd[-1])
            return {"returncode": 0}

        with patch.object(session, "run_tool", return_value={
            "returncode": 1, "stdout": "", "stderr": "offline audit interruption",
        }), pytest.raises(StepFailure, match="approved_publication_failed"):
            session._publish_approved()
        approval_raw = approval.read_bytes()
        receipt = launcher.read(approval)
        assert official.read_bytes() == previous
        time.sleep(1.1)  # The actual verifier emits second-resolution timestamps.
        with patch("batch_orchestrator.utc_now", return_value="2099-01-01T00:00:00Z"):
            config["status"] = session.step_11_config_verify(config)
            step["status"] = session.step_13_terminal_adjudication(step)
        assert config["status"] == step["status"] == "PASS"
        assert audit.discover_unknown_batches()["eligible"] == [(output, manifest)]
        assert launcher.sha(receipt["adjudication"]) == receipt["adjudication_sha256"]
        with patch.object(session, "run_tool", publish):
            assert session._publish_approved()["status"] == "PUBLISHED"
        assert approval.read_bytes() == approval_raw
        published = launcher.read(official)
        assert [row["output"] for row in published["parent_records"]] == [str(output)]
        assert published["resources"]["calls"] == 6
        history = root / audit.GOAL_PROGRESS_HISTORY / f"{audit.hashlib.sha256(previous).hexdigest()}.json"
        assert history.read_bytes() == previous


if __name__ == "__main__":
    exercise(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])

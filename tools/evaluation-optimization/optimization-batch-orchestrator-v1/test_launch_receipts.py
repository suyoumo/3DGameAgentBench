"""Exercise reconciliation against receipts emitted by the actual launcher."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
from threading import Barrier
from types import SimpleNamespace

import pytest

import batch_orchestrator as batch
from app.services.judge_provenance import InvocationResult, object_sha256
from batch_orchestrator import Orchestrator, STEP_IDS, StepFailure, build_parser
from launch_receipts import COMPLETE, PARTIAL, LaunchReceiptError, reconcile_launch


LAUNCHER = (Path(__file__).resolve().parents[1]
            / "optimization-launcher-baseline-v1" / "launch_template.py")
spec = importlib.util.spec_from_file_location("receipt_test_launcher", LAUNCHER)
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    launcher.write(path, value)


def retained_vote(work, call, normalized, *, parsed=None, valid=True):
    # Retained provenance only; no actual provider or credential is used.
    path = work / "invocations" / call
    parsed = parsed or {"valid": True}
    write(path / "parsed.json", parsed)
    write(work / f"{call}-parsed.json", parsed)
    answer = json.dumps(parsed)
    provider = {"model": "fixture", "usage": {},
                "choices": [{"message": {"content": answer}, "finish_reason": "stop"}]}
    write(path / "response-wire.bin", provider)
    write(path / "api-response.json", provider)
    (path / "raw-response.txt").write_text(answer)
    prompt = "Offline fixture"
    (path / "prompt.txt").write_text(prompt)
    request = {"model": "fixture", "max_tokens": 1024, "temperature": 0,
               "messages": [{"role": "system", "content": "Fixture"},
                            {"role": "user", "content": [{"type": "text", "text": prompt}]}]}
    write(path / "request.json", request)
    process = {"schema": "judge-invocation/v1", "invocation_id": path.name, "name": call,
               "invocation": str(path.relative_to(work)), "status": "completed",
               "model": "fixture", "actual_model": "fixture", "usage": {},
               "max_output_tokens": 1024, "temperature": 0, "reasoning_effort": "not_applicable",
               "parsed_sha256": object_sha256(parsed),
               "request_sha256": launcher.sha(path / "request.json"),
               "prompt_sha256": launcher.sha(path / "prompt.txt"),
               "answer_sha256": launcher.sha(path / "raw-response.txt"),
               "response_sha256": launcher.sha(path / "response-wire.bin")}
    write(path / "process.json", process)
    write(work / f"{call}-process.json", process)
    write(path / "host-validation.json",
          {"schema": "judge-host-validation/v1", "invocation_id": path.name, "valid": valid,
           "parsed_sha256": process["parsed_sha256"], "normalized": normalized,
           "normalized_sha256": object_sha256(normalized)})
    return process


@pytest.fixture
def terminal_run(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    profile_path = root / "prep/profile.json"
    manifest = root / "prep/manifest.json"
    registry = root / "prep/registry.json"
    plan = root / "prep/plan.json"
    output = root / "formal"
    progress = output / "progress.json"
    guard_path = profile_path.parent / "launch-state.json"
    dispatch = root / "formal.dispatch.json"
    monkeypatch.setattr(launcher, "ROOT", root)
    monkeypatch.setenv("JUDGE_API_KEY", "fixture-never-sent")
    monkeypatch.setattr(launcher, "pin_parameter_env", lambda profile: None)
    monkeypatch.setattr(launcher, "channel_report", lambda *a: ({}, None))
    monkeypatch.setattr(launcher, "trigger_report",
                        lambda work, cfg: ({}, {"s2": "no trigger"} if work.name == "gated" else {}))
    guard = None

    def intercept(profile, modules, instance):
        nonlocal guard
        guard = instance
        return nullcontext()

    monkeypatch.setattr(launcher, "guarded_runner", intercept)

    def run(parents=("ok",), *, grouped=False, imported=False, partial_group=False):
        grouped = grouped or partial_group
        policy = dict.fromkeys(launcher.POLICY_KEYS, 1)
        policy.update(harness="deepseek-api+fixture", timeout_seconds=1200,
                      judgment_grouping="grouped" if grouped else "single")
        task = {"id": "T001", "parent_ids": list(parents)}
        scope = "offline receipt fixture"
        write(manifest, {"scope": scope, "tasks": [task],
                         "policy": {**policy, "judgment_grouping": "scene" if grouped else "single"}})
        checks = [{"atom_id": f"a{i}", "case_id": f"c{i}"} for i in (1, 2)]
        scenarios = {"s1": checks} if partial_group else {"s1": checks[:1], "s2": checks[1:]}
        write(plan, {"scenarios": [{"id": name, "atomic_checks": checks}
                                   for name, checks in scenarios.items()]})
        candidates = [{"task_id": "T001", "parent_id": name, "plan_path": str(plan),
                       "plan_sha256": launcher.sha(plan)} for name in parents]
        write(registry, {"candidates": candidates})
        frozen = {"manifest_sha256": launcher.sha(manifest), "prebuilt_candidates": {
            "path": str(registry), "sha256": launcher.sha(registry),
            "descriptors": {f"T001/{row['parent_id']}": row for row in candidates}}}
        identity = {"policy_mode": "fresh", "manifest": str(manifest), "registry": str(registry)}
        pins = {}
        if imported:
            origin_batch = root / "origin/frozen-batch.json"
            origin = root / "origin/T001/ok"
            import_path = root / "prep/import.json"
            slot_path = "slots/0001-r1.json"
            write(origin_batch, frozen)
            pins[str(origin_batch)] = launcher.sha(origin_batch)
            write(origin / slot_path, {"scenario_id": "s1", "atom_id": "a1", "case_id": "c1",
                                      "repeat": 1, "verdict": "PASS", "judgment_completed": True})
            write(import_path, {"include": {slot_path: launcher.sha(origin / slot_path)}})
            identity.update(policy_mode="frozen-continuation", origin_frozen_batch=str(origin_batch),
                            origin_manifest_sha256=launcher.sha(manifest),
                            origin_registry_sha256=launcher.sha(registry),
                            imports=[{"task": "T001", "parent": "ok", "kind": "evidence",
                                      "manifest": str(import_path), "origin": str(origin)}])
        write(profile_path, {
            "schema": launcher.PROFILE_SCHEMA, "extension_id": "receipt-fixture", "output_name": output.name,
            "policy": policy, "identity": identity, "pinned": pins,
            "parents": [{"task": "T001", "parent": name, "scenarios_channels": dict.fromkeys(scenarios, []),
                         "fresh_review_calls": 0 if imported and name == "ok" else 1,
                         "imported_slots": ["0001-r1"] if imported and name == "ok" else []}
                        for name in parents],
            "concurrency": {"policy": 1, "effective_send_gate": 1},
        })
        profile = launcher.load_profile(profile_path)
        profile["_pins"] = launcher.fill_pins(launcher.profile_pins(profile))
        acceptance = profile_path.with_name("main-acceptance.json")
        write(acceptance, launcher.expected_acceptance(profile))
        full = SimpleNamespace(retained_judgment=lambda work, call, *, allow_partial=False: (
            InvocationResult(launcher.read(work / f"{call}-parsed.json"), f"invocations/{call}"),
            launcher.read(work / "invocations" / call / "host-validation.json")))

        def partial_votes(work, bindings, harness, timeout):
            groups = [{"id": f"g0001-r{repeat}", "slots": [f"0001-r{repeat}.json", f"0002-r{repeat}.json"]}
                      for repeat in (1, 2)]
            write(work / "judgment-groups.json", {"schema": "atomic-judge-groups/v1",
                                                 "max_cases": 4, "groups": groups})
            for group in groups:
                members = [bindings[slot[:-5]] for slot in group["slots"]]
                scope = [(member["scenario_id"], member["atom_id"], member["case_id"]) for member in members]
                call = f"judgment-{group['id']}-a1"
                attempt = f"judgment-batches/{group['id']}-a1.json"
                guard.reserve_call(work, call, harness, timeout, {"scenario_ids": ["s1"], "check_scope": scope})
                accepted = [{"atom_id": aid, "case_id": cid, "status": "FAIL"} for _, aid, cid in scope]
                missing = []
                if group["id"].endswith("r1"):
                    accepted.pop()
                    missing = [list(scope[-1])]
                parsed = {"valid": True, "scenarios": [{"id": "s1", "checks": accepted}]}
                normalized = {"schema": "atomic-judge-batch-validation/v1", "valid": not missing,
                              "errors": ["missing check"] if missing else [], "missing": missing,
                              "case_keys": [list(key) for key in scope],
                              "accepted": [{**check, "scenario_id": "s1"} for check in accepted]}
                process = retained_vote(work, call, normalized, parsed=parsed, valid=not missing)
                write(work / attempt, {
                    "schema": "atomic-judge-batch/v1", "name": call, "group_id": group["id"],
                    "prompt_sha256": process["prompt_sha256"], "max_output_tokens": process["max_output_tokens"],
                    "members": [{**binding, "slot": slot, "attempt": 1, "attempt_limit": 1}
                                for slot, binding in zip(group["slots"], members)],
                })
                for i, (slot, binding) in enumerate(zip(group["slots"], members)):
                    vote = ({"verdict": "FAIL", "judgment_completed": True, "judgment": f"{call}-parsed.json",
                             "process": f"{call}-process.json"} if i < len(accepted) else
                            {"verdict": "UNKNOWN", "judgment_completed": False,
                             "last_error_kind": "invalid_scene_attempt", "last_error_type": "InvalidAttempt"})
                    write(work / "slots" / slot, {**binding, **vote, "batch_attempt": attempt})
            return 3

        async def driver(_manifest, out, **_options):
            write(out / "frozen-batch.json", frozen)
            results = []
            for parent in profile["parents"]:
                name = parent["parent"]
                key = f"T001/{name}"
                work = out / key
                facts = guard.state["parents"][key]
                write(work / "frozen-parent.json", {"parent_id": name, "task": task, "batch": frozen})
                status = {"parent_id": name}
                harness, timeout = policy["harness"], policy["timeout_seconds"]
                if not facts["review_imported"]:
                    guard.reserve_call(work, "review-1", harness, timeout, {})
                    guard.gate_max_in_flight = 1
                    guard.mark_review(work, name != "rejected")
                if name == "channel":
                    with monkeypatch.context() as m:
                        m.setattr(launcher, "channel_report", lambda *a: ({}, "missing image evidence"))
                        guard.mark_capture(work)
                elif not facts["capture_imported"] and name != "rejected":
                    guard.mark_capture(work, "InvalidAttempt" if name == "capture" else None)
                if facts["failed"]:
                    phase = "review" if name == "rejected" else "capture"
                    status.update(status="ERROR", error_type="CandidateFailure",
                                  error=f"invalid_scene_attempt: {phase}: fixture failure")
                elif partial_group:
                    bindings = parent["_slot_bindings"]
                    done = partial_votes(work, bindings, harness, timeout)
                    guard.verify_judgments(work, full)
                    guard.schedule_rejudge(key, work)
                    status.update(status="NEEDS_RETRY", planned_slots=len(bindings), completed_slots=done)
                else:
                    bindings = parent["_slot_bindings"]
                    gated = set(facts["not_triggered_slots"])
                    casualty = "0001-r1" if name == "outage" else None
                    unsent = "0002-r2" if name == "outage" else None
                    if grouped:
                        groups = [{"id": f"g{i:04d}-r{stem[-1]}", "slots": [f"{stem}.json"]}
                                  for i, stem in enumerate(bindings, 1)]
                        write(work / "judgment-groups.json", {"schema": "atomic-judge-groups/v1",
                                                             "max_cases": 4, "groups": groups})
                    done = 0
                    for i, (stem, binding) in enumerate(bindings.items(), 1):
                        if stem in parent["imported_slots"]:
                            done += 1
                            continue
                        if stem in gated or stem == unsent:
                            continue
                        group = f"g{i:04d}-r{stem[-1]}" if grouped else stem
                        call = f"judgment-{group}-a1"
                        scope_args = ({"check_scope": [(binding["scenario_id"], binding["atom_id"],
                                                        binding["case_id"])]} if grouped else
                                      {"atomic_scope": (binding["atom_id"], binding["case_id"])})
                        guard.reserve_call(work, call, harness, timeout,
                                           {"scenario_ids": [binding["scenario_id"]], **scope_args})
                        guard.gate_max_in_flight = 1
                        slot = {**binding, "verdict": "FAIL", "judgment_completed": True,
                                "judgment": f"{call}-parsed.json", "process": f"{call}-process.json"}
                        if grouped:
                            slot["batch_attempt"] = f"judgment-batches/{group}-a1.json"
                        if stem == casualty:
                            slot.update(verdict="UNKNOWN", judgment_completed=False, last_error_kind="service")
                        else:
                            done += 1
                            check = {**binding, "status": "FAIL"}
                            retained_vote(work, call, {"accepted": [check]} if grouped else check)
                        write(work / "slots" / f"{stem}.json", slot)
                    if casualty:
                        guard.mark_judgment_failure(key, "service")
                        write(work / "resume-status.json", {
                            "status": "PAUSED", "interruption": {"kind": "service"},
                            "planned_slots": len(bindings), "completed_slots": done,
                            "unsent_slots": [f"{unsent}.json"],
                        })
                        status.update(status="NEEDS_RETRY", error_type="JudgeInfrastructureInterrupted",
                                      error="Judge infrastructure interrupted: {'kind': 'service'}")
                    else:
                        guard.verify_judgments(work, full)
                        if grouped:
                            guard.schedule_rejudge(key, work)
                        status.update(status="COMPLETED" if done == len(bindings) else "NEEDS_RETRY",
                                      planned_slots=len(bindings), completed_slots=done)
                write(work / "validation-status.json", status)
                results.append(status)
            write(progress, {"status": "FINISHED", "scope": scope,
                             "finished_at": "2026-11-19T03:04:05+00:00",
                             "total_parents": len(parents), "evaluated_parents": len(parents),
                             "skipped_saturated_parents": 0, "tasks": {"T001": {
                                 "status": ("NEEDS_ATTENTION" if any(r["status"] != "COMPLETED"
                                                                    for r in results) else "COMPLETED"),
                                 "parents": results}}})

        assert asyncio.run(launcher.launch(profile, (SimpleNamespace(run=driver), full), acceptance)) == 0
        return SimpleNamespace(root=root, output=output, profile=profile_path, manifest=manifest,
                               progress=progress, guard=guard_path, dispatch=dispatch, plan=plan,
                               reconcile=lambda: reconcile_launch(root, profile_path, LAUNCHER))

    return run


def test_complete_reconciliation_is_read_only(terminal_run, monkeypatch):
    run = terminal_run()
    before = {path: (path.stat().st_mtime_ns, launcher.sha(path)) for path in run.root.rglob("*")
              if path.is_file()}
    monkeypatch.delenv("JUDGE_API_KEY")
    result = run.reconcile()
    assert result["guard_terminal"] == COMPLETE
    assert result["run_output"] == str(run.output)
    assert result["dispatch"] == str(run.dispatch)
    assert result["guard_state"] == str(run.guard)
    assert result["manifest"] == str(run.manifest)
    assert result["progress"] == str(run.progress)
    assert result["receipt_sha256"]["progress.json"] == launcher.sha(run.progress)
    assert result["receipt_sha256"]["profile"] == launcher.sha(run.profile)
    assert result["parents"] == [{"parent": "T001/ok", "terminal": "COMPLETED", "status": "COMPLETED",
                                  "planned_slots": 4, "completed_slots": 4, "failure": None}]
    assert before == {path: (path.stat().st_mtime_ns, launcher.sha(path)) for path in run.root.rglob("*")
                      if path.is_file()}


def test_partial_retains_every_parent_and_driver_failure(terminal_run):
    result = terminal_run(("ok", "rejected", "capture", "channel", "outage", "gated")).reconcile()
    assert result["guard_terminal"] == PARTIAL
    rows = {row["parent"]: row for row in result["parents"]}
    assert result["completion"]["failed_parents"] == {
        "REVIEW_REJECTED": ["T001/rejected"], "CAPTURE_FAILED": ["T001/capture", "T001/channel"],
        "JUDGMENT_FAILED": ["T001/outage"],
    }
    for name in ("rejected", "capture", "channel"):
        assert rows[f"T001/{name}"]["status"] == "ERROR"
        assert rows[f"T001/{name}"]["error_type"] == "CandidateFailure"
        assert rows[f"T001/{name}"]["completed_slots"] is None
    outage = rows["T001/outage"]
    assert outage["status"] == "NEEDS_RETRY"
    assert outage["terminal"] == "JUDGMENT_FAILED"
    assert outage["planned_slots"] == 4 and outage["completed_slots"] == 2
    assert outage["driver_planned_slots"] is None and outage["driver_completed_slots"] is None
    assert outage["retained_slots"] == ["0001-r2", "0002-r1"]
    assert outage["missing_slots"] == ["0001-r1", "0002-r2"]
    assert outage["casualty_slots"] == ["0001-r1"]
    assert outage["unsent_slots"] == ["0002-r2"]
    assert rows["T001/gated"]["terminal"] == "COMPLETED"
    assert rows["T001/gated"]["status"] == "NEEDS_RETRY"
    assert rows["T001/gated"]["completed_slots"] == 2


def test_only_review_failures_still_reconcile_as_partial(terminal_run):
    result = terminal_run(("rejected",)).reconcile()
    assert result["guard_terminal"] == PARTIAL
    assert result["completion"]["completed_parents"] == []


@pytest.mark.parametrize("matching_root", [True, False])
def test_real_launcher_preflight_checks_audit_layer_plan_before_runner(terminal_run, monkeypatch, matching_root):
    run = terminal_run(("ok",))
    orchestrator = Orchestrator(build_parser().parse_args([
        "--root", str(run.root), "--output-dir", str(run.root / "orchestrator"),
        "--profile", str(run.profile), "--spec-dir", str(run.root), "--game-dir", str(run.root),
    ]))
    audit = LAUNCHER.parents[1] / "optimization-audit-generalize-v1" / "audit_goal_progress_v2.py"
    orchestrator.tools.audit = audit
    plan = launcher.read(audit.with_name("audit-layer-plan-hardbench37-v1.json"))
    parser_path = run.root / "frozen/parser.py"
    parser_path.parent.mkdir()
    parser_path.write_text("# Offline preflight hashes but does not execute this source.\n")
    plan.update(root=str(run.root if matching_root else run.root / "wrong-root"), base_outputs=[],
                layers=[{**layer, "outputs": [], "entries": []} for layer in plan["layers"]],
                extra_roots=[{**item, "root": str(run.root / item["name"])} for item in plan["extra_roots"]],
                continuation_parser={"path": str(parser_path.relative_to(run.root)),
                                     "sha256": launcher.sha(parser_path)})
    plan_path = run.root / "audit-plan.json"
    write(plan_path, plan)
    monkeypatch.setenv("HARDBENCH_AUDIT_LAYER_PLAN", str(plan_path))
    orchestrator.state = orchestrator.fresh_state()
    entry = orchestrator.state["steps"]["06_launcher_instantiate"]
    run_tool = orchestrator.run_tool
    commands = []

    def offline_tool(step, command, **kwargs):
        commands.append(command[-1])
        if command[-1] == "--check-layer-plan":
            return run_tool(step, command, **kwargs)
        assert command[-1] == "--check"
        return {"returncode": 0, "stdout": "fixture launcher check", "stderr": ""}

    monkeypatch.setattr(orchestrator, "run_tool", offline_tool)
    official = run.root / "goal-progress.json"
    official.write_bytes(b"previous formal results")
    if matching_root:
        assert orchestrator.step_06_launcher_instantiate(entry) == "PASS"
        assert commands == ["--check-layer-plan", "--check"]
    else:
        with pytest.raises(StepFailure) as error:
            orchestrator.step_06_launcher_instantiate(entry)
        assert error.value.reason == "audit_layer_plan_preflight_failed"
        assert "Layer plan root does not match" in error.value.details["stderr_tail"]
        assert commands == ["--check-layer-plan"]
    assert official.read_bytes() == b"previous formal results"


@pytest.mark.parametrize("restored_step", ["MOCK", "PASS"])
@pytest.mark.parametrize("failure", [None, "--check-layer-plan", "--check"])
def test_resume_requires_live_preflight_before_first_dispatch(tmp_path, monkeypatch, restored_step, failure):
    out = tmp_path / "monitor"
    base = ["--root", str(tmp_path), "--output-dir", str(out),
            "--spec-dir", str(tmp_path), "--game-dir", str(tmp_path)]
    initial = Orchestrator(build_parser().parse_args(base))
    initial.state = initial.fresh_state()
    initial.state["steps"]["06_launcher_instantiate"].update(status=restored_step, result={"mode": restored_step})
    # The monitor was interrupted after persisting RUNNING, before recording any launch intent.
    initial.state["steps"]["09_launch_monitor"].update(status="RUNNING", attempts=1)
    initial.save_state()
    profile = tmp_path / "profiles/profile.json"
    write(profile, {"output_name": "formal"})
    session = Orchestrator(build_parser().parse_args(
        base + ["--resume", "--profile", str(profile), "--steps", "09_launch_monitor"]))
    session.tools.audit = Path(__file__)
    events = []

    def offline_tool(step, cmd, **kwargs):
        assert step == "06_launcher_instantiate"
        events.append(cmd[-1])
        return {"returncode": int(cmd[-1] == failure), "stdout": "", "stderr": ""}

    def spawn(cmd, **kwargs):
        assert failure is None
        events.append("spawn")
        assert "--launch" in cmd
        assert session._dispatch_intent(tmp_path / "formal").is_file()

        def wait(timeout):
            raise subprocess.TimeoutExpired(cmd, timeout)

        return SimpleNamespace(wait=wait)

    monkeypatch.setattr(session, "run_tool", offline_tool)
    monkeypatch.setattr(batch.subprocess, "Popen", spawn)
    assert session.run() == (0 if failure is None else 2)
    expected = ["--check-layer-plan"]
    if failure != "--check-layer-plan":
        expected.append("--check")
    if failure is None:
        expected.append("spawn")
        assert session.run() == 0
        assert session.state["batch_status"] == "WAITING_FOR_RECEIPT"
        assert session.state["steps"]["06_launcher_instantiate"]["status"] == "PASS"
        assert session.state["steps"]["09_launch_monitor"]["result"]["dispatch_state"] == "POSSIBLY_DISPATCHED"
        # A different orchestrator directory still cannot start the same output again.
        other = Orchestrator(build_parser().parse_args(
            base + ["--output-dir", str(tmp_path / "other"), "--profile", str(profile),
                    "--steps", "09_launch_monitor"]))
        monkeypatch.setattr(other, "run_tool", offline_tool)
        assert other.run() == 0
        assert other.state["batch_status"] == "WAITING_FOR_RECEIPT"
    else:
        assert not session._dispatch_intent(tmp_path / "formal").exists()
    assert events == expected


@pytest.mark.parametrize("outcome", ["spawn_error", "preclaim_exit", "legacy", "claimed", "claimed_exit"])
def test_dispatch_recovers_only_with_proof_of_no_launch(tmp_path, monkeypatch, outcome):
    profile = tmp_path / "profiles/profile.json"
    write(profile, {"output_name": "formal"})
    session = Orchestrator(build_parser().parse_args([
        "--root", str(tmp_path), "--output-dir", str(tmp_path / "monitor"),
        "--profile", str(profile), "--spec-dir", str(tmp_path), "--game-dir", str(tmp_path),
        "--steps", "09_launch_monitor",
    ]))
    session.tools.audit = Path(__file__)
    monkeypatch.setattr(session, "run_tool", lambda *a, **k: {"returncode": 0, "stdout": "", "stderr": ""})
    session.state = session.fresh_state()
    step = session.state["steps"]["09_launch_monitor"]
    step.update(status="RUNNING", attempts=1)
    if outcome == "legacy":
        del step["dispatch_intent_version"]
    elif outcome == "claimed":
        write(profile.with_name("launch-claim.json"), {})
    session.save_state()
    session.args.resume = True
    starts = 0

    def spawn(*args, **kwargs):
        nonlocal starts
        starts += 1
        assert outcome in {"spawn_error", "preclaim_exit", "claimed_exit"}
        if starts == 1:
            if outcome == "spawn_error":
                raise FileNotFoundError("offline fixture")
            if outcome == "claimed_exit":
                write(profile.with_name("launch-claim.json"), {})
            return SimpleNamespace(wait=lambda timeout: 2)
        write(profile.with_name("launch-state.json"), {"status": "RESERVED_NO_REFUND"})

        def wait(timeout):
            raise subprocess.TimeoutExpired(args[0], timeout)

        return SimpleNamespace(wait=wait)

    monkeypatch.setattr(batch.subprocess, "Popen", spawn)
    intent = session._dispatch_intent(tmp_path / "formal")
    if outcome == "claimed":
        assert session.run() == 0
        assert session.state["steps"]["09_launch_monitor"]["result"]["dispatch_state"] == "CLAIMED"
        assert starts == 0 and not intent.exists()
    elif outcome == "legacy":
        assert session.run() == 2
        assert session.state["steps"]["09_launch_monitor"]["error"]["reason"] == "legacy_launch_dispatch_unverified"
        assert starts == 0 and not intent.exists()
    elif outcome == "claimed_exit":
        assert session.run() == 2
        assert session.state["steps"]["09_launch_monitor"]["error"]["reason"] == \
            "launcher_exited_after_claim_without_receipt"
        assert starts == 1 and intent.exists()
    else:
        assert session.run() == 2
        assert starts == 1 and not intent.exists()
        session.args.force_rerun = "09_launch_monitor"
        assert session.run() == 0
        assert starts == 2 and intent.exists()
        assert session.state["batch_status"] == "WAITING_FOR_RECEIPT"


def test_concurrent_monitors_share_one_dispatch_intent(tmp_path, monkeypatch):
    profile = tmp_path / "profiles/profile.json"
    write(profile, {"output_name": "formal"})
    sessions = [Orchestrator(build_parser().parse_args([
        "--root", str(tmp_path), "--output-dir", str(tmp_path / name), "--profile", str(profile),
        "--spec-dir", str(tmp_path), "--game-dir", str(tmp_path),
    ])) for name in ("monitor-a", "monitor-b")]
    for session in sessions:
        session.state = session.fresh_state()
        session.tools.audit = Path(__file__)
        monkeypatch.setattr(session, "run_tool", lambda *a, **k: {"returncode": 0, "stdout": "", "stderr": ""})
    intent = sessions[0]._dispatch_intent(tmp_path / "formal")
    barrier = Barrier(2, timeout=5)
    original_write = batch.atomic_write_json
    starts = []

    def write_with_race(path, payload, **kwargs):
        if path == intent:
            barrier.wait()
        original_write(path, payload, **kwargs)

    def spawn(cmd, **kwargs):
        starts.append(cmd)

        def wait(timeout):
            raise subprocess.TimeoutExpired(cmd, timeout)

        return SimpleNamespace(wait=wait)

    monkeypatch.setattr(batch, "atomic_write_json", write_with_race)
    monkeypatch.setattr(batch.subprocess, "Popen", spawn)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda s: s.step_09_launch_monitor(s.state["steps"]["09_launch_monitor"]),
                                sessions))
    assert results == ["WAITING_FOR_RECEIPT"] * 2
    assert len(starts) == 1 and intent.is_file()


@pytest.mark.parametrize("outcome", ["partial", "missing_group_member", "config_warning",
                                     "publication_drift", "approved",
                                     "approval_retry_same", "approval_retry_drift"])
def test_real_orchestrator_resume_and_publication_order(terminal_run, monkeypatch, outcome):
    run = terminal_run(("ok", "outage") if outcome == "partial" else ("ok",),
                       partial_group=outcome == "missing_group_member")
    orchestrator = Orchestrator(build_parser().parse_args([
        "--root", str(run.root), "--output-dir", str(run.root / "orchestrator"),
        "--profile", str(run.profile), "--spec-dir", str(run.root), "--game-dir", str(run.root),
        "--resume",
    ]))
    orchestrator.tools.launch_template = LAUNCHER
    orchestrator.tools.audit = Path(__file__)
    orchestrator.artifacts_dir.mkdir(parents=True)
    orchestrator.state = orchestrator.fresh_state()
    steps = orchestrator.state["steps"]
    for step_id in STEP_IDS[:8]:
        steps[step_id]["status"] = "PASS"
    steps["01_intake_gate"]["result"] = {"worst_verdict": "ACQUIRABLE"}
    orchestrator.step_08_main_acceptance(steps["08_main_acceptance"])
    step09 = "09_launch_monitor"
    steps[step09].update(status="RUNNING", attempts=1)
    orchestrator.save_state()
    official = run.root / "goal-progress.json"
    official.write_bytes(b"previous official result")
    approval = run.output / "publication-approval.json"
    original_guard = run.guard.read_bytes()
    original_progress = run.progress.read_bytes()
    calls = []
    retry = outcome.startswith("approval_retry_")

    def no_launch(*_args):
        pytest.fail("Resuming a claimed real batch must not dispatch")

    def offline_tool(step, command, **_kwargs):
        calls.append(step)
        assert official.read_bytes() == b"previous official result"
        if step == "10_audit_refresh":
            assert not approval.exists()
            assert "--diagnostic-batch" in command and "--require-approved-batch" not in command
            write(Path(command[command.index("--output") + 1]), {"audit_engine": {"mode": "diagnostic"}})
        elif step == "11_config_verify":
            assert command[command.index("--workspace") + 1] == str(run.output)
            count = calls.count(step)
            assert approval.exists() == (retry and count > 1)
            write(Path(command[command.index("--out") + 1]) / "report.json", {
                "stats": {"generated_at": str(count), "duration_seconds": count,
                          "mode": ("changed" if outcome == "approval_retry_drift" and count > 1 else "pinned")},
                "workspaces": [{"workspace_root": str(run.output), "scan_seconds": count}],
            })
            if outcome == "config_warning":
                return {"returncode": 1, "stdout": "", "stderr": ""}
        elif step == "12_attribution":
            assert approval.exists() == (retry and calls.count(step) > 1)
            assert Path(command[command.index("--gp") + 1]).name == "diagnostic-goal-progress.json"
            if outcome == "publication_drift":
                # Even a slot field that does not break semantic replay must
                # remain byte-identical to the step-09 accepted evidence.
                slot = run.output / "T001/ok/slots/0001-r1.json"
                write(slot, {**launcher.read(slot), "first_attempt": {"valid": False}})
        elif step == "14_report":
            assert outcome == "approved" or retry
            assert command[-2:] == ["--require-approved-batch", str(run.output)]
            record = launcher.read(approval)
            assert record["guard_state_sha256"] == launcher.sha(run.guard)
            assert launcher.read(record["adjudication"])["decision"]["verdict"] == "COMPLETE"
            assert record["adjudication_sha256"] == launcher.sha(record["adjudication"])
            assert record["config_report_sha256"] == launcher.sha(record["config_report"])
            slot = run.output / "T001/ok/slots/0001-r1.json"
            assert record["evidence_sha256"][str(slot.relative_to(run.output))] == launcher.sha(slot)
            if retry and calls.count(step) == 1:
                return {"returncode": 1, "stdout": "", "stderr": "simulated audit failure"}
            official.write_bytes(b"approved result")
        else:
            pytest.fail(f"Unexpected step {step}")
        return {"returncode": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(orchestrator, "_start_launcher", no_launch)
    monkeypatch.setattr(orchestrator, "run_tool", offline_tool)
    # An interrupted monitor first sees an incomplete receipt. No later step
    # may run until the launcher has finished writing its terminal receipt.
    write(run.guard, {**launcher.read(run.guard), "status": "RESERVED_NO_REFUND"})
    assert orchestrator.run() == 0
    assert orchestrator.state["batch_status"] == "WAITING_FOR_RECEIPT"
    assert calls == []
    run.guard.write_bytes(original_guard)
    if retry:
        assert orchestrator.run() == 2
        assert orchestrator.state["steps"]["14_report"]["error"]["reason"] == "approved_publication_failed"
        assert official.read_bytes() == b"previous official result"
        approval_raw = approval.read_bytes()
        monkeypatch.setattr(batch, "utc_now", lambda: "2099-01-01T00:00:00Z")
        orchestrator.args.force_rerun = "11_config_verify"
        assert orchestrator.run() == (2 if outcome == "approval_retry_drift" else 0)
        assert approval.read_bytes() == approval_raw
        if outcome == "approval_retry_drift":
            assert calls.count("14_report") == 1
            assert orchestrator.state["steps"]["14_report"]["error"]["reason"] == "conflicting_publication_approval"
            assert official.read_bytes() == b"previous official result"
        else:
            assert calls.count("14_report") == 2
            assert official.read_bytes() == b"approved result"
        return
    if outcome == "publication_drift":
        assert orchestrator.run() == 2
        assert not approval.exists()
        assert official.read_bytes() == b"previous official result"
        assert orchestrator.state["steps"]["14_report"]["error"]["reason"] == \
            "launch_receipts_changed_after_reconciliation"
        return
    assert orchestrator.run() == 0
    steps = orchestrator.state["steps"]
    incomplete = outcome in {"partial", "missing_group_member"}
    assert steps[step09]["status"] == ("WARN" if incomplete else "PASS")
    assert steps[step09]["result"]["reconciled"] is True
    assert run.guard.read_bytes() == original_guard
    assert run.progress.read_bytes() == original_progress
    expected_calls = ["10_audit_refresh", "11_config_verify", "12_attribution"]
    if outcome == "approved":
        expected_calls.append("14_report")
        assert official.read_bytes() == b"approved result"
        assert orchestrator.state["batch_status"] == "COMPLETED"
        assert steps["14_report"]["result"]["publication"]["status"] == "PUBLISHED"
    else:
        assert not approval.exists()
        assert official.read_bytes() == b"previous official result"
        assert orchestrator.state["batch_status"] == (PARTIAL if incomplete else "NEEDS_HUMAN")
        assert steps["14_report"]["result"]["publication"]["status"] == "NOT_APPROVED"
    assert orchestrator.run() == 0
    assert calls == expected_calls


def test_frozen_continuation_pins_historical_vote_without_resending(terminal_run):
    run = terminal_run(imported=True)
    assert run.reconcile()["guard_terminal"] == COMPLETE
    slot = run.output / "T001/ok/slots/0001-r1.json"
    write(slot, {**launcher.read(slot), "verdict": "UNKNOWN"})
    with pytest.raises(LaunchReceiptError, match="imported artifact changed"):
        run.reconcile()


def test_grouped_receipt_and_outer_host_rejection(terminal_run):
    run = terminal_run(grouped=True)
    assert run.reconcile()["guard_terminal"] == COMPLETE
    host = run.output / "T001/ok/invocations/judgment-g0001-r1-a1/host-validation.json"
    write(host, {**launcher.read(host), "valid": False})
    with pytest.raises(LaunchReceiptError, match="does not match"):
        run.reconcile()


def test_partial_group_retains_only_host_accepted_members(terminal_run, monkeypatch):
    run = terminal_run(partial_group=True)
    monkeypatch.delenv("JUDGE_API_KEY")
    result = run.reconcile()
    assert result["guard_terminal"] == COMPLETE
    assert result["parents"] == [{"parent": "T001/ok", "terminal": "COMPLETED", "status": "NEEDS_RETRY",
                                  "planned_slots": 4, "completed_slots": 3, "failure": None,
                                  "grouped_missing_slots": ["0002-r1"]}]
    assert launcher.read(run.guard)["parents"]["T001/ok"]["grouped_missing_slots"] == ["0002-r1"]


@pytest.mark.parametrize("tamper,reason", [
    ("marker", "guard missing group members"),
    ("attempt", "reserved member"),
    ("slot_alias", "slot 0002-r1 does not match"),
    ("scope", "partial host membership"),
    ("accepted", "accepted group check"),
    ("wire", "provider answer hash mismatch"),
])
def test_rejects_unverified_partial_group(terminal_run, tamper, reason):
    run = terminal_run(partial_group=True)
    work = run.output / "T001/ok"
    call = "judgment-g0001-r1-a1"
    invocation = work / "invocations" / call
    if tamper == "marker":
        state = launcher.read(run.guard)
        del state["parents"]["T001/ok"]["grouped_missing_slots"]
        write(run.guard, state)
    elif tamper == "attempt":
        path = work / "judgment-batches/g0001-r1-a1.json"
        reservation = launcher.read(path)
        reservation["members"][1]["attempt_limit"] = 2
        write(path, reservation)
    elif tamper == "slot_alias":
        path = work / "slots/0002-r1.json"
        write(path, {**launcher.read(path), "batch_attempt": "judgment-batches/g0001-r2-a1.json"})
    elif tamper == "wire":
        path = invocation / "response-wire.bin"
        response = launcher.read(path)
        response["choices"][0]["message"]["content"] = '{"valid": false}'
        write(path, response)
        write(invocation / "api-response.json", response)
        process = launcher.read(invocation / "process.json")
        process["response_sha256"] = launcher.sha(path)
        write(invocation / "process.json", process)
        write(work / f"{call}-process.json", process)
    else:
        path = invocation / "host-validation.json"
        host = launcher.read(path)
        table = host["normalized"]
        if tamper == "scope":
            table["case_keys"].pop()
        else:
            table["accepted"][0]["reasoning"] = "not in the original check"
        write(path, {**host, "normalized_sha256": object_sha256(table)})
    with pytest.raises(LaunchReceiptError, match=reason):
        run.reconcile()


@pytest.mark.parametrize("kind", ["historical", "unknown", "mixed_claim", "mixed_acceptance"])
def test_only_consistent_trusted_launcher_fingerprints(terminal_run, kind):
    run = terminal_run()
    historical = "10f3b08ef76e4b939d143bce7ba6bba16ba213dae69dc49422ff9290e79fc982"
    live = run.root / "current-launcher.py"
    live.touch()
    current = launcher.sha(live)
    receipts = [run.guard, run.profile.with_name("launch-claim.json"),
                run.profile.with_name("main-acceptance.json")]
    for path in receipts:
        digest = ("1" * 64 if kind == "unknown" else current
                  if (kind, path.name) in (("mixed_claim", "launch-claim.json"),
                                          ("mixed_acceptance", "main-acceptance.json"))
                  else historical)
        write(path, {**launcher.read(path), "launcher_template_sha256": digest})
    if kind == "historical":
        assert reconcile_launch(run.root, run.profile, live)["receipt_sha256"]["launcher"] == historical
    else:
        expected = {"unknown": "untrusted launcher fingerprint", "mixed_claim": "launch claim",
                    "mixed_acceptance": "MAIN acceptance"}
        with pytest.raises(LaunchReceiptError, match=expected[kind]):
            reconcile_launch(run.root, run.profile, live)


@pytest.mark.parametrize("file,modify", [
    ("guard", {"status": "STOPPED_NO_REFUND"}),
    ("guard", {"status": "RESERVED_NO_REFUND"}),
    ("guard", {"status": "RUNNING"}),
    ("guard", {"schema": "older-launcher-state/v1"}),
    ("guard", {"first_failure": "stopped"}),
    ("guard", {"simulated": True}),
    ("guard", {"completion": {}}),
    ("guard", {"review_rejections": [{"parent": "T001/ok"}]}),
    ("guard", {"call_ledger": [{"parent": "T001/unknown", "name": "review-1"}]}),
    ("dispatch", {"output": "/different/output"}),
    ("dispatch", {"parents": {}}),
    ("dispatch", {"implicit_resume_or_retry": True}),
    ("profile", {"_note": "changed after acceptance"}),
    ("plan", {"extra": "not pinned"}),
    ("progress", {"status": "RUNNING"}),
    ("progress", {"finished_at": None}),
    ("progress", {"finished_at": "not a timestamp"}),
    ("progress", {"evaluated_parents": 2}),
    ("progress", {"tasks": {"T001": {"status": "COMPLETED", "parents": [
        {"parent_id": "ok", "status": "COMPLETED", "planned_slots": 4, "completed_slots": 3}]}}}),
])
def test_rejects_inconsistent_records(terminal_run, file, modify):
    run = terminal_run()
    path = getattr(run, file)
    write(path, {**launcher.read(path), **modify})
    with pytest.raises(LaunchReceiptError):
        run.reconcile()


@pytest.mark.parametrize("missing", [
    "launch-state.json", "launch-claim.json", "main-acceptance.json", "formal.dispatch.json",
    "formal/progress.json", "formal/T001/ok/validation-status.json", "formal/T001/ok/slots/0001-r1.json",
])
def test_rejects_missing_receipts(terminal_run, missing):
    run = terminal_run()
    path = run.root / missing
    if "/" not in missing and missing != "formal.dispatch.json":
        path = run.profile.parent / missing
    path.unlink()
    with pytest.raises(LaunchReceiptError):
        run.reconcile()


def test_rejects_a_failed_parent_with_completed_slot_accounting(terminal_run):
    run = terminal_run(("ok", "rejected"))
    status_path = run.output / "T001/rejected/validation-status.json"
    status = {**launcher.read(status_path), "planned_slots": 4, "completed_slots": 4}
    write(status_path, status)
    progress = launcher.read(run.progress)
    progress["tasks"]["T001"]["parents"][1] = status
    write(run.progress, progress)
    with pytest.raises(LaunchReceiptError, match="zero judgment accounting"):
        run.reconcile()

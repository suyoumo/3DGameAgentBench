"""Run a frozen whole-task manifest through native capture, atomic repeats and release.

Plans and specifications are inputs, not generated approval. Existing game sources
are copied without edits. A terminal missing slot stays missing; a rerun does not
silently reset its attempt budget. No model call is made by --capture-only.
Use --acquire-only for adaptive browser acquisition without subsequent judging.
New captures record scene video by default; policy.record_video=false opts out.
Retained captures are reused as-is, including older captures without video.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import getpass
import hashlib
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.atomic_scene import (
    JUDGE_PROMPT, aggregate_atomic, atomic_cases, _runtime_refs,
    _validate_error_attributions, validate_atomic_evidence,
)
from app.services.evidence_contract import (
    attach_evidence_contracts, canonical_hash, evaluator_fingerprint, file_sha256,
)
from app.services.evaluation_record import summarize_evaluation
from app.services.deepseek_judge import DEFAULT_BASE_URL, generation_request_parameters
from app.services.judge_request_parameters import generation_parameters
from app.services.judge_provenance import (
    InvocationResult, atomic_write_json, record_host_validation, verify_invocation,
)
from app.services.judge_repeat_metrics import summarize_atoms, summarize_repeats
from app.services.rubric_specification import validate_rubric_specification
from app.services.scene_harness import (
    InvalidAttempt, Plan, execute_plan, invoke_json, validate_captured_runtime,
)
from app.services.scoring import JudgeUnmeasurable
from scripts.plan_evaluation import plan_specification, verified_plan_rows
from scripts.release_readiness import evaluate


class EvaluationInterrupted(RuntimeError):
    """Infrastructure stopped the queue; retained votes and attempts remain usable."""


@contextmanager
def output_lock(output):
    """One writer, including concurrent coroutines in the same process."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    with (output / ".evaluation.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError(f"evaluation output is already in use: {output}") from error
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(Path(path), value)


def files(root):
    return {p.relative_to(root).as_posix(): file_sha256(p)
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


def reference(path):
    return {"path": str(Path(path).resolve()), "sha256": file_sha256(path)}


def validate_single(raw, scenario, binding, atom, runtime, work):
    """Apply the production evidence checks to the one provider-owned response."""
    if not isinstance(raw, dict) or raw.get("valid") is not True:
        raise InvalidAttempt("judge rejected the evidence or returned a non-object")
    rows = raw.get("scenarios")
    if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
            or rows[0].get("id") != scenario.id):
        raise InvalidAttempt("single-atom reply must contain its exact scenario")
    row = rows[0]
    checks = row.get("checks")
    if not isinstance(checks, list) or len(checks) != 1 or not isinstance(checks[0], dict):
        raise InvalidAttempt("single-atom reply must contain exactly one check")
    check = checks[0]
    if (check.get("atom_id"), check.get("case_id")) != (binding.atom_id, binding.case_id):
        raise InvalidAttempt("single-atom reply changed its atom/case")
    if (check.get("status") not in {"PASS", "FAIL", "UNKNOWN"}
            or not isinstance(check.get("reasoning"), str) or not check["reasoning"].strip()):
        raise InvalidAttempt("check needs a valid status and nonempty reasoning")
    if check["status"] == "UNKNOWN" and (
            not isinstance(check.get("unknown_reason"), str) or not check["unknown_reason"].strip()):
        raise InvalidAttempt("UNKNOWN requires its actual evidence gap")
    _validate_error_attributions(scenario.id, runtime.get("errors", []), row.get("runtime_errors", []), "runtime")
    _validate_error_attributions(scenario.id, runtime.get("console_errors", []),
                                row.get("console_error_attributions", []), "console")
    resolved = _runtime_refs(check.get("evidence_refs", []), runtime, work,
                             allow_navigation=binding.trigger_phase == "navigation")
    validate_atomic_evidence(atom, check, resolved, binding=binding, runtime=runtime, work=work)
    return check


def retained_judgment(work, name):
    """Recover a completed call without rewriting its original response or aliases."""
    process_path = work / f"{name}-process.json"
    if not process_path.exists():
        return None, None
    process = read(process_path)
    if process.get("status") != "completed":
        return None, None
    invocation = (work / process["invocation"]).resolve()
    if invocation.parent != work.resolve() / "invocations" or process.get("name") != name:
        raise ValueError("Cached invocation identity changed")
    checked = verify_invocation(invocation)
    request = read(work / f"{name}-request.json")
    if (checked["process"] != process or request.get("model") != process["model"]
            or request.get("prompt") != (invocation / "prompt.txt").read_text()):
        raise ValueError("Cached invocation bindings changed")
    if checked["parsed"] != read(work / f"{name}-parsed.json"):
        raise ValueError("Cached original response changed")
    validation = checked.get("host_validation")
    if validation and not validation["valid"]:
        return None, validation
    return InvocationResult(checked["parsed"], process["invocation"]), validation


def retained_truncation(work, name):
    """Recover a provider truncation even when cancellation prevented slot commit."""
    process_path = work / f"{name}-process.json"
    if not process_path.exists():
        return False
    process = read(process_path)
    if process.get("schema") != "judge-invocation/v1" or process.get("status") == "completed":
        return False
    invocation = (work / process["invocation"]).resolve()
    if invocation.parent != work.resolve() / "invocations" or process.get("name") != name:
        raise ValueError("Cached invocation identity changed")
    checked = verify_invocation(invocation, require_completed=False)
    request = read(work / f"{name}-request.json")
    if (checked["process"] != process or request.get("model") != process["model"]
            or request.get("prompt") != (invocation / "prompt.txt").read_text()):
        raise ValueError("Cached invocation bindings changed")
    if not process.get("response_sha256"):
        return False
    try:
        provider = read(invocation / "response-wire.bin")
    except (ValueError, UnicodeDecodeError):
        return False
    choices = provider.get("choices") if isinstance(provider, dict) else None
    return bool(isinstance(choices, list) and choices and isinstance(choices[0], dict)
                and provider.get("model") == process["model"]
                and choices[0].get("finish_reason") == "length")


def build_result(work, spec, plan, runtime, slots, harness):
    """Fuse only per-case observations; missing calls never become judge UNKNOWN."""
    by_case = {}
    for slot in slots:
        by_case.setdefault((slot["atom_id"], slot["case_id"]), []).append(slot)
    summaries, scenes = {}, []
    for scenario in plan.scenarios:
        checks = []
        errors, console = {}, {}
        for binding in scenario.atomic_checks:
            key = binding.atom_id, binding.case_id
            pair = sorted(by_case.get(key, []), key=lambda row: row["repeat"])
            summary = summarize_repeats(pair, expected_repeats=2)
            summaries[key] = summary
            if summary["all_state_agreement"]:
                raw = read(work / pair[0]["judgment"])
                check = deepcopy(raw["scenarios"][0]["checks"][0])
            else:
                check = {"atom_id": key[0], "case_id": key[1], "status": "UNKNOWN",
                         "unknown_reason": ("repeat_disagreement" if summary["judgments_completed"]
                                            else "missing_judgment"),
                         "reasoning": "Host fusion of independent original calls; see retained repeat records.",
                         "evidence_refs": []}
            checks.append(check)
            for slot in pair:
                if slot["judgment_completed"]:
                    row = read(work / slot["judgment"])["scenarios"][0]
                    for attribution in row.get("runtime_errors", []):
                        errors.setdefault(attribution["index"], attribution)
                    for attribution in row.get("console_error_attributions", []):
                        console.setdefault(attribution["index"], attribution)
        scenes.append({"id": scenario.id, "checks": checks,
                       **({"runtime_errors": list(errors.values())} if errors else {}),
                       **({"console_error_attributions": list(console.values())} if console else {})})
    fused = {"valid": True, "issues": [], "scenarios": scenes,
             "host_fusion": {"policy": "two_independent_judgments", "expected_repeats": 2}}
    criteria = [{"id": r["id"], "description": r["text"], "weight": r.get("weight", 1)}
                for r in spec["input"]["rubrics"]]
    unjudged = {scenario.id for scenario in plan.scenarios if all(
        summaries[binding.atom_id, binding.case_id]["completed_repeats"] == 0
        for binding in scenario.atomic_checks)}
    results = aggregate_atomic(plan, fused, criteria, spec, runtime, work, unjudged_scenarios=unjudged)
    for parent in results:
        for diagnostic in parent["diagnostics"]:
            key = diagnostic.get("atom_id"), diagnostic.get("case_id")
            if key in summaries:
                diagnostic["repeat_summary"] = summaries[key]
                diagnostic["judgment_completed"] = summaries[key]["judgments_completed"]
                diagnostic["repeat_judgments"] = by_case[key]
        required = [d for d in parent["diagnostics"] if d.get("atom_id")]
        incomplete = [d["id"] for d in required if not d["judgment_completed"]]
        parent.update(required_case_count=len(required), completed_case_count=len(required) - len(incomplete),
                      missing_case_ids=incomplete, judgments_completed=(
                          bool(required) and not incomplete and not parent.get("unresolved_requirement_count")))
    source_hashes = files(work / "source")
    metadata = attach_evidence_contracts(
        results, work=work, harness_id=harness, spec_sha256=canonical_hash(spec),
        source_hashes=source_hashes, plan_path=work / "plan.json", runtime_path=work / "runtime.json")
    write(work / "judgment.json", fused)
    write(work / "result.json", {"results": results, "source_sha256": source_hashes,
                               "game_sha256": files(work / "game"),
                               "repeat_summary": summarize_atoms(summaries.values()), **metadata})


def attempt_limits(work, jobs, policy, retry_failed=None, extra_attempts=3):
    """Persist each explicit retry allowance once; resuming never refills it."""
    base = policy.get("max_attempts", 4)  # Initial call plus three retries.
    if type(base) is not int or base < 1 or type(extra_attempts) is not int or extra_attempts < 1:
        raise ValueError("Attempt budgets must be positive integers")
    limits = {f"{index:04d}-r{repeat}.json": base for index, _, _, repeat in jobs}
    identity = {name: file_sha256(work / name) for name in ("request.json", "plan.json", "runtime.json")}
    for path in sorted((work / "retry-budgets").glob("*.json")):
        receipt = read(path)
        if receipt["inputs"] != identity or receipt["base_max_attempts"] != base:
            raise ValueError("Retry budget belongs to different frozen inputs")
        for name, ceiling in receipt["limits"].items():
            if name not in limits or type(ceiling) is not int or ceiling < base:
                raise ValueError("Invalid retained retry budget")
            limits[name] = max(limits[name], ceiling)
    if retry_failed is not None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", retry_failed):
            raise ValueError("Retry session needs a short filename-safe identifier")
        path = work / "retry-budgets" / f"{retry_failed}.json"
        if path.exists():
            if read(path)["extra_attempts"] != extra_attempts:
                raise ValueError("Existing retry session has a different allowance")
        else:
            selected = {}
            for name, ceiling in limits.items():
                slot_path = work / "slots" / name
                slot = read(slot_path) if slot_path.exists() else None
                if slot and (slot["judgment_completed"] or slot.get("preflight_error")
                             or slot.get("last_error_kind") == "truncated"):
                    continue
                # Unsent work keeps its original budget. Interrupted sent work can
                # be selected, but a retained valid response is always reused first.
                if slot or any(work.glob(f"judgment-{name[:-5]}-a*-request.json")):
                    selected[name] = ceiling + extra_attempts
            write(path, {"session": retry_failed, "inputs": identity,
                         "base_max_attempts": base, "extra_attempts": extra_attempts,
                         "limits": selected, "created_at": datetime.now(timezone.utc).isoformat()})
            limits.update(selected)
    return limits


async def judge_checkpoint(work, frozen, limiter, *, retry_failed=None, extra_attempts=3):
    request, plan, runtime = read(work / "request.json"), Plan.model_validate(read(work / "plan.json")), read(work / "runtime.json")
    adaptive = any(s.acquisition_mode == "adaptive" for s in plan.scenarios)
    if adaptive:
        validate_captured_runtime(plan, runtime, work)
    spec, policy = request["rubric_specification"], frozen["manifest"]["policy"]
    atoms = {(r["atom_id"], r["case_id"]): r["atom"] for r in atomic_cases(spec)}
    runtime_map = {r["id"]: r for r in runtime}
    protected = {name: file_sha256(work / name) for name in
                 ("request.json", "plan.json", "runtime.json", "review.json", "interventions.json")}
    image_hashes = files(work / "screenshots")
    acquisition_hashes = files(work / "acquisition") if adaptive else None
    jobs = [(index, scenario, binding, repeat)
            for index, (scenario, binding) in enumerate(
                ((s, b) for s in plan.scenarios for b in s.atomic_checks), 1)
            for repeat in (1, 2)]
    interruption = {}
    global_failures = {"service", "rate_limit", "auth", "quota", "access_denied", "binary_missing"}
    model = policy["harness"].split("+", 1)[-1]
    endpoint = os.environ.get("JUDGE_BASE_URL") or os.environ.get("DEEPSEEK_BASE_URL", DEFAULT_BASE_URL)
    judge_settings = {
        "model": model, "endpoint_sha256": hashlib.sha256(endpoint.encode()).hexdigest(),
        "parameters": generation_parameters(generation_request_parameters(model), source="api_request")["sent"],
    } if policy["harness"].startswith("deepseek-api+") else {"harness": policy["harness"]}

    def verify():
        if evaluator_fingerprint()[1] != frozen["evaluator_code_sha256"]:
            raise ValueError("Evaluator changed during the frozen run")
        if any(file_sha256(work / name) != digest for name, digest in protected.items()):
            raise ValueError("Frozen input changed")
        if files(work / "screenshots") != image_hashes:
            raise ValueError("Frozen screenshots changed")
        if adaptive and files(work / "acquisition") != acquisition_hashes:
            raise ValueError("Frozen acquisition records changed")
        if files(work / "source") != frozen["sources"][str(request["checkpoint"])]:
            raise ValueError("Frozen source changed")
        if files(work / "game") != frozen["sources"][str(request["checkpoint"])]:
            raise ValueError("Captured game differs from original source")

    def verify_judge(name):
        if "parameters" not in judge_settings:
            return
        process = read(work / f"{name}-process.json")
        if (any(process.get(key) != judge_settings[key] for key in ("model", "endpoint_sha256"))
                or process.get("request_parameters", {}).get("sent") != judge_settings["parameters"]):
            raise ValueError("Retained judgment uses different judge model/parameters/endpoint")

    verify()
    resume_identity = {"inputs": protected, "screenshots": image_hashes,
                       "source": frozen["sources"][str(request["checkpoint"])],
                       "evaluator": frozen["evaluator_code_sha256"], "judge": judge_settings}
    if adaptive:
        resume_identity["acquisition"] = acquisition_hashes
    identity_path = work / "resume-identity.json"
    if identity_path.exists() and read(identity_path) != resume_identity:
        raise ValueError("Resume inputs or judge configuration changed")
    if not identity_path.exists():
        for path in (work / "slots").glob("*.json"):
            cached = read(path)
            if cached["judgment_completed"]:
                verify_judge(cached["process"].removesuffix("-process.json"))
        write(identity_path, resume_identity)
    limits = attempt_limits(work, jobs, policy, retry_failed, extra_attempts)

    async def call(index, scenario, binding, repeat):
        slot_path = work / "slots" / f"{index:04d}-r{repeat}.json"
        key = binding.atom_id, binding.case_id
        limit = limits[slot_path.name]
        async with limiter:
            verify()
            slot = {"atom_id": key[0], "case_id": key[1], "scenario_id": scenario.id,
                    "repeat": repeat, "verdict": "UNKNOWN", "judgment_completed": False,
                    "accepted_attempt": None, "first_attempt": {"valid": False}}
            if slot_path.exists():
                slot = read(slot_path)
                if (slot["atom_id"], slot["case_id"], slot["scenario_id"], slot["repeat"]) != (
                        key[0], key[1], scenario.id, repeat):
                    raise ValueError("Cached slot identity changed")
                if slot["judgment_completed"]:
                    attempt = slot["accepted_attempt"]
                    if type(attempt) is not int or not 1 <= attempt <= limit:
                        raise ValueError("Cached attempt budget changed")
                    name = f"judgment-{index:04d}-r{repeat}-a{attempt}"
                    verify_judge(name)
                    if (slot["judgment"], slot["process"]) != (f"{name}-parsed.json", f"{name}-process.json"):
                        raise ValueError("Cached slot aliases changed")
                    response, validation = retained_judgment(work, name)
                    if response is None or not validation:
                        raise ValueError("Cached slot lacks its accepted original invocation")
                    check = validate_single(response, scenario, binding, atoms[key], runtime_map[scenario.id], work)
                    if slot["verdict"] != check["status"] or validation["normalized"] != check:
                        raise ValueError("Cached slot differs from its original judgment")
                    return slot
                if (slot.get("preflight_error") or slot.get("last_error_kind") == "truncated"
                        or (slot.get("resume_state") != "paused" and limit <=
                            slot.get("attempt_limit", policy.get("max_attempts", 4)))):
                    return slot
                archive = work / "slot-history" / f"{slot_path.stem}-{canonical_hash(slot)}.json"
                if not archive.exists():
                    write(archive, slot)
            if interruption:
                # A missing provider judgment is not a valid UNKNOWN. Keep queued,
                # unsent work out of slots so a restart can still execute it.
                return {**slot, "resume_state": "not_started"}
            prompt = JUDGE_PROMPT
            slot.pop("resume_state", None)
            retained_truncated = False
            for attempt in range(1, limit + 1):
                name = f"judgment-{index:04d}-r{repeat}-a{attempt}"
                response, validation = None, None
                if (work / f"{name}-request.json").exists():
                    response, validation = retained_judgment(work, name)
                    if response is not None:
                        verify_judge(name)
                    if response is None:
                        if retained_truncation(work, name):
                            verify_judge(name)
                            retained_truncated = True
                        # Interrupted or rejected attempts still consume their original budget.
                        continue
                elif retained_truncated:
                    # Older runners may have archived a valid later response.
                    # Reuse those receipts, but never send a new identical call.
                    continue
                try:
                    verify()
                    if response is None:
                        if interruption:
                            slot["resume_state"] = "paused"
                            break
                        invocation = asyncio.create_task(invoke_json(
                            work, prompt, name, policy["harness"], policy["timeout_seconds"],
                            scenario_ids=[scenario.id], atomic_scope=key))
                        try:
                            response = await asyncio.shield(invocation)
                        except asyncio.CancelledError:
                            # Thread-backed transports can still receive and archive
                            # an answer after task cancellation. Keep the writer lock
                            # until they finish; resume can then reuse that receipt.
                            await asyncio.gather(invocation, return_exceptions=True)
                            raise
                    check = validate_single(response, scenario, binding, atoms[key], runtime_map[scenario.id], work)
                    if validation is None:
                        record_host_validation(work, response, valid=True, normalized=check)
                    elif validation["normalized"] != check:
                        raise ValueError("Cached host validation differs from original judgment")
                    slot.update(verdict=check["status"], judgment_completed=True, accepted_attempt=attempt,
                                judgment=f"{name}-parsed.json", process=f"{name}-process.json",
                                first_attempt={"valid": attempt == 1, **({"verdict": check["status"]} if attempt == 1 else {})})
                    break
                except (JudgeUnmeasurable, TimeoutError, ValueError) as error:
                    if validation is not None:
                        raise
                    if response is not None:
                        record_host_validation(work, response, valid=False, error=str(error))
                    slot["last_error_type"] = type(error).__name__
                    slot.pop("last_error_kind", None)
                    if isinstance(error, InvalidAttempt) and not (work / f"{name}-request.json").exists():
                        # An unchanged local payload cannot repair itself by repeating it.
                        # Preserve the cause separately from provider/answer failures.
                        slot["preflight_error"] = str(error)[:4000]
                        break
                    # Feedback is a validation error, never a requested verdict.
                    if isinstance(error, InvalidAttempt):
                        prompt = JUDGE_PROMPT + "\nPrevious response failed host validation. Independently re-evaluate " \
                            "the same unchanged evidence; do not preserve a previous status. Validation feedback:\n" + str(error)[:4000]
                    if isinstance(error, JudgeUnmeasurable):
                        slot["last_error_kind"] = error.kind
                        # A frozen request budget must not be spent repeatedly on a
                        # known truncated answer. Change transport/budget explicitly.
                        if error.kind == "truncated" or not error.retryable:
                            if error.kind in global_failures:
                                interruption.update(kind=error.kind, slot=slot_path.name)
                            break
                    kind = error.kind if isinstance(error, JudgeUnmeasurable) else (
                        "service" if isinstance(error, TimeoutError) else None)
                    if kind in global_failures:
                        slot["last_error_kind"] = kind
                        if attempt == limit:
                            interruption.update(kind=kind, slot=slot_path.name)
                        elif not interruption:
                            await asyncio.sleep(min(2 ** (attempt - 1), 8))
                finally:
                    verify()
            if retained_truncated and not slot["judgment_completed"]:
                slot.update(last_error_type="JudgeUnmeasurable", last_error_kind="truncated")
            if (interruption and not slot["judgment_completed"]
                    and attempt < limit and slot.get("last_error_kind") in global_failures):
                slot["resume_state"] = "paused"
            slot["attempt_limit"] = limit
            slot["finished_at"] = datetime.now(timezone.utc).isoformat()
            write(slot_path, slot)
            print(json.dumps({"checkpoint": request["checkpoint"], **slot}, ensure_ascii=False), flush=True)
            return slot

    tasks = [asyncio.create_task(call(*job)) for job in jobs]
    try:
        slots = await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    build_result(work, spec, plan, runtime, slots, policy["harness"])
    write(work / "evaluation-record.json", summarize_evaluation(work, verify=True))
    write(work / "resume-status.json", {
        "status": "PAUSED" if interruption else "FINISHED",
        "planned_slots": len(jobs),
        "completed_slots": sum(slot["judgment_completed"] for slot in slots),
        "unsent_slots": [f"{index:04d}-r{repeat}.json" for index, _, _, repeat in jobs
                         if not (work / "slots" / f"{index:04d}-r{repeat}.json").exists()],
        "interruption": interruption or None,
    })
    if interruption:
        raise EvaluationInterrupted(f"Judge infrastructure interrupted: {interruption}")
    return slots


async def _run(manifest_path, output, capture_only=False, checkpoints=None, *,
               retry_failed=None, extra_attempts=3, previous_driver=None, acquire_only=False):
    manifest = read(manifest_path)
    policy = manifest["policy"]
    if capture_only and acquire_only:
        raise ValueError("--capture-only and --acquire-only are mutually exclusive")
    if capture_only and any(
            scenario.acquisition_mode == "adaptive"
            for item in manifest["checkpoints"]
            if not checkpoints or item["checkpoint"] in checkpoints
            for scenario in Plan.model_validate(read(item["plan"])).scenarios):
        raise ValueError("Adaptive acquisition calls a model; use --acquire-only instead of --capture-only")
    evidence_only = capture_only or acquire_only
    record_video = policy.get("record_video", True)
    if type(record_video) is not bool:
        raise ValueError("policy.record_video must be a boolean")
    output.mkdir(parents=True, exist_ok=True)
    frozen_path = output / "frozen-run.json"
    sources = {str(row["checkpoint"]): files(Path(row["source"])) for row in manifest["checkpoints"]}
    inputs = {str(Path(row[field]).resolve()): file_sha256(row[field])
              for row in manifest["checkpoints"] for field in ("specification", "plan", "review")}
    frozen = {"manifest": manifest, "manifest_sha256": file_sha256(manifest_path), "sources": sources,
              "inputs": inputs, "driver_sha256": file_sha256(__file__),
              "evaluator_code_sha256": evaluator_fingerprint()[1]}
    if frozen_path.exists():
        previous = read(frozen_path)
        if previous != frozen:
            # Explicit scheduler-only migration. Evidence/evaluator/judge policy
            # still have to match exactly; the old frozen manifest is retained.
            if {k: v for k, v in previous.items() if k != "driver_sha256"} != {
                    k: v for k, v in frozen.items() if k != "driver_sha256"}:
                raise ValueError("Frozen run inputs/code changed; use a new output root")
            transition_path = output / "driver-transitions" / f'{frozen["driver_sha256"]}.json'
            transition = {"previous_driver_sha256": previous["driver_sha256"],
                          "driver_sha256": frozen["driver_sha256"],
                          "frozen_run_sha256": file_sha256(frozen_path)}
            if transition_path.exists():
                if read(transition_path) != transition:
                    raise ValueError("Driver migration identity changed")
            elif previous_driver and file_sha256(previous_driver) == previous["driver_sha256"]:
                write(transition_path, transition)
            else:
                raise ValueError("Driver changed; explicitly provide --previous-driver with its frozen source")
    else:
        write(frozen_path, frozen)
    expected = list(range(1, manifest["final_checkpoint"] + 1))
    if [r["checkpoint"] for r in manifest["checkpoints"]] != expected:
        raise ValueError("Manifest must contain every original checkpoint in order")
    if checkpoints and (set(checkpoints) - set(expected) or len(set(checkpoints)) != len(checkpoints)):
        raise ValueError("Selected checkpoints must exist exactly once in the manifest")
    if not capture_only:
        if not os.environ.get("JUDGE_API_KEY"):
            os.environ["JUDGE_API_KEY"] = getpass.getpass("Step-5 credential (not echoed): ")
        os.environ.update(JUDGE_BASE_URL=policy["base_url"], JUDGE_TRANSPORT="stepfun-openai-chat",
                          JUDGE_MAX_OUTPUT_TOKENS=str(policy["max_output_tokens"]), JUDGE_USE_CURL="1",
                          JUDGE_DISABLE_THINKING="0")
        os.environ.pop("JUDGE_REASONING_EFFORT", None)
    limiter = asyncio.Semaphore(policy["concurrency"])
    started = time.monotonic()
    bundles = []
    completed_slots = missing_slots = 0
    for item in manifest["checkpoints"]:
        cp = item["checkpoint"]
        if checkpoints and cp not in checkpoints:
            continue
        work = output / f"cp{cp}"
        work.mkdir(exist_ok=True)
        spec = validate_rubric_specification(read(item["specification"]))
        plan = Plan.model_validate(read(item["plan"]))
        criteria = [{"id": r["id"], "description": r["text"], "weight": r.get("weight", 1)}
                    for r in spec["input"]["rubrics"]]
        plan.check_coverage(criteria, spec)
        routing = verified_plan_rows(spec, plan_specification(spec, file_sha256(item["specification"])))
        for entry in plan.unplannable:
            route = routing[entry.atom_id]
            if route["route"] != "runtime_unsupported" or not set(route["selected_evidence"]) & {"geometry", "video", "audio"}:
                raise ValueError("Supported cases must have an actual capture and two judgments")
        if not (work / "request.json").exists():
            shutil.copytree(item["source"], work / "source")
            shutil.copytree(item["source"], work / "game")
            write(work / "request.json", {"entry": item.get("entry", "index.html"),
                  "checkpoint": cp, "task_prompt": spec["input"]["task_prompt"], "criteria": criteria,
                  "rubric_specification": spec, "judge_harness": policy["harness"], "progress_harness": policy["harness"],
                  "record_video": record_video})
            write(work / "plan.json", plan.model_dump(mode="json"))
            write(work / "review.json", read(item["review"]))
            write(work / "interventions.json", [])
        if not (work / "capture-completed.json").exists():
            if (work / "runtime.json").exists():
                raise ValueError("Incomplete capture retained; correct acquisition in a new frozen run")
            runtime = await execute_plan(
                work / "game", item.get("entry", "index.html"), plan, work, record_video=record_video)
            validate_captured_runtime(plan, runtime, work, record_video=record_video)
            write(work / "capture-completed.json", {
                "files": files(work), "judge_calls": 0, "record_video": record_video})
        else:
            for name, digest in read(work / "capture-completed.json")["files"].items():
                if file_sha256(work / name) != digest:
                    raise ValueError("Retained capture changed")
        if evidence_only:
            if acquire_only:
                write(work / "evaluation-record.json", summarize_evaluation(work, verify=True))
            continue
        try:
            slots = await judge_checkpoint(work, frozen, limiter,
                                           retry_failed=retry_failed, extra_attempts=extra_attempts)
        except EvaluationInterrupted:
            write(output / "progress.json", {"status": "PAUSED", "interrupted_checkpoint": cp,
                                            "wall_seconds": time.monotonic() - started})
            raise
        completed_slots += sum(slot["judgment_completed"] for slot in slots)
        missing_slots += sum(not slot["judgment_completed"] for slot in slots)
        bundles.append({"checkpoint": cp, "specification": reference(item["specification"]),
                        "candidate": {"id": f'{manifest["task"]}-cp{cp}', "model": manifest["model"],
                                      "directory": str(work.resolve()), "files": files(work),
                                      "repeats": [{"judgment": s["judgment"], "process": s["process"]}
                                                  for s in slots if s["judgment_completed"]]}})
        write(output / "progress.json", {"finished_checkpoint": cp, "wall_seconds": time.monotonic() - started})
    if not evidence_only and len(bundles) == manifest["final_checkpoint"]:
        document = {"task": manifest["task"], "final_checkpoint": manifest["final_checkpoint"],
                    "scope": {"kind": "task"}, "artifacts": {"checkpoints": bundles}}
        write(output / "release-input.json", document)
        report = evaluate(document, sota_model=manifest["model"], base_dir=output)
        write(output / "release-report.json", report)
        write(output / "evaluation-record.json", summarize_evaluation(output, verify=True))
        print(json.dumps({"status": report["status"], "failed_reasons": report["failed_reasons"]}), flush=True)
    status = {"status": "ACQUIRED" if acquire_only else "CAPTURED" if capture_only else "NEEDS_RETRY" if missing_slots else "COMPLETED",
              "completed_slots": completed_slots, "missing_slots": missing_slots,
              "wall_seconds": time.monotonic() - started}
    write(output / "progress.json", status)
    return status


async def run(manifest_path, output, capture_only=False, checkpoints=None, **kwargs):
    with output_lock(output):
        try:
            return await _run(manifest_path, output, capture_only, checkpoints, **kwargs)
        except asyncio.CancelledError:
            write(output / "progress.json", {"status": "INTERRUPTED",
                                            "reason": "caller_cancelled",
                                            "retained_requests_consume_their_original_budget": True})
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--capture-only", action="store_true")
    parser.add_argument("--acquire-only", action="store_true",
                        help="Allow adaptive acquisition model calls, then stop before judging")
    parser.add_argument("--checkpoint", type=int, action="append")
    parser.add_argument("--resume", action="store_true",
                        help="Resume retained capture and judgments (also the default for an existing output)")
    parser.add_argument("--retry-failed", metavar="SESSION",
                        help="Named, persistent allowance for failed slots; reuse the same name after interruption")
    parser.add_argument("--extra-attempts", type=int, default=3,
                        help="Additional calls per failed slot in this retry session (default: 3)")
    parser.add_argument("--previous-driver", type=Path,
                        help="Explicitly adopt a scheduler update using the exact archived old driver")
    args = parser.parse_args()
    asyncio.run(run(args.manifest, args.output, args.capture_only, args.checkpoint,
                    retry_failed=args.retry_failed, extra_attempts=args.extra_attempts,
                    previous_driver=args.previous_driver, acquire_only=args.acquire_only))

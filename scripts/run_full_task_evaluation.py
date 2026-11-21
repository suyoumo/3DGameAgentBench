"""Run a frozen whole-task manifest through native capture, atomic repeats and release.

Plans and specifications are inputs, not generated approval: each plan passes the same
review gate, advisory safe subset and reviewed bridge as run_artifact_validation. Existing
game sources are preserved; optional checkpoint.atomic_start files bind a reviewed progress overlay.
A terminal missing slot stays missing; a rerun does not
silently reset its attempt budget. No model call is made by --capture-only.
Use --acquire-only for adaptive browser acquisition without subsequent judging.
New captures record scene video by default; policy.record_video=false opts out.
Retained captures are reused as-is, including older captures without video.
Each checkpoint supplies the public track. The final checkpoint may include `hidden` (a
release bundle with a hash-bound specification and candidate archive, paths relative to
the release output) or `hidden_empty_authoring` (an audited empty table), never both.
"""
from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from contextvars import copy_context
from copy import deepcopy
from datetime import datetime, timezone
from functools import partial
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
from app.services.atomic_plugin import validate_atomic_binding, validate_case_policies
from app.services.atomic_plugin_capture import validate_atomic_plugin_capture
from app.services.atomic_plugin_runtime import PluginEpochLedger, install_atomic_overlay
from app.services.evidence_contract import (
    attach_evidence_contracts, canonical_hash, evaluator_fingerprint, file_sha256,
)
from app.services.evaluation_record import summarize_evaluation
from app.services.deepseek_judge import DEFAULT_BASE_URL, generation_request_parameters, output_token_budget
from app.services.judge_request_parameters import generation_parameters
from app.services.judge_provenance import (
    InvocationResult, atomic_write_json, record_host_validation, verify_invocation,
)
from app.services.judge_repeat_metrics import summarize_atoms, summarize_repeats
from app.services.judgment_sample_visibility import visibility_from_prompt, validate_check_visibility
from app.services.rubric_specification import validate_rubric_specification
from app.services.progress_plugin import install_plugin
from app.services.scene_checkpoint import SceneCheckpointStore
from app.services.scene_harness import (
    ATOMIC_PLUGIN_JUDGE_RULES, InvalidAttempt, Plan, TaskCaptureFailure, _atomic_plugin_material,
    _check_atomic_plugin_plan, execute_plan, invoke_json, validate_captured_runtime, validate_captured_scene,
    bind_plan_actor, plan_actor_binding_record, apply_insertions,
)
from app.services.scene_payload import accepts_sparse_samples
from app.services.scene_syntax import check_inserted_javascript, check_plan_javascript
from app.services.scoring import JudgeUnmeasurable
from scripts.plan_evaluation import plan_specification, verified_plan_rows
from scripts.release_readiness import evaluate
from scripts.artifact_stage_retry import is_infrastructure_failure
from scripts.evidence_routing import evidence_selection


AUTO_JUDGE_RETRY = "auto-judge-pass-2"
# usage_limit: a Codex subscription usage limit stops like exhausted quota.
JUDGE_HARD_STOPS = frozenset({"auth", "quota", "access_denied", "binary_missing", "model_mismatch",
                              "usage_limit"})
# A credential this process prompted for is stored in os.environ; bind it to its endpoint.
_PROMPTED_CREDENTIAL = {}


class EvaluationInterrupted(RuntimeError):
    """Infrastructure stopped the queue; retained votes and attempts remain usable."""


class JudgeInfrastructureInterrupted(EvaluationInterrupted):
    """Identify a judge outage so a batch can isolate transient parent failures."""
    def __init__(self, interruption):
        self.kind = interruption["kind"]
        super().__init__(f"Judge infrastructure interrupted: {interruption}")


class JudgeDispatchStopped(JudgeInfrastructureInterrupted):
    """A shared judge hard stop denied a new dispatch, not an in-flight call."""


_LOCAL_CHECK_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="evaluation-check")


async def run_local_check(function, *args, **kwargs):
    """Serialize local checks off-loop and drain submitted work before cancelling."""
    pending = asyncio.get_running_loop().run_in_executor(
        _LOCAL_CHECK_EXECUTOR, partial(copy_context().run, function, *args, **kwargs))
    cancelled = None
    while not pending.done():
        try:
            await asyncio.shield(pending)
        except asyncio.CancelledError as error:
            # A repeated cancellation must not release the caller's output lock
            # while its worker still reads or validates that output.
            cancelled = error
        except BaseException:
            break  # Propagate the worker's result below, after it has finished.
    if cancelled is not None:
        if not pending.cancelled():
            pending.exception()
        raise cancelled
    return pending.result()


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


def initialize_checkpoint(work, source, source_files, staging, *, plugin_context, plugin_start,
                          plan, game_files):
    """Finish only an exact, pre-acquisition initialization."""
    retained = {path.name for path in work.iterdir()}

    def refuse(reason):
        raise ValueError(f"Incomplete checkpoint staging {reason}; preserve it and use a new output root")

    if retained:
        # Unrecognized entries may belong to capture or a consumed actor/epoch budget.
        if plugin_context is not None or retained - (staging.keys() | {"source", "game"}):
            refuse("contains plugin state or non-staging artifacts")
        for name in ("source", "game"):
            tree = work / name
            if (not tree.is_dir() or tree.is_symlink()
                    or any(path.is_symlink() or not (path.is_dir() or path.is_file())
                           for path in tree.rglob("*"))
                    or files(tree) != (game_files if name == "game" else source_files)):
                refuse(f"has a missing or changed {name} tree")
        for name in retained & staging.keys():
            path = work / name
            expected = (json.dumps(staging[name], ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
            if path.is_symlink() or not path.is_file() or path.read_bytes() != expected:
                refuse(f"has changed bytes in {name}")
    else:
        shutil.copytree(source, work / "source")
        shutil.copytree(source, work / "game")
        if plugin_context is not None:
            write(work / "atomic-start.json", plugin_start)
            write(work / "atomic-plugin-overlay.json",
                  install_atomic_overlay((work / "source").resolve(), (work / "game").resolve(), plugin_context))
        # The game copy receives only the reviewed plan's additive insertions.
        if apply_insertions(work / "game", plan) != staging["interventions.json"]:
            refuse("differs from the reviewed bridge")
    # request.json is the commit marker for fresh staging; leave matching legacy bytes untouched.
    for name, value in staging.items():
        if name not in retained:
            write(work / name, value)


def reference(path):
    return {"path": str(Path(path).resolve()), "sha256": file_sha256(path)}


def atomic_plugin_code_hashes():
    """Keep optional plugin code in its own identity, preserving unbound runs."""
    root = Path(__file__).resolve().parents[1] / "app/services"
    return {name: file_sha256(root / name) for name in (
        "atomic_plugin.py", "atomic_plugin_capture.py", "atomic_plugin_runtime.py",
        "progress_plugin.py", "progress_contract.py", "progress_validation.py",
        "scene_start.py", "start_mapping.py")}


def load_atomic_start(path, spec, source, entry):
    """Load an explicit host binding; relative history paths use this file's directory."""
    path = Path(path).resolve()
    saved = read(path)
    if not isinstance(saved, dict) or set(saved) != {"atomic_start_binding", "atomic_start_policies"}:
        raise ValueError("atomic_start requires atomic_start_binding and atomic_start_policies")
    saved["atomic_start_policies"] = [
        policy.model_dump(mode="json") for policy in validate_case_policies(spec, saved["atomic_start_policies"])]
    for policy in saved["atomic_start_policies"]:
        for ref in policy.get("history_refs", []):
            if isinstance(ref.get("path"), str):
                ref["path"] = str((path.parent / ref["path"]).resolve())
    context = validate_atomic_binding(saved["atomic_start_binding"], spec, source, entry,
                                      saved["atomic_start_policies"])
    inputs = {str(path): file_sha256(path), **{
        ref["path"]: ref["sha256"] for policy in context.policies.values() for ref in policy.history_refs}}
    return saved, context, inputs


def validate_plugin_capture(work, request, plan, runtime):
    """Verify the exact host start and its actual invocation before any judgment."""
    saved = read(work / "atomic-start.json")
    context = validate_atomic_binding(saved["atomic_start_binding"], request["rubric_specification"],
                                      work / "source", request["entry"], saved["atomic_start_policies"])
    if request["atomic_plugin"] != _atomic_plugin_material(context):
        raise ValueError("Frozen atomic plugin request differs from its binding")
    _check_atomic_plugin_plan(context, plan)
    validate_captured_runtime(plan, runtime, work, record_video=request.get("record_video", False))
    validate_atomic_plugin_capture(context, plan, runtime, work)
    overlay = read(work / "atomic-plugin-overlay.json")
    if overlay.get("binding") != context.metadata:
        raise ValueError("Frozen atomic plugin overlay binding changed")
    return context


def find_original_check(raw, scenario_id, atom_id, case_id):
    """Locate the unique original row/check without cropping or rewriting the response."""
    rows = raw.get("scenarios") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        raise InvalidAttempt("judge reply must contain scenario rows")
    matches = [row for row in rows if isinstance(row, dict) and row.get("id") == scenario_id]
    if len(matches) != 1:
        raise InvalidAttempt(f"{scenario_id}: missing or duplicate original scenario")
    row = matches[0]
    checks = row.get("checks")
    if not isinstance(checks, list):
        raise InvalidAttempt(f"{scenario_id}: checks must be an array")
    matches = [check for check in checks if isinstance(check, dict)
               and (check.get("atom_id"), check.get("case_id")) == (atom_id, case_id)]
    if len(matches) != 1:
        raise InvalidAttempt(f"{scenario_id}/{atom_id}/{case_id}: missing or duplicate original check")
    return row, matches[0]


def _invocation_visibility(raw, work):
    # Plain legacy verdicts have no native receipt. Never downgrade a native result.
    if not isinstance(raw, InvocationResult):
        return None
    try:
        relative = Path(raw.invocation_path)
        root = Path(work).resolve()
        path = root / relative
        if (relative.parent != Path("invocations") or relative.name == ".."
                or path.resolve(strict=True) != path):
            raise ValueError("invalid judgment invocation path")
        process_path, prompt_path = path / "process.json", path / "prompt.txt"
        if process_path.is_symlink() or prompt_path.is_symlink():
            raise ValueError("symlinked judgment invocation record")
        process = read(process_path)
        prompt = prompt_path.read_bytes()
        if (not isinstance(process, dict) or process.get("invocation_id") != path.name
                or process.get("invocation") != relative.as_posix()
                or process.get("prompt_sha256") != hashlib.sha256(prompt).hexdigest()):
            raise ValueError("judgment invocation identity or prompt hash mismatch")
        return visibility_from_prompt(prompt.decode("utf-8"))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
        raise InvalidAttempt(f"Invalid judgment prompt binding: {error}") from error


def _validate_original_check(row, check, scenario, binding, atom, runtime, work, visibility):
    if runtime.get("id") != scenario.id:
        raise InvalidAttempt("atomic evidence runtime belongs to a different scenario")
    if (check.get("status") not in {"PASS", "FAIL", "UNKNOWN"}
            or not isinstance(check.get("reasoning"), str) or not check["reasoning"].strip()):
        raise InvalidAttempt("check needs a valid status and nonempty reasoning")
    if check["status"] == "UNKNOWN" and (
            not isinstance(check.get("unknown_reason"), str) or not check["unknown_reason"].strip()):
        raise InvalidAttempt("UNKNOWN requires its actual evidence gap")
    _validate_error_attributions(scenario.id, runtime.get("errors", []), row.get("runtime_errors", []),
                                "runtime", work=work)
    _validate_error_attributions(scenario.id, runtime.get("console_errors", []),
                                row.get("console_error_attributions", []), "console", work=work)
    if visibility is not None:
        samples = runtime.get("samples")
        if not isinstance(samples, list):
            raise InvalidAttempt("thinned judgment lacks original runtime samples")
        try:
            validate_check_visibility(visibility, scenario.id, check, original_count=len(samples))
        except ValueError as error:
            raise InvalidAttempt(str(error)) from error
        if not accepts_sparse_samples(atom, binding.model_dump()):
            raise InvalidAttempt(f"{scenario.id}/{binding.atom_id}/{binding.case_id}: contract requires complete samples")
    resolved = _runtime_refs(check.get("evidence_refs", []), runtime, work,
                             allow_navigation=binding.trigger_phase == "navigation")
    validate_atomic_evidence(atom, check, resolved, binding=binding, runtime=runtime, work=work)
    return check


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
    return _validate_original_check(row, check, scenario, binding, atom, runtime, work,
                                    _invocation_visibility(raw, work))


def validate_batch(raw, members, work):
    """Validate explicit (scenario, binding, atom, runtime) members independently.

    This returns one per-call validation table, never standalone provider replies.
    A partial table can retain accepted siblings even when its overall valid is
    false; scheduling and provenance admission must handle that distinction.
    """
    expected = {}
    for scenario, binding, atom, runtime in members:
        key = scenario.id, binding.atom_id, binding.case_id
        if key in expected:
            raise ValueError("duplicate batch member")
        if binding not in scenario.atomic_checks or atom.get("id") != binding.atom_id:
            raise ValueError("batch member differs from its scenario/atom binding")
        expected[key] = scenario, binding, atom, runtime
    if not expected:
        raise ValueError("batch requires explicit members")
    metadata = {"schema": "atomic-judge-batch-validation/v1",
                "case_keys": [list(key) for key in expected]}
    rows = raw.get("scenarios") if isinstance(raw, dict) else None
    if not isinstance(rows, list) or raw.get("valid") is not True:
        return {**metadata, "valid": False, "errors": ["invalid/rejected batch envelope"],
                "accepted": [], "missing": [list(key) for key in expected]}
    try:
        visibility = _invocation_visibility(raw, work)
    except InvalidAttempt as error:
        return {**metadata, "valid": False, "errors": [str(error)],
                "accepted": [], "missing": [list(key) for key in expected]}
    errors, accepted, missing = [], [], []
    scenario_ids = {key[0] for key in expected}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            errors.append("non-object scenario or invalid scenario id")
            continue
        sid = row["id"]
        if sid not in scenario_ids:
            errors.append({"scenario_id": sid, "error": "unexpected scenario"})
        checks = row.get("checks")
        if not isinstance(checks, list):
            errors.append({"scenario_id": sid, "error": "checks must be an array"})
            continue
        for check in checks:
            if (not isinstance(check, dict) or not isinstance(check.get("atom_id"), str)
                    or not isinstance(check.get("case_id"), str)):
                errors.append({"scenario_id": sid, "error": "non-object check or invalid atom/case"})
                continue
            key = sid, check["atom_id"], check["case_id"]
            if key not in expected:
                errors.append({"case": list(key), "error": "unexpected check"})
    for key, (scenario, binding, atom, runtime) in expected.items():
        try:
            row, check = find_original_check(raw, *key)
            _validate_original_check(row, check, scenario, binding, atom, runtime, work, visibility)
            accepted.append({**check, "scenario_id": scenario.id})
        except (InvalidAttempt, ValueError, TypeError, KeyError) as error:
            errors.append({"case": list(key), "error": str(error)})
            missing.append(list(key))
    return {**metadata, "valid": not errors, "errors": errors, "accepted": accepted, "missing": missing}


def judgment_retry_prompt(error, *, base_prompt=JUDGE_PROMPT):
    return (base_prompt + "\nPrevious response failed host validation. Independently re-evaluate "
            "the same unchanged evidence; do not preserve a previous status. Validation feedback:\n"
            + str(error)[:4000])


def retained_judgment(work, name, *, allow_partial=False):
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
    if validation and not validation["valid"] and not allow_partial:
        return None, validation
    return InvocationResult(checked["parsed"], process["invocation"]), validation


def retained_provider_failure(work, name):
    """Check the frozen aliases and original native receipt before classifying failure."""
    process_path = work / f"{name}-process.json"
    if not process_path.exists():
        return None
    process = read(process_path)
    if process.get("schema") != "judge-invocation/v1" or process.get("status") == "completed":
        return None
    invocation = (work / process["invocation"]).resolve()
    if invocation.parent != work.resolve() / "invocations" or process.get("name") != name:
        raise ValueError("Cached invocation identity changed")
    checked = verify_invocation(invocation, require_completed=False)
    request = read(work / f"{name}-request.json")
    if (checked["process"] != process or request.get("model") != process["model"]
            or request.get("prompt") != (invocation / "prompt.txt").read_text()):
        raise ValueError("Cached invocation bindings changed")
    return process, invocation


def retained_truncation(work, name, *, receipt=None):
    """Recover a provider truncation even when cancellation prevented slot commit."""
    receipt = receipt if receipt is not None else retained_provider_failure(work, name)
    if receipt is None:
        return False
    process, invocation = receipt
    if not process.get("response_sha256"):
        return False
    try:
        provider = read(invocation / "response-wire.bin")
    except (ValueError, UnicodeDecodeError):
        return False
    if not isinstance(provider, dict) or provider.get("model") != process["model"]:
        return False
    if process.get("api_protocol") == "anthropic":
        return provider.get("stop_reason") == "max_tokens"
    choices = provider.get("choices")
    return bool(isinstance(choices, list) and choices and isinstance(choices[0], dict)
                and choices[0].get("finish_reason") == "length")


def provider_failure_kind(process):
    if not process or process.get("status") != "failed" or not process.get("finished_at"):
        return "interrupted"
    kind = process.get("error_kind")
    if kind:
        return "unverified_truncation" if kind == "truncated" else kind
    if process.get("actual_model") not in (None, process.get("model")):
        return "model_mismatch"
    return "service" if is_infrastructure_failure(process) else "invalid_response"


def advisory_input_hashes(work):
    names = ("candidate-plan.json", "blocked-adapter.json")
    present = [name for name in names if (work / name).exists()]
    if present and len(present) != len(names):
        raise ValueError("Incomplete advisory execution projection")
    return {name: file_sha256(work / name) for name in present}


def advisory_blocked_cases(work, plan=None):
    """Verify the execution subset against the original, independently audited plan."""
    if not advisory_input_hashes(work):
        return []
    from app.services.scene_advisory import prepare_missing_overlap_recovery, safe_subplan, validate_scene_audit

    request = read(work / "request.json")
    if request["rubric_specification"].get("assurance_mode") != "advisory_audit":
        raise ValueError("Advisory projection requires an advisory specification")
    original = Plan.model_validate(read(work / "candidate-plan.json"))
    if (work / "candidate.json").exists():
        candidate = read(work / "candidate.json")
        built = Plan.model_validate(candidate)
        if (work / "actor-binding.json").exists():
            changes = bind_plan_actor(built, request)
            if not changes or read(work / "actor-binding.json") != plan_actor_binding_record(candidate, changes):
                raise ValueError("Retained host actor binding changed")
        if original != built:
            raise ValueError("Original advisory plan differs from the builder response")
    ledger = read(work / "blocked-adapter.json")
    recovery = ledger.get("missing_overlap_recovery")
    if recovery is not None:
        expected = prepare_missing_overlap_recovery(
            original, request["criteria"], request["rubric_specification"])
        if recovery != expected:
            raise ValueError("Saved missing-overlap recovery binding changed")
    else:
        original.check_coverage(request["criteria"], request["rubric_specification"])
    audit = validate_scene_audit(read(work / "review.json"), original)
    safe, blocked = safe_subplan(original, audit, missing_overlap_recovery=recovery)
    plan = plan or Plan.model_validate(read(work / "plan.json"))
    if safe != plan or ledger.get("cause") != "evaluator_error" or ledger.get("cases") != blocked:
        raise ValueError("Advisory execution projection or blocked cases changed")
    safe.check_coverage(request["criteria"], request["rubric_specification"], blocked_cases=blocked)
    return blocked


def reviewed_acquisition(item, plugin_context=None):
    """Apply run_artifact_validation's review gate, advisory safe subset and reviewed bridge.

    Returns the execution plan, its advisory projection, the bridged game hashes and interventions.
    """
    from app.services.scene_advisory import safe_subplan, validate_scene_audit
    from scripts.run_artifact_validation import reviewed_bridge

    plan, review, projection = Plan.model_validate(read(item["plan"])), read(item["review"]), {}
    check_plan_javascript(plan, require_node=True)
    if read(item["specification"]).get("assurance_mode") == "advisory_audit":
        # A frozen manifest has no candidate repair; keep the safe subset, as a final candidate does.
        safe, blocked = safe_subplan(plan, validate_scene_audit(review, plan))
        if blocked:
            projection = {"candidate-plan.json": plan.model_dump(mode="json"), "blocked-adapter.json": {
                "cause": "evaluator_error", "cases": blocked,
                "note": "Withheld before execution; not a completed judgment or a game failure"}}
        plan = safe
    elif review.get("approved") is not True:
        raise ValueError(f'cp{item["checkpoint"]}: independent acquisition review rejected: {review.get("issues")}')
    return (plan, projection, *reviewed_bridge(Path(item["source"]), plan, plugin_context))


def partial_capture_scope(plan, runtime, work, *, record_video=False):
    """Keep complete independent scenes; retain failed/missing scenes as obligations."""
    if (not isinstance(runtime, list) or any(not isinstance(row, dict) for row in runtime)
            or len({row.get("id") for row in runtime}) != len(runtime)
            or not {row.get("id") for row in runtime} <= {s.id for s in plan.scenarios}):
        raise InvalidAttempt("partial runtime contains duplicate or unknown scenarios")
    records = {row["id"]: row for row in runtime}
    unavailable, available, earlier_cases, evidence_paths = {}, [], {}, set()
    for scenario in plan.scenarios:
        try:
            if scenario.id not in records:
                raise InvalidAttempt("scene was not executed")
            required = set(scenario.depends_on)
            required.update(earlier_cases[p.atom_id, p.case_id]
                            for check in scenario.atomic_checks for p in check.prerequisites)
            if required & set(unavailable):
                raise InvalidAttempt("required prerequisite scene has no complete capture")
            paths = validate_captured_scene(scenario, records[scenario.id], work, record_video)
        except InvalidAttempt as error:
            unavailable[scenario.id] = str(error)
        else:
            if evidence_paths & paths:
                raise InvalidAttempt("duplicate captured evidence reference")
            evidence_paths.update(paths)
            available.append(scenario.id)
        earlier_cases.update({(b.atom_id, b.case_id): scenario.id for b in scenario.atomic_checks})
    return {"available_scenario_ids": available, "unavailable_scenarios": unavailable}


def build_result(work, spec, plan, runtime, slots, harness, *, capture_scope=None):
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
            invocations = [(work / read(work / slot["process"])["invocation"]).resolve()
                           for slot in pair if slot["judgment_completed"] and slot.get("process")]
            if len(invocations) != len(set(invocations)):
                raise ValueError("independent repeats cannot share a native invocation")
            summary = summarize_repeats(pair, expected_repeats=2)
            summaries[key] = summary
            if summary["all_state_agreement"]:
                raw = read(work / pair[0]["judgment"])
                _, original = find_original_check(raw, scenario.id, *key)
                check = deepcopy(original)
            else:
                check = {"atom_id": key[0], "case_id": key[1], "status": "UNKNOWN",
                         "unknown_reason": ("repeat_disagreement" if summary["judgments_completed"]
                                            else "missing_judgment"),
                         "reasoning": "Host fusion of independent original calls; see retained repeat records.",
                         "evidence_refs": []}
            checks.append(check)
            for slot in pair:
                if slot["judgment_completed"]:
                    row, _ = find_original_check(read(work / slot["judgment"]), scenario.id, *key)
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
    aggregate_runtime = runtime
    if capture_scope is not None:
        unavailable = capture_scope["unavailable_scenarios"]
        if not set(unavailable) <= unjudged:
            raise ValueError("Unavailable capture cannot contain accepted judgments")
        records = {row["id"]: row for row in runtime}
        # These are host diagnostics for absent rows, never persisted observations.
        aggregate_runtime = [records.get(s.id, {"id": s.id, "events": [], "errors": [],
                                               "capture_status": "not_executed"})
                             for s in plan.scenarios]
    results = aggregate_atomic(plan, fused, criteria, spec, aggregate_runtime, work,
                               unjudged_scenarios=unjudged, blocked_cases=advisory_blocked_cases(work, plan))
    for parent in results:
        for diagnostic in parent["diagnostics"]:
            key = diagnostic.get("atom_id"), diagnostic.get("case_id")
            if key in summaries:
                diagnostic["repeat_summary"] = summaries[key]
                diagnostic["judgment_completed"] = summaries[key]["judgments_completed"]
                diagnostic["repeat_judgments"] = by_case.get(key, [])
            if capture_scope is not None and diagnostic.get("scenario_id") in unavailable:
                diagnostic["capture_error"] = unavailable[diagnostic["scenario_id"]]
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
                               **({"capture_availability": capture_scope} if capture_scope is not None else {}),
                               "repeat_summary": summarize_atoms(summaries.values()), **metadata})


def repeat_descriptors(slots):
    """Reference shared original calls once, selecting only admitted batch members."""
    result, grouped = [], {}
    for slot in slots:
        if not slot["judgment_completed"]:
            continue
        row = {"judgment": slot["judgment"], "process": slot["process"]}
        if slot.get("batch_attempt"):
            identity = slot["process"], slot["judgment"]
            if identity not in grouped:
                grouped[identity] = {**row, "case_keys": []}
                result.append(grouped[identity])
            grouped[identity]["case_keys"].append(
                [slot["scenario_id"], slot["atom_id"], slot["case_id"]])
        else:
            result.append(row)
    return result


def batch_slot_attempts(work, slot_name, identity):
    """Find reserved member attempts, including calls interrupted before slot commit."""
    attempts = []
    for path in sorted((work / "judgment-batches").glob("*.json")):
        saved = read(path)
        if (saved.get("schema") != "atomic-judge-batch/v1"
                or any(saved.get("inputs", {}).get(name) != digest for name, digest in identity.items())
                or not re.fullmatch(r"judgment-g\d{4}-r[12]-a[1-9]\d*", saved.get("name", ""))):
            raise ValueError("Batch reservation belongs to different frozen inputs")
        for member in saved["members"]:
            if member["slot"] == slot_name:
                attempts.append((member["attempt"], work / f'{saved["name"]}-process.json'))
    return attempts


def automatic_retry_eligible(slot):
    if slot["judgment_completed"] or slot.get("preflight_error"):
        return False
    kind = slot.get("last_error_kind")
    if kind == "truncated":
        return bool(slot.get("output_budget_pending"))
    return kind in {"service", "rate_limit", "invalid_response", "invalid_scene_attempt"} or (
        kind is None and slot.get("last_error_type") in {"InvalidAttempt", "ValueError"})


def needs_automatic_retry(work, slots):
    return (not (work / "retry-budgets" / f"{AUTO_JUDGE_RETRY}.json").exists()
            and any(automatic_retry_eligible(slot) for slot in slots))


def judge_attempt_budget(policy):
    """Per-slot judge calls; manifests without judge_max_attempts keep their original meaning."""
    return policy.get("judge_max_attempts", policy.get("max_attempts", 4))  # Initial call plus three retries.


def attempt_limits(work, jobs, policy, retry_failed=None, extra_attempts=3, *,
                   retry_infrastructure_only=False):
    """Persist each retry allowance once; resuming never refills it."""
    base = judge_attempt_budget(policy)
    if type(base) is not int or base < 1 or type(extra_attempts) is not int or extra_attempts < 1:
        raise ValueError("Attempt budgets must be positive integers")
    limits = {f"{index:04d}-r{repeat}.json": base for index, _, _, repeat in jobs}
    identity = {name: file_sha256(work / name) for name in ("request.json", "plan.json", "runtime.json")}
    identity.update(advisory_input_hashes(work))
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
        automatic = retry_failed == AUTO_JUDGE_RETRY
        if automatic and (extra_attempts != 1 or retry_infrastructure_only):
            raise ValueError("The automatic judge retry session allows exactly one extra attempt")
        path = work / "retry-budgets" / f"{retry_failed}.json"
        if path.exists():
            receipt = read(path)
            if (receipt["extra_attempts"] != extra_attempts
                    or receipt.get("infrastructure_only", False) != retry_infrastructure_only):
                raise ValueError("Existing retry session has a different allowance or scope")
        else:
            selected = {}
            for name, ceiling in limits.items():
                slot_path = work / "slots" / name
                slot = read(slot_path) if slot_path.exists() else None
                if slot and (slot["judgment_completed"] or slot.get("preflight_error")
                             or (slot.get("last_error_kind") == "truncated"
                                 and not slot.get("output_budget_pending"))):
                    continue
                if automatic and (slot is None or not automatic_retry_eligible(slot)):
                    continue
                if retry_infrastructure_only:
                    processes = [(attempt, path) for attempt, path in
                                 batch_slot_attempts(work, name, identity) if path.exists()]
                    for process_path in work.glob(f"judgment-{name[:-5]}-a*-process.json"):
                        match = re.fullmatch(
                            re.escape(f"judgment-{name[:-5]}-a") + r"([1-9]\d*)-process.json",
                            process_path.name)
                        if match:
                            processes.append((int(match[1]), process_path))
                    if not processes:
                        continue
                    process_path = max(processes)[1]
                    process = read(process_path)
                    invocation = (work / process["invocation"]).resolve()
                    if (invocation.parent != work.resolve() / "invocations"
                            or verify_invocation(invocation, require_completed=False)["process"] != process):
                        raise ValueError("Infrastructure recovery invocation changed")
                    if not is_infrastructure_failure(process):
                        continue
                # Unsent work keeps its original budget. Interrupted sent work can
                # be selected, but a retained valid response is always reused first.
                if (slot or any(work.glob(f"judgment-{name[:-5]}-a*-request.json"))
                        or batch_slot_attempts(work, name, identity)):
                    selected[name] = ceiling + extra_attempts
            write(path, {"session": retry_failed, "inputs": identity,
                         "base_max_attempts": base, "extra_attempts": extra_attempts,
                         **({"infrastructure_only": True} if retry_infrastructure_only else {}),
                         "limits": selected, "created_at": datetime.now(timezone.utc).isoformat()})
            limits.update(selected)
    return limits


async def judge_checkpoint(work, frozen, limiter, *, retry_failed=None, extra_attempts=3,
                           retry_infrastructure_only=False, partial_capture=False):
    request, plan, runtime = read(work / "request.json"), Plan.model_validate(read(work / "plan.json")), read(work / "runtime.json")
    adaptive = any(s.acquisition_mode == "adaptive" for s in plan.scenarios)
    if type(partial_capture) is not bool:
        raise ValueError("partial_capture must be a boolean")
    capture_scope = None
    driver_sha256 = file_sha256(__file__)
    if partial_capture:
        if "atomic_plugin" in request:
            raise ValueError("Partial plugin capture requires its complete plugin validation")
        capture_scope = await run_local_check(
            partial_capture_scope, plan, runtime, work, record_video=request.get("record_video", False))
    elif adaptive:
        validate_captured_runtime(plan, runtime, work)
    spec, policy = request["rubric_specification"], frozen["manifest"]["policy"]
    grouping = policy.get("judgment_grouping", "single")
    if grouping not in {"single", "scene"}:
        raise ValueError("judgment_grouping must be single or scene")
    if grouping == "single" and (work / "judgment-groups.json").exists():
        raise ValueError("A retained grouped run requires judgment_grouping=scene")
    blocked = advisory_blocked_cases(work, plan)
    atoms = {(r["atom_id"], r["case_id"]): r["atom"] for r in atomic_cases(spec)}
    runtime_map = {r["id"]: r for r in runtime}
    protected = {name: file_sha256(work / name) for name in
                 ("request.json", "plan.json", "runtime.json", "review.json", "interventions.json")}
    protected.update(advisory_input_hashes(work))
    if (work / "actor-binding.json").exists():
        protected["actor-binding.json"] = file_sha256(work / "actor-binding.json")
    if (work / "prebuilt-candidate.json").exists():
        protected.update({name: file_sha256(work / name) for name in
                          ("candidate.json", "prebuilt-candidate.json")})
        protected.update({f"prebuilt-provenance/{name}": digest
                          for name, digest in files(work / "prebuilt-provenance").items()})
        if (work / "judgment-gate.json").exists():
            protected["judgment-gate.json"] = file_sha256(work / "judgment-gate.json")
    judge_prompt = JUDGE_PROMPT
    plugin_context = None
    if "atomic_plugin" in request:
        plugin_context = await run_local_check(validate_plugin_capture, work, request, plan, runtime)
        protected.update({name: file_sha256(work / name) for name in (
            "atomic-start.json", "atomic-plugin-overlay.json", "atomic-plugin-capture.json")})
        plugin_code = atomic_plugin_code_hashes()
        plugin_inputs = {ref["path"]: ref["sha256"]
                         for policy in plugin_context.policies.values() for ref in policy.history_refs}
        plugin_inputs.update(frozen.get("inputs", {}))
        judge_prompt += ATOMIC_PLUGIN_JUDGE_RULES
    # A reviewed acquisition or optional plugin overlay freezes its instrumented
    # copy separately from the original source.
    expected_game = frozen.get("games", {}).get(
        str(request["checkpoint"]), frozen["sources"][str(request["checkpoint"])])
    image_hashes = files(work / "screenshots")
    acquisition_hashes = files(work / "acquisition") if adaptive else None
    jobs = [(index, scenario, binding, repeat)
            for index, (scenario, binding) in enumerate(
                ((s, b) for s in plan.scenarios for b in s.atomic_checks), 1)
            for repeat in (1, 2)]
    active_jobs = (jobs if capture_scope is None else
                   [job for job in jobs if job[1].id in capture_scope["available_scenario_ids"]])
    interruption = {}
    hard_stops = JUDGE_HARD_STOPS
    transient_failures = {"service", "rate_limit"}
    infrastructure_failures = hard_stops | transient_failures
    exhausted_scopes = set()
    on_hard_failure = getattr(limiter, "on_hard_failure", None)

    def stop_for_hard_failure(kind, slot, *, notify=True):
        if interruption.get("kind") not in hard_stops:
            # An in-flight credential failure takes priority over a transient pause.
            interruption.clear()
            interruption.update(kind=kind, slot=slot)
            if notify and on_hard_failure is not None:
                on_hard_failure(kind)

    @asynccontextmanager
    async def judgment_permit(slot):
        async with AsyncExitStack() as stack:
            try:
                await stack.enter_async_context(limiter)
            except JudgeDispatchStopped as error:
                # Replay retained work and recap, without cancelling in-flight votes.
                stop_for_hard_failure(error.kind, slot, notify=False)
            yield

    async def can_dispatch(slot):
        before_dispatch = getattr(limiter, "before_dispatch", None)
        if before_dispatch is not None and not interruption:
            try:
                await before_dispatch()
            except JudgeDispatchStopped as error:
                stop_for_hard_failure(error.kind, slot, notify=False)
        return not interruption

    def observe_exhaustion(kind, scope, slot):
        if interruption:
            return
        # Both independent repeats may share the same broken payload. Look for
        # another exhausted scope without an intervening successful provider call.
        exhausted_scopes.add(tuple(scope))
        if len(exhausted_scopes) >= 2:
            interruption.update(kind=kind, slot=slot, exhausted_scopes=len(exhausted_scopes))

    model = policy["harness"].split("+", 1)[-1]
    endpoint = os.environ.get("JUDGE_BASE_URL") or os.environ.get("DEEPSEEK_BASE_URL", DEFAULT_BASE_URL)
    judge_settings = {
        "model": model, "endpoint_sha256": hashlib.sha256(endpoint.encode()).hexdigest(),
        "parameters": generation_parameters(generation_request_parameters(model), source="api_request")["sent"],
    } if policy["harness"].startswith("deepseek-api+") else {"harness": policy["harness"]}
    initial_tokens = judge_settings.get("parameters", {}).get("max_tokens")
    ceiling_tokens = policy.get("max_output_tokens_ceiling", initial_tokens)
    if "max_output_tokens_ceiling" in policy:
        if (type(initial_tokens) is not int or type(ceiling_tokens) is not int
                or not initial_tokens <= ceiling_tokens <= 65536):
            raise ValueError("Output ceiling must cover the initial API budget and be at most 65536")
        judge_settings["max_output_tokens_ceiling"] = ceiling_tokens

    def verify():
        if partial_capture and file_sha256(__file__) != driver_sha256:
            raise ValueError("Partial capture scheduler changed during the frozen run")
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
        if files(work / "game") != expected_game:
            raise ValueError("Captured game differs from frozen game")
        if plugin_context is not None:
            if (atomic_plugin_code_hashes() != plugin_code
                    or frozen.get("atomic_plugin_code", plugin_code) != plugin_code
                    or any(file_sha256(path) != digest for path, digest in plugin_inputs.items())):
                raise ValueError("Frozen atomic plugin code or external inputs changed")
            validate_atomic_plugin_capture(plugin_context, plan, runtime, work)

    def verify_judge(name):
        if "parameters" not in judge_settings:
            return
        process = read(work / f"{name}-process.json")
        parameters = process.get("request_parameters", {}).get("sent")
        tokens = parameters.get("max_tokens") if isinstance(parameters, dict) else None
        expected = {**judge_settings["parameters"], "max_tokens": tokens}
        if (any(process.get(key) != judge_settings[key] for key in ("model", "endpoint_sha256"))
                or type(tokens) is not int or tokens not in {initial_tokens, ceiling_tokens}
                or parameters != expected):
            raise ValueError("Retained judgment uses different judge model/parameters/endpoint")
        if tokens != initial_tokens:
            prefix, attempt = name.rsplit("-a", 1)
            for previous in range(1, int(attempt)):
                old_name = f"{prefix}-a{previous}"
                if not (work / f"{old_name}-process.json").exists():
                    continue
                old = read(work / f"{old_name}-process.json")
                if (old.get("request_parameters", {}).get("sent", {}).get("max_tokens") == initial_tokens
                        and retained_truncation(work, old_name)):
                    verify_judge(old_name)
                    break
            else:
                raise ValueError("Raised output budget lacks a verified original truncation")

    await run_local_check(verify)
    resume_identity = {"inputs": protected, "screenshots": image_hashes,
                       "source": frozen["sources"][str(request["checkpoint"])],
                       "evaluator": frozen["evaluator_code_sha256"], "judge": judge_settings}
    if partial_capture:
        resume_identity["partial_capture"] = {**capture_scope, "driver_sha256": driver_sha256}
    if str(request["checkpoint"]) in frozen.get("games", {}):
        resume_identity["game"] = expected_game
    if adaptive:
        resume_identity["acquisition"] = acquisition_hashes
    if plugin_context is not None:
        resume_identity.update(atomic_plugin_code=plugin_code, atomic_plugin_inputs=plugin_inputs)
    identity_path = work / "resume-identity.json"
    if identity_path.exists() and read(identity_path) != resume_identity:
        raise ValueError("Resume inputs or judge configuration changed")
    if not identity_path.exists():
        for path in (work / "slots").glob("*.json"):
            cached = read(path)
            if cached["judgment_completed"]:
                verify_judge(cached["process"].removesuffix("-process.json"))
        write(identity_path, resume_identity)
    limits = attempt_limits(work, jobs, policy, retry_failed, extra_attempts,
                            retry_infrastructure_only=retry_infrastructure_only)

    async def call(index, scenario, binding, repeat):
        slot_path = work / "slots" / f"{index:04d}-r{repeat}.json"
        key = binding.atom_id, binding.case_id
        limit = limits[slot_path.name]
        async with judgment_permit(slot_path.name):
            await run_local_check(verify)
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
                if (slot.get("preflight_error")
                        or (slot.get("last_error_kind") == "truncated"
                            and not slot.get("output_budget_pending"))
                        or (slot.get("resume_state") != "paused" and limit <=
                            slot.get("attempt_limit", judge_attempt_budget(policy)))):
                    return slot
                archive = work / "slot-history" / f"{slot_path.stem}-{canonical_hash(slot)}.json"
                if not archive.exists():
                    write(archive, slot)
            if interruption:
                # A missing provider judgment is not a valid UNKNOWN. Keep queued,
                # unsent work out of slots so a restart can still execute it.
                return {**slot, "resume_state": "not_started"}
            prompt = judge_prompt
            slot.pop("resume_state", None)
            slot.pop("output_budget_pending", None)  # Rebuild from verified truncation receipts.
            retained_truncated = False
            token_budget = initial_tokens
            for attempt in range(1, limit + 1):
                name = f"judgment-{index:04d}-r{repeat}-a{attempt}"
                response, validation = None, None
                if (work / f"{name}-request.json").exists():
                    response, validation = retained_judgment(work, name)
                    if response is not None or validation is not None:
                        verify_judge(name)
                    if response is None:
                        slot.pop("last_error_kind", None)
                        slot.pop("last_error_type", None)
                        if validation and not validation["valid"]:
                            # Resume must carry the verified rejection forward,
                            # just as an uninterrupted retry does.
                            prompt = judgment_retry_prompt(validation["error"], base_prompt=judge_prompt)
                            slot.update(last_error_kind="invalid_scene_attempt", last_error_type="InvalidAttempt")
                        receipt = retained_provider_failure(work, name)
                        if receipt is not None:
                            verify_judge(name)
                            process, _ = receipt
                            if retained_truncation(work, name, receipt=receipt):
                                slot.update(last_error_type="JudgeUnmeasurable", last_error_kind="truncated")
                                if (initial_tokens is not None and process["max_output_tokens"] == initial_tokens
                                        and ceiling_tokens > initial_tokens):
                                    token_budget = ceiling_tokens
                                    slot["output_budget_pending"] = ceiling_tokens
                                else:
                                    retained_truncated = True
                                    slot.pop("output_budget_pending", None)
                            else:
                                slot.update(last_error_type="JudgeUnmeasurable",
                                            last_error_kind=provider_failure_kind(process))
                        # Interrupted or rejected attempts still consume their original budget.
                        continue
                elif retained_truncated:
                    # Older runners may have archived a valid later response.
                    # Reuse those receipts, but never send a new identical call.
                    continue
                try:
                    await run_local_check(verify)
                    if response is None:
                        if interruption:
                            slot["resume_state"] = "paused"
                            break
                        # Context-local overrides are inherited by the task and
                        # provider thread, without changing simultaneous calls.
                        with output_token_budget(token_budget):
                            if not await can_dispatch(slot_path.name):
                                slot["resume_state"] = "paused"
                                break
                            invocation = asyncio.create_task(invoke_json(
                                work, prompt, name, policy["harness"], policy["timeout_seconds"],
                                scenario_ids=[scenario.id], atomic_scope=key, defer_sample_validation=True))
                        try:
                            response = await asyncio.shield(invocation)
                            exhausted_scopes.clear()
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
                    slot.pop("last_error_kind", None)
                    slot.pop("last_error_type", None)
                    slot.pop("output_budget_pending", None)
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
                        prompt = judgment_retry_prompt(error, base_prompt=judge_prompt)
                    if isinstance(error, JudgeUnmeasurable):
                        slot["last_error_kind"] = error.kind
                        if error.kind == "rate_limit":
                            on_rate_limit = getattr(limiter, "on_rate_limit", None)
                            if on_rate_limit is not None:
                                on_rate_limit()
                        if error.kind == "truncated":
                            # Only a bound native provider receipt can authorize
                            # the one configured budget increase.
                            if (initial_tokens is not None and token_budget < ceiling_tokens
                                    and retained_truncation(work, name)):
                                verify_judge(name)
                                token_budget = ceiling_tokens
                                slot["output_budget_pending"] = ceiling_tokens
                                continue
                            slot.pop("output_budget_pending", None)
                            break
                        if error.kind in hard_stops:
                            stop_for_hard_failure(error.kind, slot_path.name)
                            break
                        if not error.retryable:
                            break
                    kind = error.kind if isinstance(error, JudgeUnmeasurable) else (
                        "service" if isinstance(error, TimeoutError) else None)
                    if kind in transient_failures:
                        slot["last_error_kind"] = kind
                        if attempt == limit:
                            observe_exhaustion(kind, [(scenario.id, *key)], slot_path.name)
                        elif not interruption:
                            await asyncio.sleep(min(2 ** (attempt - 1), 8))
                finally:
                    await run_local_check(verify)
            if retained_truncated and not slot["judgment_completed"]:
                slot.update(last_error_type="JudgeUnmeasurable", last_error_kind="truncated")
                slot.pop("output_budget_pending", None)
            if (attempt == 1 and slot.get("resume_state") == "paused"
                    and "last_error_type" not in slot and not slot_path.exists()):
                # The dispatch gate paused this slot before its first request.
                return {**slot, "resume_state": "not_started"}
            if (interruption and not slot["judgment_completed"]
                    and attempt < limit and slot.get("last_error_kind") in infrastructure_failures):
                slot["resume_state"] = "paused"
            slot["attempt_limit"] = limit
            slot["finished_at"] = datetime.now(timezone.utc).isoformat()
            write(slot_path, slot)
            print(json.dumps({"checkpoint": request["checkpoint"], **slot}, ensure_ascii=False), flush=True)
            return slot

    async def call_group(group_id, group_jobs, max_chars):
        """One disjoint scene/repeat group, replayed from immutable member reservations."""
        indexed = {f"{index:04d}-r{repeat}.json": (index, scenario, binding, repeat)
                   for index, scenario, binding, repeat in group_jobs}
        saved = {name: read(work / "slots" / name) for name in indexed
                 if (work / "slots" / name).exists()}
        states, feedback, terminal = {}, {}, set()

        def member_context(names):
            return [(scenario, binding, atoms[binding.atom_id, binding.case_id], runtime_map[scenario.id])
                    for name in names for _, scenario, binding, _ in [indexed[name]]]

        def accept(name, check, call_name, attempt, reservation=None):
            slot = states[name]
            slot.update(verdict=check["status"], judgment_completed=True, accepted_attempt=attempt,
                        process=f"{call_name}-process.json", judgment=f"{call_name}-parsed.json")
            if attempt == 1:
                slot["first_attempt"] = {"valid": True, "verdict": check["status"]}
            if reservation is not None:
                slot["batch_attempt"] = reservation
            for field in ("last_error_kind", "last_error_type", "output_budget_pending", "resume_state"):
                slot.pop(field, None)

        def failure(name, process, call_name, previous_limit):
            slot = states[name]
            truncated = retained_truncation(work, call_name) if process else False
            kind = "truncated" if truncated else provider_failure_kind(process)
            slot.update(last_error_kind=kind, last_error_type="JudgeUnmeasurable")
            if truncated:
                if (initial_tokens is not None and process["max_output_tokens"] == initial_tokens
                        and ceiling_tokens > initial_tokens):
                    slot["output_budget_pending"] = ceiling_tokens
                else:
                    slot.pop("output_budget_pending", None)
                    terminal.add(name)
            elif kind == "capacity" or (kind in JudgeUnmeasurable.NON_RETRYABLE - hard_stops
                                        and limits[name] <= previous_limit):
                # A hard stop pauses this invocation, not future runs after repair.
                terminal.add(name)
            feedback[name] = "The previous invocation returned no valid judgment."
            return kind

        def verify_process(call_name, reservation=None):
            path = work / f"{call_name}-process.json"
            if not path.exists():
                return None
            process = read(path)
            invocation = (work / process["invocation"]).resolve()
            if (invocation.parent != work.resolve() / "invocations"
                    or process.get("name") != call_name
                    or verify_invocation(invocation, require_completed=False)["process"] != process):
                raise ValueError("Retained batch invocation changed")
            prompt = (invocation / "prompt.txt").read_text()
            if (read(work / f"{call_name}-request.json") != {"model": process["model"], "prompt": prompt}
                    or reservation and (
                        hashlib.sha256(prompt.encode()).hexdigest() != reservation["prompt_sha256"]
                        or process.get("max_output_tokens") != reservation["max_output_tokens"])):
                raise ValueError("Retained batch prompt differs from its reservation")
            verify_judge(call_name)
            return process

        def replay(reservation, relative):
            names = [member["slot"] for member in reservation["members"]]
            if (reservation.get("schema") != "atomic-judge-batch/v1"
                    or reservation.get("group_id") != group_id or reservation.get("inputs") != protected
                    or len(set(names)) != len(names) or not names or not set(names) <= set(indexed)
                    or reservation["name"] != "judgment-" + Path(relative).stem):
                raise ValueError("Retained batch membership changed")
            for member in reservation["members"]:
                name = member["slot"]
                _, scenario, binding, repeat = indexed[name]
                slot = states[name]
                if (slot["judgment_completed"] or member != {
                        "slot": name, "scenario_id": scenario.id, "atom_id": binding.atom_id,
                        "case_id": binding.case_id, "repeat": repeat,
                        "attempt": slot["attempts_used"] + 1, "attempt_limit": member["attempt_limit"]}
                        or type(member["attempt_limit"]) is not int
                        or not member["attempt"] <= member["attempt_limit"] <= limits[name]
                        or reservation["max_output_tokens"] != slot.get("output_budget_pending", initial_tokens)):
                    raise ValueError("Retained batch changed a member's attempt budget")
                slot.update(attempts_used=member["attempt"], batch_attempt=relative)
                # Spending a raised attempt does not revoke the proven need for
                # that budget. Acceptance or terminal truncation clears it.
            call_name = reservation["name"]
            process = verify_process(call_name, reservation)
            response, validation = retained_judgment(work, call_name, allow_partial=True)
            if response is not None:
                report = validate_batch(response, member_context(names), work)
                if validation is None:
                    record_host_validation(work, response, valid=report["valid"], normalized=report,
                                           error=None if report["valid"] else "Batch has per-case host failures")
                elif validation["normalized"] != report or validation["valid"] != report["valid"]:
                    raise ValueError("Retained batch validation differs from its original response")
                accepted = {(row["scenario_id"], row["atom_id"], row["case_id"]): row
                            for row in report["accepted"]}
                for member in reservation["members"]:
                    name = member["slot"]
                    key = member["scenario_id"], member["atom_id"], member["case_id"]
                    if key in accepted:
                        accept(name, accepted[key], call_name, member["attempt"], relative)
                    else:
                        states[name].update(last_error_kind="invalid_scene_attempt", last_error_type="InvalidAttempt")
                        feedback[name] = json.dumps(report["errors"], ensure_ascii=False)
                return None
            kinds = [failure(member["slot"], process, call_name, member["attempt_limit"])
                     for member in reservation["members"]]
            return next((kind for kind in kinds if kind in infrastructure_failures), None)

        def commit(name):
            slot, old = states[name], saved.get(name)
            if old and old["judgment_completed"] and not old.get("batch_attempt"):
                return old
            if not slot["attempts_used"] and not slot.get("preflight_error"):
                return {**slot, "resume_state": "not_started"}
            if (interruption and not slot["judgment_completed"] and slot["attempts_used"] < limits[name]
                    and slot.get("last_error_kind") in infrastructure_failures):
                slot["resume_state"] = "paused"
            slot["attempt_limit"] = limits[name]
            if old and {k: v for k, v in old.items() if k != "finished_at"} == slot:
                states[name] = old
                return old
            if old == slot:
                return old
            if old:
                history = work / "slot-history" / f"{Path(name).stem}-{canonical_hash(old)}.json"
                if not history.exists():
                    write(history, old)
            slot["finished_at"] = datetime.now(timezone.utc).isoformat()
            write(work / "slots" / name, slot)
            saved[name] = deepcopy(slot)
            return slot

        # Single-call imports keep their original identity, attempts and validation.
        for name, (index, scenario, binding, repeat) in indexed.items():
            old = saved.get(name)
            key = binding.atom_id, binding.case_id
            identity = {"atom_id": key[0], "case_id": key[1], "scenario_id": scenario.id, "repeat": repeat}
            if old and any(old.get(field) != value for field, value in identity.items()):
                raise ValueError("Cached slot identity changed")
            if old and old["judgment_completed"] and not old.get("batch_attempt"):
                states[name] = await call(index, scenario, binding, repeat)
                continue
            states[name] = {**identity, "verdict": "UNKNOWN", "judgment_completed": False,
                            "accepted_attempt": None, "first_attempt": {"valid": False}, "attempts_used": 0}
            if old and old.get("preflight_error"):
                states[name].update(preflight_error=old["preflight_error"])
                terminal.add(name)
            old_attempts = []
            for path in work.glob(f"judgment-{name[:-5]}-a*-request.json"):
                match = re.fullmatch(re.escape(f"judgment-{name[:-5]}-a") + r"([1-9]\d*)-request.json", path.name)
                if match:
                    old_attempts.append(int(match[1]))
            for attempt in sorted(old_attempts):
                if attempt > limits[name] or states[name]["judgment_completed"]:
                    raise ValueError("Retained single-call attempt budget changed")
                call_name = f"judgment-{name[:-5]}-a{attempt}"
                process = verify_process(call_name)
                response, validation = retained_judgment(work, call_name)
                states[name]["attempts_used"] = attempt
                if response is not None:
                    try:
                        check = validate_single(response, scenario, binding, atoms[key], runtime_map[scenario.id], work)
                    except InvalidAttempt as error:
                        if validation is not None:
                            raise
                        record_host_validation(work, response, valid=False, error=str(error))
                        states[name].update(last_error_kind="invalid_scene_attempt", last_error_type="InvalidAttempt")
                        feedback[name] = str(error)
                        continue
                    if validation is None:
                        record_host_validation(work, response, valid=True, normalized=check)
                    elif validation["normalized"] != check:
                        raise ValueError("Retained single-call validation changed")
                    accept(name, check, call_name, attempt)
                else:
                    failure(name, process, call_name, old.get("attempt_limit", limits[name]) if old else limits[name])
                    if validation:
                        feedback[name] = validation["error"]

        async with judgment_permit(next(iter(indexed))):
            await run_local_check(verify)
            reservations = []
            for path in (work / "judgment-batches").glob(f"{group_id}-a*.json"):
                match = re.fullmatch(re.escape(group_id) + r"-a([1-9]\d*)\.json", path.name)
                if match:
                    reservations.append((int(match[1]), path))
            for sequence, path in sorted(reservations):
                if sequence != len([n for n, _ in reservations if n <= sequence]):
                    raise ValueError("Retained batch sequence has a gap")
                replay(read(path), path.relative_to(work).as_posix())
            for name, old in saved.items():
                if old["judgment_completed"] and old.get("batch_attempt"):
                    if any(old.get(field) != states[name].get(field) for field in (
                            "verdict", "judgment_completed", "accepted_attempt", "process", "judgment",
                            "first_attempt", "batch_attempt", "attempts_used")):
                        raise ValueError("Cached batch slot differs from its original invocation")
            sequence = len(reservations)
            while not interruption:
                pending = [name for name, slot in states.items() if not slot["judgment_completed"]
                           and name not in terminal and slot["attempts_used"] < limits[name]]
                if not pending:
                    break
                tokens = states[pending[0]].get("output_budget_pending", initial_tokens)
                selected = [name for name in pending
                            if states[name].get("output_budget_pending", initial_tokens) == tokens]
                prompt = judge_prompt
                messages = [feedback[name] for name in selected if name in feedback]
                if messages:
                    prompt = judgment_retry_prompt("\n".join(dict.fromkeys(messages)), base_prompt=judge_prompt)
                # Measure the final complete payload before spending any member attempt.
                while selected:
                    scope = [(s.id, b.atom_id, b.case_id) for name in selected for _, s, b, _ in [indexed[name]]]
                    try:
                        prepared = await invoke_json(work, prompt, "judgment-prepare", policy["harness"],
                                                     policy["timeout_seconds"], scenario_ids=[scope[0][0]],
                                                     check_scope=scope, prepare_only=True)
                    except InvalidAttempt as error:
                        for name in selected:
                            states[name]["preflight_error"] = str(error)
                            terminal.add(name)
                        selected = []
                        break
                    except JudgeUnmeasurable as error:
                        if error.kind not in hard_stops:
                            raise
                        stop_for_hard_failure(error.kind, selected[0])
                        selected = []
                        break
                    if (prepared["prompt_chars"] <= max_chars
                            and len(prepared["images"]) <= prepared["image_limit"]):
                        break
                    if len(selected) > 1:
                        selected = selected[:max(1, len(selected) // 2)]
                        continue
                    name = selected.pop()
                    states[name]["preflight_error"] = (
                        f"Complete scene evidence exceeds grouped-call capacity: "
                        f"{prepared['prompt_chars']} characters, {len(prepared['images'])} images")
                    terminal.add(name)
                if not selected:
                    continue
                await run_local_check(verify)
                if not await can_dispatch(selected[0]):
                    break
                sequence += 1
                call_name = f"judgment-{group_id}-a{sequence}"
                relative = f"judgment-batches/{group_id}-a{sequence}.json"
                reservation = {"schema": "atomic-judge-batch/v1", "name": call_name, "group_id": group_id,
                               "inputs": protected, "max_output_tokens": tokens,
                               "prompt_sha256": hashlib.sha256(prepared["prompt"].encode()).hexdigest(),
                               "members": [{"slot": name, "scenario_id": s.id, "atom_id": b.atom_id,
                                            "case_id": b.case_id, "repeat": repeat,
                                            "attempt": states[name]["attempts_used"] + 1,
                                            "attempt_limit": limits[name]}
                                           for name in selected for _, s, b, repeat in [indexed[name]]]}
                (work / "judgment-batches").mkdir(exist_ok=True)
                atomic_write_json(work / relative, reservation, exclusive=True)
                dispatch_error = None
                try:
                    with output_token_budget(tokens):
                        invocation = asyncio.create_task(invoke_json(
                            work, prompt, call_name, policy["harness"], policy["timeout_seconds"],
                            scenario_ids=[scope[0][0]], check_scope=scope, defer_sample_validation=True))
                    try:
                        await asyncio.shield(invocation)
                        exhausted_scopes.clear()
                    except asyncio.CancelledError:
                        await asyncio.gather(invocation, return_exceptions=True)
                        raise
                except (JudgeUnmeasurable, TimeoutError, ValueError) as error:
                    dispatch_error = error
                    if (on_hard_failure is not None and isinstance(error, JudgeUnmeasurable)
                            and error.kind in hard_stops):
                        stop_for_hard_failure(error.kind, selected[0])
                finally:
                    await run_local_check(verify)
                kind = replay(reservation, relative)
                if dispatch_error is not None and not (work / f"{call_name}-process.json").exists():
                    if isinstance(dispatch_error, InvalidAttempt) or (
                            isinstance(dispatch_error, JudgeUnmeasurable) and dispatch_error.kind == "capacity"):
                        for name in selected:
                            states[name]["preflight_error"] = str(dispatch_error)
                            terminal.add(name)
                    elif isinstance(dispatch_error, JudgeUnmeasurable):
                        kind = dispatch_error.kind
                    elif isinstance(dispatch_error, TimeoutError):
                        kind = "service"
                    if kind in infrastructure_failures:
                        for name in selected:
                            states[name].update(last_error_kind=kind,
                                                last_error_type=type(dispatch_error).__name__)
                delay = 0
                if kind in hard_stops:
                    stop_for_hard_failure(kind, selected[0])
                if kind in transient_failures:
                    if kind == "rate_limit" and getattr(limiter, "on_rate_limit", None):
                        limiter.on_rate_limit()
                    if all(states[name]["attempts_used"] >= limits[name] for name in selected):
                        observe_exhaustion(kind, scope, selected[0])
                    else:
                        delay = min(2 ** (max(states[name]["attempts_used"] for name in selected) - 1), 8)
                for name in selected:
                    commit(name)
                if delay and not interruption:
                    await asyncio.sleep(delay)
            return [commit(name) for name in indexed]

    if grouping == "scene":
        max_cases = policy.get("judgment_group_max_cases", 4)
        max_chars = policy.get("judgment_group_max_prompt_chars", 950_000)
        if (type(max_cases) is not int or max_cases < 1
                or type(max_chars) is not int or not 1 <= max_chars <= 950_000):
            raise ValueError("Grouped calls require positive max_cases and max_prompt_chars <= 950000")
        buckets = {}
        for index, scenario, binding, repeat in active_jobs:
            atom = atoms[binding.atom_id, binding.case_id]
            selection = evidence_selection(atom)
            complex_case = (atom["template"].get("temporal_mode") or atom["template"].get("throughout")
                            or binding.input_duration or binding.action_response or binding.prerequisites
                            or binding.navigation_deadline_ms or scenario.depends_on)
            compatibility = canonical_hash({
                "parent": binding.criterion_id or scenario.criterion_id, "scenario": scenario.id,
                "evidence": selection["selected_evidence"], "route": selection["selected_evidence_route"],
                "binding": binding.model_dump(mode="json", exclude={"atom_id", "case_id"}),
                "independent_case": index if complex_case else None, "repeat": repeat})
            buckets.setdefault(compatibility, []).append((index, scenario, binding, repeat))
        groups = [rows[start:start + max_cases] for rows in buckets.values()
                  for start in range(0, len(rows), max_cases)]
        group_ids = [f"g{index:04d}-r{rows[0][3]}" for index, rows in enumerate(groups, 1)]
        manifest = {"schema": "atomic-judge-groups/v1", "inputs": protected, "max_cases": max_cases,
                    "max_prompt_chars": max_chars, "groups": [
                        {"id": group_id, "slots": [f"{index:04d}-r{repeat}.json" for index, _, _, repeat in rows]}
                        for group_id, rows in zip(group_ids, groups, strict=True)]}
        group_path = work / "judgment-groups.json"
        if group_path.exists() and read(group_path) != manifest:
            raise ValueError("Retained judgment grouping changed")
        if not group_path.exists():
            write(group_path, manifest)
        for path in (work / "judgment-batches").glob("*.json"):
            if not any(re.fullmatch(re.escape(group_id) + r"-a[1-9]\d*\.json", path.name)
                       for group_id in group_ids):
                raise ValueError("Retained batch belongs to an unknown group")
        tasks = [asyncio.create_task(call_group(group_id, rows, max_chars))
                 for group_id, rows in zip(group_ids, groups, strict=True)]
    else:
        tasks = [asyncio.create_task(call(*job)) for job in active_jobs]
    try:
        slots = await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    if grouping == "scene":
        by_slot = {(slot["atom_id"], slot["case_id"], slot["repeat"]): slot
                   for rows in slots for slot in rows}
        slots = [by_slot[binding.atom_id, binding.case_id, repeat] for _, _, binding, repeat in active_jobs]
    if capture_scope is not None:
        by_slot = {(slot["atom_id"], slot["case_id"], slot["repeat"]): slot for slot in slots}
        slots = [by_slot.get((binding.atom_id, binding.case_id, repeat), {
            "atom_id": binding.atom_id, "case_id": binding.case_id, "scenario_id": scenario.id,
            "repeat": repeat, "verdict": "UNKNOWN", "judgment_completed": False,
            "accepted_attempt": None, "first_attempt": {"valid": False},
            "resume_state": "capture_unavailable",
        }) for _, scenario, binding, repeat in jobs]
    build_result(work, spec, plan, runtime, slots, policy["harness"], capture_scope=capture_scope)
    write(work / "evaluation-record.json", await run_local_check(summarize_evaluation, work, verify=True))
    write(work / "resume-status.json", {
        "status": ("PAUSED" if interruption else "NEEDS_ATTENTION"
                   if blocked or any(not slot["judgment_completed"] for slot in slots) else "FINISHED"),
        "planned_slots": len(jobs),
        "completed_slots": sum(slot["judgment_completed"] for slot in slots),
        **({"blocked_adapter_cases": len(blocked)} if blocked else {}),
        **({"capture_availability": capture_scope} if capture_scope is not None else {}),
        "unsent_slots": [f"{index:04d}-r{repeat}.json" for index, _, _, repeat in jobs
                         if not (work / "slots" / f"{index:04d}-r{repeat}.json").exists()],
        "interruption": interruption or None,
    })
    if interruption:
        raise JudgeInfrastructureInterrupted(interruption)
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
    final_item = manifest["checkpoints"][-1]
    if any("hidden" in row or "hidden_empty_authoring" in row for row in manifest["checkpoints"][:-1]):
        raise ValueError("Only the final checkpoint can declare hidden evidence")
    if "hidden" in final_item and "hidden_empty_authoring" in final_item:
        raise ValueError("Specify either hidden or hidden_empty_authoring, not both")
    if "hidden" in final_item and (not isinstance(final_item["hidden"], dict)
                                   or not {"specification", "candidate"} <= final_item["hidden"].keys()
                                   or "empty_authoring" in final_item["hidden"]):
        raise ValueError("Final hidden bundle requires a specification and candidate")
    if "hidden_empty_authoring" in final_item:
        inputs[str(Path(final_item["hidden_empty_authoring"]).resolve())] = file_sha256(
            final_item["hidden_empty_authoring"])
    plugin_starts, plugin_contexts, games = {}, {}, {}
    for item in manifest["checkpoints"]:
        if "atomic_start" not in item:
            continue
        cp = str(item["checkpoint"])
        source, entry = Path(item["source"]), item.get("entry", "index.html")
        saved, context, plugin_inputs = load_atomic_start(
            Path(manifest_path).resolve().parent / item["atomic_start"],
            validate_rubric_specification(read(item["specification"])), source, entry)
        _check_atomic_plugin_plan(context, Plan.model_validate(read(item["plan"])))
        plugin_starts[cp], plugin_contexts[cp] = saved, context
        inputs.update(plugin_inputs)
        overlay = install_plugin(source, context.package) if context.package is not None else {}
        games[cp] = {**sources[cp], **{name: hashlib.sha256(body).hexdigest()
                                      for name, body in overlay.items()}}
    reviewed = {}
    for item in manifest["checkpoints"]:
        cp = str(item["checkpoint"])
        reviewed[cp] = reviewed_acquisition(item, plugin_contexts.get(cp))
        if reviewed[cp][0].insertions:
            games[cp] = reviewed[cp][2]
    frozen = {"manifest": manifest, "manifest_sha256": file_sha256(manifest_path), "sources": sources,
              "inputs": inputs, "driver_sha256": file_sha256(__file__),
              "evaluator_code_sha256": evaluator_fingerprint()[1]}
    if plugin_contexts:
        frozen.update(games=games, atomic_plugin_code=atomic_plugin_code_hashes())
    elif games:
        frozen["games"] = games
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
        model = policy["harness"].split("+", 1)[-1]
        if (policy["harness"].startswith("deepseek-api+") and model != "step-5-preview"
                and not {"api_protocol", "transport"} <= policy.keys()):
            raise ValueError("Non-Step judge requires explicit policy.api_protocol and policy.transport")
        protocol = policy.get("api_protocol", "openai")
        transport = policy.get("transport", "stepfun-openai-chat")
        if protocol not in {"openai", "anthropic"} or not isinstance(transport, str) or not transport.strip():
            raise ValueError("Judge policy requires a supported api_protocol and nonempty transport")
        # Resolve the credential before changing the process-wide endpoint or other settings.
        key = os.environ.get("JUDGE_API_KEY")
        prompted = not key
        if prompted:
            key = getpass.getpass(f"{model} credential (not echoed): ")
            if not key.strip():
                raise ValueError("A nonempty judge credential is required")
        digest = hashlib.sha256(key.encode()).hexdigest()
        if _PROMPTED_CREDENTIAL.get("sha256") == digest and _PROMPTED_CREDENTIAL["base_url"] != policy["base_url"]:
            raise ValueError("The judge credential prompted in this process belongs to another base_url; "
                             "run each judge endpoint in its own process")
        os.environ.update(JUDGE_BASE_URL=policy["base_url"], JUDGE_TRANSPORT=transport,
                          JUDGE_API_PROTOCOL=protocol,
                          JUDGE_MAX_OUTPUT_TOKENS=str(policy["max_output_tokens"]), JUDGE_USE_CURL="1",
                          JUDGE_DISABLE_THINKING="0")
        if policy.get("reasoning_effort") is None:
            os.environ.pop("JUDGE_REASONING_EFFORT", None)
        else:
            os.environ["JUDGE_REASONING_EFFORT"] = policy["reasoning_effort"]
        generation_request_parameters(model)
        if prompted:
            os.environ["JUDGE_API_KEY"] = key
            _PROMPTED_CREDENTIAL.update(sha256=digest, base_url=policy["base_url"])
    limiter = asyncio.Semaphore(policy["concurrency"])
    started = time.monotonic()
    bundles = []
    completed_slots = missing_slots = 0
    auto_retry_pending = False
    capture_failure = None
    release_report = None
    for item in manifest["checkpoints"]:
        cp = item["checkpoint"]
        if checkpoints and cp not in checkpoints:
            continue
        work = output / f"cp{cp}"
        work.mkdir(exist_ok=True)
        spec = validate_rubric_specification(read(item["specification"]))
        plan = Plan.model_validate(read(item["plan"]))
        plugin_context = plugin_contexts.get(str(cp))
        criteria = [{"id": r["id"], "description": r["text"], "weight": r.get("weight", 1)}
                    for r in spec["input"]["rubrics"]]
        plan.check_coverage(criteria, spec)
        routing = verified_plan_rows(spec, plan_specification(spec, file_sha256(item["specification"])))
        for entry in plan.unplannable:
            route = routing[entry.atom_id]
            if route["route"] != "runtime_unsupported" or not set(route["selected_evidence"]) & {"geometry", "video", "audio"}:
                raise ValueError("Supported cases must have an actual capture and two judgments")
        plan, projection, _, interventions = reviewed[str(cp)]
        if projection:
            plan.check_coverage(criteria, spec, blocked_cases=projection["blocked-adapter.json"]["cases"])
        request = {"entry": item.get("entry", "index.html"),
                   "checkpoint": cp, "task_prompt": spec["input"]["task_prompt"], "criteria": criteria,
                   "rubric_specification": spec, "judge_harness": policy["harness"], "progress_harness": policy["harness"],
                   "record_video": record_video}
        review = read(item["review"])
        if plugin_context is not None:
            request["atomic_plugin"] = _atomic_plugin_material(plugin_context)
        capture_bindings = {"plan.json": plan.model_dump(mode="json"), "review.json": review,
                            "interventions.json": interventions, **projection, "request.json": request}
        required_staging = tuple(capture_bindings) + (
            ("atomic-start.json", "atomic-plugin-overlay.json") if plugin_context is not None else ())
        if not all((work / name).exists() for name in required_staging):
            initialize_checkpoint(work, item["source"], sources[str(cp)], capture_bindings,
                                  plugin_context=plugin_context, plugin_start=plugin_starts.get(str(cp)),
                                  plan=plan, game_files=games.get(str(cp), sources[str(cp)]))
        completed = work / "capture-completed.json"
        if plugin_context is not None:
            if (read(work / "atomic-start.json") != plugin_starts[str(cp)]
                    or read(work / "request.json").get("atomic_plugin") != _atomic_plugin_material(plugin_context)
                    or files(work / "source") != sources[str(cp)] or files(work / "game") != games[str(cp)]
                    or any(file_sha256(path) != digest for path, digest in inputs.items())):
                raise ValueError("Frozen atomic plugin inputs or installed game changed")
        syntax_path = work / "adapter-syntax.json"
        if plugin_context is not None or (
                not completed.exists() and plan.scenarios and not (work / "scene-capture-identity.json").exists()):
            paths = {edit.path for edit in plan.insertions}
            if plugin_context is not None and plugin_context.package:
                paths.update(edit["path"] for edit in plugin_context.package["plan"]["insertions"])
            syntax = await run_local_check(check_inserted_javascript, work / "source", work / "game", sorted(paths))
            if paths and syntax["status"] != "checked":
                raise ValueError("Reviewed insertions require a JavaScript syntax check before capture or reuse")
            if syntax_path.exists() and read(syntax_path) != syntax:
                raise ValueError("Retained adapter syntax preflight changed")
            if not completed.exists() and not syntax_path.exists():
                write(syntax_path, syntax)
        if not completed.exists():
            scene_checkpoints = None
            can_resume_capture = plugin_context is None and bool(plan.scenarios)
            marker = work / "scene-capture-identity.json"
            if (work / "runtime.json").exists() and (not can_resume_capture or not marker.exists()):
                raise ValueError("Incomplete capture retained; correct acquisition in a new frozen run")
            if can_resume_capture:
                def capture_identity():
                    if (any(file_sha256(path) != digest for path, digest in inputs.items())
                            or file_sha256(manifest_path) != frozen["manifest_sha256"]
                            or any(read(work / name) != value for name, value in capture_bindings.items())):
                        raise ValueError("Frozen whole-task capture inputs changed")
                    return {"manifest_sha256": frozen["manifest_sha256"], "checkpoint": cp,
                            "driver_sha256": file_sha256(__file__),
                            "evaluator_code_sha256": evaluator_fingerprint()[1]}

                if (files(work / "source") != sources[str(cp)]
                        or files(work / "game") != games.get(str(cp), sources[str(cp)])):
                    raise ValueError("Frozen whole-task source or game changed")
                await run_local_check(capture_identity)
                scene_checkpoints = SceneCheckpointStore(work, identity=capture_identity)
            capture_options = {}
            if scene_checkpoints is not None:
                capture_options["scene_checkpoints"] = scene_checkpoints
            if plugin_context is not None:
                capture_options.update(atomic_plugin_context=plugin_context,
                                       plugin_epoch_ledger=PluginEpochLedger(work, plugin_context))
            try:
                runtime = await execute_plan(
                    work / "game", item.get("entry", "index.html"), plan, work,
                    record_video=record_video, judge_harness=policy["harness"], **capture_options)
            except TaskCaptureFailure as error:
                if evidence_only:
                    raise
                capture_failure = {"checkpoint": cp, "error": str(error)}
                break
            validate_captured_runtime(plan, runtime, work, record_video=record_video)
            if plugin_context is not None:
                validate_plugin_capture(work, read(work / "request.json"), plan, runtime)
                if (files(work / "game") != games[str(cp)] or files(work / "source") != sources[str(cp)]
                        or any(file_sha256(path) != digest for path, digest in inputs.items())
                        or atomic_plugin_code_hashes() != frozen["atomic_plugin_code"]):
                    raise ValueError("Atomic plugin capture changed frozen inputs or code")
            write(completed, {
                "files": files(work), "judge_calls": 0, "record_video": record_video})
        else:
            for name, digest in read(completed)["files"].items():
                if file_sha256(work / name) != digest:
                    raise ValueError("Retained capture changed")
            if (Plan.model_validate(read(work / "plan.json")) != plan
                    or read(work / "interventions.json") != interventions
                    or set(advisory_input_hashes(work)) != projection.keys()):
                raise ValueError("Retained capture differs from the reviewed acquisition; use a new output root")
            if plugin_context is not None:
                validate_plugin_capture(work, read(work / "request.json"), plan, read(work / "runtime.json"))
        if evidence_only:
            if acquire_only:
                write(work / "evaluation-record.json", await run_local_check(summarize_evaluation, work, verify=True))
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
        auto_retry_pending |= needs_automatic_retry(work, slots)
        bundles.append({"checkpoint": cp, "specification": reference(item["specification"]),
                        "candidate": {"id": f'{manifest["task"]}-cp{cp}', "model": manifest["model"],
                                      "directory": str(work.resolve()), "files": files(work),
                                      "repeats": repeat_descriptors(slots)}})
        write(output / "progress.json", {"finished_checkpoint": cp, "wall_seconds": time.monotonic() - started})
    if not evidence_only and (capture_failure or len(bundles) == manifest["final_checkpoint"]):
        bundles = [{"checkpoint": row["checkpoint"], "tracks": {"public": row}} for row in bundles]
        if not capture_failure:
            if "hidden" in final_item:
                bundles[-1]["tracks"]["hidden"] = final_item["hidden"]
            elif "hidden_empty_authoring" in final_item:
                path = str(Path(final_item["hidden_empty_authoring"]).resolve())
                bundles[-1]["tracks"]["hidden"] = {"empty_authoring": {"path": path, "sha256": inputs[path]}}
        document = {"task": manifest["task"], "final_checkpoint": manifest["final_checkpoint"],
                    "scope": {"kind": "task"}, "artifacts": {"checkpoints": bundles}}
        if capture_failure:
            # Keep checkpoint artifacts on disk, but replace any current READY
            # input with a diagnostic input that cannot qualify for ranking.
            document.update(artifacts={"checkpoints": []}, capture_failures=[capture_failure])
        write(output / "release-input.json", document)
        release_report = evaluate(document, sota_model=manifest["model"], base_dir=output)
        if capture_failure:
            release_report["capture_failures"] = document["capture_failures"]
            release_report["failed_reasons"].insert(
                0, f'artifacts:cp{capture_failure["checkpoint"]}:{capture_failure["error"]}')
        write(output / "release-report.json", release_report)
        write(output / "evaluation-record.json", await run_local_check(summarize_evaluation, output, verify=True))
        print(json.dumps({"status": release_report["status"],
                          "failed_reasons": release_report["failed_reasons"]}), flush=True)
    status = {"status": "ACQUIRED" if acquire_only else "CAPTURED" if capture_only else "NEEDS_RETRY" if missing_slots else "COMPLETED",
              "completed_slots": completed_slots, "missing_slots": missing_slots,
              "wall_seconds": time.monotonic() - started}
    if release_report is not None:
        status["release_status"] = release_report["status"]
        if capture_failure or (not missing_slots and release_report["result_status"] == "INCOMPLETE"):
            status["status"] = "NEEDS_REVIEW"
    if missing_slots and not capture_failure:
        status["auto_retry_pending"] = auto_retry_pending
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

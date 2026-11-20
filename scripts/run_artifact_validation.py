"""Validate existing game artifacts with reviewed acquisition and atomic repeats.

One process owns one API pool. Tasks share a request semaphore; acquisition,
review and the two independent atomic judgments all count against that pool.
This is a diagnostic experiment, not a whole-trajectory admission certificate.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import ExitStack, asynccontextmanager
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.atomic_scene import atomic_cases, BUILD_RULES, REVIEW_RULES, EVIDENCE_CAPABILITIES, NATIVE_ROUTE_RULES
from app.services.atomic_plugin import project_atomic_start, validate_atomic_binding
from app.services.atomic_plugin_capture import validate_atomic_plugin_capture
from app.services.atomic_plugin_runtime import PluginEpochLedger, install_atomic_overlay
from app.services.deepseek_judge import (
    generation_request_parameters, judge_api_executor, output_token_budget, supports_minimax_token_capacity,
)
from app.services.evaluation_copy import copy_evaluation_file
from app.services.evaluation_record import summarize_evaluation
from app.services.evidence_contract import evaluator_fingerprint, canonical_hash
from app.services.folder_eval import snapshot, web_files
from app.services.judge_provenance import verify_invocation
from app.services.judge_request_parameters import generation_parameters
from app.services.scene_payload import restore_request_material
from app.services.scene_checkpoint import ContinuationRefused, SceneCheckpointStore
from app.services.scene_source_acquisition import SOURCE_ACQUISITION_RULES
from app.services.saturated_parent_scope import load_saturated_parent_scope, validate_saturated_parent_tasks
from app.services.rubric_specification import validate_rubric_specification
from app.services.scene_syntax import check_plan_javascript
from app.services.scene_advisory import (
    AUDIT_PROMPT, SceneAdvisoryAudit, adapter_findings, prepare_missing_overlap_recovery,
    safe_subplan, validate_scene_audit,
)
from app.services.scene_harness import (
    BUILD_PROMPT, REVIEW_PROMPT, MODEL_DATA_NOTE, InvalidAttempt, Plan, apply_insertions,
    check_inserted_javascript, digest_files, execute_plan, invoke_json,
    plan_schema_for_request, validate_plan_actor_binding, bind_plan_actor, plan_actor_binding_record,
    validate_captured_runtime, validate_plan_image_budget, source_prompt_chars,
    _atomic_plugin_material, _check_atomic_plugin_plan, ATOMIC_PLUGIN_PLAN_RULES,
)
from app.services.scoring import JudgeUnmeasurable
from scripts.run_full_task_evaluation import (
    AUTO_JUDGE_RETRY, JUDGE_HARD_STOPS, needs_automatic_retry,
    EvaluationInterrupted, JudgeDispatchStopped, JudgeInfrastructureInterrupted,
    files, file_sha256, judge_checkpoint, output_lock, read, write,
    retained_truncation, run_local_check, load_atomic_start, advisory_input_hashes, advisory_blocked_cases,
)
from scripts.artifact_judgment_reuse import migrate_judgments
from scripts.artifact_stage_retry import stage_attempt_limits


class IntegrityError(ValueError):
    """A frozen identity changed; stop the whole experiment before new sends."""


class OperatorPause(EvaluationInterrupted):
    """A stop file lets an already started scene finish its normal decisions."""


class LocalPreflightError(InvalidAttempt):
    """No provider request was created; repeating unchanged material cannot help."""


class CandidateFailure(InvalidAttempt):
    def __init__(self, phase, error):
        self.phase = phase
        self.original_type = type(error).__name__
        self.original_error = str(error)
        super().__init__(f"{phase}: {error}")


def bind_plan_protocol(candidate):
    if not isinstance(candidate, dict):
        raise ValueError("Acquisition candidate must be a JSON object")
    original = candidate.get("version")
    if original == 1:
        return candidate, None
    plan = deepcopy(candidate)
    plan["version"] = 1
    return plan, {"field": "version", "from": original, "to": 1,
                  "reason": "Plan version is the host protocol constant, not a candidate revision number"}


def json_file_sha256(value):
    raw = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    return hashlib.sha256(raw).hexdigest()


def require_sha256(value, name):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError(f"{name} must be a lowercase SHA-256 hex digest")


def verify_prebuilt_material(descriptor):
    paths = [(Path(descriptor["plan_path"]), descriptor["plan_sha256"])]
    paths.extend((Path(path), digest) for path, digest in descriptor["provenance_files"].items())
    if descriptor["judgment_gate"] is not None:
        gate = descriptor["judgment_gate"]
        paths.append((Path(gate["path"]), gate["sha256"]))
    for path, expected in paths:
        if not path.is_file() or file_sha256(path) != expected:
            raise IntegrityError(f"Prebuilt candidate material changed or is missing: {path}")


def load_prebuilt_candidates(path, tasks, specifications, policy):
    path = Path(path).resolve()
    payload = read(path)
    rows = payload if isinstance(payload, list) else payload.get("candidates") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Prebuilt candidates must be an array or an object containing candidates")
    available = {(task["id"], parent): task for task in tasks for parent in task["parent_ids"]}
    required = {"task_id", "parent_id", "plan_path", "plan_sha256", "expected_reviewed_plan_sha256",
                "source_index_sha256", "recovery_id", "provenance_files", "judgment_gate"}
    result = {}

    def resolve(value):
        if not isinstance(value, str) or not value:
            raise ValueError("Prebuilt candidate paths must be nonempty strings")
        candidate = Path(value)
        return (candidate if candidate.is_absolute() else path.parent / candidate).resolve()

    for original in rows:
        if not isinstance(original, dict) or set(original) != required:
            raise ValueError(f"Prebuilt candidate descriptor must contain exactly {sorted(required)}")
        key = original["task_id"], original["parent_id"]
        if key not in available:
            raise ValueError(f"Prebuilt candidate does not belong to the manifest: {key}")
        if key in result:
            raise ValueError(f"Manifest parent has more than one prebuilt candidate: {key}")
        if not isinstance(original["recovery_id"], str) or not original["recovery_id"]:
            raise ValueError("Prebuilt candidate recovery_id must be a nonempty string")
        for name in ("plan_sha256", "expected_reviewed_plan_sha256", "source_index_sha256"):
            require_sha256(original[name], name)
        if not isinstance(original["provenance_files"], dict):
            raise ValueError("provenance_files must map paths to SHA-256 digests")
        descriptor = deepcopy(original)
        descriptor["plan_path"] = str(resolve(original["plan_path"]))
        descriptor["provenance_files"] = {str(resolve(name)): digest
                                          for name, digest in original["provenance_files"].items()}
        for name, digest in descriptor["provenance_files"].items():
            require_sha256(digest, f"provenance_files[{name}]")
        gate = original["judgment_gate"]
        if gate is not None:
            if (not isinstance(gate, dict) or set(gate) != {"path", "sha256"}
                    or Path(gate["path"]).name != "judgment-gate.json"):
                raise ValueError("judgment_gate must be null or {path: judgment-gate.json, sha256: ...}")
            require_sha256(gate["sha256"], "judgment_gate.sha256")
            descriptor["judgment_gate"] = {"path": str(resolve(gate["path"])), "sha256": gate["sha256"]}
        task = available[key]
        index = Path(task["source"]) / task["entry"]
        if descriptor["source_index_sha256"] != file_sha256(index):
            raise ValueError(f"Prebuilt candidate source index differs for {key}")
        verify_prebuilt_material(descriptor)
        candidate_plan, _ = bind_plan_protocol(read(descriptor["plan_path"]))
        plan = Plan.model_validate(candidate_plan)
        check_plan_javascript(plan)
        bind_plan_actor(plan, {"progress_harness": policy["harness"]})
        if json_file_sha256(plan.model_dump(mode="json")) != descriptor["expected_reviewed_plan_sha256"]:
            raise ValueError(f"Prebuilt reviewed plan hash differs for {key}")
        projected = project_parent(specifications[task["id"]], key[1], file_sha256(task["specification"]))
        selected = set(projected["selected_parent_validation"]["selected_parent_ids"])
        criteria = [{"id": row["id"], "description": row["text"], "weight": row.get("weight", 1)}
                    for row in projected["input"]["rubrics"] if row["id"] in selected]
        plan.check_coverage(criteria, projected)
        validate_plan_actor_binding(plan, {"progress_harness": policy["harness"]})
        # Prebuilt checks precede run()'s provider setup; bind only this synchronous gate.
        provider_environment = {
            "JUDGE_API_PROTOCOL": policy["api_protocol"], "JUDGE_BASE_URL": policy["base_url"],
        }
        if any(not isinstance(value, str) or not value for value in provider_environment.values()):
            raise ValueError("Prebuilt provider protocol and base URL must be nonempty strings")
        previous_environment = {name: os.environ.get(name) for name in provider_environment}
        try:
            os.environ.update(provider_environment)
            validate_plan_image_budget(plan, harness_id=policy["harness"])
        finally:
            for name, value in previous_environment.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        reviewed_bridge(Path(task["source"]), plan)
        result[key] = descriptor
    missing = set(available) - set(result)
    if missing:
        raise ValueError(f"Prebuilt candidates are missing manifest parents: {sorted(missing)}")
    return result


def import_prebuilt_candidate(work, descriptor):
    verify_prebuilt_material(descriptor)
    if (work / "build-identity.json").exists() or list(work.glob("build-*-process.json")):
        raise IntegrityError("Prebuilt candidate cannot reuse a builder work directory")
    copies = {"candidate.json": (Path(descriptor["plan_path"]), descriptor["plan_sha256"])}
    for index, (source, digest) in enumerate(descriptor["provenance_files"].items()):
        copies[f"prebuilt-provenance/{index:03d}-{Path(source).name}"] = (Path(source), digest)
    if descriptor["judgment_gate"] is not None:
        gate = descriptor["judgment_gate"]
        copies["judgment-gate.json"] = (Path(gate["path"]), gate["sha256"])
    retained = {}
    for name, (source, digest) in copies.items():
        target = work / name
        if target.exists():
            if file_sha256(target) != digest:
                raise IntegrityError(f"Retained prebuilt candidate file changed: {name}")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            copy_evaluation_file(source, target)
        retained[name] = digest
    receipt = {"schema": "artifact-prebuilt-candidate/v1", "descriptor": descriptor, "files": retained}
    path = work / "prebuilt-candidate.json"
    if path.exists() and read(path) != receipt:
        raise IntegrityError("Retained prebuilt candidate identity changed")
    write(path, receipt)
    return read(work / "candidate.json")


def judgment_gate_error(work, descriptor):
    requirement = descriptor["judgment_gate"]
    if requirement is None:
        return None
    path = work / "judgment-gate.json"
    try:
        if not path.is_file() or file_sha256(path) != requirement["sha256"]:
            return "judgment-gate.json changed or is missing"
        gate = read(path)
    except (OSError, ValueError) as error:
        return f"judgment-gate.json is invalid: {error}"
    if not isinstance(gate, dict) or gate.get("ready") is not True:
        return "judgment-gate.json ready is not true"
    expected = {"task_id": descriptor["task_id"], "parent_id": descriptor["parent_id"],
                "recovery_id": descriptor["recovery_id"], "plan_sha256": descriptor["plan_sha256"],
                "reviewed_plan_sha256": descriptor["expected_reviewed_plan_sha256"],
                "source_index_sha256": descriptor["source_index_sha256"]}
    if any(gate.get(name) != value for name, value in expected.items()):
        return "judgment-gate.json binding hashes or identity differ"
    return None


def project_parent(original, parent_id, original_sha):
    """Keep all children, original wording and findings of one existing parent."""
    validate_rubric_specification(original)
    if "authoring_source" in original or "evaluation_scope" in original:
        raise ValueError("Scoped authoring requires its own validated projection")
    spec = deepcopy(original)
    parents = [p for p in spec["detailed_rubrics"]["rubrics"] if p["criterion_id"] == parent_id]
    if len(parents) != 1:
        raise ValueError("Selected parent must already be published")
    # Same-checkpoint source_refs may quote another original parent. Keep the
    # complete source context; only published contracts and scoring are scoped.
    spec["detailed_rubrics"]["rubrics"] = parents
    if spec.get("assurance_mode") == "advisory_audit":
        spec["semantic_audit"]["rubrics"] = [
            p for p in spec["semantic_audit"]["rubrics"] if p["criterion_id"] == parent_id]
        spec["joint_audit"]["semantic_audit"] = deepcopy(spec["semantic_audit"])
        spec["joint_audit"]["checked_parent_ids"] = [parent_id]
    else:
        spec["semantic_review"]["rubrics"] = [
            p for p in spec["semantic_review"]["rubrics"] if p["criterion_id"] == parent_id]
    spec["selected_parent_validation"] = {
        "source_specification_sha256": original_sha, "selected_parent_ids": [parent_id],
        "whole_task_score": False, "all_child_contracts_preserved": True,
        "source_metadata_describes_original_artifact": True,
        "input_rubrics_role": "complete_original_source_context",
    }
    return validate_rubric_specification(spec)


class RequestSemaphore(asyncio.Semaphore):
    """Also guard direct judge calls, without terminating in-flight transports."""
    def __init__(self, value, check, requests_per_minute=None, *, on_hard_failure):
        super().__init__(value)
        if requests_per_minute is not None and (
                type(requests_per_minute) is not int or requests_per_minute <= 0):
            raise ValueError("Requests per minute must be a positive integer")
        self.check = check
        self.on_hard_failure = on_hard_failure
        self.dispatch_interval = 60 / requests_per_minute if requests_per_minute else None
        self.dispatch_lock = asyncio.Lock()
        self.next_dispatch = 0.0

    async def acquire(self, *, in_flight=False):
        self.check(in_flight=in_flight)
        await super().acquire()
        try:
            self.check(in_flight=in_flight)
        except BaseException:
            self.release()
            raise
        return True

    async def before_dispatch(self, *, in_flight=False):
        """Space actual sends across all roles; cached results never enter here."""
        self.check(in_flight=in_flight)
        if self.dispatch_interval is None and self.next_dispatch <= time.monotonic():
            return
        async with self.dispatch_lock:
            while True:
                self.check(in_flight=in_flight)
                remaining = self.next_dispatch - time.monotonic()
                if remaining <= 0:
                    break
                await asyncio.sleep(min(remaining, 0.25))
            self.next_dispatch = time.monotonic() + (self.dispatch_interval or 0)

    def on_rate_limit(self):
        self.next_dispatch = max(self.next_dispatch, time.monotonic() + 60)


class Pool:
    def __init__(self, concurrency, stop_file=None, *, browser_concurrency=2,
                 retry_infrastructure=None, extra_attempts=3, requests_per_minute=None):
        if type(concurrency) is not int or not 1 <= concurrency <= 150:
            raise ValueError("API concurrency must be 1..150")
        if type(browser_concurrency) is not int or not 1 <= browser_concurrency <= 10:
            raise ValueError("Browser concurrency must be 1..10")
        self._stop_error = None
        self.stop_file = Path(stop_file) if stop_file else None
        self.retry_infrastructure = retry_infrastructure
        self.extra_attempts = extra_attempts
        self.limiter = RequestSemaphore(concurrency, self.check_stopped, requests_per_minute,
                                        on_hard_failure=self.stop_for_judge_failure)
        self.browsers = asyncio.Semaphore(browser_concurrency)

    @property
    def stopped(self):
        if isinstance(self._stop_error, JudgeDispatchStopped):
            return self._stop_error.kind
        return str(self._stop_error) if self._stop_error is not None else None

    def stop(self, reason):
        if self._stop_error is None or isinstance(self._stop_error, OperatorPause):
            self._stop_error = (reason if isinstance(reason, (OperatorPause, JudgeDispatchStopped))
                                else EvaluationInterrupted(str(reason)))

    def stop_for_judge_failure(self, kind):
        self.stop(JudgeDispatchStopped({"kind": kind}))

    def check_stopped(self, *, in_flight=False):
        if self._stop_error is None and self.stop_file and self.stop_file.exists():
            self.stop(OperatorPause(f"Stop file requested: {self.stop_file}"))
        if self._stop_error is not None and not (in_flight and isinstance(self._stop_error, OperatorPause)):
            if isinstance(self._stop_error, JudgeDispatchStopped):
                raise JudgeDispatchStopped({"kind": self._stop_error.kind})
            raise type(self._stop_error)(str(self._stop_error))

    @asynccontextmanager
    async def request_slot(self, *, in_flight=False):
        """Reserve a paced slot and provide a final check for separately timed sends."""
        await self.limiter.acquire(in_flight=in_flight)
        try:
            await self.limiter.before_dispatch(in_flight=in_flight)
            yield lambda: self.check_stopped(in_flight=in_flight)
        finally:
            self.limiter.release()

    async def dispatch(self, *args, **kwargs):
        """Send inside a slot already held by the caller."""
        async def send():
            self.check_stopped(in_flight=True)  # A hard stop can arrive after the slot check.
            try:
                return await invoke_json(*args, **kwargs)
            except JudgeUnmeasurable as error:
                if error.kind == "rate_limit":
                    self.limiter.on_rate_limit()
                if error.kind in JUDGE_HARD_STOPS:
                    self.stop_for_judge_failure(error.kind)
                raise

        invocation = asyncio.create_task(send())
        try:
            return await asyncio.shield(invocation)
        except asyncio.CancelledError:
            # A scenario watchdog also cancels its own call. Drain its
            # provider writer, but let the batch/parent cancellation owner
            # decide whether unrelated work must stop.
            await asyncio.gather(invocation, return_exceptions=True)
            raise

    async def call(self, *args, _attempt_path=None, _attempt_record=None, **kwargs):
        async with self.request_slot():
            if _attempt_path is not None:
                write(_attempt_path, _attempt_record)
            return await self.dispatch(*args, **kwargs)


def token_budgets(policy):
    base = policy["max_output_tokens"]
    ceiling = policy.get("max_output_tokens_ceiling", base)
    if type(base) is not int or base <= 0 or type(ceiling) is not int:
        raise ValueError("Output token budgets must be positive integers")
    if ceiling != base and (base, ceiling) != (32768, 65536):
        raise ValueError("Only the explicit 32768 -> 65536 escalation is supported")
    return [base] if ceiling == base else [base, ceiling]


def stage_identity(work, prompt, stage, policy):
    names = ["request.json", "schema.json"] + (["plan.json"] if stage == "review" else [])
    configured = generation_parameters(
        generation_request_parameters(policy["harness"].split("+", 1)[-1]),
        source="api_request")["sent"]
    with output_token_budget(token_budgets(policy)[0]):
        parameters = generation_parameters(
            generation_request_parameters(policy["harness"].split("+", 1)[-1]),
            source="api_request")["sent"]
    return {
        "prompt": prompt, "policy": policy,
        "inputs": {name: read(work / ("candidate-plan.json" if name == "plan.json"
                                    and (work / "candidate-plan.json").exists() else name))
                   for name in names},
        "source": files(work / "source"),
        "driver_sha256": file_sha256(__file__),
        "evaluator_code_sha256": evaluator_fingerprint()[1],
        "parameters": parameters, "configured_parameters": configured,
    }


def retained_stage(work, name, identity, *, require_completed=True, historical_budgets=()):
    try:
        process = read(work / f"{name}-process.json")
        invocation = (work / process["invocation"]).resolve()
        if invocation.parent != work.resolve() / "invocations" or process.get("name") != name:
            raise IntegrityError("Retained stage invocation identity changed")
        checked = verify_invocation(invocation, require_completed=require_completed)
        request = read(work / f"{name}-request.json")
        full_prompt = (invocation / "prompt.txt").read_text()
        policy = identity["policy"]
        budgets = (*token_budgets(policy), *historical_budgets)
        budget = process.get("request_parameters", {}).get("sent", {}).get("max_tokens")
        expected_parameters = {**identity["parameters"], "max_tokens": budget}
        if (checked["process"] != process or request != {
                "model": policy["harness"].split("+", 1)[-1], "prompt": full_prompt}
                or (process.get("status") == "completed"
                    and checked["parsed"] != read(work / f"{name}-parsed.json"))
                or process.get("model") != request["model"]
                or process.get("api_protocol", "openai") != policy["api_protocol"]
                or process.get("endpoint_sha256") != hashlib.sha256(policy["base_url"].encode()).hexdigest()
                or budget not in budgets
                or process.get("request_parameters", {}).get("sent") != expected_parameters):
            raise IntegrityError("Retained stage model, parameters, endpoint or aliases changed")
        prefix = identity["prompt"] + MODEL_DATA_NOTE
        if not full_prompt.startswith(prefix):
            raise IntegrityError("Retained stage prompt changed")
        material = restore_request_material(json.loads(full_prompt[len(prefix):]))
        if any(material.get(key) != value for key, value in identity["inputs"].items()):
            raise IntegrityError("Retained stage material changed")
        if any(identity["source"].get(key) != digest
               for key, digest in material.get("source_file_sha256", {}).items()):
            raise IntegrityError("Retained stage source changed")
        if budget > budgets[0]:
            stage, attempt = name.rsplit("-", 1)
            prior_truncation = False
            for index in range(1, int(attempt)):
                previous = f"{stage}-{index}"
                if not (work / f"{previous}-process.json").exists():
                    continue
                previous_process = read(work / f"{previous}-process.json")
                previous_budget = previous_process.get("request_parameters", {}).get("sent", {}).get("max_tokens")
                if retained_truncation(work, previous):
                    if previous_budget >= budget:
                        raise IntegrityError("Retained stage continued after ceiling truncation")
                    retained_stage(work, previous, identity, require_completed=False,
                                   historical_budgets=historical_budgets)
                    prior_truncation = True
            if not prior_truncation:
                raise IntegrityError("Escalated stage lacks an earlier verified provider truncation")
        return checked["parsed"]
    except (ValueError, OSError, KeyError) as error:
        if isinstance(error, IntegrityError):
            raise
        raise IntegrityError(f"Retained stage receipt invalid: {error}") from error


CAPTURE_REUSE_JUDGE_KEYS = ("harness", "base_url", "api_protocol", "transport")


def compatible_stage(original, identity):
    mutable = {"timeout_seconds", "max_output_tokens", "max_output_tokens_ceiling", "concurrency",
               "browser_concurrency", "reasoning_effort", "parent_concurrency", "requests_per_minute",
               "judgment_grouping", "judge_max_attempts", "allow_capture_reuse_with_judge_change"}
    judge_change = identity["policy"].get("allow_capture_reuse_with_judge_change") is True
    if judge_change:
        mutable.update(CAPTURE_REUSE_JUDGE_KEYS)
    efforts = original["policy"].get("reasoning_effort"), identity["policy"].get("reasoning_effort")
    original_inputs = original["inputs"]
    requested_inputs = identity["inputs"]
    if judge_change:
        original_request = original_inputs["request.json"]
        requested_request = requested_inputs["request.json"]
        requested_inputs = {**requested_inputs, "request.json": {
            **requested_request,
            "judge_harness": original_request["judge_harness"],
            "progress_harness": original_request["progress_harness"],
        }}
        if "plan.json" in requested_inputs:
            original_plan = deepcopy(original_inputs["plan.json"])
            for scenario in original_plan["scenarios"]:
                if scenario.get("acquisition_mode") == "adaptive":
                    scenario["adaptive_policy"]["harness_id"] = requested_request["progress_harness"]
            original_inputs = {**original_inputs, "plan.json": original_plan}

    def without_mutable(parameters):
        value = deepcopy(parameters)
        value.pop("reasoning_effort", None)
        value.pop("max_tokens", None)
        if "output_config" in value:
            value["output_config"].pop("effort", None)
        return value

    if (efforts[0] != efforts[1] and efforts != ("max", "high")
            or {k: v for k, v in original["policy"].items() if k not in mutable}
            != {k: v for k, v in identity["policy"].items() if k not in mutable}
            or any(original[key] != identity[key] for key in ("prompt", "source"))
            or original_inputs != requested_inputs
            # Early identities recorded only the parameters actually sent.
            # Use that verified value for their absent environment snapshot;
            # retained_stage still checks every original provider request.
            or not judge_change and any(without_mutable(original.get(key, original["parameters"]))
                                        != without_mutable(identity.get(key, identity["parameters"]))
                                        for key in ("parameters", "configured_parameters"))):
        raise IntegrityError("Acquisition reuse changed model, endpoint, prompt, specification or source")


def verify_references(origin, references):
    for name, digest in references.items():
        path = origin / name
        if (not path.resolve().is_relative_to(origin.resolve()) or path.is_symlink()
                or not path.is_file() or file_sha256(path) != digest):
            raise IntegrityError(f"Acquisition reuse receipt changed: {name}")


def stage_history(origin, stage, seen=()):
    """Resolve a bounded chain, including reused stages without local calls."""
    origin = origin.resolve()
    if origin in seen or len(seen) >= 32:
        raise IntegrityError("Acquisition reuse chain is cyclic or too deep")
    original = read(origin / f"{stage}-identity.json")
    reviewed_plan = origin / ("candidate-plan.json" if (origin / "candidate-plan.json").exists() else "plan.json")
    if (files(origin / "source") != original["source"]
            or read(origin / "request.json") != original["inputs"]["request.json"]
            or (stage == "review" and read(reviewed_plan) != original["inputs"]["plan.json"])):
        raise IntegrityError("Acquisition reuse original source or input changed")
    references = {f"{stage}-identity.json": file_sha256(origin / f"{stage}-identity.json")}
    if (origin / "candidate-plan.json").exists() or (origin / "blocked-adapter.json").exists():
        advisory_blocked_cases(origin)
        references.update(advisory_input_hashes(origin))
    for path in sorted(origin.glob(f"{stage}-*-*.json")):
        references[path.name] = file_sha256(path)
    for path in sorted((origin / "stage-retry-budgets").glob(f"{stage}-*.json")):
        references[path.relative_to(origin).as_posix()] = file_sha256(path)
    completed, historical_budgets = [], []
    chain = [{"origin": str(origin), "files": references}]
    reuse_path = origin / f"{stage}-reuse.json"
    old_parsed = None
    if reuse_path.exists():
        receipt = read(reuse_path)
        ancestor = Path(receipt["origin"])
        if (receipt.get("schema") not in {"artifact-stage-reuse/v1", "artifact-stage-reuse/v2"}
                or not ancestor.is_absolute()
                or receipt["stage"] != stage or receipt["requested_policy"] != original["policy"]
                or receipt["requested_parameters"] != original["parameters"]
                or canonical_hash(receipt["receipt_files"]) != receipt["receipt_sha256"]):
            raise IntegrityError("Acquisition reuse link identity changed")
        verify_references(ancestor, receipt["receipt_files"])
        ancestor_identity, old_parsed, old_invocation, old_chain, ancestor_budgets = stage_history(
            ancestor, stage, (*seen, origin))
        compatible_stage(ancestor_identity, original)
        if (receipt["original_policy"] != ancestor_identity["policy"]
                or receipt["original_parameters"] != ancestor_identity["parameters"]
                or receipt.get("chain", old_chain) != old_chain
                or receipt.get("completed_invocation") != old_invocation):
            raise IntegrityError("Acquisition reuse ancestor changed")
        historical_budgets = [*token_budgets(receipt["original_policy"]), *ancestor_budgets]
        references[reuse_path.name] = file_sha256(reuse_path)
        chain.extend(old_chain)
    for path in sorted(origin.glob(f"{stage}-*-process.json")):
        name = path.name.removesuffix("-process.json")
        if not re.fullmatch(re.escape(stage) + r"-\d+", name):
            raise IntegrityError("Unsupported original acquisition attempt name")
        process = read(path)
        parsed = retained_stage(origin, name, original, require_completed=False,
                                historical_budgets=historical_budgets)
        references.update({f"{process['invocation']}/{filename}": digest
                           for filename, digest in files(origin / process["invocation"]).items()})
        if process.get("status") == "completed":
            completed.append((parsed, {"name": name, "invocation": process["invocation"]}))
    if len(completed) > 1:
        raise IntegrityError("Acquisition reuse requires one unambiguous completed stage")
    if old_parsed is not None:
        if completed:
            raise IntegrityError("Acquisition stage has both reused and local completed calls")
        return original, old_parsed, old_invocation, chain, historical_budgets
    if completed:
        return original, *completed[0], chain, historical_budgets
    return original, None, None, chain, historical_budgets


def stage_reuse(work, origin, stage, identity):
    """Verify successful reuse and preserve same-condition failed-call budgets."""
    policy = identity["policy"]
    default = (None, token_budgets(policy)[0], policy["max_attempts"], ())
    resume_reuse = origin is None and (work / f"{stage}-reuse.json").exists()
    if origin is None and not resume_reuse:
        return default
    if resume_reuse:
        origin = work
    if not (origin / f"{stage}-identity.json").exists():
        if (list(origin.glob(f"{stage}-*-request.json")) or (origin / f"{stage}-reuse.json").exists()
                or (origin / "capture-completed.json").exists()):
            raise IntegrityError("Original acquisition stage has no frozen identity")
        return default
    try:
        original, parsed, invocation, chain, historical_budgets = stage_history(origin, stage)
    except (ValueError, OSError, KeyError) as error:
        if isinstance(error, IntegrityError):
            raise
        raise IntegrityError(f"Acquisition reuse receipt invalid: {error}") from error
    compatible_stage(original, identity)
    historical_budgets = (*token_budgets(original["policy"]), *historical_budgets)
    if resume_reuse:
        return None, default[1], default[2], historical_budgets
    same_condition = (original["policy"].get("reasoning_effort") == policy.get("reasoning_effort")
                      and all(original["policy"].get(key) == policy.get(key)
                              for key in CAPTURE_REUSE_JUDGE_KEYS))
    if parsed is None and not same_condition:
        return default
    references = chain[0]["files"]
    receipt = {
        "schema": "artifact-stage-reuse/v2", "origin": str(origin.resolve()),
        "stage": stage, "original_policy": original["policy"], "requested_policy": policy,
        "original_parameters": original["parameters"], "requested_parameters": identity["parameters"],
        "reasoning_condition_changed": not same_condition,
        "original_driver_sha256": original["driver_sha256"], "driver_sha256": identity["driver_sha256"],
        "original_evaluator_code_sha256": original["evaluator_code_sha256"],
        "evaluator_code_sha256": identity["evaluator_code_sha256"],
        "receipt_files": references, "receipt_sha256": canonical_hash(references), "chain": chain,
        "completed_invocation": invocation,
        "scope": "Acquisition receipts only; same-condition failed calls keep their consumed attempts",
    }
    path = work / f"{stage}-reuse.json"
    if path.exists() and read(path) != receipt:
        raise IntegrityError("Referenced acquisition receipts changed after migration")
    if parsed is None:
        for name, digest in references.items():
            if name in {f"{stage}-identity.json", f"{stage}-reuse.json"}:
                continue
            target = work / name
            if target.exists():
                if file_sha256(target) != digest:
                    raise IntegrityError(f"Imported acquisition attempt changed: {name}")
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                copy_evaluation_file(origin / name, target)
    if not path.exists():
        write(path, receipt)
    return parsed, default[1], default[2], historical_budgets


async def stage_call(pool, work, prompt, stage, policy, *, reuse_from=None, reuse_only=False,
                     retain_completed_protocol=False):
    """Reuse completed stage responses; failed transmissions keep their budget."""
    identity = await run_local_check(stage_identity, work, prompt, stage, policy)
    protocol_path = work / f"{stage}-protocol-reuse.json"
    if protocol_path.exists():
        archived_origin = Path(read(protocol_path)["origin"])
        if not archived_origin.is_absolute() or (reuse_from is not None and reuse_from.resolve() != archived_origin):
            raise IntegrityError("Retained planning protocol origin changed")
        reuse_from, retain_completed_protocol = archived_origin, True
    if retain_completed_protocol:
        if reuse_from is None:
            raise IntegrityError("Retained planning protocol requires an original candidate")
        original, parsed, _, _, _ = await run_local_check(stage_history, reuse_from, stage)
        if parsed is None:
            raise IntegrityError("Retained planning protocol requires a completed original response")
        retained_identity = {**identity, "prompt": original["prompt"]}
        # Keep exact compatibility checks. Only the recorded old protocol is
        # selected, and its response must already exist: no new call uses it.
        compatible_stage(original, retained_identity)
        if original["prompt"] != prompt or protocol_path.exists():
            protocol = {
                "schema": "artifact-planning-protocol-reuse/v1", "stage": stage,
                "origin": str(reuse_from.resolve()),
                "original_identity_sha256": file_sha256(reuse_from / f"{stage}-identity.json"),
                "retained_prompt_sha256": hashlib.sha256(original["prompt"].encode()).hexdigest(),
                "current_prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
                "scope": "Retained completed response under its original planning protocol; no new model call.",
            }
            if protocol_path.exists() and read(protocol_path) != protocol:
                raise IntegrityError("Retained planning protocol changed")
            write(protocol_path, protocol)
        identity, reuse_only = retained_identity, True
    identity_path = work / f"{stage}-identity.json"
    if identity_path.exists() and read(identity_path) != identity:
        raise IntegrityError("Frozen acquisition stage inputs or configuration changed")
    if not identity_path.exists():
        if list(work.glob(f"{stage}-*-request.json")) or list(work.glob(f"{stage}-*-process.json")):
            raise IntegrityError("Retained acquisition stage has no frozen identity")
        write(identity_path, identity)
    reused, budget, allowance, historical_budgets = await run_local_check(
        stage_reuse, work, reuse_from, stage, identity)
    if reused is not None:
        return reused
    if reuse_only:
        raise IntegrityError("Safe-subplan recovery requires retained build and review responses")
    allowance = await run_local_check(
        stage_attempt_limits, work, stage, identity, session=pool.retry_infrastructure,
        extra_attempts=pool.extra_attempts,
        verify_attempt=lambda name: retained_stage(
            work, name, identity, require_completed=False, historical_budgets=historical_budgets),
        verify_reuse=lambda: stage_history(work, stage)[3])
    preflight_path = work / f"{stage}-preflight-failure.json"
    if preflight_path.exists():
        raise LocalPreflightError(read(preflight_path)["error"])
    for attempt in range(1, allowance + 1):
        if await run_local_check(stage_identity, work, prompt, stage, policy) != identity:
            raise IntegrityError("Frozen acquisition stage inputs changed")
        name = f"{stage}-{attempt}"
        process_path = work / f"{name}-process.json"
        if process_path.exists():
            process = read(process_path)
            if process.get("status") == "completed":
                return await run_local_check(retained_stage, work, name, identity, historical_budgets=historical_budgets)
            await run_local_check(retained_stage, work, name, identity, require_completed=False,
                                historical_budgets=historical_budgets)
            if retained_truncation(work, name):
                larger = [value for value in token_budgets(policy)
                          if value > process["request_parameters"]["sent"]["max_tokens"]]
                if not larger:
                    raise JudgeUnmeasurable("truncated", f"{stage}: provider exhausted the token ceiling")
                budget = larger[0]
            continue
        failure_path = work / f"{name}-failure.json"
        if failure_path.exists() and not (work / f"{name}-request.json").exists():
            failure = read(failure_path)
            if failure["type"] in {"ValueError", "InvalidAttempt", "LocalPreflightError"}:
                write(preflight_path, {**failure, "model_calls": 0, "original_failure": failure_path.name})
                raise LocalPreflightError(failure["error"])
        if any((work / f"{name}-{suffix}.json").exists() for suffix in ("request", "failure", "attempt")):
            continue
        try:
            with output_token_budget(budget):
                await pool.call(
                    work, prompt, name, policy["harness"], policy["timeout_seconds"],
                    _attempt_path=work / f"{name}-attempt.json",
                    _attempt_record={"max_output_tokens": budget, "attempt": attempt})
            if await run_local_check(stage_identity, work, prompt, stage, policy) != identity:
                raise IntegrityError("Frozen acquisition inputs changed during stage")
            return await run_local_check(retained_stage, work, name, identity, historical_budgets=historical_budgets)
        except (JudgeUnmeasurable, TimeoutError, ValueError) as error:
            if isinstance(error, IntegrityError):
                raise
            write(work / f"{name}-failure.json", {"type": type(error).__name__, "error": str(error),
                                                "max_output_tokens": budget})
            if (isinstance(error, (InvalidAttempt, ValueError))
                    and not (work / f"{name}-request.json").exists() and not process_path.exists()):
                write(preflight_path, {"type": type(error).__name__, "error": str(error),
                                      "model_calls": 0, "original_failure": f"{name}-failure.json"})
                raise LocalPreflightError(str(error)) from error
            if isinstance(error, JudgeUnmeasurable) and error.kind == "truncated":
                if not retained_truncation(work, name):
                    raise
                await run_local_check(retained_stage, work, name, identity, require_completed=False,
                                historical_budgets=historical_budgets)
                larger = [value for value in token_budgets(policy) if value > budget]
                if not larger:
                    raise
                budget = larger[0]
                continue
            if isinstance(error, JudgeUnmeasurable) and not error.retryable:
                raise
            if attempt < allowance:
                await asyncio.sleep(min(2 ** (attempt - 1), 8))
    # A timeout or transient service failure belongs to this stage. Keep its
    # consumed allowance, but let unrelated queued parents run. Pool.call still
    # stops shared credentials on auth/quota failures and paces rate limits.
    raise InvalidAttempt(f"{stage}: transmission budget exhausted; retained for explicit recovery")


def reviewed_bridge(source, plan, plugin_context=None, *, syntax_path=None):
    expected = files(source)
    with tempfile.TemporaryDirectory(prefix="artifact-bridge-") as directory:
        root = Path(directory).resolve()
        paths = {edit.path for edit in plan.insertions}
        if plugin_context is not None and plugin_context.package:
            paths.update(edit["path"] for edit in plugin_context.package["plan"]["insertions"])
        for name in paths:
            path = (source / name).resolve()
            if not path.is_relative_to(source.resolve()):
                raise ValueError("Unsafe reviewed insertion path")
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            copy_evaluation_file(path, target)
        if plugin_context is not None:
            install_atomic_overlay(source, root, plugin_context)
        interventions = apply_insertions(root, plan)
        if syntax_path is not None:
            syntax = check_inserted_javascript(source, root, sorted(paths))
            if syntax_path.exists() and read(syntax_path) != syntax:
                raise IntegrityError("Retained adapter preflight changed")
            write(syntax_path, syntax)
        expected.update(files(root))
    return expected, interventions


def capture_receipt(work, game_hashes):
    retained = {name: digest for name, digest in files(work).items()
                if name not in {".evaluation.lock", "validation-status.json", "evaluation-record.json",
                                "capture-completed.json", "acquisition-attempts.json",
                                "atomic-plugin-epoch-ledger.json"}
                and not name.startswith("acquisition-attempts/")}
    write(work / "capture-completed.json",
          {"files": retained, "game_sha256": game_hashes, "record_video": True})


def verify_capture_receipt(work, receipt):
    verify_references(work, receipt["files"])
    checkpoints = {"scene-capture-identity.json", "scene-assembly.json", "frame-state-observer.js"}
    present = {path.relative_to(work).as_posix()
               for path in (work / "capture-runs").rglob("*") if path.is_file()}
    present.update(name for name in checkpoints if (work / name).exists())
    expected = {name for name in receipt["files"]
                if name.startswith("capture-runs/") or name in checkpoints}
    if present != expected:
        raise IntegrityError("Scene checkpoint capture files differ from the completed receipt")


def verify_completed_capture(work, plan, receipt, plugin_context):
    if files(work / "game") != receipt["game_sha256"]:
        raise IntegrityError("Retained game differs from the completed capture")
    verify_capture_receipt(work, receipt)
    try:
        runtime = read(work / "runtime.json")
        validate_captured_runtime(plan, runtime, work, record_video=True)
        if plugin_context is not None:
            validate_atomic_plugin_capture(plugin_context, plan, runtime, work)
    except (ValueError, JudgeUnmeasurable) as error:
        raise IntegrityError(f"Retained completed capture is invalid: {error}") from error


def scene_capture_identity(work, policy):
    """Reverify the completed provider stages each time a scene is committed/reused."""
    code = {"driver_sha256": file_sha256(__file__),
            "evaluator_code_sha256": evaluator_fingerprint()[1]}
    configured = generation_parameters(
        generation_request_parameters(policy["harness"].split("+", 1)[-1]),
        source="api_request")["sent"]
    stages = {}
    prebuilt_path = work / "prebuilt-candidate.json"
    for stage, filename in (("build", "candidate.json"), ("review", "review.json")):
        if stage == "build" and prebuilt_path.exists():
            receipt = read(prebuilt_path)
            descriptor = receipt["descriptor"]
            reviewed = work / ("candidate-plan.json" if (work / "candidate-plan.json").exists() else "plan.json")
            if (receipt.get("schema") != "artifact-prebuilt-candidate/v1"
                    or file_sha256(work / "candidate.json") != descriptor["plan_sha256"]
                    or file_sha256(reviewed) != descriptor["expected_reviewed_plan_sha256"]):
                raise IntegrityError("Scene capture requires unchanged prebuilt candidate material")
            verify_references(work, receipt["files"])
            stages[stage] = {"prebuilt": receipt}
            continue
        identity, parsed, invocation, chain, _ = stage_history(work, stage)
        if (parsed is None or parsed != read(work / filename) or identity["policy"] != policy
                or any(identity[key] != value for key, value in code.items())
                or identity.get("configured_parameters", identity["parameters"]) != configured):
            raise IntegrityError("Scene capture requires unchanged verified planning stages")
        stages[stage] = {"identity": identity, "invocation": invocation, "chain": chain}
    return {"policy": policy, "runner": code, "stages": stages}


def retained_scene_checkpoints(work, entry, policy, *, atomic_start=None, missing_overlap_recovery=None):
    """Validate a same-candidate interruption before any game/schema rewrite or send."""
    marker = work / "scene-capture-identity.json"
    if (work / "capture-completed.json").exists():
        return None
    if not marker.exists():
        if (work / "capture-runs").exists() or (work / "scene-assembly.json").exists():
            raise IntegrityError("Partial scene capture has no frozen scene identity")
        return None
    try:
        if (atomic_start is not None
                or ((work / "candidate-failure.json").exists() and missing_overlap_recovery is None)):
            raise IntegrityError("Scene continuation requires the same pending non-plugin candidate")
        if missing_overlap_recovery is not None:
            advisory_blocked_cases(work)
            if read(work / "blocked-adapter.json").get("missing_overlap_recovery") != missing_overlap_recovery:
                raise IntegrityError("Scene continuation changed the named host recovery")
        plan = Plan.model_validate(read(work / "plan.json"))
        store = SceneCheckpointStore(work, identity=lambda: scene_capture_identity(work, policy))
        store.prepare(work / "game", entry, plan, True)
        return store
    except (ValueError, OSError, KeyError, TypeError, AttributeError, JudgeUnmeasurable) as error:
        raise IntegrityError(f"Retained scene checkpoint is invalid: {error}") from error


def uncaptured_bridge(work, game_hashes, interventions):
    """Only the complete reviewed snapshot exists; no browser or actor evidence was written."""
    capture = ("runtime.json", "screenshots", "videos", "acquisition", "capture-runs", "cleanup.json",
               "scene-capture-identity.json", "scene-assembly.json", "asset-serving.json",
               "frame-state-observer.js", "atomic-plugin-overlay.json", "atomic-plugin-capture.json")
    return (not any((work / name).exists() for name in capture)
            and (work / "adapter-syntax.json").exists()  # Written last by the snapshot step.
            and read(work / "interventions.json") == interventions
            and files(work / "game") == game_hashes)


def reuse_capture(work, origin, plan, review, game_hashes, interventions):
    """Copy only a complete reviewed acquisition; retain its original receipt."""
    if origin is None or not (origin / "capture-completed.json").exists():
        return
    if not all((work / f"{stage}-reuse.json").exists() for stage in ("build", "review")):
        raise IntegrityError("Capture reuse requires verified original build and review")
    receipt = read(origin / "capture-completed.json")
    if (receipt.get("record_video") is not True
            or read(origin / "plan.json") != plan.model_dump(mode="json")
            or read(origin / "review.json") != review
            or advisory_input_hashes(origin) != advisory_input_hashes(work)
            or read(origin / "interventions.json") != interventions
            or receipt["game_sha256"] != game_hashes or files(origin / "game") != game_hashes
            or files(origin / "source") != files(work / "source")):
        raise IntegrityError("Original capture differs from the reviewed acquisition")
    verify_capture_receipt(origin, receipt)
    try:
        validate_captured_runtime(plan, read(origin / "runtime.json"), origin, record_video=True)
    except (ValueError, JudgeUnmeasurable) as error:
        raise IntegrityError(f"Original completed capture is invalid: {error}") from error
    copied = {name: digest for name, digest in receipt["files"].items()
              if name.split("/", 1)[0] in {"game", "screenshots", "videos", "acquisition", "capture-runs"}
              or name in {"runtime.json", "interventions.json", "adapter-syntax.json", "asset-serving.json",
                          "atomic-plugin-overlay.json", "atomic-plugin-capture.json",
                          "scene-capture-identity.json", "scene-assembly.json", "frame-state-observer.js"}}
    migration = {"schema": "artifact-capture-reuse/v1", "origin": str(origin.resolve()),
                 "original_receipt_sha256": file_sha256(origin / "capture-completed.json"),
                 "copied_files": copied, "scope": "Acquisition evidence only; no judgment or resume identity"}
    migration_path = work / "capture-reuse.json"
    if migration_path.exists() and read(migration_path) != migration:
        raise IntegrityError("Referenced capture changed after migration")
    if (work / "capture-completed.json").exists():
        return
    verify_references(work, {name: digest for name, digest in copied.items() if (work / name).exists()})
    for name in copied:
        target = work / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copy_evaluation_file(origin / name, target)
    verify_references(work, copied)
    try:
        validate_captured_runtime(plan, read(work / "runtime.json"), work, record_video=True)
    except (ValueError, JudgeUnmeasurable) as error:
        raise IntegrityError(f"Copied completed capture is invalid: {error}") from error
    write(migration_path, migration)
    capture_receipt(work, game_hashes)


async def _acquire_candidate(work, spec, source, entry, policy, pool, *, reuse_from=None, request_extras=None,
                              atomic_start=None, plugin_epoch_ledger=None, retain_safe_subplan=False,
                              reuse_only=False, missing_overlap_recovery=None, prebuilt=None):
    """Build or import and independently review one immutable acquisition candidate."""
    if prebuilt is not None and reuse_from is not None:
        raise IntegrityError("Prebuilt candidates require fresh review and capture, not acquisition reuse")
    if (work / "actor-binding.json").exists():
        saved_candidate = read(work / "candidate.json")
        saved_plan = Plan.model_validate(saved_candidate)
        changes = bind_plan_actor(saved_plan, read(work / "request.json"))
        if not changes or read(work / "actor-binding.json") != plan_actor_binding_record(saved_candidate, changes):
            raise IntegrityError("Retained host actor binding changed")
    if missing_overlap_recovery is None:
        for previous in (work, reuse_from):
            if previous is not None and (previous / "blocked-adapter.json").exists():
                saved = read(previous / "blocked-adapter.json").get("missing_overlap_recovery")
                if saved is not None:
                    advisory_blocked_cases(previous)
                    missing_overlap_recovery = saved
                    break
    scene_checkpoints = await run_local_check(
        retained_scene_checkpoints, work, entry, policy, atomic_start=atomic_start,
        missing_overlap_recovery=missing_overlap_recovery)
    selected = set(spec["selected_parent_validation"]["selected_parent_ids"])
    criteria = [{"id": p["id"], "description": p["text"], "weight": p.get("weight", 1)}
                for p in spec["input"]["rubrics"] if p["id"] in selected]
    request = {
        "entry": entry, "checkpoint": spec["input"]["checkpoint"], "task_prompt": spec["input"]["task_prompt"],
        "criteria": criteria, "rubric_specification": spec,
        "atomic_cases": [{k: v for k, v in case.items() if k != "atom"} for case in atomic_cases(spec)],
        "judge_harness": policy["harness"], "progress_harness": policy["harness"], "record_video": True,
        **(request_extras or {}),
    }
    plugin_context = None
    if atomic_start is not None:
        plugin_context = validate_atomic_binding(
            atomic_start["atomic_start_binding"], spec, source, entry, atomic_start["atomic_start_policies"])
        request["atomic_plugin"] = _atomic_plugin_material(plugin_context)
        saved_path = work / "atomic-start.json"
        if saved_path.exists() and read(saved_path) != atomic_start:
            raise IntegrityError("Frozen progress plugin binding or policies changed")
        write(saved_path, atomic_start)
    if (reuse_from is not None and (reuse_from / "capture-completed.json").exists()
            and policy.get("allow_capture_reuse_with_judge_change") is True):
        original_request = read(reuse_from / "request.json")
        if original_request != {
                **request, "judge_harness": original_request["judge_harness"],
                "progress_harness": original_request["progress_harness"]}:
            raise IntegrityError("Capture reuse changed prompt, input or contract")
        request = original_request
    if (work / "request.json").exists():
        if read(work / "request.json") != request:
            raise IntegrityError("Frozen acquisition request changed")
    else:
        await run_local_check(snapshot, source, web_files(source), work / "source")
        write(work / "request.json", request)
    if await run_local_check(digest_files, source) != await run_local_check(files, work / "source"):
        raise IntegrityError("Original game differs from the frozen source copy")
    # Existing stage identities retain their actual schema. Changing it would
    # invalidate successful calls instead of resuming them; stage_call still
    # verifies the original invocation and every frozen input.
    schema_origin = next((path for path in (work, reuse_from)
                          if path is not None and (path / "build-identity.json").exists()), None)
    plan_schema = (read(schema_origin / "build-identity.json")["inputs"]["schema.json"]
                   if schema_origin is not None else plan_schema_for_request(request))
    write(work / "schema.json", plan_schema)
    build_prompt = BUILD_PROMPT + BUILD_RULES
    if plugin_context is not None:
        build_prompt += ATOMIC_PLUGIN_PLAN_RULES
    if request_extras:
        build_prompt += ("\nRepair only the acquisition candidate using previous_candidate and the actual "
                         "repair_feedback. Preserve every original criterion, atom, case and contract. "
                         "Correct the reported schema, coverage, bridge or capture defect; do not infer "
                         "a game verdict from an acquisition failure. The new plan receives independent review.\n")
    retain_protocol = reuse_only or (
        reuse_from is not None and (reuse_from / "capture-completed.json").exists())
    if prebuilt is not None:
        candidate = await run_local_check(import_prebuilt_candidate, work, prebuilt)
    else:
        candidate = (read(work / "candidate.json") if scene_checkpoints is not None else
                     await stage_call(pool, work, build_prompt, "build", policy,
                                      reuse_from=reuse_from, reuse_only=reuse_only,
                                      retain_completed_protocol=(
                                          retain_protocol or missing_overlap_recovery is not None)))
    if (work / "candidate.json").exists() and read(work / "candidate.json") != candidate:
        raise IntegrityError("Saved candidate differs from the original candidate")
    if prebuilt is None:
        write(work / "candidate.json", candidate)
    retained_capture = any(path is not None and (path / "capture-completed.json").exists()
                           for path in (work, reuse_from))
    try:
        candidate_plan, protocol_change = bind_plan_protocol(candidate)
        if protocol_change:
            binding = {**protocol_change, "candidate_sha256": file_sha256(work / "candidate.json")}
            path = work / "protocol-binding.json"
            if path.exists() and read(path) != binding:
                raise IntegrityError("Retained protocol binding changed")
            write(path, binding)
        plan = Plan.model_validate(candidate_plan)
        check_plan_javascript(plan)
        binding_paths = [path / "actor-binding.json" for path in (work, reuse_from) if path is not None]
        if not retained_capture or any(path.exists() for path in binding_paths):
            changes = bind_plan_actor(plan, request)
            if changes:
                binding = plan_actor_binding_record(candidate, changes)
                for path in binding_paths:
                    if path.exists() and read(path) != binding:
                        raise IntegrityError("Retained host actor binding changed")
                write(work / "actor-binding.json", binding)
            elif any(path.exists() for path in binding_paths):
                raise IntegrityError("Retained host actor binding no longer matches the builder")
        if (prebuilt is not None
                and json_file_sha256(plan.model_dump(mode="json")) != prebuilt["expected_reviewed_plan_sha256"]):
            raise IntegrityError("Prebuilt reviewed plan hash differs from its descriptor")
        # A retained advisory capture may have already withheld a bad scene.
        # Reconstruct and verify that exact safe subset before checking its
        # actors; an unused historical scene must not invalidate valid siblings.
        if not retained_capture:
            validate_plan_actor_binding(plan, request)
        if missing_overlap_recovery is not None:
            if missing_overlap_recovery != prepare_missing_overlap_recovery(plan, criteria, spec):
                raise IntegrityError("Missing-overlap recovery differs from the original candidate")
        else:
            plan.check_coverage(criteria, spec)
        validate_plan_image_budget(plan, harness_id=policy["harness"])
        if plugin_context is not None:
            _check_atomic_plugin_plan(plugin_context, plan)
    except IntegrityError:
        raise
    except Exception as error:
        raise CandidateFailure("schema_or_coverage", error) from error
    original_path = work / ("candidate-plan.json" if (work / "candidate-plan.json").exists() else "plan.json")
    if original_path.exists() and read(original_path) != plan.model_dump(mode="json"):
        raise IntegrityError("Saved plan differs from the original builder response")
    if not (work / "candidate-plan.json").exists():
        write(work / "plan.json", plan.model_dump(mode="json"))
    try:
        await run_local_check(reviewed_bridge, work / "source", plan, plugin_context,
                              syntax_path=work / "adapter-preflight.json")
    except IntegrityError:
        raise
    except Exception as error:
        raise CandidateFailure("adapter", error) from error
    advisory = spec.get("assurance_mode") == "advisory_audit"
    if advisory:
        write(work / "schema.json", SceneAdvisoryAudit.model_json_schema())
    review_prompt = (AUDIT_PROMPT + EVIDENCE_CAPABILITIES + NATIVE_ROUTE_RULES + SOURCE_ACQUISITION_RULES
                     if advisory else REVIEW_PROMPT + REVIEW_RULES)
    if plugin_context is not None:
        review_prompt += ATOMIC_PLUGIN_PLAN_RULES
    review = (read(work / "review.json") if scene_checkpoints is not None else
              await stage_call(pool, work, review_prompt, "review", policy,
                               reuse_from=reuse_from, reuse_only=reuse_only,
                               retain_completed_protocol=retain_protocol))
    if (work / "review.json").exists() and read(work / "review.json") != review:
        raise IntegrityError("Saved review differs from the original auditor response")
    write(work / "review.json", review)
    write(work / "schema.json", plan_schema)
    try:
        if advisory:
            audit = validate_scene_audit(review, plan)
            safe_plan, blocked = safe_subplan(plan, audit, **(
                {"missing_overlap_recovery": missing_overlap_recovery}
                if missing_overlap_recovery is not None else {}))
            # Retain independent useful work before spending a whole-candidate repair.
            if (adapter_findings(audit) and not retain_safe_subplan
                    and not any(s.actions or not s.missing_reason for s in safe_plan.scenarios)):
                raise InvalidAttempt("Advisory adapter repair required: " + json.dumps(review, ensure_ascii=False))
            safe_plan.check_coverage(criteria, spec, blocked_cases=blocked)
            projection = {
                "candidate-plan.json": plan.model_dump(mode="json"),
                "blocked-adapter.json": {
                    "cause": "evaluator_error", "cases": blocked,
                    **({"missing_overlap_recovery": missing_overlap_recovery}
                       if missing_overlap_recovery is not None else {}),
                    "note": "Withheld before execution; not a completed judgment or a game failure"},
            }
            if blocked or any((work / name).exists() for name in projection):
                if (work / "candidate-plan.json").exists() and read(work / "plan.json") != safe_plan.model_dump(mode="json"):
                    raise IntegrityError("Saved execution subset changed")
                for name, value in projection.items():
                    if (work / name).exists() and read(work / name) != value:
                        raise IntegrityError("Saved advisory projection changed")
                    write(work / name, value)
            plan = safe_plan
            write(work / "plan.json", plan.model_dump(mode="json"))
        elif review.get("approved") is not True:
            raise InvalidAttempt(f"Independent acquisition review rejected: {review.get('issues')}")
        validate_plan_actor_binding(plan, request)
    except IntegrityError:
        raise
    except Exception as error:
        raise CandidateFailure("review", error) from error
    try:
        game_hashes, expected_interventions = await run_local_check(
            reviewed_bridge, work / "source", plan, plugin_context)
    except Exception as error:
        raise CandidateFailure("adapter", error) from error
    await run_local_check(reuse_capture, work, reuse_from, plan, review, game_hashes, expected_interventions)
    receipt_path = work / "capture-completed.json"
    if receipt_path.exists():
        receipt = read(receipt_path)
        if receipt["game_sha256"] != game_hashes:
            raise IntegrityError("Retained game differs from the reviewed bridge")
        if read(work / "interventions.json") != expected_interventions:
            raise IntegrityError("Retained interventions differ from the reviewed bridge")
        await run_local_check(verify_completed_capture, work, plan, receipt, plugin_context)
        return
    retained_bridge = False
    for previous in (work, reuse_from):
        if previous == work and scene_checkpoints is not None:
            continue
        if (previous == work and plugin_context is None and await run_local_check(
                uncaptured_bridge, work, game_hashes, expected_interventions)):
            # Stopped after the reviewed snapshot but before any browser work:
            # nothing was captured, so this is not a capture failure.
            retained_bridge = True
            continue
        if previous is not None and ((previous / "runtime.json").exists() or (previous / "game").exists()):
            status = read(previous / "validation-status.json") if (previous / "validation-status.json").exists() else {}
            if previous != work and (not status.get("error") or status.get("status") == "PAUSED"):
                # An old process crash may have lost its exception, and a pause
                # reason is not a capture result. Re-run this approved plan once
                # here to retain the real error or a valid capture; the old
                # incomplete evidence is never overwritten.
                continue
            cause = status.get("error", "Interrupted acquisition retained; use a new acquisition attempt")
            raise CandidateFailure("capture", RuntimeError(cause))
    try:
        changed = {edit.path for edit in plan.insertions}
        if plugin_context is not None and plugin_context.package:
            changed.update(edit["path"] for edit in plugin_context.package["plan"]["insertions"])
        if scene_checkpoints is None and not retained_bridge:
            await run_local_check(snapshot, work / "source", web_files(work / "source"), work / "game")
            if plugin_context is not None:
                overlay = await run_local_check(
                    install_atomic_overlay, work / "source", work / "game", plugin_context)
                write(work / "atomic-plugin-overlay.json", overlay)
            interventions = await run_local_check(apply_insertions, work / "game", plan)
            write(work / "interventions.json", interventions)
            syntax = await run_local_check(check_inserted_javascript, work / "source", work / "game", sorted(changed))
            write(work / "adapter-syntax.json", syntax)
        else:
            interventions = read(work / "interventions.json")
            syntax = await run_local_check(check_inserted_javascript, work / "source", work / "game", sorted(changed))
            if syntax != read(work / "adapter-syntax.json"):
                raise IntegrityError("Retained scene adapter syntax changed")
        if interventions != expected_interventions or await run_local_check(files, work / "game") != game_hashes:
            raise IntegrityError("Captured game differs from the reviewed bridge")
        if (scene_checkpoints is None and plugin_context is None and plugin_epoch_ledger is None
                and plan.scenarios and all(scene.acquisition_mode in {"fixed", "source", "adaptive"}
                                           for scene in plan.scenarios)):
            scene_checkpoints = SceneCheckpointStore(work, identity=lambda: scene_capture_identity(work, policy))
        async with pool.browsers:
            pool.check_stopped()
            runtime = await execute_plan(work / "game", entry, plan, work, record_video=True,
                                         acquisition_model_call=pool.dispatch,
                                         acquisition_request_slot=pool.request_slot,
                                         judge_harness=policy["harness"],
                                         **({"atomic_plugin_context": plugin_context,
                                             "plugin_epoch_ledger": plugin_epoch_ledger}
                                             if plugin_context is not None else {}),
                                         **({"scene_checkpoints": scene_checkpoints}
                                            if scene_checkpoints is not None else {})) if plan.scenarios else []
        if plugin_context is not None and not plan.scenarios:
            write(work / "atomic-plugin-capture.json", {
                "format": "arena-atomic-plugin-capture/v1", "binding": plugin_context.metadata,
                "ledger_path": str(plugin_epoch_ledger.path.resolve()), "allocations": []})
        runtime_path = work / "runtime.json"
        if runtime_path.exists():
            # Scene assembly receipts bind the exact serialized bytes.
            if read(runtime_path) != runtime:
                raise IntegrityError("Retained runtime differs from the captured scenes")
        else:
            write(runtime_path, runtime)
        await run_local_check(validate_captured_runtime, plan, runtime, work, record_video=True)
        if plugin_context is not None:
            await run_local_check(validate_atomic_plugin_capture, plugin_context, plan, runtime, work)
        if (await run_local_check(files, work / "game") != game_hashes
                or await run_local_check(files, work / "source") != await run_local_check(digest_files, source)):
            raise IntegrityError("Acquisition changed frozen game/source")
    except (IntegrityError, EvaluationInterrupted):
        raise
    except ContinuationRefused as error:
        raise IntegrityError(f"Scene checkpoint continuity failed: {error}") from error
    except Exception as error:
        if pool.stopped:
            pool.check_stopped()
        raise CandidateFailure("capture", error) from error
    await run_local_check(capture_receipt, work, game_hashes)


def attempt_directory(work, index):
    return work if index == 1 else work / "acquisition-attempts" / f"{index:03d}"


def acquisition_history(work):
    path = work / "acquisition-attempts.json"
    if not path.exists():
        return {"schema": "artifact-acquisition-attempts/v1", "max_candidates": 3, "attempts": []}
    ledger = read(path)
    if (ledger.get("schema") != "artifact-acquisition-attempts/v1" or ledger.get("max_candidates") != 3
            or not 0 < len(ledger["attempts"]) <= 3):
        raise IntegrityError("Acquisition candidate history changed")
    for index, record in enumerate(ledger["attempts"], 1):
        expected = attempt_directory(work, index)
        if (record.get("attempt") != index or record.get("path") != expected.relative_to(work).as_posix()
                or record.get("status") not in {"pending", "failed", "completed"}):
            raise IntegrityError("Acquisition candidate ordering changed")
        if record["status"] == "failed":
            verify_references(expected, {"candidate-failure.json": record["failure_sha256"]})
            if record.get("origin"):
                original = Path(record["origin"])
                verify_references(original.parent, {original.name: record["origin_sha256"]})
        if record["status"] == "completed":
            verify_references(expected, {"capture-completed.json": record["capture_sha256"]})
            if index != len(ledger["attempts"]) or ledger.get("selected_attempt") != record["path"]:
                raise IntegrityError("Selected acquisition candidate changed")
    return ledger


def verify_retry_capture(work, original, plugin_context):
    """Use only the exact completed candidate from the drained first pass."""
    try:
        ledger = acquisition_history(work)
        attempts = ledger["attempts"]
        if (not attempts or attempts[-1]["status"] != "completed"
                or ledger.get("selected_attempt") != original["selected_attempt"]
                or attempts[-1]["capture_sha256"] != original["auto_retry_pending"]):
            raise IntegrityError("Selected acquisition changed before automatic judge retry")
        selected = attempt_directory(work, attempts[-1]["attempt"])
        if selected.resolve() != selected:
            raise IntegrityError("Retained acquisition path changed before automatic judge retry")
        receipt = read(selected / "capture-completed.json")
        verify_completed_capture(selected, Plan.model_validate(read(selected / "plan.json")),
                                 receipt, plugin_context)
    except (OSError, KeyError, TypeError, AttributeError) as error:
        raise IntegrityError(f"Retained acquisition is invalid: {error}") from error
    return selected, receipt


def reuse_plugin_ledger(work, origin):
    """Carry consumed preparation budgets into a new run before any new capture."""
    if origin is None or not (origin / "atomic-plugin-epoch-ledger.json").exists():
        return
    original = origin / "atomic-plugin-epoch-ledger.json"
    receipt = {"origin": str(original.resolve()), "sha256": file_sha256(original)}
    marker = work / "atomic-plugin-epoch-migration.json"
    target = work / original.name
    if marker.exists():
        if read(marker) != receipt or not target.exists():
            raise IntegrityError("Migrated progress plugin budget changed")
        return
    if target.exists():
        if file_sha256(target) != receipt["sha256"]:
            raise IntegrityError("Cannot replace an existing progress plugin budget")
    else:
        copy_evaluation_file(original, target)
    write(marker, receipt)


async def acquire(work, spec, source, entry, policy, pool, *, reuse_from=None,
                  atomic_start=None, plugin_epoch_ledger=None, prebuilt=None):
    """One initial candidate and at most two repairs; resume never refills either budget."""
    ledger = acquisition_history(work)
    ledger_path = work / "acquisition-attempts.json"
    if not ledger["attempts"] and reuse_from and (reuse_from / "acquisition-attempts.json").exists():
        old = acquisition_history(reuse_from)
        # Carry earlier rejected proposals forward by exact reference. Never read
        # result.json, judge responses or slot verdicts into a repair prompt.
        for record in old["attempts"]:
            if record["status"] != "failed":
                break
            target = attempt_directory(work, record["attempt"])
            original = attempt_directory(reuse_from, record["attempt"]) / "candidate-failure.json"
            write(target / "candidate-failure.json", read(original))
            copied = {**record, "origin": str(original), "origin_sha256": file_sha256(original)}
            old_identity = original.parent / "build-identity.json"
            if (record.get("terminal") and old_identity.exists()
                    and read(old_identity)["driver_sha256"] != file_sha256(__file__)):
                copied["terminal"] = False
            ledger["attempts"].append(copied)
    for index in range(1, 4):
        candidate_work = attempt_directory(work, index)
        origin = attempt_directory(reuse_from, index) if reuse_from else None
        projection_recovery = False
        if len(ledger["attempts"]) >= index:
            record = ledger["attempts"][index - 1]
            if record["status"] == "failed":
                if record.get("terminal"):
                    raise LocalPreflightError(read(candidate_work / "candidate-failure.json")["error"])
                failure = read(candidate_work / "candidate-failure.json")
                projection_recovery = (
                    index == 3 and origin is not None
                    and spec.get("assurance_mode") == "advisory_audit"
                    and failure.get("phase") == "review"
                    and "partial safe-subplan judging is not supported" in failure.get("error", "")
                    and all((origin / f"{stage}-identity.json").exists() for stage in ("build", "review")))
                if not projection_recovery:
                    continue
        else:
            record = {"attempt": index, "path": candidate_work.relative_to(work).as_posix(), "status": "pending"}
            ledger["attempts"].append(record)
        write(ledger_path, ledger)
        extras = {}
        if index > 1:
            failure = read(attempt_directory(work, index - 1) / "candidate-failure.json")
            extras = {"previous_candidate": failure.get("previous_candidate"),
                      "repair_feedback": {k: v for k, v in failure.items() if k != "previous_candidate"}}
        try:
            await _acquire_candidate(candidate_work, spec, source, entry, policy, pool,
                                     reuse_from=origin, request_extras=extras,
                                     retain_safe_subplan=index == 3,
                                     reuse_only=projection_recovery, prebuilt=prebuilt,
                                     **({"atomic_start": atomic_start,
                                         "plugin_epoch_ledger": plugin_epoch_ledger}
                                        if atomic_start is not None else {}))
        except (CandidateFailure, LocalPreflightError) as error:
            local = isinstance(error, LocalPreflightError)
            failure = {"phase": "local_preflight" if local else error.phase,
                       "error_type": type(error).__name__ if local else error.original_type,
                       "error": str(error) if local else error.original_error}
            for name, key in (("candidate.json", "previous_candidate"), ("review.json", "independent_review")):
                if (candidate_work / name).exists():
                    failure[key] = read(candidate_work / name)
            write(candidate_work / "candidate-failure.json", failure)
            # A code migration can repair an old zero-send preflight once in a
            # distinct directory. An unchanged local rejection is terminal.
            recovery = (local and origin is not None and (origin / "build-identity.json").exists()
                        and read(origin / "build-identity.json")["driver_sha256"] != file_sha256(__file__))
            record.update(status="failed", failure_sha256=file_sha256(candidate_work / "candidate-failure.json"),
                          terminal=(local and not recovery) or prebuilt is not None)
            write(ledger_path, ledger)
            if record["terminal"]:
                raise
            continue
        record.update(status="completed", capture_sha256=file_sha256(candidate_work / "capture-completed.json"))
        ledger["selected_attempt"] = record["path"]
        write(ledger_path, ledger)
        return candidate_work
    failure = read(attempt_directory(work, 3) / "candidate-failure.json")
    raise InvalidAttempt(f"Acquisition candidate budget exhausted (3 candidates): {failure['error']}")


async def run_parent(task, parent_id, output, policy, pool, identity, *, reuse_from=None,
                     retry_failed=None, extra_attempts=3, auto_retry=None):
    output = Path(output).resolve()
    reuse_from = Path(reuse_from).resolve() if reuse_from is not None else None
    work = output / task["id"] / parent_id
    selected_work, cancelled = work, None
    default_pass = auto_retry is None and retry_failed is None and pool.retry_infrastructure is None
    with output_lock(work):
        started = time.monotonic()
        try:
            if (file_sha256(task["specification"]) != identity["specifications"][task["id"]]
                    or await run_local_check(digest_files, Path(task["source"])) != identity["sources"][task["id"]]):
                raise IntegrityError("Original task changed after batch preflight")
            spec = project_parent(read(task["specification"]), parent_id, file_sha256(task["specification"]))
            prebuilt = identity.get("prebuilt_candidates", {}).get("descriptors", {}).get(
                f'{task["id"]}/{parent_id}')
            frozen_path = work / "frozen-parent.json"
            parent_identity = {"batch": identity, "task": task, "parent_id": parent_id,
                               "specification_sha256": canonical_hash(spec)}
            if frozen_path.exists() and read(frozen_path) != parent_identity:
                raise IntegrityError("Frozen parent changed")
            if not frozen_path.exists():
                if auto_retry is not None:
                    raise IntegrityError("Frozen parent is missing before automatic judge retry")
                write(frozen_path, parent_identity)
            origin = Path(reuse_from) / task["id"] / parent_id if reuse_from else None
            atomic_start, plugin_context = None, None
            if "atomic_start" in task:
                saved, _, plugin_inputs = await run_local_check(
                    load_atomic_start, task["atomic_start"], read(task["specification"]),
                    Path(task["source"]), task["entry"])
                if (file_sha256(task["atomic_start"]) != identity["atomic_starts"][task["id"]]
                        or plugin_inputs != identity["atomic_start_inputs"][task["id"]]):
                    raise IntegrityError("Frozen progress plugin input changed")
                atomic_start = await run_local_check(
                    project_atomic_start, saved, read(task["specification"]),
                    spec, Path(task["source"]), task["entry"])
                plugin_context = validate_atomic_binding(
                    atomic_start["atomic_start_binding"], spec, Path(task["source"]), task["entry"],
                    atomic_start["atomic_start_policies"])
            if auto_retry is not None:
                selected_work, capture = await run_local_check(verify_retry_capture, work, auto_retry, plugin_context)
            else:
                acquisition_kwargs = {}
                if atomic_start is not None:
                    await run_local_check(reuse_plugin_ledger, work, origin)
                    acquisition_kwargs = {"atomic_start": atomic_start,
                                          "plugin_epoch_ledger": PluginEpochLedger(work, plugin_context)}
                selected_work = await acquire(work, spec, Path(task["source"]), task["entry"], policy, pool,
                                              reuse_from=origin, prebuilt=prebuilt, **acquisition_kwargs)
                capture = read(selected_work / "capture-completed.json")
            if (file_sha256(task["specification"]) != identity["specifications"][task["id"]]
                    or await run_local_check(files, selected_work / "source") != identity["sources"][task["id"]]):
                raise IntegrityError("Original task changed during acquisition")
            if atomic_start is not None and any(
                    file_sha256(path) != digest
                    for path, digest in identity["atomic_start_inputs"][task["id"]].items()):
                raise IntegrityError("Frozen progress plugin input changed during acquisition")
            cp = str(spec["input"]["checkpoint"])
            frozen = {"manifest": {"policy": policy},
                      "sources": {cp: await run_local_check(files, selected_work / "source")},
                      "games": {cp: capture["game_sha256"]},
                      "evaluator_code_sha256": identity["evaluator_code_sha256"]}
            if atomic_start is not None:
                frozen["inputs"] = identity["atomic_start_inputs"][task["id"]]
            gate_error = judgment_gate_error(selected_work, prebuilt) if prebuilt is not None else None
            if gate_error is not None:
                result = {"status": "INCOMPLETE_DO_NOT_JUDGE", "judgment_status": "NOT_JUDGED",
                          "parent_id": parent_id, "planned_slots": 0, "completed_slots": 0,
                          "selected_attempt": selected_work.relative_to(work).as_posix(),
                          "gate_error": gate_error}
            else:
                # Only the exact selected capture can receive old judgment slots.
                capture_origin = (read(selected_work / "capture-reuse.json")["origin"]
                                  if (selected_work / "capture-reuse.json").exists() else None)
                if capture_origin:
                    original_policy = read(selected_work / "build-reuse.json")["original_policy"]
                    if (original_policy.get("reasoning_effort") != policy.get("reasoning_effort")
                            or any(original_policy.get(key) != policy.get(key)
                                   for key in CAPTURE_REUSE_JUDGE_KEYS)):
                        capture_origin = None
                try:
                    migration = await run_local_check(migrate_judgments, selected_work, capture_origin, frozen)
                    if auto_retry is not None:
                        pool.check_stopped()
                        kwargs = {"retry_failed": AUTO_JUDGE_RETRY, "extra_attempts": 1}
                    elif pool.retry_infrastructure:
                        kwargs = {"retry_failed": pool.retry_infrastructure, "retry_infrastructure_only": True,
                                  "extra_attempts": pool.extra_attempts}
                    elif retry_failed:
                        kwargs = {"retry_failed": retry_failed, "extra_attempts": extra_attempts}
                    else:
                        kwargs = {}
                    if default_pass:
                        capture_sha256 = file_sha256(selected_work / "capture-completed.json")
                    slots = await judge_checkpoint(selected_work, frozen, pool.limiter, **kwargs)
                except ValueError as error:
                    raise IntegrityError(f"Frozen judgment identity or evidence changed: {error}") from error
                result_path = selected_work / "result.json"
                report = read(result_path)
                report["results"] = [r for r in report["results"] if r["criterion_id"] == parent_id]
                report["selected_parent_validation"] = spec["selected_parent_validation"]
                write(result_path, report)
                unplannable = len(read(selected_work / "plan.json").get("unplannable", []))
                blocked = len(advisory_blocked_cases(selected_work))
                result = {"status": ("NEEDS_ATTENTION" if unplannable or blocked else
                                     "COMPLETED" if all(s["judgment_completed"] for s in slots) else "NEEDS_RETRY"),
                          "parent_id": parent_id, "planned_slots": len(slots),
                          "completed_slots": sum(s["judgment_completed"] for s in slots),
                          "unplannable_cases": unplannable,
                          **({"blocked_adapter_cases": blocked} if blocked else {}),
                          "selected_attempt": selected_work.relative_to(work).as_posix()}
                if migration:
                    result["judgment_migration"] = (selected_work / "judgment-migration.json").relative_to(work).as_posix()
                if default_pass and needs_automatic_retry(selected_work, slots):
                    # The pending marker also binds the exact first-pass receipt.
                    result["auto_retry_pending"] = capture_sha256
        except asyncio.CancelledError as error:
            cancelled = error
            pool.stop("Cancelled; draining dispatched requests")
            result = {"status": "PAUSED", "parent_id": parent_id, "error_type": type(error).__name__,
                      "error": pool.stopped}
        except Exception as error:
            local_outage = (isinstance(error, JudgeInfrastructureInterrupted)
                            and error.kind in {"service", "rate_limit"})
            if isinstance(error, (ValueError, EvaluationInterrupted)) and not local_outage:
                pool.stop(error)
            result = {"status": ("PAUSED" if pool.stopped else "NEEDS_RETRY" if local_outage else "ERROR"),
                      "parent_id": parent_id,
                      "error_type": type(error).__name__, "error": str(error)}
        def record_summary():
            write(work / "evaluation-record.json", summarize_evaluation(work, verify=True))

        try:
            await run_local_check(record_summary)
        except asyncio.CancelledError as error:
            # The local helper has drained before this point; retain the lock
            # through status publication even when cancellation arrived in summary.
            cancelled = cancelled or error
            pool.stop("Cancelled; draining dispatched requests")
            result.update(status="PAUSED", error_type=type(error).__name__, error=pool.stopped)
        except (ValueError, OSError) as error:
            result.update(record_status="ERROR", record_error=f"{type(error).__name__}: {error}")
        if cancelled:
            result.pop("auto_retry_pending", None)
        result["wall_seconds_this_run"] = time.monotonic() - started
        result["wall_seconds_scope"] = "parent lock acquired through summary completion; excludes status publication"
        if auto_retry is not None:
            result["wall_seconds_this_run"] += auto_retry["wall_seconds_this_run"]
            result["wall_seconds_scope"] += "; summed across initial and automatic retry passes"
        if selected_work != work:
            write(selected_work / "validation-status.json", result)
        write(work / "validation-status.json", result)
        if cancelled:
            raise cancelled
        return result


def compatible_batch_inputs(original, identity):
    return all(original[key].get(task_id) == digest
               for key in ("sources", "specifications")
               for task_id, digest in identity[key].items())


async def run(manifest_path, output, *, prepare_only=False, reuse_from=None, stop_file=None,
              retry_failed=None, retry_infrastructure=None, extra_attempts=3, prebuilt_candidates=None):
    started, started_at = time.monotonic(), datetime.now(timezone.utc).isoformat()
    if prebuilt_candidates is not None and reuse_from is not None:
        raise ValueError("Prebuilt candidates require fresh review and capture; --reuse-from is incompatible")
    manifest_path, output = Path(manifest_path).resolve(), Path(output).resolve()
    manifest = read(manifest_path)
    policy, tasks = manifest["policy"], deepcopy(manifest["tasks"])
    saturated_scope = load_saturated_parent_scope(manifest_path, manifest)
    token_budgets(policy)
    if type(policy["max_attempts"]) is not int or not 1 <= policy["max_attempts"] <= 3:
        raise ValueError("Acquisition transmission budget must be 1..3")
    if "judge_max_attempts" in policy and (
            type(policy["judge_max_attempts"]) is not int or policy["judge_max_attempts"] < 1):
        raise ValueError("Judge attempt budget must be a positive integer")
    if retry_failed and retry_infrastructure:
        raise ValueError("Choose either failed-judge recovery or infrastructure-only recovery")
    pool = Pool(policy["concurrency"], stop_file, browser_concurrency=policy.get("browser_concurrency", 2),
                retry_infrastructure=retry_infrastructure, extra_attempts=extra_attempts,
                requests_per_minute=policy.get("requests_per_minute"))
    parent_concurrency = policy.get("parent_concurrency")
    if parent_concurrency is not None and (type(parent_concurrency) is not int or parent_concurrency <= 0):
        raise ValueError("Parent concurrency must be a positive integer")
    ids = [t["id"] for t in tasks]
    if not ids or len(set(ids)) != len(ids):
        raise ValueError("Expected unique nonempty task IDs")
    atomic_start_inputs, specifications = {}, {}
    for task in tasks:
        if not task["id"] or task["id"] in {".", ".."} or "/" in task["id"]:
            raise ValueError("Unsafe task ID")
        spec = validate_rubric_specification(read(task["specification"]))
        specifications[task["id"]] = spec
        if "atomic_start" in task:
            task["atomic_start"] = str((manifest_path.parent / task["atomic_start"]).resolve())
            saved, _, inputs = load_atomic_start(
                task["atomic_start"], spec, Path(task["source"]), task["entry"])
            project_atomic_start(saved, spec, spec, Path(task["source"]), task["entry"])
            atomic_start_inputs[task["id"]] = inputs
        if not (Path(task["source"]) / task["entry"]).is_file():
            raise ValueError(f"{task['id']}: missing actual game entry")
        published = {p["criterion_id"] for p in spec["detailed_rubrics"]["rubrics"]}
        if (not task["parent_ids"] or len(set(task["parent_ids"])) != len(task["parent_ids"])
                or not set(task["parent_ids"]) <= published):
            raise ValueError("Validation parents must be a nonempty unique subset of the selected checkpoint")
        for parent_id in task["parent_ids"]:
            if not parent_id or parent_id in {".", ".."} or "/" in parent_id:
                raise ValueError("Unsafe parent ID")
            project_parent(spec, parent_id, file_sha256(task["specification"]))
    validate_saturated_parent_tasks(saturated_scope, tasks)
    prebuilt = (load_prebuilt_candidates(prebuilt_candidates, tasks, specifications, policy)
                if prebuilt_candidates is not None else {})
    identity = {
        "manifest_sha256": file_sha256(manifest_path), "driver_sha256": file_sha256(__file__),
        "judgment_runner_sha256": file_sha256(sys.modules[judge_checkpoint.__module__].__file__),
        "judgment_migration_sha256": file_sha256(sys.modules[migrate_judgments.__module__].__file__),
        "evaluator_code_sha256": evaluator_fingerprint()[1],
        "sources": {t["id"]: digest_files(Path(t["source"])) for t in tasks},
        "specifications": {t["id"]: file_sha256(t["specification"]) for t in tasks},
    }
    if prebuilt_candidates is not None:
        identity["prebuilt_candidates"] = {
            "path": str(Path(prebuilt_candidates).resolve()), "sha256": file_sha256(prebuilt_candidates),
            "descriptors": {f"{task_id}/{parent_id}": descriptor
                            for (task_id, parent_id), descriptor in prebuilt.items()}}
    if saturated_scope["parents"]:
        identity["saturated_parent_scope"] = {
            "path": saturated_scope["path"], "sha256": saturated_scope["sha256"]}
    if atomic_start_inputs:
        identity["atomic_starts"] = {task["id"]: file_sha256(task["atomic_start"])
                                     for task in tasks if "atomic_start" in task}
        identity["atomic_start_inputs"] = atomic_start_inputs
    if reuse_from:
        reuse_from = Path(reuse_from).resolve()
        if output.is_relative_to(reuse_from) or reuse_from.is_relative_to(output):
            raise ValueError("Acquisition migration requires separate output directories")
        original = read(reuse_from / "frozen-batch.json")
        if not compatible_batch_inputs(original, identity):
            raise ValueError("Original batch sources or specifications differ")
        identity["reuse_from"] = {"path": str(reuse_from),
                                 "frozen_batch_sha256": file_sha256(reuse_from / "frozen-batch.json")}
    with ExitStack() as locks:
        if reuse_from:
            handle = locks.enter_context((reuse_from / ".evaluation.lock").open("r"))
            try:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError("Original acquisition batch is still running") from error
        locks.enter_context(output_lock(output))
        frozen_path = output / "frozen-batch.json"
        if frozen_path.exists() and read(frozen_path) != identity:
            raise ValueError("Frozen batch inputs/code changed")
        if not frozen_path.exists():
            write(frozen_path, identity)
        total_parents = sum(len(t["parent_ids"]) for t in tasks)
        skipped_parents = len(saturated_scope["parents"])
        progress = {"status": "RUNNING", "scope": manifest["scope"],
                    "started_at": started_at, "finished_at": None, "wall_seconds_this_run": None,
                    "wall_seconds_scope": "current invocation including preflight and worker/resource drain; excludes final progress publication and lock release",
                    "total_parents": total_parents, "skipped_saturated_parents": skipped_parents,
                    "evaluated_parents": total_parents - skipped_parents,
                    "tasks": {t["id"]: {"status": "QUEUED", "parents": []} for t in tasks}}

        def finish_progress(exc_type, error, traceback):
            if error is not None:
                status = "PAUSED" if isinstance(error, asyncio.CancelledError) else "ERROR"
                progress.update(status=status, error_type=type(error).__name__, error=str(error))
                for row in progress["tasks"].values():
                    if row["status"] in {"QUEUED", "RUNNING"}:
                        row["status"] = status
            progress.update(finished_at=datetime.now(timezone.utc).isoformat(),
                            wall_seconds_this_run=time.monotonic() - started)
            write(output / "progress.json", progress)

        # Entered after output ownership/frozen checks, before the executor, so
        # timing closes after executor cleanup while the output remains locked.
        locks.push(finish_progress)
        write(output / "progress.json", progress)
        if prepare_only:
            source_chars = {}
            for task in tasks:
                if all((task["id"], parent) in saturated_scope["parents"] for parent in task["parent_ids"]):
                    continue
                try:
                    source_chars[task["id"]] = source_prompt_chars(Path(task["source"]), task["entry"])
                except InvalidAttempt as error:
                    raise ValueError(f"{task['id']}: {error}") from error
            native_capacity = policy["harness"].startswith("deepseek-api+") and supports_minimax_token_capacity(
                policy["harness"].split("+", 1)[1], protocol=policy.get("api_protocol"), base_url=policy.get("base_url"))
            over = [] if native_capacity else sorted(
                task_id for task_id, chars in source_chars.items() if chars > 950_000)
            write(output / "preflight.json", {"status": "SOURCE_OVER_BUDGET" if over else "PREPARED", "tasks": len(tasks),
                  "parents": total_parents, "skipped_saturated_parents": skipped_parents,
                  "evaluated_parents": total_parents - skipped_parents, "model_calls": 0,
                  "source_prompt_chars": source_chars, "prompt_char_limit": 950_000})
            if over:
                raise ValueError(f"Model-view source alone exceeds the 950000-character prompt budget: {over}")
            progress["status"] = "PREPARED"
            for row in progress["tasks"].values():
                row["status"] = "PREPARED"
            return
        if skipped_parents < total_parents:
            locks.enter_context(judge_api_executor(policy["concurrency"], on_rate_limit=pool.limiter.on_rate_limit))
            os.environ.update(
                JUDGE_BASE_URL=policy["base_url"], JUDGE_API_PROTOCOL=policy["api_protocol"],
                JUDGE_TRANSPORT=policy["transport"], JUDGE_REASONING_EFFORT=policy["reasoning_effort"],
                JUDGE_MAX_OUTPUT_TOKENS=str(policy["max_output_tokens"]), JUDGE_DISABLE_THINKING="0",
                JUDGE_USE_CURL="1",
            )
            if not os.environ.get("JUDGE_API_KEY"):
                os.environ["JUDGE_API_KEY"] = getpass.getpass("Judge API credential (not echoed): ")
        worker_failed = False

        async def parent_worker(jobs, pending):
            nonlocal worker_failed
            for task, parent_id in jobs:
                row = progress["tasks"][task["id"]]
                previous = pending.get((task["id"], parent_id))
                skipped = saturated_scope["parents"].get((task["id"], parent_id))
                if skipped is not None:
                    result = {"status": "SKIPPED_SATURATED", "parent_id": parent_id,
                              "score_treatment": skipped["score_treatment"],
                              "annotation_sha256": saturated_scope["sha256"],
                              "model_calls": 0, "browser_calls": 0, "wall_seconds_this_run": 0.0}
                    write(output / task["id"] / parent_id / "validation-status.json", result)
                    row["parents"].append(result)
                    row["parents"].sort(key=lambda parent: task["parent_ids"].index(parent["parent_id"]))
                    if len(row["parents"]) == len(task["parent_ids"]):
                        row["status"] = "COMPLETED_WITH_SKIPS"
                    print(json.dumps({"task": task["id"], **result}, ensure_ascii=False), flush=True)
                    write(output / "progress.json", progress)
                    continue
                try:
                    pool.check_stopped()
                except EvaluationInterrupted as error:
                    row["error"] = str(error)
                    return
                active = row.setdefault("current_parents", [])
                active.append(parent_id)
                row["status"] = "RUNNING"
                if len(active) == 1:
                    row["current_parent"] = parent_id
                else:
                    row.pop("current_parent", None)
                write(output / "progress.json", progress)
                result = None
                try:
                    result = await run_parent(task, parent_id, output, policy, pool, identity, reuse_from=reuse_from,
                                              retry_failed=retry_failed, extra_attempts=extra_attempts,
                                              **({"auto_retry": previous} if previous is not None else {}))
                except (IntegrityError, EvaluationInterrupted) as error:
                    pool.stop(error)
                    row["error"] = str(error)
                    result = {"status": "PAUSED", "parent_id": parent_id,
                              "error_type": type(error).__name__, "error": str(error)}
                except asyncio.CancelledError:
                    pool.stop("Cancelled; draining dispatched requests")
                    raise
                except Exception as error:
                    worker_failed = True
                    row["error"] = f"{type(error).__name__}: {error}"
                    result = {"status": "ERROR", "parent_id": parent_id,
                              "error_type": type(error).__name__, "error": str(error)}
                finally:
                    if result is not None:
                        if previous is not None:
                            row["parents"][row["parents"].index(previous)] = result
                        else:
                            row["parents"].append(result)
                            row["parents"].sort(key=lambda parent: task["parent_ids"].index(parent["parent_id"]))
                        print(json.dumps({"task": task["id"], **result}, ensure_ascii=False), flush=True)
                    active.remove(parent_id)
                    if len(active) == 1:
                        row["current_parent"] = active[0]
                    else:
                        row.pop("current_parent", None)
                    if not active:
                        row.pop("current_parents", None)
                    if pool.stopped:
                        row["status"] = "PAUSED"
                    elif not active and len(row["parents"]) == len(task["parent_ids"]):
                        statuses = {p["status"] for p in row["parents"]}
                        row["status"] = ("NEEDS_ATTENTION" if statuses - {"COMPLETED", "SKIPPED_SATURATED"}
                                         else "COMPLETED_WITH_SKIPS" if "SKIPPED_SATURATED" in statuses
                                         else "COMPLETED")
                    write(output / "progress.json", progress)
                if pool.stopped:
                    return

        async def run_pass(pending):
            def selected(task, parent_id):
                return not pending or (task["id"], parent_id) in pending

            if parent_concurrency is None:
                queues = [[(task, parent) for parent in task["parent_ids"] if selected(task, parent)]
                          for task in tasks]
            else:
                jobs = [(task, task["parent_ids"][index])
                        for index in range(max(len(task["parent_ids"]) for task in tasks))
                        for task in tasks if index < len(task["parent_ids"])
                        and selected(task, task["parent_ids"][index])]
                queue = iter(jobs)
                queues = [queue] * min(parent_concurrency, len(jobs))
            workers = asyncio.gather(*(parent_worker(queue, pending) for queue in queues), return_exceptions=True)
            try:
                results = await asyncio.shield(workers)
            except asyncio.CancelledError:
                pool.stop("Cancelled; draining dispatched requests")
                await workers
                raise
            return [f"{type(error).__name__}: {error}" for error in results if isinstance(error, BaseException)]

        try:
            unexpected = await run_pass({})
            if retry_failed is None and retry_infrastructure is None and not (worker_failed or unexpected or pool.stopped):
                pending = {(task_id, parent["parent_id"]): parent
                           for task_id, row in progress["tasks"].items()
                           for parent in row["parents"] if parent.get("auto_retry_pending")}
                if pending:
                    try:
                        pool.check_stopped()
                    except EvaluationInterrupted:
                        pass
                    else:
                        unexpected = await run_pass(pending)
        finally:
            progress["status"] = "PAUSED" if pool.stopped else "FINISHED"
            if pool.stopped:
                progress["stop_reason"] = pool.stopped
            for row in progress["tasks"].values():
                if row["status"] in {"QUEUED", "RUNNING"}:
                    row["status"] = "PAUSED" if pool.stopped else "NEEDS_ATTENTION"
            write(output / "progress.json", progress)
        if unexpected:
            progress.update(status="NEEDS_ATTENTION", worker_errors=unexpected)
            write(output / "progress.json", progress)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--prebuilt-candidates", type=Path, metavar="PREBUILT.json",
                        help="Import hashed plans without builder calls; retain fresh review and capture")
    parser.add_argument("--reuse-from", type=Path, help="Verify and reuse acquisition and same-condition judge receipts")
    parser.add_argument("--stop-file", type=Path, help="Stop new dispatches when this file exists; drain in-flight calls")
    retries = parser.add_mutually_exclusive_group()
    retries.add_argument("--retry-failed", help="Explicit persistent retry session for failed judge slots")
    retries.add_argument("--retry-infrastructure", metavar="SESSION",
                         help="Explicit persistent recovery session for acquisition and judge infrastructure failures")
    parser.add_argument("--extra-attempts", type=int, default=3, help="Additional attempts in that explicit retry session")
    args = parser.parse_args()
    asyncio.run(run(args.manifest, args.output, prepare_only=args.prepare_only,
                    reuse_from=args.reuse_from, stop_file=args.stop_file,
                    retry_failed=args.retry_failed, retry_infrastructure=args.retry_infrastructure,
                    extra_attempts=args.extra_attempts, prebuilt_candidates=args.prebuilt_candidates))

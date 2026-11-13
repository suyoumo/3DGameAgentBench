"""Explicit, read-only migration of judge receipts after an acquisition fix.

The old evaluator identity is retained. Responses, failed attempts and retry
allowances keep their original bytes; the normal runner revalidates accepted
responses before reusing them. This is not permission to mix judge conditions.
"""
import hashlib
import json
import os
from pathlib import Path
import re

from app.services.atomic_scene import JUDGE_PROMPT_VERSIONS, atomic_cases
from app.services.deepseek_judge import DEFAULT_BASE_URL, generation_request_parameters
from app.services.evaluation_copy import copy_evaluation_file
from app.services.judge_provenance import verify_invocation
from app.services.judge_request_parameters import generation_parameters
from app.services.scene_harness import ATOMIC_PLUGIN_JUDGE_RULES, Plan
from app.services.scene_payload import restore_request_material
from scripts.run_full_task_evaluation import (
    canonical_hash, file_sha256, files, read, retained_judgment, validate_single, write,
    atomic_plugin_code_hashes, validate_plugin_capture, advisory_input_hashes, advisory_blocked_cases,
)


def _current_identity(work, frozen):
    request = read(work / "request.json")
    advisory_blocked_cases(work)
    policy = frozen["manifest"]["policy"]
    model = policy["harness"].split("+", 1)[-1]
    endpoint = os.environ.get("JUDGE_BASE_URL") or os.environ.get("DEEPSEEK_BASE_URL", DEFAULT_BASE_URL)
    judge = {
        "model": model, "endpoint_sha256": hashlib.sha256(endpoint.encode()).hexdigest(),
        "parameters": generation_parameters(
            generation_request_parameters(model), source="api_request")["sent"],
    }
    if "max_output_tokens_ceiling" in policy:
        judge["max_output_tokens_ceiling"] = policy["max_output_tokens_ceiling"]
    result = {
        "inputs": {name: file_sha256(work / name) for name in
                   ("request.json", "plan.json", "runtime.json", "review.json", "interventions.json")},
        "screenshots": files(work / "screenshots"), "source": files(work / "source"),
        "evaluator": frozen["evaluator_code_sha256"], "judge": judge,
    }
    result["inputs"].update(advisory_input_hashes(work))
    if (work / "actor-binding.json").exists():
        result["inputs"]["actor-binding.json"] = file_sha256(work / "actor-binding.json")
    if (work / "prebuilt-candidate.json").exists():
        result["inputs"].update({name: file_sha256(work / name) for name in
                                 ("candidate.json", "prebuilt-candidate.json")})
        result["inputs"].update({f"prebuilt-provenance/{name}": digest
                                 for name, digest in files(work / "prebuilt-provenance").items()})
        if (work / "judgment-gate.json").exists():
            result["inputs"]["judgment-gate.json"] = file_sha256(work / "judgment-gate.json")
    if "games" in frozen:
        result["game"] = files(work / "game")
    if any(s.acquisition_mode == "adaptive" for s in Plan.model_validate(read(work / "plan.json")).scenarios):
        result["acquisition"] = files(work / "acquisition")
    if "atomic_plugin" in request:
        context = validate_plugin_capture(
            work, request, Plan.model_validate(read(work / "plan.json")), read(work / "runtime.json"))
        result["inputs"].update({name: file_sha256(work / name) for name in (
            "atomic-start.json", "atomic-plugin-overlay.json", "atomic-plugin-capture.json")})
        plugin_inputs = {ref["path"]: ref["sha256"]
                         for policy in context.policies.values() for ref in policy.history_refs}
        plugin_inputs.update(frozen.get("inputs", {}))
        result.update(atomic_plugin_code=atomic_plugin_code_hashes(), atomic_plugin_inputs=plugin_inputs)
        if any(file_sha256(path) != digest for path, digest in plugin_inputs.items()):
            raise ValueError("Judgment migration atomic plugin inputs changed")
    cp = str(request["checkpoint"])
    if (result["source"] != frozen["sources"][cp]
            or files(work / "game") != frozen.get("games", {}).get(cp, frozen["sources"][cp])):
        raise ValueError("Judgment migration source or captured game changed")
    return result


def _verify_calls(origin, identity):
    """Check native receipts and exact scopes, including rejected attempts."""
    request = read(origin / "request.json")
    plan = Plan.model_validate(read(origin / "plan.json"))
    jobs = [(s, b) for s in plan.scenarios for b in s.atomic_checks]
    atoms = {(r["atom_id"], r["case_id"]): r["atom"] for r in atomic_cases(request["rubric_specification"])}
    runtime = {row["id"]: row for row in read(origin / "runtime.json")}
    copied = {}
    for path in sorted(origin.glob("judgment-*-process.json")):
        process = read(path)
        name = path.name.removesuffix("-process.json")
        match = re.fullmatch(r"judgment-(\d{4})-r([12])-a([1-9]\d*)", name)
        if not match or not 1 <= int(match[1]) <= len(jobs) or process.get("name") != name:
            raise ValueError("Original judgment has an invalid slot identity")
        invocation = (origin / process["invocation"]).resolve()
        if invocation.parent != origin.resolve() / "invocations":
            raise ValueError("Original judgment has an unsafe invocation path")
        checked = verify_invocation(invocation, require_completed=False)
        prompt = (invocation / "prompt.txt").read_text()
        if (checked["process"] != process
                or read(origin / f"{name}-request.json") != {"model": process["model"], "prompt": prompt}
                or not prompt.startswith(JUDGE_PROMPT_VERSIONS)):
            raise ValueError("Original judgment prompt or aliases changed")
        if "atomic_plugin" in request and ATOMIC_PLUGIN_JUDGE_RULES not in prompt[:prompt.find('{"request.json":')]:
            raise ValueError("Original plugin judgment omitted preparation evidence rules")
        settings = identity["judge"]
        parameters = process.get("request_parameters", {}).get("sent", {})
        budget = parameters.get("max_tokens")
        if (process.get("model") != settings["model"]
                or process.get("endpoint_sha256") != settings["endpoint_sha256"]
                or budget not in {settings["parameters"].get("max_tokens"),
                                  settings.get("max_output_tokens_ceiling",
                                               settings["parameters"].get("max_tokens"))}
                or parameters != {**settings["parameters"], "max_tokens": budget}):
            raise ValueError("Original judgment uses different model parameters or endpoint")
        material_start = prompt.find('{"request.json":')
        if material_start < 0:
            raise ValueError("Original judgment has no bound material")
        material = json.loads(prompt[material_start:])
        scenario, binding = jobs[int(match[1]) - 1]
        scope = material.get("judgment_atomic_scope", {})
        if any(scope.get(key) != value for key, value in (
                ("scenario_id", scenario.id), ("atom_id", binding.atom_id), ("case_id", binding.case_id))):
            raise ValueError("Original judgment prompt belongs to another atom/case")
        # Restore documented lossless aliases before comparing the complete
        # specification. Single-atom transport never changes its obligations.
        supplied = restore_request_material(material)["request.json"]
        expected = {k: v for k, v in request.items() if k not in {"previous_candidate", "repair_feedback"}}
        if supplied != expected:
            raise ValueError("Original judgment specification differs from captured request")
        response, validation = retained_judgment(origin, name)
        if response is not None and validation:
            check = validate_single(response, scenario, binding,
                                    atoms[binding.atom_id, binding.case_id], runtime[scenario.id], origin)
            if validation["normalized"] != check:
                raise ValueError("Original host judgment fails current evidence validation")
        for relative, digest in files(invocation).items():
            copied[f"{process['invocation']}/{relative}"] = digest
    for pattern in ("judgment-*-*", "slots/*", "slot-history/*", "retry-budgets/*"):
        for path in origin.glob(pattern):
            # Keep each directory's migration provenance separate from call aliases.
            if pattern == "judgment-*-*" and not re.fullmatch(
                    r"judgment-\d{4}-r[12]-a[1-9]\d*-.+", path.name):
                continue
            if path.is_file():
                if path.is_symlink() or not path.resolve().is_relative_to(origin.resolve()):
                    raise ValueError("Original judgment ledger has an unsafe path")
                copied[path.relative_to(origin).as_posix()] = file_sha256(path)
    return copied


def migrate_judgments(work, origin, frozen):
    """Import old attempts only when source, evidence and judge are unchanged."""
    if origin is None:
        return None
    work, origin = Path(work).resolve(), Path(origin).resolve()
    if work.is_relative_to(origin) or origin.is_relative_to(work):
        raise ValueError("Judgment migration needs separate output directories")
    original_path = origin / "resume-identity.json"
    if not original_path.exists():
        if list(origin.glob("judgment-*-request.json")):
            raise ValueError("Original judgment ledger has no frozen identity")
        return None
    original, current = read(original_path), _current_identity(work, frozen)
    if {k: v for k, v in original.items() if k != "evaluator"} != {
            k: v for k, v in current.items() if k != "evaluator"}:
        raise ValueError("Judgment migration changed evidence or judge conditions")
    for name, digest in original["inputs"].items():
        if file_sha256(origin / name) != digest:
            raise ValueError(f"Original judgment input changed: {name}")
    for key in ("source", "game", "screenshots", "acquisition"):
        if key in original and files(origin / key) != original[key]:
            raise ValueError(f"Original judgment {key} changed")
    copied = _verify_calls(origin, original)
    reopened = {}
    if original["evaluator"] != current["evaluator"]:
        for path in (origin / "slots").glob("*.json"):
            slot = read(path)
            if (slot.get("preflight_error") and not slot.get("judgment_completed")
                    and not list(origin.glob(f"judgment-{path.stem}-a*-request.json"))
                    and not list(origin.glob(f"judgment-{path.stem}-a*-attempt.json"))):
                reopened[path.name] = {
                    "original_slot_sha256": file_sha256(path), "error": slot["preflight_error"],
                    "reason": "Local-only rejection: no provider request was dispatched; retry after input fix.",
                }
    receipt = {
        "schema": "artifact-judgment-migration/v1", "origin": str(origin),
        "original_identity": original, "current_identity": current,
        "original_identity_sha256": file_sha256(original_path),
        "copied_files": copied, "copied_files_sha256": canonical_hash(copied),
        "reopened_unsent_preflights": reopened,
        "scope": "Original attempts retained without new allowance; current host revalidates accepted votes.",
    }
    receipt_path = work / "judgment-migration.json"
    if receipt_path.exists():
        if read(receipt_path) != receipt:
            raise ValueError("Judgment migration origin or conditions changed")
        # Slots evolve as missing votes finish; raw receipts remain immutable.
        for name, digest in copied.items():
            if not name.startswith(("slots/", "slot-history/")) and file_sha256(work / name) != digest:
                raise ValueError(f"Imported judgment receipt changed: {name}")
        if read(work / "resume-identity.json") != current:
            raise ValueError("Migrated resume identity changed")
        return receipt
    pending = work / "judgment-migration-pending.json"
    if pending.exists() and read(pending) != receipt:
        raise ValueError("Interrupted migration belongs to different evidence")
    if not pending.exists():
        if (work / "resume-identity.json").exists() or list(work.glob("judgment-*-request.json")):
            raise ValueError("Cannot import judgments over another run")
        write(pending, receipt)
    for name, digest in copied.items():
        target = work / name
        if name.startswith("slots/") and target.name in reopened:
            old_slot = read(origin / name)
            resumed = {k: v for k, v in old_slot.items() if k != "preflight_error"}
            resumed.update(resume_state="paused", preflight_recovery=reopened[target.name])
            if target.exists() and read(target) not in (old_slot, resumed):
                raise ValueError(f"Interrupted migration slot changed: {name}")
            write(target, resumed)
            continue
        if target.exists():
            if file_sha256(target) != digest:
                raise ValueError(f"Interrupted migration copy changed: {name}")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            copy_evaluation_file(origin / name, target)
    write(work / "resume-identity.json", current)
    write(receipt_path, receipt)
    return receipt

"""Assemble optional per-case progress starts once, before running any scoring."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.atomic_plugin import (
    AtomicCaseStartPolicy, _overlap, _state_path, validate_atomic_binding, validate_case_policies,
)
from app.services.rubric_specification import validate_rubric_specification
from app.services.scene_harness import digest_files
from app.services.start_mapping import (
    ALLOWED_START_RULES, DEFAULT_HARNESS, PROMPT, case_items, map_starts, mapping_report, select_plugin,
)
from scripts.run_full_task_evaluation import (
    file_sha256, load_atomic_start, output_lock, read, write,
)


def case_permissions(spec, path):
    """Explicit permissions may be sparse; every other case keeps a fresh start."""
    path = Path(path).resolve()
    raw = read(path)
    if not isinstance(raw, list):
        raise ValueError("Case permissions must be a JSON list")
    supplied = [AtomicCaseStartPolicy.model_validate(row) for row in raw]
    keys = [(row.atom_id, row.case_id) for row in supplied]
    expected = {(item["atom_id"], item["case_id"]) for item in case_items(spec)}
    if len(keys) != len(set(keys)) or set(keys) - expected:
        raise ValueError("Case permissions contain duplicate or unknown cases")
    by_case = dict(zip(keys, supplied, strict=True))
    policies = []
    for item in case_items(spec):
        policy = by_case.get((item["atom_id"], item["case_id"]), AtomicCaseStartPolicy(
            atom_id=item["atom_id"], case_id=item["case_id"]))
        row = policy.model_dump(mode="json")
        for ref in row["history_refs"]:
            ref["path"] = str((path.parent / ref["path"]).resolve())
        policies.append(row)
    return [row.model_dump(mode="json") for row in validate_case_policies(spec, policies)]


def allowed_controls(spec, policies, package):
    """Restrict model suggestions with explicit permissions, never prose matching."""
    controls = {row["id"]: row for row in package["plan"]["controls"]
                if row["id"] in package["validated_controls"]}
    allowed, exclusions = {}, {}
    for item, policy in zip(case_items(spec), policies, strict=True):
        names = policy["allowed_controls"]
        if set(names) - controls.keys():
            raise ValueError(f"{item['id']}: policy names unvalidated controls")
        protected = [_state_path(path) for path in policy["protected_changes"]]
        reason = None
        if policy["requires_native_transition"]:
            reason = "The case requires its native progression."
        elif names and (policy["prior_epoch_upper"] is None or policy["native_epoch_upper"] is None
                        or not policy["history_refs"]):
            reason = "Preparation history or its reviewed budget is not available; keep native acquisition."
        elif names and (policy["native_epoch_upper"] < 1
                        or policy["prior_epoch_upper"] + policy["native_epoch_upper"] > 5):
            reason = "Preparation exceeds the existing epoch allowance; keep native acquisition."
        usable = [] if reason else [
            name for name in names if not any(
                _overlap(_state_path(change), protect)
                for change in controls[name]["changes"] for protect in protected)]
        allowed[item["id"]] = usable
        if names and not usable:
            exclusions[item["id"]] = reason or "The controls change state protected by this case."
    return allowed, exclusions


async def assemble(*, source, entry, specification, policies, output, job_id=None, attempt_id=None,
                   harness=DEFAULT_HARNESS, timeout=300, max_attempts=2, model_call=None):
    source, output = Path(source).resolve(), Path(output).resolve()
    if output.is_relative_to(source):
        raise ValueError("Keep assembly output outside the original game source")
    game_entry = (source / entry).resolve()
    if not game_entry.is_relative_to(source) or not game_entry.is_file():
        raise ValueError("Missing game entry inside the selected source")
    spec = validate_rubric_specification(read(specification))
    permissions = case_permissions(spec, policies)
    inputs = {str(Path(path).resolve()): file_sha256(path) for path in (specification, policies)}
    inputs.update({ref["path"]: file_sha256(ref["path"])
                   for row in permissions for ref in row["history_refs"]})
    if any(ref["sha256"] != inputs[ref["path"]]
           for row in permissions for ref in row["history_refs"]):
        raise ValueError("Original preparation history hash mismatch")
    identity = {"inputs": inputs, "source": digest_files(source), "entry": entry,
                "job": job_id, "attempt": attempt_id, "harness": harness,
                "mapping_prompt_sha256": hashlib.sha256((PROMPT + ALLOWED_START_RULES).encode()).hexdigest(),
                "mapping_code_sha256": file_sha256(sys.modules[map_starts.__module__].__file__),
                "assembly_code_sha256": file_sha256(__file__)}
    report_path = output.with_suffix(output.suffix + ".assembly.json")
    with output_lock(output.parent / (output.name + ".assembly-lock")):
        if report_path.exists():
            report = read(report_path)
            if report["identity"] != identity:
                raise ValueError("Assembly inputs changed; use a new output file")
            if report.get("atomic_start"):
                if file_sha256(output) != report["atomic_start"]["sha256"]:
                    raise ValueError("Saved atomic start changed")
                load_atomic_start(output, spec, source, entry)
            elif output.exists():
                raise ValueError("Unexpected atomic start beside a no-plugin report")
            return {**report, "reused": True}
        if output.exists():
            raise ValueError("Atomic start already exists without its assembly receipt")
        package, allowed, excluded = None, {}, {}
        if any(row["allowed_controls"] and not row["requires_native_transition"] for row in permissions):
            if job_id is None or attempt_id is None:
                raise ValueError("Selected cases require an explicit validated plugin job and attempt")
            _, _, _, package = select_plugin(job_id, attempt_id)
            if (package is None or package["source_sha256"] != identity["source"] or package["entry"] != entry):
                raise ValueError("Selected plugin belongs to a different game source or entry")
            allowed, excluded = allowed_controls(spec, permissions, package)
        result = {"identity": identity, "excluded_cases": excluded, "atomic_start": None,
                  "status": "NO_PLUGIN_NEEDED", "scoring_started": False,
                  "case_starts": [{"item_id": item["id"], "start": None,
                                   "reason": excluded.get(item["id"], "No optional control selected.")}
                                  for item in case_items(spec)]}
        if any(allowed.values()):
            mapping_path, binding, reused = await map_starts(
                job_id, case_items(spec), attempt_id=attempt_id, harness_id=harness, timeout=timeout,
                max_attempts=max_attempts, model_call=model_call, allowed_starts=allowed)
            start = {"atomic_start_binding": {"binding": binding, "package": package},
                     "atomic_start_policies": permissions}
            validate_atomic_binding(start["atomic_start_binding"], spec, source, entry, permissions)
            result["mapping"] = mapping_report(binding)
            result["mapping_source"] = {"path": str(mapping_path.resolve()),
                                        "sha256": file_sha256(mapping_path), "reused": reused}
            result["case_starts"] = binding["assignments"]
            if any(row["start"] is not None for row in binding["assignments"]):
                if digest_files(source) != identity["source"] or any(
                        file_sha256(path) != digest for path, digest in inputs.items()):
                    raise ValueError("Assembly inputs changed during mapping")
                write(output, start)
                result.update(status="ASSEMBLED", atomic_start={"path": str(output), "sha256": file_sha256(output)})
        if digest_files(source) != identity["source"] or any(
                file_sha256(path) != digest for path, digest in inputs.items()):
            raise ValueError("Assembly inputs changed during mapping")
        write(report_path, result)
        return result


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--entry", default="index.html")
    parser.add_argument("--specification", type=Path, required=True)
    parser.add_argument("--policies", type=Path, required=True, help="Sparse explicit case permissions")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--job-id")
    parser.add_argument("--attempt-id")
    parser.add_argument("--harness", default=DEFAULT_HARNESS)
    args = parser.parse_args()
    result = await assemble(**vars(args))
    print(result["status"])
    print("Reuse the saved atomic_start in scoring." if result["atomic_start"]
          else "Use ordinary scoring without atomic_start.")


if __name__ == "__main__":
    asyncio.run(main())

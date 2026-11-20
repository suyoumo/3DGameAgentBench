"""Deterministic, read-only planning for one transient judgment continuation."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import tempfile


SCHEMA = "hardbench37-launcher-continuation/v1"
DIRECTORY = "transient-continuation"
PROFILE = "continuation-profile.json"
FAILURES = {"service", "rate_limit"}
REGENERATED = {"result.json", "judgment.json", "resume-status.json", "validation-status.json",
               "evaluation-record.json"}


class Ineligible(ValueError):
    """A verified original run is outside the continuation contract."""


def load_tool(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def snapshot(work, digest):
    include = {}
    for path in sorted(work.rglob("*")):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError(f"Non-regular source artifact: {path}")
        if path.is_file() and path.name != ".evaluation.lock":
            include[path.relative_to(work).as_posix()] = digest(path)
    return include


def evidence(work, files, read):
    needed = {"capture-completed.json", "acquisition-attempts.json", "resume-identity.json",
              "request.json", "plan.json", "runtime.json", "review.json", "interventions.json"}
    if not needed <= files.keys():
        raise Ineligible(f"{work}: missing completed acquisition or judgment identity")
    capture = read(work / "capture-completed.json")
    identity = read(work / "resume-identity.json")
    ledger = read(work / "acquisition-attempts.json")
    if (capture["record_video"] is not True or identity.get("partial_capture")
            or ledger.get("schema") != "artifact-acquisition-attempts/v1" or ledger.get("max_candidates") != 3
            or ledger["attempts"] != [{
                "attempt": 1, "path": ".", "status": "completed",
                "capture_sha256": files["capture-completed.json"],
            }] or ledger.get("selected_attempt") != "."
            or read(work / "review.json").get("approved") is not True):
        raise Ineligible(f"{work}: acquisition is not a single complete independently reviewed capture")

    def bound(prefix, expected):
        return {name.removeprefix(prefix): digest for name, digest in files.items()
                if name.startswith(prefix)} == expected

    if (not all(capture["files"].get(name) == files[name] == identity["inputs"].get(name)
                for name in ("request.json", "plan.json", "runtime.json", "review.json", "interventions.json"))
            or any(files.get(name) != digest for table in (capture["files"], identity["inputs"])
                   for name, digest in table.items())
            or identity.get("game") != capture["game_sha256"]
            or not bound("game/", identity["game"])
            or not bound("source/", identity["source"])
            or not bound("screenshots/", identity["screenshots"])
            or not bound("acquisition/", identity.get("acquisition", {}))):
        raise ValueError(f"{work}: a completed capture or judgment input changed")


def failed_invocation(work, call, invocations, kind, read):
    if len(invocations) != 1:
        raise Ineligible(f"{work}: {call} has no unique failure invocation")
    path = invocations[0]
    process = read(path / "process.json")
    if (process["status"] != "failed" or not process.get("finished_at")
            or process["invocation_id"] != path.name
            or process["invocation"] != path.relative_to(work).as_posix()
            or process != read(work / f"{call}-process.json")
            or (path / "host-validation.json").exists()):
        raise Ineligible(f"{work}: {call} does not have a final transport failure")
    error_kind = process.get("error_kind")
    if error_kind is None and re.match(r"(URLError|TimeoutError|_TransportFailure):", process.get("error", "")):
        error_kind = "service"  # The frozen transport stamps these exception classes, not error_kind.
    if error_kind != kind or kind not in FAILURES:
        raise Ineligible(f"{work}: {call} is not a matching transient failure")
    request = read(work / f"{call}-request.json")
    if (request["model"] != process["model"]
            or request["prompt"] != (path / "prompt.txt").read_text(encoding="utf-8")):
        raise ValueError(f"{work}: {call} request alias changed")
    return path


def plan(root, source_path, receipt, *, read, digest):
    """Compute the only continuation permitted by the original terminal receipt."""
    source = read(source_path)
    if (source.get("continuation") or source["policy"]["judgment_grouping"] != "single"
            or source["policy"]["max_attempts"] != 1
            or receipt["guard_terminal"] != "PARTIAL_COMPLETED_WITH_FAILURES"):
        raise Ineligible("Only an original partial, single-slot, one-shot batch can continue")
    out = Path(receipt["run_output"])
    acceptance_path = source_path.with_name("main-acceptance.json")
    guard_path, dispatch_path = Path(receipt["guard_state"]), Path(receipt["dispatch"])
    refs = receipt["receipt_sha256"]
    guard = read(guard_path)
    dispatch = read(dispatch_path)
    acceptance = read(acceptance_path)
    if any(digest(path) != refs[label] for path, label in (
            (source_path, "profile"), (guard_path, "launch-state.json"),
            (dispatch_path, dispatch_path.name), (acceptance_path, "main-acceptance.json"))):
        raise ValueError("Original launch identity changed after reconciliation")
    rows = {row["parent"]: row for row in receipt["parents"]}
    calls = 0
    profile = deepcopy(source)
    profile.pop("allow_transient_continuation", None)
    profile.pop("budget", None)
    profile.get("guard", {}).pop("judgment_send_whitelist", None)
    dest = source_path.parent / DIRECTORY
    profile["output_name"] += "-transient-continuation"
    profile["extension_id"] += "-transient-continuation"
    imports = {}
    for number, parent in enumerate(profile["parents"], 1):
        key = f"{parent['task']}/{parent['parent']}"
        row, state = rows[key], guard["parents"][key]
        if (row["terminal"] not in {"COMPLETED", "JUDGMENT_FAILED"}
                or state["not_triggered_slots"] or state.get("grouped_missing_slots")):
            raise Ineligible(f"{key}: acquisition, trigger or grouped omissions cannot continue")
        work = out / key
        files = snapshot(work, digest)
        evidence(work, files, read)
        if any(name.startswith(("retry-budgets/", "judgment-batches/", "slot-history/"))
               for name in files):
            raise Ineligible(f"{key}: origin already has judgment recovery or grouped history")
        fresh = set(row.get("unsent_slots", []))
        retry = set(row.get("casualty_slots", []))
        accepted = {path.stem for path in (work / "slots").glob("*.json")
                    if read(path)["judgment_completed"] is True}
        if (accepted & (fresh | retry) or fresh & retry
                or len(accepted) != row["completed_slots"]
                or len(accepted | fresh | retry) != row["planned_slots"]
                or fresh | retry != set(row.get("missing_slots", []))):
            raise ValueError(f"{key}: source slots are not a complete, disjoint partition")
        if any(read(work / f"slots/{stem}.json").get("accepted_attempt") != 1 for stem in accepted):
            raise Ineligible(f"{key}: origin includes a vote outside the original attempt budget")
        origin_calls = set(dispatch["parents"][key]["judgment_send_whitelist"])
        if not {f"judgment-{stem}-a1" for stem in fresh | retry} <= origin_calls:
            raise ValueError(f"{key}: continuation escapes the original judgment scope")
        invocations = {}
        for path in (work / "invocations").iterdir():
            if not path.is_dir():
                raise ValueError(f"{key}: invalid invocation directory: {path}")
            invocations.setdefault(read(path / "process.json")["name"], []).append(path)
        mutable = {f"slots/{stem}.json" for stem in retry}
        for stem in sorted(fresh | retry):
            call = f"judgment-{stem}-a1"
            pattern = re.compile(rf"^judgment-{re.escape(stem)}-a\d+(?:[.-].*)?$")
            history = {name for name in files if pattern.fullmatch(Path(name).name)}
            invocation_history = {name for name in invocations if pattern.fullmatch(name)}
            if stem in fresh:
                if (history or invocation_history or any(pattern.fullmatch(name) for name in state["judgment_slots"])
                        or f"slots/{stem}.json" in files):
                    raise Ineligible(f"{key}: supposedly unsent slot {stem} has dispatch history")
            else:
                slot = read(work / f"slots/{stem}.json")
                if (call not in state["judgment_slots"] or slot.get("attempt_limit") != 1
                        or slot.get("accepted_attempt") is not None
                        or invocation_history != {call}
                        or any(not Path(name).name.startswith(f"{call}-") for name in history)):
                    raise Ineligible(f"{key}: {stem} does not have exactly one consumed original attempt")
                failed_invocation(work, call, invocations[call], slot["last_error_kind"], read)
        parent.update(fresh_review_calls=0, imported_slots=sorted(accepted),
                      continuation_fresh_slots=sorted(fresh), continuation_retry_slots=sorted(retry))
        calls += len(fresh) + len(retry)
        path = dest / "imports" / f"{number:04d}.json"
        excluded = files.keys() & REGENERATED
        document = {"schema": "hardbench37-evidence-import/v1", "kind": "evidence",
                    "include": {name: digest for name, digest in files.items() if name not in excluded},
                    "regenerated_exclusions": sorted(excluded),
                    "mutable_unfinished_slot_files": sorted(mutable)}
        imports[path] = ({"kind": "evidence", "name": f"source-{number:04d}", "manifest": str(path),
                          "origin": str(work), "task": parent["task"], "parent": parent["parent"]}, document)
    if not calls:
        raise Ineligible("The original batch has no eligible missing calls")
    frozen = out / "frozen-batch.json"
    profile["identity"].update(
        policy_mode="frozen-continuation", manifest=str(root / source["identity"]["manifest"]),
        registry=str(root / source["identity"]["registry"]), origin_frozen_batch=str(frozen),
        origin_manifest_sha256=refs["manifest"], origin_registry_sha256=refs["registry"],
        imports=[entry for entry, _doc in imports.values()],
    )
    profile.setdefault("pinned", {})[str(frozen)] = refs["frozen-batch.json"]
    preauthorization = {
        "max_launches": 1, "max_extra_attempts": 1,
        "max_judgment_calls": dispatch["limits"]["judgment_calls"],
        "eligible_failures": ["service", "rate_limit"],
    }
    profile["continuation"] = {
        "schema": SCHEMA, "origin_profile": str(source_path), "origin_profile_sha256": refs["profile"],
        "origin_acceptance": str(acceptance_path), "origin_acceptance_sha256": refs["main-acceptance.json"],
        "source_guard": str(guard_path), "source_guard_sha256": refs["launch-state.json"],
        "source_dispatch": str(dispatch_path), "source_dispatch_sha256": refs[dispatch_path.name],
        "retry_session": DIRECTORY, "extra_attempts": 1,
        "origin_preauthorized": source.get("allow_transient_continuation") is True
        and acceptance.get("continuation_policy") == preauthorization
        and calls <= preauthorization["max_judgment_calls"],
    }
    profile["budget"] = {"fresh_review_calls": 0, "judgment_calls": calls,
                         "adaptive_decision_ceiling": 0,
                         "slot_files": sum(row["planned_slots"] for row in rows.values()),
                         "total_model_call_hard_ceiling": calls}
    return dest / PROFILE, profile, imports


def write_once(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path != path.resolve():
        raise ValueError(f"Linked continuation preparation path: {path}")
    raw = (json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode()
    if not os.path.lexists(path):
        with tempfile.NamedTemporaryFile(dir=path.parent) as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
            try:
                os.link(stream.name, path)
            except FileExistsError:
                pass
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    if path.is_symlink() or path.read_bytes() != raw:
        raise ValueError(f"Existing continuation preparation differs: {path}")


def persist(planned):
    path, profile, imports = planned
    for target, (_entry, document) in imports.items():
        write_once(target, document)
    write_once(path, profile)
    return path


def from_origin(root, source_path, launcher_path):
    receipts = load_tool(Path(__file__).with_name("launch_receipts.py"), "origin_receipts")
    receipt = receipts.reconcile_launch(root, source_path, launcher_path)
    return plan(root, source_path, receipt, read=receipts._read, digest=receipts._sha)


def verify_planned(path, profile, planned, *, read):
    expected_path, expected, imports = planned
    if path != expected_path or profile != expected:
        raise ValueError("Continuation profile differs from the only plan permitted by the origin")
    for target, (_entry, document) in imports.items():
        if target != target.resolve() or read(target) != document:
            raise ValueError(f"Continuation import manifest changed: {target}")

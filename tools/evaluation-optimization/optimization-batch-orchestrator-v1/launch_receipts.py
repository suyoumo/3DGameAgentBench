"""Read-only reconciliation of the real HardBench one-shot launcher.

These are local, unsigned records. Reconciliation checks their bindings and
accounting; it cannot authenticate a directory whose entire history was replaced.
"""

from datetime import datetime
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys


COMPLETE = "COMPLETED_NO_RELAUNCH"
PARTIAL = "PARTIAL_COMPLETED_WITH_FAILURES"
GUARD_SCHEMA = "hardbench37-launcher-guard-state/v1"
GROUP_FORM = "judgment-<group>-rN-a1 (one-shot a1)"
CASE_FIELDS = ("scenario_id", "atom_id", "case_id")
# Exact launch_template.py bytes at commit 37ea107b.
HISTORICAL_LAUNCHER_SHA256 = "10f3b08ef76e4b939d143bce7ba6bba16ba213dae69dc49422ff9290e79fc982"


class LaunchReceiptError(ValueError):
    """The on-disk records do not establish an admissible terminal launch."""


def _require(condition, reason):
    if not condition:
        raise LaunchReceiptError(reason)


def _pairs(pairs):
    document = dict(pairs)
    _require(len(document) == len(pairs), "duplicate JSON key")
    return document


def _read(path, digests=None, label=None):
    _require(path.is_file() and not path.is_symlink(), f"missing or linked receipt: {path}")

    def bad_constant(value):
        raise LaunchReceiptError(f"non-finite JSON value {value} in {path}")

    raw = path.read_bytes()
    result = json.loads(raw, object_pairs_hook=_pairs, parse_constant=bad_constant)
    _require(isinstance(result, dict), f"expected a JSON object: {path}")
    if digests is not None:
        digests[label or path.name] = hashlib.sha256(raw).hexdigest()
    return result


def _sha(path):
    _require(path.is_file(), f"missing pinned file: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def publication_evidence(output):
    """Bind all files the downstream audit can read, not just summary receipts."""
    files = {}
    for path in sorted(output.rglob("*")):
        _require(not path.is_symlink() and (path.is_dir() or path.is_file()),
                 f"non-regular publication artifact: {path}")
        relative = path.relative_to(output).as_posix()
        if path.is_file() and path.name != ".evaluation.lock" and relative != "publication-approval.json":
            files[relative] = _sha(path)
    return files


def _matches(document, expected, label):
    # JSON equality distinguishes a Boolean from a numeric slot count.
    _require(all(key in document and json.dumps(document[key], sort_keys=True)
                 == json.dumps(value, sort_keys=True) for key, value in expected.items()),
             f"{label} does not match the frozen launch")


def _component(value):
    _require(isinstance(value, str) and value not in ("", ".", "..")
             and Path(value).name == value and "/" not in value,
             f"unsafe path component: {value!r}")
    return value


def _unique(values, label):
    _require(isinstance(values, list) and all(isinstance(v, str) for v in values)
             and len(set(values)) == len(values), f"invalid or duplicate {label}")
    return set(values)


def _terminal(failure):
    if failure is None:
        return "COMPLETED", None, None
    if failure == "review_rejected" or re.fullmatch(r"review_exception:\w+", failure):
        return "REVIEW_REJECTED", "review_rejections", {"name": "review-1"}
    if failure.startswith(("capture_failure:", "channel_gate:")) and failure.split(":", 1)[1]:
        return "CAPTURE_FAILED", "capture_failures", {"stage": failure.split(":", 1)[0]
                                                      .removesuffix("_failure")}
    if failure in ("judgment_failure:service", "judgment_failure:rate_limit"):
        return "JUDGMENT_FAILED", "judgment_failures", {"stage": "judgment"}
    raise LaunchReceiptError(f"unknown guard parent failure: {failure!r}")


def _object_sha(document):
    return hashlib.sha256(json.dumps(document, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _verify_groups(work, state, slots, bindings, groups):
    manifest = _read(work / "judgment-groups.json")
    _matches(state, {"judgment_groups": manifest}, f"{work} guard grouping")
    limit = manifest["max_cases"]
    _require(manifest.get("schema") == "atomic-judge-groups/v1"
             and type(limit) is int and limit > 0, f"{work}: invalid grouping manifest")
    seen, calls = set(), {}
    for group in manifest["groups"]:
        group_id = group["id"]
        call = f"judgment-{group_id}-a1"
        filenames = _unique(group["slots"], f"{work} group slots")
        members = {name.removesuffix(".json") for name in filenames if name.endswith(".json")}
        _require(re.fullmatch(r"g\d{4}-r[12]", group_id) and call not in calls
                 and 0 < len(members) == len(filenames) <= limit
                 and members <= slots and not seen & members
                 and len({bindings[s]["scenario_id"] for s in members}) == 1
                 and {bindings[s]["repeat"] for s in members} == {int(group_id[-1])},
                 f"{work}: invalid grouping membership")
        seen.update(members)
        calls[call] = members
    _require(seen == slots and groups <= calls.keys(), f"{work}: invalid group coverage or dispatch")
    return {stem: call for call in groups for stem in calls[call]}


def _verify_invocation(work, call, invocations, allow_partial):
    process = _read(work / f"{call}-process.json")
    path = work / process["invocation"]
    _require(path.parent == work / "invocations" and path == path.resolve()
             and all(path != saved_path for saved_path, _ in invocations.values()),
             f"{work}: invalid or reused invocation for {call}")
    _matches(process, {"schema": "judge-invocation/v1", "name": call,
                       "status": "completed", "invocation_id": path.name}, str(path))
    _matches(_read(path / "process.json"), process, str(path))
    parsed = _read(work / f"{call}-parsed.json")
    _matches({"parsed": _read(path / "parsed.json")}, {"parsed": parsed}, str(path))
    parsed_sha = _object_sha(parsed)
    _matches(process, {"parsed_sha256": parsed_sha,
                       "response_sha256": _sha(path / "response-wire.bin")}, str(path))
    host = _read(path / "host-validation.json")
    normalized = host["normalized"]
    _matches(host, {"schema": "judge-host-validation/v1", "invocation_id": path.name,
                    "parsed_sha256": parsed_sha,
                    "normalized_sha256": _object_sha(normalized)}, str(path))
    _require(host.get("valid") is True or allow_partial and host.get("valid") is False,
             f"{path}: host validation does not match the launcher policy")
    invocations[call] = path, host
    return parsed


def _case_key(binding):
    return tuple(binding[field] for field in CASE_FIELDS)


def _case_set(rows):
    _require(isinstance(rows, list) and all(isinstance(row, list) and len(row) == 3
                                          and all(isinstance(value, str) for value in row)
                                          for row in rows), "invalid grouped host case keys")
    keys = {tuple(row) for row in rows}
    _require(len(keys) == len(rows), "duplicate grouped host case key")
    return keys


def _verify_partial_group(work, call, path, host, parsed, members, bindings, missing):
    table = host["normalized"]
    _matches(table, {"schema": "atomic-judge-batch-validation/v1", "valid": False}, str(path))
    _require(isinstance(table["errors"], list) and table["errors"],
             f"{path}: partial group has no host errors")
    scoped = {_case_key(bindings[stem]) for stem in members}
    accepted = {_case_key(row): row for row in table["accepted"]}
    rejected = _case_set(table["missing"])
    _require(len(scoped) == len(members) and scoped == _case_set(table["case_keys"])
             and len(accepted) == len(table["accepted"])
             and rejected == {_case_key(bindings[stem]) for stem in missing}
             and accepted.keys() == scoped - rejected,
             f"{path}: partial host membership differs from sent and retained slots")
    _require(all(row.get("status") in ("PASS", "FAIL", "UNKNOWN")
                 for row in accepted.values()), f"{path}: invalid accepted group verdict")
    group = call.removeprefix("judgment-").removesuffix("-a1")
    reservation = _read(work / "judgment-batches" / f"{group}-a1.json")
    _matches(reservation, {"schema": "atomic-judge-batch/v1", "name": call, "group_id": group},
             f"{path} grouped reservation")
    reserved = {row["slot"]: row for row in reservation["members"]}
    _require(len(reserved) == len(reservation["members"])
             and reserved.keys() == {f"{stem}.json" for stem in members},
             f"{path}: grouped reservation differs from dispatched slots")
    for stem in members:
        _matches(reserved[f"{stem}.json"], {**bindings[stem], "attempt": 1, "attempt_limit": 1},
                 f"{path} reserved member")

    # Reuse the read-only wire verifier, including when the CLI runs with -I.
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    try:
        from app.services.judge_provenance import verify_invocation
        verified = verify_invocation(path)
    finally:
        sys.path.pop(0)
    _matches(verified, {"parsed": parsed, "host_validation": host}, f"{path} original wire")
    process = verified["process"]
    _matches(reservation, {field: process[field] for field in ("prompt_sha256", "max_output_tokens")},
             f"{path} grouped reservation")
    _matches(parsed, {"valid": True}, f"{path} original group envelope")
    _require(isinstance(parsed["scenarios"], list), f"{path}: missing original grouped scenarios")
    for (sid, aid, cid), row in accepted.items():
        scenarios = [item for item in parsed["scenarios"] if isinstance(item, dict) and item.get("id") == sid]
        _require(len(scenarios) == 1, f"{path}: missing or duplicate original scenario")
        checks = [check for check in scenarios[0]["checks"] if isinstance(check, dict)
                  and (check.get("atom_id"), check.get("case_id")) == (aid, cid)]
        _require(len(checks) == 1, f"{path}: missing or duplicate original group check")
        _matches({"check": row}, {"check": {**checks[0], "scenario_id": sid}}, f"{path} accepted group check")


def _verify_slots(work, state, bindings, imported, judgments, grouped, terminal, allow_partial,
                  authorized, historical_unsent=()):
    slots = set(bindings)
    scenarios = _unique(state["not_triggered"], f"{work} gated scenarios")
    _require(scenarios == state["trigger_problems"].keys(), f"{work}: gated scenarios disagree")
    gated = {stem for stem in slots - imported if bindings[stem]["scenario_id"] in scenarios}
    _matches(state, {"not_triggered_slots": sorted(gated)}, f"{work} trigger gate")
    unsent, casualties = set(), set()
    if terminal == "JUDGMENT_FAILED":
        resume = _read(work / "resume-status.json")
        filenames = _unique(resume["unsent_slots"], f"{work} unsent queue")
        unsent = {name.removesuffix(".json") for name in filenames}
        _require(filenames == {f"{stem}.json" for stem in unsent}
                 and unsent <= slots - imported - gated
                 and resume["interruption"]["kind"] == state["failed"].split(":", 1)[1],
                 f"{work}: judgment interruption or unsent queue disagrees")
        _matches(state, {"judgment_unsent_slots": sorted(unsent | set(historical_unsent))}, f"{work} unsent queue")
    paths = {path.stem: path for path in (work / "slots").glob("*.json")}
    _require(paths.keys() == slots - unsent, f"{work}: slot files do not match the frozen plan")
    _matches(state, {"judgments_verified": len(paths)}, f"{work} verified slots")
    records = {}
    dropped, group_missing = set(), set()
    for stem, path in paths.items():
        _require(path == path.resolve(), f"linked slot file: {path}")
        slot = records[stem] = _read(path)
        _matches(slot, bindings[stem], str(path))
        _require(type(slot.get("judgment_completed")) is bool, f"{path}: missing judgment status")
        if stem in gated:
            _require(slot.get("preflight_error", "").startswith("not_triggered:"),
                     f"{path}: missing trigger-gate reason")
        if stem in gated or grouped and slot.get("preflight_error") and stem not in imported:
            _matches(slot, {"verdict": "UNKNOWN", "judgment_completed": False}, str(path))
            if stem not in gated:
                dropped.add(stem)
        elif stem in historical_unsent:
            _matches(slot, {"verdict": "UNKNOWN", "judgment_completed": False}, str(path))
        elif (terminal == "JUDGMENT_FAILED" and stem not in imported
              and slot.get("judgment_completed") is False and slot.get("verdict") == "UNKNOWN"
              and slot.get("last_error_kind") in ("service", "rate_limit")):
            casualties.add(stem)
        elif (allow_partial and stem not in imported and slot["judgment_completed"] is False
              and slot.get("verdict") == "UNKNOWN" and slot.get("last_error_kind") == "invalid_scene_attempt"):
            group_missing.add(stem)
        elif stem not in imported:
            _require(slot["judgment_completed"] and slot.get("verdict") in ("PASS", "FAIL", "UNKNOWN"),
                     f"{path}: unexplained incomplete judgment")

    sendable = slots - imported - gated - dropped - unsent - set(historical_unsent)
    if grouped:
        # The launcher only schedules a2 in this run; that plan is not a send.
        calls = _verify_groups(work, state, slots, bindings, judgments)
    else:
        calls = {stem: authorized[stem] for stem in sendable}
    _require(calls.keys() == sendable and set(calls.values()) == judgments,
             f"{work}: judgment dispatch does not match the sendable slots")
    _matches({"grouped_missing_slots": state.get("grouped_missing_slots", [])},
             {"grouped_missing_slots": sorted(group_missing)}, f"{work} guard missing group members")
    invocations = {}
    for stem in sendable - casualties:
        call = calls[stem]
        expected = {}
        if stem not in group_missing:
            expected = {"judgment": f"{call}-parsed.json", "process": f"{call}-process.json"}
        if grouped:
            expected["batch_attempt"] = f"judgment-batches/{call.removeprefix('judgment-')}.json"
        _matches(records[stem], expected, f"{work} slot {stem}")
        if not grouped and call.endswith("-a2"):
            _matches(records[stem], {"accepted_attempt": 2, "attempt_limit": 2},
                     f"{work} continued slot {stem}")
        if call not in invocations:
            parsed = _verify_invocation(work, call, invocations, allow_partial)
            path, host = invocations[call]
            if host["valid"] is False:
                members = {member for member, name in calls.items() if call == name}
                _verify_partial_group(work, call, path, host, parsed, members, bindings,
                                      group_missing & members)
        _, host = invocations[call]
        if stem in group_missing:
            _require(host["valid"] is False, f"{work}: slot {stem} lacks a verified host rejection")
            continue
        normalized = host["normalized"]
        checks = normalized["accepted"] if grouped else [normalized]
        identity_fields = CASE_FIELDS if grouped else CASE_FIELDS[1:]
        matching = [row for row in checks if all(row.get(field) == bindings[stem][field]
                                                for field in identity_fields)]
        _require(len(matching) == 1 and matching[0]["status"] == records[stem]["verdict"],
                 f"{work}: slot {stem} differs from its host-accepted verdict")
    retained = {stem for stem, record in records.items() if record["judgment_completed"]}
    completed = len(retained)
    diagnostics = {"grouped_missing_slots": sorted(group_missing)} if group_missing else {}
    if terminal == "JUDGMENT_FAILED":
        _matches(state, {"judgment_casualty_slots": sorted(casualties)}, f"{work} casualties")
        _matches(resume, {"status": "PAUSED", "planned_slots": len(slots),
                          "completed_slots": completed}, f"{work} resume-status")
        diagnostics.update(retained_slots=sorted(retained), missing_slots=sorted(slots - retained),
                           casualty_slots=sorted(casualties), unsent_slots=sorted(unsent | set(historical_unsent)))
    else:
        _require(not historical_unsent, f"{work}: a completed continuation did not send its authorized slot")
        _require(completed == len(slots) - len(gated | dropped | group_missing),
                 f"{work}: completed slots do not match tolerated omissions")
    return len(slots), completed, diagnostics


def _reconcile(root, profile_path, launcher_path, *, original_only=False):
    refs = {}
    profile = _read(profile_path, refs, "profile")
    retry = profile.get("continuation")
    _require(not original_only or retry is None, "a continuation cannot be its own origin")
    profile_dir = profile_path.parent
    output = root / _component(profile["output_name"])
    guard_path = profile_dir / "launch-state.json"
    dispatch_path = root / f"{output.name}.dispatch.json"
    state = _read(guard_path, refs)
    terminal = state.get("status")
    _require(terminal in (COMPLETE, PARTIAL), f"not an admissible guard terminal: {terminal!r}")
    _require(output.is_dir() and output == output.resolve(), f"missing or linked formal output: {output}")
    published_material = publication_evidence(output) if terminal == COMPLETE else None
    _matches(profile, {"schema": "hardbench37-launcher-profile/v1"}, "profile")
    _require(not output.name.startswith(".") and isinstance(profile["extension_id"], str)
             and profile["extension_id"], "invalid launcher profile identity")

    claim = _read(profile_dir / "launch-claim.json", refs)
    dispatch = _read(dispatch_path, refs)
    acceptance = _read(profile_dir / "main-acceptance.json", refs)
    for record in (claim, state, dispatch, acceptance):
        _require(not ({"dry_run", "simulated"} & record.keys()), "mock launch receipt")
    launcher_sha = state["launcher_template_sha256"]
    _require(launcher_sha in (_sha(launcher_path), HISTORICAL_LAUNCHER_SHA256),
             "untrusted launcher fingerprint")
    refs["launcher"] = launcher_sha
    identity = profile["identity"]
    mode = identity["policy_mode"]
    common = {"extension_id": profile["extension_id"], "identity_policy": mode}
    gate = profile["concurrency"]["effective_send_gate"]
    peak = state["send_gate_max_in_flight"]
    _require(type(gate) is int and type(peak) is int and 0 <= peak <= gate and gate > 0,
             "invalid send gate accounting")
    guard_id = {**common, "schema": GUARD_SCHEMA, "launcher_template_sha256": launcher_sha,
                "effective_send_gate": gate, "first_failure": None}
    _matches(state, guard_id, "launch state")
    _matches(claim, {**guard_id, "status": "RESERVED_NO_REFUND", "call_ledger": [],
                     "review_rejections": [], "capture_failures": [], "judgment_failures": []},
             "launch claim")

    manifest_path, registry_path = root / identity["manifest"], root / identity["registry"]
    manifest = _read(manifest_path, refs, "manifest")
    registry = _read(registry_path, refs, "registry")
    material = {"manifest": str(manifest_path), "manifest_sha256": refs["manifest"],
                "registry": str(registry_path), "registry_sha256": refs["registry"]}
    batch = _read(output / "frozen-batch.json", refs)
    progress_path = output / "progress.json"
    progress = _read(progress_path, refs)
    finished = datetime.fromisoformat(progress["finished_at"])
    _require(finished.tzinfo is not None, "driver progress has no timezone-aware finish time")
    _matches(batch, {"manifest_sha256": refs["manifest"]}, "driver frozen batch")
    prebuilt = batch["prebuilt_candidates"]
    _matches(prebuilt, {"path": str(registry_path.resolve()), "sha256": refs["registry"]},
             "driver frozen registry")
    policy = profile["policy"]
    grouping = policy["judgment_grouping"]
    _require(grouping in ("single", "grouped"), "unknown judgment grouping")
    grouped = grouping == "grouped"
    _matches(manifest, {"policy": {**policy, "judgment_grouping": "scene" if grouped else "single"}},
             "manifest")

    parents = {f"{_component(p['task'])}/{_component(p['parent'])}": p for p in profile["parents"]}
    candidates = {f"{row['task_id']}/{row['parent_id']}": row for row in registry["candidates"]}
    tasks = {task["id"]: task for task in manifest["tasks"]}
    _require(parents and len(parents) == len(profile["parents"])
             and len(candidates) == len(registry["candidates"])
             and len(tasks) == len(manifest["tasks"])
             and parents.keys() == candidates.keys() == prebuilt["descriptors"].keys()
             == state["parents"].keys() == claim["parents"].keys()
             == {f"{task}/{parent}" for task, row in tasks.items() for parent in row["parent_ids"]},
             "parent sets disagree across profile, driver, guard and registry")
    _matches(progress, {"status": "FINISHED", "scope": manifest["scope"],
                        "total_parents": len(parents), "evaluated_parents": len(parents),
                        "skipped_saturated_parents": 0}, "driver progress")
    _require(progress["tasks"].keys() == tasks.keys() and not progress.get("stop_reason")
             and not progress.get("worker_errors"), "unexpected tasks or failure in driver progress")
    reported = {}
    for task, task_progress in progress["tasks"].items():
        results = task_progress["parents"]
        _require(isinstance(results, list) and results
                 and not ({"current_parent", "current_parents"} & task_progress.keys()),
                 f"{task}: nonterminal driver task progress")
        expected = "COMPLETED" if all(result["status"] == "COMPLETED" for result in results) else "NEEDS_ATTENTION"
        _matches(task_progress, {"status": expected}, f"{task} driver task status")
        for result in results:
            key = f"{task}/{result['parent_id']}"
            _require(key not in reported, f"{key}: duplicate driver parent result")
            reported[key] = result
    _require(reported.keys() == parents.keys(), "driver progress has the wrong set of parents")
    imports = {}
    import_refs = []
    for item in identity.get("imports") or []:
        key = f"{item['task']}/{item['parent']}"
        _require(key in parents and key not in imports and item["kind"] in ("review", "evidence"),
                 "invalid imported parent")
        path = root / item["manifest"]
        document = _read(path, refs, f"{key}/import")
        imports[key] = item["kind"], document
        import_refs.append({"manifest": str(path), "manifest_sha256": refs[f"{key}/import"],
                            "origin": str(root / item["origin"]), "parent": key, "kind": item["kind"]})
    continuation = {}
    accepted_by = "MAIN"
    if mode == "fresh":
        _require(not imports and not identity.get("origin_frozen_batch")
                 and all(path.resolve().is_relative_to(profile_dir)
                         for path in (manifest_path, registry_path)), "invalid fresh launch identity")
    else:
        _require(mode == "frozen-continuation", "unknown launcher identity policy")
        origin = root / identity["origin_frozen_batch"]
        _require(_sha(origin) == refs["frozen-batch.json"]
                 and identity["origin_manifest_sha256"] == refs["manifest"]
                 and identity["origin_registry_sha256"] == refs["registry"],
                 "frozen continuation does not match its origin")
        continuation = {"reused_frozen_batch": {
            "manifest": str(manifest_path), "registry": str(registry_path),
            "origin_frozen_batch": str(origin), "origin_frozen_batch_sha256": refs["frozen-batch.json"],
            "three_way_equality": "prepare-only recompute == origin receipt (v89 pattern)",
        }}
    if retry is not None:
        spec = importlib.util.spec_from_file_location(
            "reconcile_continuation", Path(__file__).with_name("launch_continuation.py"))
        recovery = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(recovery)
        origin_profile = Path(retry["origin_profile"])
        origin = _reconcile(root, origin_profile, launcher_path, original_only=True)
        planned = recovery.plan(root, origin_profile, origin, read=_read, digest=_sha)
        recovery.verify_planned(profile_path, profile, planned, read=_read)
        continuation["continuation"] = retry
        if retry["origin_preauthorized"]:
            accepted_by = "ORIGIN_PREAUTHORIZATION"
    for path, digest in (profile.get("pinned") or {}).items():
        if digest is not None:
            _require(_sha(root / path) == digest, f"pinned material changed: {path}")

    ledger = {key: [] for key in parents}
    _require(isinstance(state["call_ledger"], list), "invalid guard call ledger")
    for row in state["call_ledger"]:
        _require(row.keys() == {"parent", "name"} and row["parent"] in ledger,
                 "invalid guard call ledger entry")
        ledger[row["parent"]].append(row["name"])

    rows, dispatch_parents, acceptance_whitelists, terminals, failed = [], {}, {}, {}, {}
    failure_ledgers = {kind: [] for kind in ("review_rejections", "capture_failures", "judgment_failures")}
    fresh_total = judgment_total = adaptive_total = slot_total = 0
    timeouts = set()
    for key, parent in parents.items():
        task, name = parent["task"], parent["parent"]
        work = output / task / name
        _require(work == work.resolve(), f"linked parent output: {work}")
        _matches(_read(work / "frozen-parent.json", refs, f"{key}/frozen-parent"),
                 {"task": tasks[task], "parent_id": name, "batch": batch}, f"{key} frozen parent")
        status = _read(work / "validation-status.json", refs, f"{key}/validation-status")
        _matches(status, {"parent_id": name}, f"{key} validation status")
        _matches({"status": reported[key]}, {"status": status}, f"{key} driver progress parent")
        candidate = candidates[key]
        plan_path = Path(candidate["plan_path"])
        plan = _read(plan_path, refs, f"{key}/plan")
        _matches(candidate, {"plan_sha256": refs[f"{key}/plan"]}, f"{key} registry plan")
        _matches(prebuilt["descriptors"][key], {"plan_sha256": refs[f"{key}/plan"],
                                               "plan_path": str(plan_path.resolve())},
                 f"{key} driver plan")
        bindings, decision_limits = {}, []
        index = 0
        for scenario in plan["scenarios"]:
            if scenario.get("acquisition_mode") == "adaptive":
                decision_limits.append(scenario["adaptive_policy"]["max_decisions"])
                timeouts.add(scenario["adaptive_policy"]["decision_timeout_s"])
            for binding in scenario.get("atomic_checks") or []:
                index += 1
                for repeat in (1, 2):
                    bindings[f"{index:04d}-r{repeat}"] = {"scenario_id": scenario["id"],
                                                          "atom_id": binding["atom_id"],
                                                          "case_id": binding["case_id"], "repeat": repeat}
        _require({scenario["id"] for scenario in plan["scenarios"]} == parent["scenarios_channels"].keys(),
                 f"{key}: scenario map does not match the frozen plan")
        import_kind, import_doc = imports.get(key, (None, None))
        imported = _unique(parent.get("imported_slots") or [], f"{key} imported slots")
        _require(imported <= bindings.keys() and (not imported or import_kind),
                 f"{key}: invalid imported slots")
        if import_doc is not None:
            immutable = import_doc["include"].keys() - set(import_doc.get("mutable_unfinished_slot_files") or [])
            for relative in immutable:
                target = work / relative
                _require(target == target.resolve() and target.is_relative_to(work)
                         and _sha(target) == import_doc["include"][relative],
                         f"{key}: imported artifact changed: {relative}")
            _require({f"slots/{stem}.json" for stem in imported} <= immutable,
                     f"{key}: an imported vote has no immutable pin")

        retry_slots = set(parent.get("continuation_retry_slots", [])) if retry else set()
        authorized = {stem: f"judgment-{stem}-a{2 if stem in retry_slots else 1}"
                      for stem in bindings.keys() - imported}
        whitelist = sorted(authorized.values())
        envelope = {"group_send_envelope": len(whitelist), "group_send_form": GROUP_FORM,
                    "rejudge_allowance": len(whitelist)} if grouped else {}
        dispatch_parents[key] = {"slots": len(bindings), "judgment_send_whitelist": whitelist,
                                 "imported_slots": parent.get("imported_slots") or [],
                                 **({"judgment_grouping": "grouped", **envelope} if grouped else {})}
        acceptance_whitelists[key] = envelope if grouped else whitelist
        fresh = parent.get("fresh_review_calls", 0)
        _require(type(fresh) is int and fresh == (0 if import_kind else 1), f"{key}: invalid review allowance")
        fresh_total += fresh
        judgment_total += len(whitelist)
        adaptive_total += 0 if retry else sum(decision_limits)
        slot_total += len(bindings)

        frozen = {"task": task, "parent": name, "review_imported": import_kind is not None,
                  "capture_imported": import_kind == "evidence"}
        _matches(claim["parents"][key], {**frozen, "review_done": import_kind is not None,
                                        "capture_done": import_kind == "evidence", "failed": None,
                                        "adaptive_calls": {}, "judgment_slots": [],
                                        "stage": {"evidence": "judgment", "review": "capture"}.get(
                                            import_kind, "review")}, f"{key} launch claim")
        facts = state["parents"][key]
        parent_terminal, failure_ledger, field = _terminal(facts["failed"])
        terminals[key] = parent_terminal
        _matches(facts, {**frozen, "terminal": parent_terminal, "review_done": True,
                         "stage": "failed" if failure_ledger else "judgment"}, f"{key} guard parent")
        names = ledger[key]
        judgments = _unique(facts["judgment_slots"], f"{key} judgment dispatches")
        acquire = [call for call in names if re.fullmatch(r"acquire-\d{4}", call)]
        _require(names == ["review-1"] * fresh + acquire + facts["judgment_slots"]
                 and all(0 < int(call[-4:]) and acquire.count(call)
                         <= sum(limit >= int(call[-4:]) for limit in decision_limits)
                         for call in set(acquire))
                 and (not acquire or import_kind != "evidence")
                 and len(judgments) <= len(whitelist) * (2 if grouped else 1),
                 f"{key}: dispatch ledger violates the parent allowance or order")
        _matches(facts, {"adaptive_calls": dict.fromkeys(acquire, True)}, f"{key} adaptive calls")
        planned, completed = status.get("planned_slots"), status.get("completed_slots")
        diagnostics = {}
        if failure_ledger:
            failed.setdefault(parent_terminal, []).append(key)
            failure_ledgers[failure_ledger].append({"parent": key, "failure": facts["failed"], **field})
            _require(status["status"] in ("ERROR", "NEEDS_RETRY")
                     and all(n is None or type(n) is int and n == 0 for n in (planned, completed))
                     and isinstance(status.get("error_type"), str) and status["error_type"]
                     and isinstance(status.get("error"), str) and status["error"],
                     f"{key}: failed parent did not retain a driver failure with zero judgment accounting")
        if parent_terminal in ("REVIEW_REJECTED", "CAPTURE_FAILED"):
            _require(not judgments and not list((work / "slots").glob("*.json"))
                     and (parent_terminal != "REVIEW_REJECTED" or not acquire)
                     and facts["channel_gate"] is None
                     and facts["capture_done"] is facts["failed"].startswith("channel_gate:"),
                     f"{key}: pre-judgment failure has unexpected capture or judgment activity")
        else:
            _matches(facts, {"capture_done": True, "channel_gate": True}, f"{key} capture")
            historical_unsent = {stem for stem in retry_slots if authorized[stem] not in judgments}
            if retry:
                retry_budget = _read(work / "retry-budgets" / f"{retry['retry_session']}.json")
                retry_inputs = {name: import_doc["include"][name] for name in (
                    "request.json", "plan.json", "runtime.json", "candidate-plan.json", "blocked-adapter.json")
                    if name in import_doc["include"]}
                _matches(retry_budget, {"session": retry["retry_session"], "base_max_attempts": 1,
                                        "extra_attempts": 1, "inputs": retry_inputs,
                                        "limits": {f"{stem}.json": 2 for stem in retry_slots}},
                         f"{key} continuation budget")
                _require({path.name for path in (work / "retry-budgets").iterdir()}
                         == {f"{retry['retry_session']}.json"}, f"{key}: extra continuation budget")
                for stem in historical_unsent:
                    name = f"slots/{stem}.json"
                    _require(_sha(work / name) == import_doc["include"][name],
                             f"{key}: unsent retained failure changed: {stem}")
                for stem in retry_slots - historical_unsent:
                    name = f"slots/{stem}.json"
                    history = list((work / "slot-history").glob(f"{stem}-*.json"))
                    _require(len(history) == 1 and _sha(history[0]) == import_doc["include"][name],
                             f"{key}: original failed slot was not archived: {stem}")
            slots, done, diagnostics = _verify_slots(
                work, facts, bindings, imported, judgments, grouped, parent_terminal,
                grouped and launcher_sha != HISTORICAL_LAUNCHER_SHA256, authorized,
                historical_unsent)
            if failure_ledger is None:
                _matches(status, {"status": "COMPLETED" if slots == done else "NEEDS_RETRY",
                                  "planned_slots": slots, "completed_slots": done}, f"{key} slot accounting")
            else:
                diagnostics.update(driver_planned_slots=planned, driver_completed_slots=completed)
                planned, completed = slots, done
        rows.append({"parent": key, "status": status["status"], "planned_slots": planned,
                     "completed_slots": completed, "terminal": parent_terminal, "failure": facts["failed"],
                     **diagnostics,
                     **{label: status[label] for label in ("error_type", "error") if label in status}})

    _require(len(timeouts) <= 1, "nonuniform adaptive decision timeout")
    limits = {"fresh_review_calls": fresh_total, "judgment_calls": judgment_total,
              "adaptive_decision_ceiling": adaptive_total, "slot_files": slot_total,
              "total_model_call_hard_ceiling": fresh_total + adaptive_total + judgment_total * (2 if grouped else 1),
              "timeout_seconds_review_judgment": policy["timeout_seconds"],
              "judgment_concurrency_policy": profile["concurrency"]["policy"],
              "effective_send_gate": gate, "judgments_per_case": 2}
    if grouped:
        limits.update(judgment_grouping="grouped", rejudge_call_allowance=judgment_total)
    if timeouts:
        limits["acquire_decision_timeout_s"] = next(iter(timeouts))
    _require(len(state["call_ledger"]) <= limits["total_model_call_hard_ceiling"]
             and (peak > 0) == bool(state["call_ledger"]), "invalid aggregate call accounting")
    _matches(dispatch, {**common, **material, "schema": "hardbench37-launcher-dispatch/v1",
                        "output": str(output), "parents": dispatch_parents, "limits": limits,
                        "implicit_resume_or_retry": False}, "dispatch reservation")
    _matches(acceptance, {**common, **material, **continuation,
                          "schema": "hardbench37-launcher-main-acceptance/v1",
                          "accepted": True, "accepted_by": accepted_by, "launcher_template_sha256": launcher_sha,
                          "profile_sha256": refs["profile"], "formal_output": str(output),
                          "judgment_send_whitelist": acceptance_whitelists, "imports": import_refs,
                          "limits": limits, "history_not_refunded": True, "implicit_resume_or_retry": False,
                          "failure_scope": "acquisition_review_capture_or_host_error_not_valid_game_verdict"},
             "MAIN acceptance")
    if profile.get("allow_transient_continuation") is True:
        _matches(acceptance, {"continuation_policy": {
            "max_launches": 1, "max_extra_attempts": 1, "max_judgment_calls": judgment_total,
            "eligible_failures": ["service", "rate_limit"],
        }}, "origin continuation preauthorization")
    else:
        _require("continuation_policy" not in acceptance, "continuation preauthorization is not in the profile")
    for kind, expected in failure_ledgers.items():
        actual = state[kind]
        _require(isinstance(actual, list) and sorted(actual, key=lambda row: row["parent"])
                 == sorted(expected, key=lambda row: row["parent"]), f"guard {kind} disagrees with parent failures")
    completion = {"planned_parents": len(rows), "parent_terminals": terminals,
                  "completed_parents": sorted(key for key, value in terminals.items() if value == "COMPLETED"),
                  "failed_parents": {value: sorted(keys) for value, keys in failed.items()}}
    _matches(state, {"status": PARTIAL if failed else COMPLETE, "completion": completion}, "guard completion")
    if published_material is not None:
        _require(published_material == publication_evidence(output),
                 "publication evidence changed during launch reconciliation")
    return {"mode": "REAL", "run_output": str(output), "guard_state": str(guard_path),
            "manifest": str(manifest_path), "progress": str(progress_path),
            "dispatch": str(dispatch_path), "launch_claim": str(profile_dir / "launch-claim.json"),
            "guard_terminal": terminal, "first_failure": None, "parents": rows,
            "completion": completion, "receipt_sha256": refs,
            **({"evidence_sha256": published_material} if published_material is not None else {})}


def reconcile_launch(root, profile_path, launcher_path):
    """Return step-09 facts for an already terminal REAL run; never dispatch."""
    try:
        return _reconcile(Path(root).resolve(), Path(profile_path).absolute(), Path(launcher_path))
    except LaunchReceiptError:
        raise
    except (OSError, ValueError, LookupError, TypeError, AttributeError, RuntimeError, ImportError) as error:
        raise LaunchReceiptError(f"invalid or missing launch receipt: {error}") from error

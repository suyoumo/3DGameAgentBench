"""Verify release inputs against archived files, original repeats and PR89 contracts.

Paths are relative to the release input, while a run's file names are relative to
its directory. Hashes establish identity, not independent semantic truth.
Quality reviews and controls are advisory unless strict certification is requested.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import re

from app.services.judge_provenance import sha256, verify_accepted, verify_invocation
from app.services.judgment_sample_visibility import validate_check_visibility, visibility_from_prompt
from app.services.atomic_scene import _runtime_refs, _validate_error_attributions, validate_atomic_evidence
from app.services.evidence_contract import (
    PROTOCOL_VERSION, REPOSITORY, canonical_hash, evaluator_fingerprint, file_sha256, validate_evidence_contract,
)
from app.services.rubric_design.coverage_review import verify
from app.services.scene_harness import MODEL_DATA_NOTE, InvalidAttempt, Plan, validate_captured_runtime
from app.services.scene_payload import accepts_sparse_samples
from app.services.rubric_specification import effective_weight, validate_rubric_specification
from app.services.score_statistics import criterion_tracks, score_tracks
from app.services.evidence_routing import UNSUPPORTED_RUNTIME_KINDS
from app.services.plan_evaluation import plan_specification, verified_plan_rows


class ArtifactError(ValueError):
    pass


def _require(condition, reason):
    if not condition:
        raise ArtifactError(reason)


def _load(reference, base):
    _require(isinstance(reference, dict) and reference.get("path") and reference.get("sha256"),
             "file reference requires path and sha256")
    path = (base / reference["path"]).resolve()
    _require(path.is_file(), f"artifact missing: {reference['path']}")
    _require(file_sha256(path) == reference["sha256"], f"artifact hash mismatch: {reference['path']}")
    return path


def _json(reference, base):
    return json.loads(_load(reference, base).read_text(encoding="utf-8-sig"))


def _atoms(spec):
    return {atom["id"]: (parent, atom)
            for parent in spec["detailed_rubrics"]["rubrics"] for atom in parent["atoms"]}


def _case_ids(atom):
    # Match atomic_scene.atomic_cases: contract cases are text, not identifiers.
    cases = (atom.get("contract") or {}).get("cases") or []
    return {f"case-{index}" for index in range(1, len(cases) + 1)} if cases else {"default"}


def _raw_checks(raw):
    checks = {}
    _require(raw.get("valid") is True, "raw judgment is not a valid scene judgment")
    _require(isinstance(raw.get("scenarios"), list), "raw scenarios must be a list")
    for scenario in raw["scenarios"]:
        _require(isinstance(scenario, dict) and isinstance(scenario.get("checks"), list), "raw scenario checks invalid")
        for check in scenario["checks"]:
            _require(isinstance(check, dict), "raw check must be an object")
            key = (check["atom_id"], check.get("case_id", "default"))
            _require(key not in checks, f"duplicate raw case: {key}")
            checks[key] = {**check, "scenario_id": scenario["id"]}
    _require(checks, "raw judgment has no case verdicts")
    return checks


def _repeat_checks(raw, repeat, verified):
    """A partial batch contributes only its host-accepted original checks."""
    validation = verified.get("host_validation")
    if "case_keys" not in repeat:
        if validation is not None:
            _require(validation["valid"] is True, "raw judgment was rejected by host validation")
        checks = _raw_checks(raw)
        if validation is not None:
            _require(len(checks) == 1 and len(raw["scenarios"]) == 1
                     and validation.get("normalized") == raw["scenarios"][0]["checks"][0],
                     "single host validation differs from original check")
        return checks

    def keys(rows):
        _require(isinstance(rows, list) and rows, "batch case keys must be a nonempty list")
        _require(all(isinstance(row, (list, tuple)) and len(row) == 3
                     and all(isinstance(value, str) and value for value in row) for row in rows),
                 "batch case keys require scenario/atom/case triples")
        result = [tuple(row) for row in rows]
        _require(len(result) == len(set(result)), "duplicate batch case key")
        return set(result)

    selected = keys(repeat["case_keys"])
    table = (validation or {}).get("normalized") or {}
    _require(isinstance(table, dict) and table.get("schema") == "atomic-judge-batch-validation/v1",
             "batch repeat requires retained per-case host validation")
    _require(table.get("valid") is validation["valid"], "batch host validation decision differs from its table")
    requested = keys(table.get("case_keys"))
    accepted = table.get("accepted")
    _require(isinstance(accepted, list), "batch accepted checks must be a list")
    accepted_keys = keys([[row.get("scenario_id"), row.get("atom_id"), row.get("case_id")]
                          for row in accepted if isinstance(row, dict)])
    _require(len(accepted_keys) == len(accepted) and accepted_keys <= requested,
             "batch host acceptance has invalid membership")
    _require(selected <= accepted_keys, "batch repeat includes an unaccepted case")
    _require(isinstance(raw, dict) and raw.get("valid") is True
             and isinstance(raw.get("scenarios"), list), "raw judgment is not a valid scene judgment")
    result = {}
    for sid, aid, cid in selected:
        rows = [row for row in raw["scenarios"] if isinstance(row, dict) and row.get("id") == sid]
        _require(len(rows) == 1 and isinstance(rows[0].get("checks"), list),
                 "missing or duplicate accepted batch scenario")
        matches = [check for check in rows[0]["checks"] if isinstance(check, dict)
                   and (check.get("atom_id"), check.get("case_id")) == (aid, cid)]
        _require(len(matches) == 1, "missing or duplicate accepted original batch check")
        check = {**matches[0], "scenario_id": sid}
        normalized = next(row for row in accepted
                          if (row["scenario_id"], row["atom_id"], row["case_id"]) == (sid, aid, cid))
        _require(check == normalized, "batch host acceptance differs from original check")
        _require((aid, cid) not in result, "duplicate selected batch case across scenarios")
        result[aid, cid] = check
    return result


def _verify_task_scope(document, base, checkpoints, trusted_sha256):
    """An out-of-band reviewed inventory is required to claim the whole task."""
    scope = document.get("scope") or {}
    if scope.get("kind") != "task":
        return False, ["scope:pilot_or_undeclared_task_scope"]
    reference = (document.get("artifacts") or {}).get("task_scope")
    if not trusted_sha256 or not isinstance(reference, dict) or reference.get("sha256") != trusted_sha256:
        return False, ["scope:trusted_task_scope_sha256_required"]
    try:
        inventory = _json(reference, base)
        _require(isinstance(inventory, dict), "task scope must be an object")
        _require(inventory.get("schema") == "release-task-scope/v1", "task scope schema mismatch")
        _require(inventory.get("task") == document.get("task") and inventory.get("reviewed_by"),
                 "task scope identity/reviewer missing")
        rows = inventory["checkpoints"]
        _require(isinstance(rows, list) and rows, "task scope checkpoints missing")
        final = document.get("final_checkpoint")
        _require(type(final) is int and final == len(rows), "final checkpoint differs from trusted task scope")
        _require({row["checkpoint"] for row in rows} == set(range(1, final + 1)), "task scope checkpoint inventory mismatch")
        actual = {row["checkpoint"]: row for row in checkpoints}
        _require(set(actual) == set(range(1, final + 1)), "task artifacts do not cover the trusted task scope")
        for row in rows:
            spec = _json(actual[row["checkpoint"]].get("specification"), base)
            _require(row.get("input_sha256") == canonical_hash(spec["input"]), "task input differs from trusted scope")
            _require(row.get("specification_sha256") == actual[row["checkpoint"]]["specification"]["sha256"],
                     "specification differs from trusted task scope")
            parents = {p["criterion_id"] for p in spec["detailed_rubrics"]["rubrics"]}
            _require(parents == set(row["parent_ids"]) == {p["id"] for p in spec["input"]["rubrics"]},
                     "task scope omits original parent rubrics")
            _require(set(row["atom_ids"]) == set(_atoms(spec)), "task scope omits frozen atoms")
    except (OSError, ValueError, TypeError, KeyError) as error:
        return False, [f"scope:{error}"]
    return True, []


def _verify_provider_judgment(directory, files, process_path, process, accepted, *, batch):
    """Only retained wire data can establish what the judge actually returned."""
    relative = process.get("invocation")
    _require(isinstance(relative, str), "raw provider invocation missing; legacy judgment requires revalidation")
    work = (directory / process_path).parent
    invocation = (work / relative).resolve()
    _require(invocation.parent == work.resolve() / "invocations", "provider invocation escapes repeat directory")
    for name in ("process.json", "request.json", "prompt.txt", "response-wire.bin", "api-response.json",
                 "raw-response.txt", "parsed.json"):
        _require(str((invocation / name).relative_to(directory)) in files,
                 f"provider invocation file not in manifest: {name}")
    verified = verify_invocation(invocation)
    if "host_validation" in verified:
        _require(str((invocation / "host-validation.json").relative_to(directory)) in files,
                 f"{'batch ' if batch else ''}host validation not in manifest")
    _require(verified["process"] == process, "raw process alias differs from retained provider invocation")
    parsed = verified["parsed"]
    if "scenario_id" in parsed:
        # The one permitted adapter is a lossless wrapper; no defaults, filtering or coercion.
        _require({"valid", "issues", "scenario_id"} <= set(parsed), "incomplete flat provider response")
        check = {key: value for key, value in parsed.items() if key not in {"valid", "issues", "scenario_id"}}
        parsed = {"valid": parsed["valid"], "issues": parsed["issues"],
                  "scenarios": [{"id": parsed["scenario_id"], "checks": [check]}]}
    _require(parsed == accepted, "accepted judgment differs from provider response")
    request = json.loads((invocation / "request.json").read_bytes())
    provider = json.loads((invocation / "api-response.json").read_bytes())
    endpoint = process.get("endpoint_sha256")
    _require(isinstance(endpoint, str) and len(endpoint) == 64 and
             all(character in "0123456789abcdef" for character in endpoint),
             "raw judge invocation lacks endpoint identity")
    settings = {key: value for key, value in request.items() if key != "messages"}
    system_messages = [
        {"role": m.get("role"), "content": m.get("content")}
        for m in (request.get("messages") or [])
        if isinstance(m, dict) and m.get("role") in {"system", "developer"}
    ]
    if system_messages:
        settings["system_messages"] = system_messages
    for tok_field in ("max_tokens", "max_completion_tokens"):
        if tok_field in settings:
            _require(type(settings[tok_field]) is int and settings[tok_field] > 0,
                     "raw judge invocation has an invalid output budget")
            # A slot can escalate its output cap without changing the scoring policy.
            # The exact cap is still verified and retained in the original request.
            settings[tok_field] = None
    policy = canonical_hash({"endpoint_sha256": endpoint, "transport": process.get("transport"),
                             "request": settings})
    prompt = (invocation / "prompt.txt").read_bytes()
    _require(sha256(prompt) == verified["process"]["prompt_sha256"], "verified judge prompt changed")
    return {**verified, "judge_policy_sha256": policy, "api_response": provider,
            "api_request": request, "prompt": prompt.decode("utf-8")}


def _verify_transformed_wire_images(directory: Path, verified: dict, process: dict) -> None:
    """When transport_resized/transport_reencoded is set, verify wire bytes match the archived screenshot."""
    images = process.get("images") or []
    if not any(isinstance(im, dict) and (im.get("transport_resized") or im.get("transport_reencoded")) for im in images):
        return
    request = verified.get("api_request") or {}
    messages = request.get("messages") or []
    user_msg = messages[-1] if messages and isinstance(messages[-1], dict) else {}
    content = user_msg.get("content") if isinstance(user_msg.get("content"), list) else []
    img_parts = [p for p in content if isinstance(p, dict) and p.get("type") in {"image", "image_url"}]
    _require(len(img_parts) == len(images), "transformed wire image count mismatch")
    import base64 as _b64
    import io as _io
    from PIL import Image as _PILImage

    for part, image in zip(img_parts, images):
        if not (image.get("transport_resized") or image.get("transport_reencoded")):
            continue
        if part.get("type") == "image":
            encoded = (part.get("source") or {}).get("data", "")
        else:
            uri = (part.get("image_url") or {}).get("url", "")
            _, _, encoded = uri.partition(";base64,")
        wire_bytes = _b64.b64decode(encoded, validate=True)
        # Locate the archived original screenshot under directory/screenshots/
        rel_name = Path(str(image.get("path") or image.get("name") or "")).name
        archived_path = directory / "screenshots" / rel_name
        _require(archived_path.is_file(), f"archived screenshot missing for transformed wire image: {rel_name}")
        archived_bytes = archived_path.read_bytes()
        _require(sha256(archived_bytes) == image.get("sha256"),
                 f"archived screenshot hash mismatch for transformed wire image: {rel_name}")
        try:
            with _PILImage.open(_io.BytesIO(archived_bytes)) as orig_im, _PILImage.open(_io.BytesIO(wire_bytes)) as wire_im:
                # Compare at the wire image's actual resolution (capped at 128x128) using BOX/LANCZOS
                # so high-frequency patterns (e.g. checkerboards) cannot alias to identical 16x16 means.
                cmp_w = max(16, min(128, wire_im.width, orig_im.width))
                cmp_h = max(16, min(128, wire_im.height, orig_im.height))
                orig_rgb = orig_im.convert("RGB").resize((cmp_w, cmp_h), _PILImage.Resampling.LANCZOS)
                wire_rgb = wire_im.convert("RGB").resize((cmp_w, cmp_h), _PILImage.Resampling.LANCZOS)
                orig_raw = orig_rgb.tobytes()
                wire_raw = wire_rgb.tobytes()
                mad = sum(abs(a - b) for a, b in zip(orig_raw, wire_raw)) / len(orig_raw)
        except Exception as exc:  # noqa: BLE001
            raise ArtifactError(f"transformed wire image cannot be verified against archived screenshot: {exc}") from exc
        _require(mad <= 15.0, f"transformed wire image visually diverges from archived screenshot (MAD={mad:.1f})")


def _attached_screenshots(prompt, process):
    """Map runtime paths to the digests verified against the retained wire request."""
    images = process.get("images") or []
    if not images:
        return {}
    _, marker, encoded = prompt.rpartition(MODEL_DATA_NOTE)
    # Scoped calls add a batch notice before the trailing JSON data object.
    material = json.loads(encoded[encoded.index("{"):]) if marker else {}
    _require(isinstance(material, dict), "invalid judge request data object")
    paths = material.get("screenshot_files")
    aliases = material.get("screenshot_aliases", {})
    if paths is None:
        # Older archives may have a plain-text prompt and relocated absolute paths.
        paths = []
        for image in images:
            path = Path(image["path"])
            _require(path.parent.name == "screenshots", "judge request attachment lacks an archived screenshot path")
            paths.append(f"screenshots/{path.name}")
    _require(isinstance(paths, list) and len(paths) == len(images) and isinstance(aliases, dict),
             "invalid judge request screenshot mapping")
    attached = {}
    for index, (path, image) in enumerate(zip(paths, images)):
        _require(isinstance(path, str) and path.startswith("screenshots/") and path not in attached
                 and image.get("index") == index and image.get("name") == Path(path).name
                 and Path(image["path"]).as_posix().endswith("/" + path),
                 "judge request screenshot path differs from attachment")
        attached[path] = image["sha256"]
    _require(all(path.startswith("screenshots/") and path not in attached and isinstance(target, str)
                 and target in attached for path, target in aliases.items()),
             "invalid judge request screenshot alias")
    attached.update({path: attached[target] for path, target in aliases.items()})
    return attached


def _repeat_number(repeat, process, verified, checks, planned_indices, read, files):
    """Recover canonical case order from production jobs, not descriptor arrival order."""
    name = process.get("name", "")
    if "case_keys" not in repeat:
        match = re.fullmatch(r"judgment-(\d{4,})-r([1-9]\d*)-a[1-9]\d*", name)
        if match:
            _require(len(checks) == 1 and planned_indices.get(next(iter(checks))) == int(match[1]),
                     "single judge repeat differs from its planned case")
            return int(match[2])
        return None

    match = re.fullmatch(r"judgment-(g\d{4,}-r([1-9]\d*))-a[1-9]\d*", name)
    if not match:
        return None  # Manually archived batches predate reservations and keep descriptor order.
    number = int(match[2])
    path = f"judgment-batches/{name.removeprefix('judgment-')}.json"
    reservation = read(path)
    inputs = reservation.get("inputs") or {}
    _require(reservation.get("schema") == "atomic-judge-batch/v1" and reservation.get("name") == name
             and reservation.get("group_id") == match[1]
             and reservation.get("prompt_sha256") == process.get("prompt_sha256")
             and reservation.get("max_output_tokens") == process.get("max_output_tokens")
             and all(field in files and inputs.get(field) == files[field]
                     for field in ("request.json", "plan.json", "runtime.json")),
             "batch reservation differs from original invocation or frozen inputs")
    members = reservation.get("members")
    _require(isinstance(members, list) and all(isinstance(member, dict) for member in members),
             "batch reservation members are invalid")
    _require([[member.get(field) for field in ("scenario_id", "atom_id", "case_id")] for member in members]
             == verified["host_validation"]["normalized"]["case_keys"],
             "batch reservation differs from host-validated membership")
    for member in members:
        key = member["atom_id"], member["case_id"]
        index = planned_indices.get(key)
        _require(index is not None and member.get("repeat") == number
                 and member.get("slot") == f"{index:04d}-r{number}.json",
                 "batch member repeat differs from its planned slot")
        if key in checks:
            slot = read(f"slots/{member['slot']}")
            _require(slot.get("judgment_completed") is True
                     and slot.get("batch_attempt") == path
                     and slot.get("accepted_attempt") == member.get("attempt")
                     and all(slot.get(field) == member[field]
                             for field in ("scenario_id", "atom_id", "case_id", "repeat"))
                     and all(slot.get(field) == repeat[field] for field in ("judgment", "process")),
                     "batch member does not match its completed slot")
    return number


def _and_status(values):
    """A proven counterexample settles AND; absence of a verdict never implies PASS."""
    return "FAIL" if "FAIL" in values else "PASS" if values and all(v == "PASS" for v in values) else "UNKNOWN"


def _check_retained_acceptances(directory, files, dispositions):
    """An omitted repeat cannot erase an immutable acceptance; failed attempts are not votes."""
    if not dispositions:
        return
    for retained in sorted(directory.rglob("accepted.json")):
        path = retained.relative_to(directory)
        name = str(path)
        if (path.parts[0] == "source" or path.name != "accepted.json"
                or path.parent.parent.name != "invocations"):
            continue
        _require(retained.resolve().is_relative_to(directory), "retained acceptance escapes run directory")
        document = json.loads((directory / path).read_text(encoding="utf-8"))
        _require(isinstance(document, dict), "retained acceptance must be an object")
        claims = [document.get("atomic_check") or document.get("result") or {}]
        claims.extend(document.get("verdicts") or [])
        claims.extend(check for scenario in document.get("scenarios", []) for check in scenario["checks"])
        keys = {(row.get("atom_id"), row.get("case_id", "default")) for row in claims if isinstance(row, dict)}
        if not keys & dispositions:
            continue
        _require(name in files, f"retained acceptance not in manifest: {name}")
        invocation = directory / path.parent
        work = invocation.parent.parent
        for leaf in ("process.json", "request.json", "prompt.txt", "response-wire.bin", "api-response.json",
                     "raw-response.txt", "parsed.json", "host-validation.json"):
            _require(str((invocation / leaf).relative_to(directory)) in files,
                     f"retained acceptance file not in manifest: {leaf}")
        _require(str((work / "prompt.txt").relative_to(directory)) in files,
                 "retained acceptance initial prompt not in manifest")
        process_path = path.parent / "process.json"
        process = json.loads((directory / process_path).read_text(encoding="utf-8"))
        # Reconstruct only the receipt envelope for the existing immutable payload;
        # verify_accepted still checks the original wire, host decision and projection.
        receipt = {"schema": "accepted-judge/v1", "status": "verified",
                   "invocation": str(invocation.relative_to(work)), "invocation_id": invocation.name,
                   "accepted_sha256": canonical_hash(document),
                   "process_sha256": files[str(process_path)],
                   "host_validation_sha256": files[str(path.parent / "host-validation.json")],
                   "parsed_sha256": process.get("parsed_sha256")}
        verify_accepted(work, {**document, "judge_provenance": receipt})
        raise ArtifactError(f"capability disposition cannot hide retained accepted judgment: {name}")


def _verify_run(run, base, spec, selected, routes, model=None, *, seen_judgments=None,
                strict_certification=True):
    _require(isinstance(run, dict) and run.get("id"), "run requires an id")
    directory = (base / run["directory"]).resolve()
    files = run.get("files") or {}
    _require(isinstance(files, dict) and files, "run requires an archived file manifest")
    for name, digest in files.items():
        path = (directory / name).resolve()
        _require(path.is_relative_to(directory), f"run file escapes directory: {name}")
        _load({"path": name, "sha256": digest}, directory)

    def read(name, expected_type=dict):
        _require(name in files, f"run file not in manifest: {name}")
        data = json.loads((directory / name).read_text(encoding="utf-8-sig"))
        _require(isinstance(data, expected_type), f"invalid JSON shape: {name}")
        return data

    source_hashes = {name.removeprefix("source/"): digest for name, digest in files.items()
                     if name.startswith("source/")}
    _require(source_hashes, "run has no original source files")
    actual_sources = {str(p.relative_to(directory / "source")): file_sha256(p)
                      for p in (directory / "source").rglob("*") if p.is_file()}
    _require(actual_sources == source_hashes, "source file inventory mismatch")
    plan = Plan.model_validate(read("plan.json"))
    runtime_rows = read("runtime.json", list)
    _require(isinstance(runtime_rows, list), "runtime must be the scene scenario list")
    # Always reject runtime rows carrying an integrity_error or unvalidated preparation,
    # and enforce planned-action execution even on ordinary fixed scenarios.
    for row in runtime_rows:
        _require(isinstance(row, dict), "runtime scenario row must be a JSON object")
        _require(not row.get("integrity_error"), f"runtime scenario has integrity_error: {row.get('id')}")
        prep = row.get("preparation")
        if isinstance(prep, dict):
            _require(prep.get("validated") is not False, f"runtime scenario preparation was not validated: {row.get('id')}")
    if any(scenario.acquisition_mode == "adaptive" for scenario in plan.scenarios) or any(
           check.observe_before_action is not None or check.required_phase is not None
           or check.input_duration is not None or check.action_response is not None
           for scenario in plan.scenarios for check in scenario.atomic_checks):
        validate_captured_runtime(plan, runtime_rows, directory)
    runtime = {row["id"]: row for row in runtime_rows}
    _require(len(runtime) == len(runtime_rows), "duplicate runtime scenario")
    _require(set(runtime) == {scenario.id for scenario in plan.scenarios}, "plan/runtime scenario mismatch")
    _require(len({scenario.id for scenario in plan.scenarios}) == len(plan.scenarios), "duplicate plan scenario")
    for scenario in plan.scenarios:
        row = runtime[scenario.id]
        prep = row.get("preparation")
        if isinstance(prep, dict):
            _require(prep.get("validated") is True, f"runtime scenario {scenario.id}: preparation was not validated")
            if "expression" in prep:
                _require(prep.get("expression") == scenario.prepare_js,
                         f"runtime scenario {scenario.id}: preparation expression differs from plan")
        if scenario.acquisition_mode != "source" and scenario.actions and not scenario.missing_reason:
            if "actions" in row or not row.get("events"):
                recorded_actions = row.get("actions")
                _require(
                    isinstance(recorded_actions, list) and len(recorded_actions) == len(scenario.actions),
                    f"runtime scenario {scenario.id}: recorded actions do not match planned actions",
                )
    # Verify archived game/ directory against source/ and interventions.json (prevent silent tampering)
    game_hashes = {name.removeprefix("game/"): digest for name, digest in files.items()
                   if name.startswith("game/")}
    if game_hashes:
        has_declared_interventions = bool(plan.insertions)
        if "interventions.json" in files:
            interventions_data = read("interventions.json", (dict, list))
            if isinstance(interventions_data, list):
                has_declared_interventions = has_declared_interventions or bool(interventions_data)
            elif isinstance(interventions_data, dict):
                has_declared_interventions = has_declared_interventions or any(
                    bool(v) for v in interventions_data.values()
                )
        if not has_declared_interventions:
            _require(game_hashes == source_hashes,
                     "archived game/ differs from source/ without declared plan insertions or non-empty interventions.json")
    result = read("result.json")
    if isinstance(result.get("game_sha256"), dict) and game_hashes:
        _require(result["game_sha256"] == game_hashes, "result game_sha256 differs from archived game/")
    planned, bindings, prerequisites, scenario_cases = {}, {}, {}, {}
    for scenario in plan.scenarios:
        _require(set(scenario.depends_on) <= set(scenario_cases),
                 "scenario dependencies must reference earlier scenarios")
        inherited = {key for dependency in scenario.depends_on for key in scenario_cases[dependency]}
        for check in scenario.atomic_checks:
            key = (check.atom_id, check.case_id)
            _require(key not in planned, f"duplicate planned case: {key}")
            planned[key], bindings[key] = scenario.id, check
            prerequisites[key] = sorted(inherited | {(p.atom_id, p.case_id) for p in check.prerequisites})
        scenario_cases[scenario.id] = [(c.atom_id, c.case_id) for c in scenario.atomic_checks]
    planned_indices = {key: index for index, key in enumerate(planned, 1)}
    result = read("result.json") if "result" not in locals() else result
    _require(result.get("source_sha256") == source_hashes, "result source identity mismatch")
    code_hashes = result.get("evaluator_code_hashes") or {}
    _require(code_hashes, "result evaluator file identities missing")
    _require(code_hashes == evaluator_fingerprint()[0], "result evaluator inventory differs from current trusted evaluator")
    for name, digest in code_hashes.items():
        path = (REPOSITORY / name).resolve()
        _require(path.is_relative_to(REPOSITORY) and path.is_file(), "evaluator file missing or outside repository")
        _require(file_sha256(path) == digest, f"evaluator code changed: {name}")
    source_sha = canonical_hash(source_hashes)
    expected_identity = {"spec_sha256": canonical_hash(spec), "source_sha256": source_sha,
                         "plan_sha256": files["plan.json"], "runtime_sha256": files["runtime.json"],
                         "evaluator_code_sha256": canonical_hash(code_hashes)}
    atom_map = _atoms(spec)
    expected_cases = {(aid, case) for aid in selected for case in _case_ids(atom_map[aid][1])}
    unavailable = {key for key in expected_cases if not strict_certification
                   and routes[key[0]]["route"] == "runtime_unsupported"
                   and set(routes[key[0]]["selected_evidence"]) & UNSUPPORTED_RUNTIME_KINDS}
    unplanned = {(row.atom_id, row.case_id) for row in plan.unplannable}
    _require(len(unplanned) == len(plan.unplannable) and not unplanned & set(planned),
             "duplicate or both planned and unplannable case")
    _require(expected_cases <= set(planned) | (unavailable & unplanned),
             "plan does not bind every selected case")
    for key in expected_cases & set(planned):
        _require(set(prerequisites[key]) <= expected_cases,
                 f"{key}: selected scope omits a necessary prerequisite")
    diagnostics, dispositions, branchless_unknowns = {}, set(), set()
    for parent in result.get("results", []):
        for diagnostic in parent.get("diagnostics", []):
            key = (diagnostic["atom_id"], diagnostic.get("case_id", "default"))
            if key[0] not in selected:
                continue
            _require(key not in diagnostics and key in expected_cases, f"unexpected/duplicate result case: {key}")
            contract = diagnostic.get("evidence_contract")
            validate_evidence_contract(contract, expected_protocol=PROTOCOL_VERSION)
            for name, value in expected_identity.items():
                _require(contract.get(name) == value, f"{key}: {name} differs from archived files")
            status = diagnostic.get("status")
            allowed = {"PASS", "FAIL"} if strict_certification else {"PASS", "FAIL", "UNKNOWN"}
            _require(status in allowed and contract["observed_verdict"] == status,
                     f"{key}: UNKNOWN, missing or inconsistent observed verdict")
            if key in unavailable and diagnostic.get("judgment_completed") is False:
                # Capability is derived from the frozen contract and verified route,
                # never from a caller's waiver or a failed/omitted supported call.
                _require(status == "UNKNOWN" and not diagnostic.get("evidence_refs")
                         and contract["admission_status"] == "diagnostic"
                         and contract["execution_status"] in {"not_executed", "unmeasurable"},
                         f"{key}: invalid capability-unavailable diagnostic")
                dispositions.add(key)
            else:
                _require(contract["admission_status"] == "accepted" and contract["execution_status"] == "completed",
                         f"{key}: evidence is not formally admitted")
                _require(diagnostic.get("judgment_completed") is not False, f"{key}: judgment is incomplete")
            _require(contract["coverage"] == (0 if status == "UNKNOWN" else 1)
                     and contract["evidence_refs"] == diagnostic.get("evidence_refs"),
                     f"{key}: coverage/evidence references differ")
            if status == "UNKNOWN":
                _require(contract["unknown_reason"] == diagnostic.get("unknown_reason"),
                         f"{key}: published UNKNOWN reason differs from its contract")
            atom = atom_map[key[0]][1]
            route = routes[key[0]]
            if status != "UNKNOWN":
                _require(route["route"] != "runtime_unsupported", f"{key}: unsupported evidence channel")
                _require(not route.get("semantic_evidence_gap"),
                         f"{key}: {route.get('semantic_evidence_gap')}")
            required = set(route["selected_evidence"])
            if (status == "UNKNOWN" and route["selected_evidence_route"] is not None
                    and contract.get("selected_evidence_route") is None):
                # Fused UNKNOWN can describe the common requirements without claiming a branch.
                required = set(route["common_evidence"])
                branchless_unknowns.add(key)
            _require(contract.get("dimension") == atom.get("dimension"), f"{key}: dimension differs from specification")
            if key not in dispositions and diagnostic.get("failure_basis") != "source_proven_missing":
                _require(required <= set(contract.get("required_evidence") or []), f"{key}: required evidence was weakened")
            if status != "UNKNOWN":
                _require(not (required & {"audio", "video", "geometry"}), f"{key}: unsupported evidence channel")
            _require(contract["evidence_method"] not in {"offline_codejudge", "human_review", "manual_source_review"},
                     f"{key}: automated release requires independently repeated execution evidence")
            _require(not diagnostic.get("injected") and not contract.get("injected"), f"{key}: injected evidence is diagnostic")
            diagnostics[key] = diagnostic
    _require(set(diagnostics) == expected_cases, "result does not cover every selected case")
    _check_retained_acceptances(directory, files, dispositions)
    repeats = run.get("repeats") or []
    _require(not (expected_cases - dispositions) or len(repeats) >= 2,
             "at least two independent raw judgments required")
    seen_paths, seen_process_paths = set(), set()
    seen_judgments = set() if seen_judgments is None else seen_judgments
    votes = {key: [] for key in expected_cases - dispositions}
    judge_policies = {}
    for repeat in repeats:
        raw_path, process_path = repeat["judgment"], repeat["process"]
        raw_file, process_file = (directory / raw_path).resolve(), (directory / process_path).resolve()
        _require(raw_file not in seen_paths, "duplicate raw judgment path")
        _require(process_file not in seen_process_paths, "duplicate raw process path")
        seen_paths.add(raw_file)
        seen_process_paths.add(process_file)
        process = read(process_path)
        _require(process.get("status") == "completed", "raw judge invocation did not complete")
        actual_model = process.get("actual_model") or process.get("model")
        _require(isinstance(actual_model, str) and actual_model, "raw judge invocation lacks model identity")
        started = process.get("started_at")
        _require(isinstance(started, str) and started and isinstance(process.get("finished_at"), str)
                 and process["finished_at"], "raw judge invocation lacks string timestamps")
        _require(datetime.fromisoformat(process["finished_at"].replace("Z", "+00:00")) >=
                 datetime.fromisoformat(started.replace("Z", "+00:00")), "invalid invocation timestamps")
        accepted = read(raw_path)
        verified = _verify_provider_judgment(directory, files, process_path, process, accepted,
                                             batch="case_keys" in repeat)
        invocation_key = ("invocation", verified["invocation_id"])
        _require(invocation_key not in seen_judgments, "reused judge invocation cannot count as an independent judgment")
        seen_judgments.add(invocation_key)
        response_id = verified["api_response"].get("id")
        if response_id is not None:
            _require(isinstance(response_id, str) and response_id, "invalid provider response identity")
            response_key = ("provider_response", process["endpoint_sha256"], process["model"], response_id)
            _require(response_key not in seen_judgments, "reused provider response cannot count as an independent judgment")
            seen_judgments.add(response_key)
        else:
            # Responses lacking a provider id (streamed or non-streamed) must still carry a distinct
            # canonical envelope digest across slots so SSE comment padding or wire replay cannot cheat.
            envelope_digest = canonical_hash(verified["api_response"])
            wire_key = ("envelope_replay", process["endpoint_sha256"], process["model"], envelope_digest)
            _require(wire_key not in seen_judgments, "reused provider response cannot count as an independent judgment")
            seen_judgments.add(wire_key)
        # Verify transformed (resized/reencoded) wire images actually match their archived screenshots
        _verify_transformed_wire_images(directory, verified, process)
        checks = _repeat_checks(accepted, repeat, verified)
        _require(set(checks) <= set(planned), "raw judgment contains unplanned cases")
        try:
            visibility = visibility_from_prompt(verified["prompt"])
            if visibility is not None:
                for key, check in checks.items():
                    _require(key[0] in atom_map and accepts_sparse_samples(atom_map[key[0]][1], bindings[key].model_dump()),
                             f"{key}: frozen atom or plan binding does not allow sparse samples")
                    sid = check["scenario_id"]
                    _require(sid in runtime, f"runtime scenario missing: {sid}")
                    samples = runtime[sid].get("samples")
                    _require(isinstance(samples, list), f"invalid runtime samples for {sid}")
                    validate_check_visibility(visibility, sid, check, original_count=len(samples))
        except ValueError as error:
            raise ArtifactError(f"{process_path}: {error}") from error
        repeat_number = _repeat_number(repeat, process, verified, checks, planned_indices, read, files)
        selected_checks = expected_cases & set(checks)
        _require(selected_checks, "raw judgment has no selected cases")
        _require(not selected_checks & dispositions, "capability disposition cannot discard raw judge replies")
        for sid in {checks[key]["scenario_id"] for key in selected_checks} & runtime.keys():
            scenario = runtime[sid]
            rows = [row for row in accepted["scenarios"] if isinstance(row, dict) and row.get("id") == sid]
            _require(len(rows) == 1, "missing or duplicate raw error attribution scenario")
            _validate_error_attributions(sid, scenario.get("errors", []),
                                         rows[0].get("runtime_errors", []), "runtime", work=directory)
            _validate_error_attributions(sid, scenario.get("console_errors", []),
                                         rows[0].get("console_error_attributions", []), "console", work=directory)
        attachments = None
        for key in selected_checks:
            check, diagnostic = checks[key], diagnostics[key]
            contract = diagnostic["evidence_contract"]
            _require(actual_model == contract["judge_model"], f"{key}: judge model mismatch")
            policy = verified["judge_policy_sha256"]
            _require(judge_policies.setdefault(key, policy) == policy, f"{key}: repeat judge policy differs")
            allowed = {"PASS", "FAIL"} if strict_certification else {"PASS", "FAIL", "UNKNOWN"}
            _require(check["status"] in allowed, f"{key}: raw judgment is not decisive")
            if check["status"] == "UNKNOWN":
                _require(isinstance(check.get("unknown_reason"), str) and check["unknown_reason"].strip(),
                         f"{key}: raw UNKNOWN requires a reason")
            _require(check["scenario_id"] == planned[key], f"{key}: raw judgment uses a different planned scenario")
            scenario = runtime.get(check["scenario_id"])
            _require(scenario is not None, f"{key}: runtime scenario missing")
            refs = check.get("evidence_refs") or []
            if check["status"] != "UNKNOWN":
                _require(refs, f"{key}: raw judgment has no evidence")
            if any(ref.get("kind") == "source" for ref in refs if isinstance(ref, dict)):
                _require("request.json" in files, "source lookup request not hash-bound")
            resolved = _runtime_refs(refs, scenario, directory,
                                     allow_navigation=bindings[key].trigger_phase == "navigation")
            validate_atomic_evidence(atom_map[key[0]][1], check, resolved,
                                     binding=bindings[key], runtime=scenario, work=directory)
            for ref, event in resolved:
                if ref["kind"] == "image":
                    path = event["screenshot"]
                    _require(path in files, "referenced screenshot not hash-bound")
                    if attachments is None:
                        attachments = _attached_screenshots(verified["prompt"], process)
                    _require(files[path] == attachments.get(path),
                             "referenced screenshot differs from judge request attachment")
                if ref["kind"] == "source":
                    _require("source/" + ref["path"] in files, "referenced source not hash-bound")
            required = set(contract.get("required_evidence") or [])
            if check["status"] != "UNKNOWN" and check.get("failure_basis") != "source_proven_missing":
                if key in branchless_unknowns:
                    route = routes[key[0]]
                    required.update(route["selected_evidence"])
                    _require(route["route"] != "runtime_unsupported" and not required & {"audio", "video", "geometry"},
                             f"{key}: unsupported evidence channel")
                    _require(not route.get("semantic_evidence_gap"), f"{key}: {route.get('semantic_evidence_gap')}")
                _require(required <= {ref["kind"] for ref in refs}, f"{key}: required observation absent")
            votes[key].append((repeat_number, check))
    consensus, case_results = {}, []
    for key, originals in votes.items():
        _require(len(originals) >= 2, f"{key}: at least two independent raw judgments required for every selected case")
        numbered = {number for number, _ in originals if number is not None}
        _require(len(numbered) == sum(number is not None for number, _ in originals),
                 f"{key}: duplicate original repeat number")
        if len(numbered) == len(originals):
            originals.sort(key=lambda vote: vote[0])
        values = [check["status"] for _, check in originals]
        stable = len(set(values)) == 1
        if strict_certification:
            _require(stable, f"{key}: repeat flip requires UNKNOWN")
        if stable:
            consensus[key] = values[0]
            winning_original = originals[0][1]
        elif len(values) >= 3:
            # 3rd-slot tie-break arbitration: accept strict majority (PASS, FAIL, or UNKNOWN)
            # matching scene_repeat._majority(), while 2-slot splits remain UNKNOWN/repeat_disagreement.
            counts: dict[str, int] = {}
            for v in values:
                if v in {"PASS", "FAIL", "UNKNOWN"}:
                    counts[v] = counts.get(v, 0) + 1
            maj = next((v for v, c in counts.items() if c * 2 > len(values)), None)
            consensus[key] = maj or "UNKNOWN"
            winning_original = (
                next(chk for _, chk in originals if chk["status"] == maj)
                if maj is not None else originals[0][1]
            )
            arbitrated_majority = maj is not None
        else:
            consensus[key] = "UNKNOWN"
            winning_original = originals[0][1]
            arbitrated_majority = False
        if stable:
            arbitrated_majority = False
        _require(consensus[key] == diagnostics[key]["status"], f"{key}: published verdict differs from repeats")
        diagnostic = diagnostics[key]
        if consensus[key] == "UNKNOWN" and not stable and not arbitrated_majority and diagnostic["evidence_refs"] == []:
            # Production fusion clears single-vote evidence after a verified disagreement.
            # Every original vote and reference has still passed the checks above.
            _require(diagnostic.get("unknown_reason") == "repeat_disagreement",
                     f"{key}: fused disagreement requires repeat_disagreement")
            for field in ("failure_basis", "missing_feature_evidence"):
                _require(diagnostic.get(field) is None,
                         f"{key}: fused disagreement cannot retain {field}")
        else:
            # Stable / majority-arbitrated results and legacy fusion retain the winning original judgment's evidence.
            published = [{k: v for k, v in ref.items() if k != "scenario_id"}
                         for ref in diagnostic["evidence_refs"]]
            _require(published == (winning_original.get("evidence_refs") or []),
                     f"{key}: published references differ from original judgment")
            for field in ("failure_basis", "missing_feature_evidence"):
                _require(diagnostic.get(field) == winning_original.get(field),
                         f"{key}: published {field} differs from original judgment")
        case_results.append({"atom_id": key[0], "case_id": key[1],
                             "processing_completed": True, "judgment_completed": True,
                             "verdict": consensus[key], "repeats": len(values), "verdicts": values,
                             "prerequisites": [{"atom_id": aid, "case_id": case} for aid, case in prerequisites[key]],
                             "stable": stable, "arbitrated": arbitrated_majority, "unknown_reason": (
                                 "repeat_disagreement" if (not stable and not arbitrated_majority)
                                 else diagnostics[key].get("unknown_reason"))})
    for key in dispositions:
        route = routes[key[0]]
        consensus[key] = "UNKNOWN"
        case_results.append({
            "atom_id": key[0], "case_id": key[1], "processing_completed": True,
            "judgment_completed": False, "verdict": "UNKNOWN", "repeats": 0, "verdicts": [],
            "prerequisites": [{"atom_id": aid, "case_id": case} for aid, case in prerequisites.get(key, [])],
            "stable": None, "unknown_reason": "capability_unavailable",
            "disposition": {"kind": "capability_unavailable", **expected_identity,
                            "route": route["route"], "route_sha256": canonical_hash(route),
                            "capability_sha256": code_hashes["app/services/evidence_routing.py"],
                            "selected_evidence_route": route["selected_evidence_route"],
                            "selected_evidence": route["selected_evidence"],
                            "unsupported_evidence": sorted(set(route["selected_evidence"]) & UNSUPPORTED_RUNTIME_KINDS)},
        })
    repeat_counts = {len(values) for values in votes.values()}
    if strict_certification:
        _require(len(repeat_counts) == 1, "raw judgments must provide equal repeat counts for every selected case")
    # Independent single-case replies may carry prerequisites in other invocations.
    # Require their fully verified, stable PASS across this same archived run.
    if strict_certification:
        for key in expected_cases:
            _require(all(consensus[p] == "PASS" for p in prerequisites[key]),
                     f"{key}: necessary prerequisite did not pass consistently")
    if model is not None:
        _require(run.get("model") == model, "candidate product model mismatch")
    statuses = {aid: _and_status([consensus[aid, case] for case in _case_ids(atom_map[aid][1])])
                for aid in selected}
    return {"run_id": run["id"], "statuses": statuses, "source_sha256": source_sha,
            "source_file_hashes": source_hashes, "model": run.get("model"),
            "processing_completed": True, "judgment_completed": not dispositions,
            "repeats": next(iter(repeat_counts)) if len(repeat_counts) == 1 else None if votes else 0,
            "cases": sorted(case_results, key=lambda row: (row["atom_id"], row["case_id"])),
            "judge_models": sorted({d["evidence_contract"]["judge_model"] for key, d in diagnostics.items()
                                    if key not in dispositions}),
            "judge_policies": {aid: {case: judge_policies[aid, case] for case in sorted(_case_ids(atom_map[aid][1]))
                                     if (aid, case) in judge_policies}
                               for aid in sorted(selected)}}


def _verify_strict_release_artifacts(document, base, sota_model, *, trusted_task_scope_sha256=None):
    """Return artifact-backed scope readiness. Never infer task completion from a pilot."""
    base = Path(base).resolve()
    checkpoints = (document.get("artifacts") or {}).get("checkpoints") or []
    _require(checkpoints, "artifacts:checkpoint_artifacts_missing")
    scope = document.get("scope") or {}
    selected_cps = scope.get("checkpoints") or [row["checkpoint"] for row in checkpoints]
    _require(len(set(selected_cps)) == len(selected_cps), "scope checkpoints duplicated")
    _require(set(selected_cps) == {row["checkpoint"] for row in checkpoints}, "scope/checkpoint artifacts mismatch")
    _require(len(checkpoints) == len(selected_cps), "duplicate checkpoint artifacts")
    selected_ids = set(scope.get("atom_ids") or [])
    seen_atoms, all_atoms, reasons, checked = set(), set(), [], []
    seen_judgments = set()
    for bundle in checkpoints:
        cp = bundle["checkpoint"]
        try:
            spec = _json(bundle.get("specification"), base)
            validate_rubric_specification(spec)
            _require(spec["input"]["checkpoint"] == cp and spec["detailed_rubrics"]["checkpoint"] == cp,
                     "specification/checkpoint mismatch")
            atoms = _atoms(spec)
            _require(atoms, "empty specification")
            all_atoms.update(atoms)
            selected = set(atoms) & selected_ids if selected_ids else set(atoms)
            _require(selected, "checkpoint has no selected atoms")
            seen_atoms.update(selected)
            review = verify(_json(bundle.get("rubric_review"), base), spec)
            _require(review.task_id == document.get("task"), "semantic review task mismatch")
            _require(not review.findings and not review.untested_branches, "semantic conflicts or untested branches remain")
            covered = {aid for req in review.requirements if req.disposition == "covered" for aid in req.atom_ids}
            _require(selected <= covered, "semantic review does not cover selected atoms")
            _require(not any(req.disposition == "unresolved" for req in review.requirements), "unresolved semantic requirements")
            sources = bundle.get("source_documents") or {}
            for source in review.source_coverage:
                _require(source.status == "reviewed" and source.sha256, "semantic source is not completely reviewed")
                path = _load(sources.get(source.source_id), base)
                _require(file_sha256(path) == source.sha256, "semantic source identity mismatch")
                text = path.read_text(encoding="utf-8-sig")
                for requirement in review.requirements:
                    if requirement.source_id == source.source_id:
                        _require(requirement.source_quote in text, "semantic source quote is absent from archived source")
            evaluation = (_json(bundle["evaluation_plan"], base) if bundle.get("evaluation_plan")
                          else plan_specification(spec, bundle["specification"]["sha256"]))
            routes = verified_plan_rows(spec, evaluation)
            candidate = _verify_run(bundle.get("candidate"), base, spec, selected, routes, sota_model,
                                    seen_judgments=seen_judgments)
            validation = _json(bundle.get("validation"), base)
            _require(validation.get("schema") == "evaluation-validation/v1", "validation artifact schema mismatch")
            _require(validation.get("model") == sota_model, "validation product model mismatch")
            channels = {"static_source": "static", "native_visual": "visual", "runtime_state": "runtime"}
            actual = Counter(channels[routes[aid]["route"]] for aid in selected)
            cases = Counter(channels[routes[aid]["route"]]
                            for aid in selected for _ in _case_ids(atoms[aid][1]))
            for channel in ("static", "visual", "runtime"):
                row = (validation.get("channels") or {}).get(channel)
                _require(isinstance(row, dict), f"validation lacks {channel} channel")
                _require(row.get("atoms") == actual[channel], f"validation {channel} atom count differs from raw evidence")
                _require(row.get("missing_judgments") == 0, f"validation {channel} has missing judgments")
                if actual[channel]:
                    _require(row.get("stability") == 1.0, f"validation {channel} stability differs from raw repeats")
                    _require(row.get("expected_judgments") == cases[channel] * candidate["repeats"],
                             f"validation {channel} repeat count differs from raw evidence")
            controls = bundle.get("controls") or {}
            positive = controls.get("positive_control")
            negatives = controls.get("negative_controls") or []
            _require(positive and negatives, "positive and negative executed controls are required")
            negative_coverage = set()
            for control, positive_role in [(positive, True), *[(r, False) for r in negatives]]:
                expected = control.get("expected") or {}
                _require(control.get("reviewed_by") and control.get("reason"), "control requires identified review and rationale")
                control_atoms = selected if positive_role else selected & set(expected)
                _require(control_atoms, "control has no selected claims")
                _require(set(expected) == control_atoms and set(expected.values()) <= {"PASS", "FAIL"},
                         "control expected verdicts do not cover its claimed scope")
                if positive_role:
                    _require(set(expected.values()) == {"PASS"}, "positive control must expect every selected atom to PASS")
                else:
                    _require("FAIL" in expected.values(), "negative control requires at least one FAIL target")
                observed = _verify_run(control, base, spec, control_atoms, routes, seen_judgments=seen_judgments)
                _require(observed["statuses"] == expected, "executed control did not satisfy its expected outcomes")
                _require(observed["judge_models"] == candidate["judge_models"], "control judge differs from candidate judge")
                _require(observed["judge_policies"] == {aid: candidate["judge_policies"][aid] for aid in control_atoms},
                         "control judge policy differs from candidate judge policy")
                if not positive_role:
                    _require(observed["source_sha256"] != candidate["source_sha256"], "negative control source equals candidate")
                    negative_coverage.update(aid for aid, status in expected.items() if status == "FAIL")
            _require(negative_coverage == selected, "negative controls do not cover every selected atom")
            checked.append({"checkpoint": cp, "atoms": sorted(selected), "candidate": candidate,
                            **_parent_scores(spec, candidate, selected)})
        except (OSError, ValueError, TypeError, KeyError, InvalidAttempt) as error:
            reasons.append(f"artifacts:cp{cp}:{error}")
    if selected_ids and selected_ids != seen_atoms:
        reasons.append("artifacts:scope_contains_unknown_or_unverified_atoms")
    final = document.get("final_checkpoint")
    trusted_scope, task_scope_reasons = _verify_task_scope(document, base, checkpoints, trusted_task_scope_sha256)
    full_task = (trusted_scope and type(final) is int and final >= 1 and set(selected_cps) == set(range(1, final + 1))
                 and seen_atoms == all_atoms and (not selected_ids or selected_ids == all_atoms))
    return {"ready": bool(checked) and not reasons, "full_task": full_task,
            "failed_reasons": reasons, "task_scope_reasons": task_scope_reasons, "checkpoints": checked,
            "scope": {"kind": scope.get("kind", "pilot"), "checkpoints": sorted(selected_cps), "atom_ids": sorted(seen_atoms)}}


def _exclude_unmet_prerequisites(cases, scoring_cases):
    """Quarantine score effects transitively; leave every provider judgment intact."""
    exclusions = []
    while True:
        changed = False
        for row in cases:
            key = row["atom_id"], row["case_id"]
            unmet = [{**p, "score_verdict": scoring_cases[p["atom_id"], p["case_id"]]}
                     for p in row["prerequisites"]
                     if scoring_cases[p["atom_id"], p["case_id"]] != "PASS"]
            if scoring_cases[key] != "UNKNOWN" and unmet:
                exclusions.append({"atom_id": key[0], "case_id": key[1],
                                   "original_verdict": scoring_cases[key], "score_verdict": "UNKNOWN",
                                   "reason": {"kind": "unmet_prerequisite", "prerequisites": unmet}})
                scoring_cases[key] = "UNKNOWN"
                changed = True
        if not changed:
            return exclusions


def _ineligible_score_cases(cases, invalid):
    """Unreliable judgments and unavailable prerequisites cannot earn a zero."""
    invalid = set(invalid) | {(row["atom_id"], row["case_id"]) for row in cases
                              if not row["judgment_completed"]}
    while True:
        dependent = {(row["atom_id"], row["case_id"]) for row in cases
                     if any((ref["atom_id"], ref["case_id"]) in invalid
                            for ref in row["prerequisites"])}
        if dependent <= invalid:
            return invalid
        invalid.update(dependent)


def _parent_scores(spec, candidate, selected):
    """Award only confirmed passes, retaining the original verdicts and bounds."""
    parents, selected_parents = [], set()
    detailed = {parent["criterion_id"]: parent for parent in spec["detailed_rubrics"]["rubrics"]}
    tracks = criterion_tracks(spec["input"]["rubrics"], spec)
    for original in spec["input"]["rubrics"]:
        parent = detailed.get(original["id"], {})
        ids = {atom["id"] for atom in parent.get("atoms", [])}
        has_unresolved = bool(parent.get("unresolved"))
        complete = bool(ids) and ids <= selected and not has_unresolved
        values = [candidate["statuses"].get(aid, "UNKNOWN") for aid in ids]
        if has_unresolved:
            values.append("UNKNOWN")
        verdict = _and_status(values)
        if ids & selected:
            selected_parents.add(original["id"])
        cases = [row for row in candidate.get("cases", []) if row["atom_id"] in ids]
        judged = (complete and {row["atom_id"] for row in cases} == ids
                  and all(row["judgment_completed"] for row in cases))
        parents.append({"criterion_id": original["id"], "weight": effective_weight(original.get("weight")),
                        "rubric_track": tracks[original["id"]],
                        "verdict": verdict, "processing_completed": complete, "judgments_completed": judged,
                        "score_eligible": not has_unresolved and not (
                            ids & set(candidate.get("ineligible_score_atoms", []))),
                        "unresolved": has_unresolved,
                        "missing_decomposition": original["id"] not in detailed,
                        "missing_atom_ids": sorted(ids - selected),
                        "score_lower": int(verdict == "PASS"),
                        "score_upper": int(verdict != "FAIL")})
    statistics = score_tracks(parents)
    combined = statistics["combined"]
    _require(combined["total_weight"] > 0, "score has no positive parent weights")
    return {"parents": parents,
            **{key: combined[key] for key in ("score", "score_lower", "score_upper", "score_exact",
                                            "score_available", "grading_policy")},
            "score_scope_complete": combined["processing_completed"], "score_tracks": statistics,
            "score_scope": "original_parent_rubrics",
            "scoped_parent_scores": [row for row in parents if row["criterion_id"] in selected_parents]}


def _verify_empty_hidden_scope(row, reference):
    _require(isinstance(row, dict) and row.get("parent_ids") == [] and row.get("atom_ids") == []
             and row.get("specification_sha256") is None and row.get("input_sha256") is None,
             "task inventory differs from empty hidden table")
    if "empty_authoring_sha256" in row:
        _require(row["empty_authoring_sha256"] == reference["sha256"],
                 "task inventory differs from empty hidden authoring identity")


def _practical_task_scope(document, base, checkpoints, selected):
    """Check declared original scope, without a second approval/pinned-review ceremony."""
    if (document.get("scope") or {}).get("kind") != "task":
        return False, ["scope:pilot_or_undeclared_task_scope"]
    try:
        final = document.get("final_checkpoint")
        _require(type(final) is int and final >= 1, "final checkpoint is invalid")
        _require({row["checkpoint"] for row in checkpoints} == set(range(1, final + 1)),
                 "task artifacts omit declared checkpoints")
        inventory_ref = (document.get("artifacts") or {}).get("task_scope")
        inventory = _json(inventory_ref, base) if inventory_ref else None
        if inventory is not None:
            _require(inventory.get("task") == document.get("task"), "task inventory identity differs")
            inventory_rows = inventory["checkpoints"]
            _require(len(inventory_rows) == final and
                     {r["checkpoint"] for r in inventory_rows} == set(range(1, final + 1)),
                     "task inventory omits declared checkpoints")
        for bundle in checkpoints:
            parts = bundle.get("tracks", {"public": bundle})
            for track, part in parts.items():
                row = None
                if inventory is not None:
                    row = next(r for r in inventory_rows if r["checkpoint"] == bundle["checkpoint"])
                    if "tracks" in bundle:
                        row = row["tracks"][track]
                    _require(isinstance(row, dict), "task inventory track must be an object")
                if "empty_authoring" in part:
                    if row is not None:
                        _verify_empty_hidden_scope(row, part["empty_authoring"])
                    continue  # The reader verifies its frozen empty table and public bindings.
                spec = _json(part["specification"], base)
                parents = {p["criterion_id"] for p in spec["detailed_rubrics"]["rubrics"]}
                _require(parents == {p["id"] for p in spec["input"]["rubrics"]},
                         "task scope omits original parent rubrics")
                _require(set(_atoms(spec)) <= selected, "task scope omits declared atoms")
                if row is not None:
                    _require(row.get("specification_sha256") == part["specification"]["sha256"] and
                             row.get("input_sha256") == canonical_hash(spec["input"]),
                             "task inventory differs from specification")
                    _require(set(row["parent_ids"]) == parents and set(row["atom_ids"]) == set(_atoms(spec)),
                             "task inventory differs from original parent/atom scope")
    except (OSError, ValueError, TypeError, KeyError, StopIteration) as error:
        return False, [f"scope:{error}"]
    return True, []


def _verify_practical_track_artifacts(document, base, sota_model):
    """Verify separate frozen tracks through the existing run/evidence reader."""
    checkpoints = document["artifacts"]["checkpoints"]
    final = document.get("final_checkpoint")
    _require(type(final) is int and final >= 1, "dual-track release requires a declared final checkpoint")
    public_hashes, bundles = {}, {}
    for bundle in checkpoints:
        cp = bundle["checkpoint"]
        _require(type(cp) is int and 1 <= cp <= final and cp not in bundles, "invalid or duplicate checkpoint")
        parts = bundle.get("tracks", {"public": bundle})
        _require(isinstance(parts, dict) and "public" in parts and set(parts) <= {"public", "hidden"},
                 "checkpoint tracks require public and optional final hidden")
        _require(cp == final or "hidden" not in parts, "hidden applies only at the declared final checkpoint")
        _require(isinstance(parts["public"], dict), "public bundle must be an object")
        spec = _json(parts["public"].get("specification"), base)
        public_hashes[str(cp)] = canonical_hash(spec)
        bundles[cp] = parts
    scope = document.get("scope") or {}
    selected_cps = scope.get("checkpoints") or list(bundles)
    _require(len(set(selected_cps)) == len(selected_cps) and set(selected_cps) == set(bundles),
             "scope/checkpoint artifacts mismatch or duplicated")
    selected_ids = set(scope.get("atom_ids") or [])
    seen_atoms, seen_judgments = set(), set()
    checked, reasons, notes, issues = [], [], [], []
    for cp, parts in bundles.items():
        try:
            rows, all_parents, all_atoms = {}, set(), set()
            missing_hidden = cp == final and "hidden" not in parts
            if missing_hidden:
                reasons.append(f"artifacts:cp{cp}:hidden:declared final hidden table or empty_authoring missing")
            for track, part in parts.items():
                _require(isinstance(part, dict) and "tracks" not in part, f"{track} bundle must be a single-track object")
                if "checkpoint" in part:
                    _require(part["checkpoint"] == cp, f"{track} bundle/checkpoint mismatch")
                if "empty_authoring" in part:
                    _require(track == "hidden" and set(part) == {"empty_authoring"},
                             "empty_authoring must be the sole hidden bundle field")
                    empty = _json(part["empty_authoring"], base)
                    _require(isinstance(empty, dict) and isinstance(empty.get("draft"), dict),
                             "hidden empty_authoring must contain a frozen draft object")
                    _require(empty.get("module") == "hidden_atomic_authoring"
                             and empty.get("status") == "AUDITED_EMPTY_HIDDEN"
                             and empty.get("task_id") == document.get("task")
                             and empty.get("rubric_track") == "hidden"
                             and empty.get("specification_sha256") is None
                             and (empty.get("draft") or {}).get("parents") == []
                             and (empty.get("draft") or {}).get("detailed_rubrics") is None,
                             "hidden empty_authoring is not a frozen empty table for this task")
                    _require(empty.get("authoring_sha256") == canonical_hash(
                        {key: value for key, value in empty.items() if key != "authoring_sha256"}),
                        "hidden empty_authoring identity mismatch")
                    binding = empty.get("public_specification_hashes") or {}
                    _require(isinstance(binding, dict) and all(
                        binding.get(key) == value for key, value in public_hashes.items()),
                        "hidden public specification bindings differ")
                    inventory_ref = document["artifacts"].get("task_scope")
                    if inventory_ref:
                        inventory = _json(inventory_ref, base)
                        _require(isinstance(inventory, dict) and isinstance(inventory.get("checkpoints"), list),
                                 "task inventory checkpoint list is invalid")
                        declared = [row for row in inventory["checkpoints"]
                                    if isinstance(row, dict) and row.get("checkpoint") == cp]
                        _require(len(declared) == 1, "task inventory differs from empty hidden checkpoint")
                        _verify_empty_hidden_scope(declared[0]["tracks"]["hidden"], part["empty_authoring"])
                    notes.append({"checkpoint": cp, "rubric_track": track, "kind": "empty_hidden",
                                  "status": "verified", "artifact": part["empty_authoring"]})
                    continue
                spec = _json(part.get("specification"), base)
                validate_rubric_specification({**spec, "review_mode": "advisory"})
                _require(spec["input"]["checkpoint"] == cp and spec["detailed_rubrics"]["checkpoint"] == cp,
                         f"{track} specification/checkpoint mismatch")
                tracks = criterion_tracks(spec["input"]["rubrics"], spec)
                _require(set(tracks.values()) == {track}, f"{track} bundle contains another rubric track")
                if track == "hidden":
                    binding = spec.get("public_specification_hashes") or {}
                    _require(isinstance(binding, dict) and all(
                        binding.get(key) == value for key, value in public_hashes.items()),
                        "hidden public specification bindings differ")
                parents, atoms = set(tracks), set(_atoms(spec))
                _require(not parents & all_parents and not atoms & all_atoms,
                         "public and hidden contain duplicate parent or atom IDs")
                all_parents.update(parents)
                all_atoms.update(atoms)
                rows[track] = {
                    "atoms": [], "candidate": {"cases": []}, "scoring_statuses": {},
                    "score_exclusions": [], "usable_signal": False,
                    **_parent_scores(spec, {"statuses": {}, "cases": []}, set())}
                track_selected = atoms & selected_ids if selected_ids else atoms
                if not track_selected:
                    continue
                single = {**document,
                          "scope": {"kind": "pilot", "checkpoints": [cp], "atom_ids": sorted(track_selected)},
                          "artifacts": {"checkpoints": [{**part, "checkpoint": cp}]}}
                result = _verify_practical_release_artifacts(
                    single, base, sota_model, _seen_judgments=seen_judgments)
                reasons.extend(f"{reason}:track={track}" for reason in result["failed_reasons"])
                notes.extend({**note, "rubric_track": track} for note in result["quality_notes"])
                issues.extend({**issue, "rubric_track": track} for issue in result["evaluation_issues"])
                seen_atoms.update(result["scope"]["atom_ids"])
                if result["checkpoints"]:
                    rows[track] = result["checkpoints"][0]
            candidates = [row["candidate"] for row in rows.values() if row["candidate"].get("source_file_hashes")]
            _require(all(candidate["source_file_hashes"] == candidates[0]["source_file_hashes"]
                         and candidate["model"] == candidates[0]["model"] for candidate in candidates),
                     "public and hidden candidate source/model identities differ")
            parents = [parent for row in rows.values() for parent in row["parents"]]
            statistics = score_tracks(parents)
            if missing_hidden:
                # An absent table has no known denominator; it is not an empty rubric table.
                for name in ("hidden", "combined"):
                    statistics[name].update(
                        applicable=True, score=None, score_lower=0.0, score_upper=1.0,
                        score_bounds={"lower": 0.0, "upper": 1.0}, score_exact=False,
                        score_available=False,
                        processing_completed=False, judgments_completed=False, missing_track=True,
                        declared=None, total_weight=None, unknown_weight=None, status="MISSING_TABLE",
                        coverage=None, unknown=None)
            combined = statistics["combined"]
            checked.append({
                "checkpoint": cp, "atoms": sorted({aid for row in rows.values() for aid in row["atoms"]}),
                "candidate": {"cases": [case for row in rows.values() for case in row["candidate"]["cases"]],
                              "runs_by_track": {track: row["candidate"] for track, row in rows.items()},
                              **({key: candidates[0][key] for key in ("model", "source_sha256", "source_file_hashes")}
                                 if candidates else {})},
                "scoring_statuses": {aid: value for row in rows.values() for aid, value in row["scoring_statuses"].items()},
                "score_exclusions": [exclusion for row in rows.values() for exclusion in row["score_exclusions"]],
                "parents": parents, "score_tracks": statistics,
                "usable_signal": any(row["usable_signal"] for row in rows.values()),
                "score_scope": "original_parent_rubrics",
                "scoped_parent_scores": [parent for row in rows.values() for parent in row["scoped_parent_scores"]],
                "score_scope_complete": combined["processing_completed"],
                **{key: combined[key] for key in ("score", "score_lower", "score_upper", "score_exact",
                                                "score_available", "grading_policy")},
            })
        except (OSError, ValueError, TypeError, KeyError, InvalidAttempt) as error:
            reasons.append(f"artifacts:cp{cp}:{error}")
    if selected_ids and selected_ids != seen_atoms:
        reasons.append("artifacts:scope_contains_unknown_or_unverified_atoms")
    full_task, scope_reasons = _practical_task_scope(document, base, checkpoints, seen_atoms)
    if final not in bundles or "hidden" not in bundles[final]:
        full_task = False
        scope_reasons.append("scope:final_hidden_table_or_empty_authoring_missing")
    return {"ready": bool(checked) and not reasons, "full_task": full_task,
            "failed_reasons": reasons, "task_scope_reasons": scope_reasons, "checkpoints": checked,
            "quality_notes": notes, "evaluation_issues": issues,
            "scope": {"kind": scope.get("kind", "pilot"), "checkpoints": sorted(selected_cps),
                      "atom_ids": sorted(seen_atoms)}}


def _verify_practical_release_artifacts(document, base, sota_model, *, _seen_judgments=None):
    base = Path(base).resolve()
    checkpoints = (document.get("artifacts") or {}).get("checkpoints") or []
    _require(checkpoints, "artifacts:checkpoint_artifacts_missing")
    if any("tracks" in bundle for bundle in checkpoints):
        return _verify_practical_track_artifacts(document, base, sota_model)
    scope = document.get("scope") or {}
    selected_cps = scope.get("checkpoints") or [row["checkpoint"] for row in checkpoints]
    _require(len(set(selected_cps)) == len(selected_cps) == len(checkpoints) and
             set(selected_cps) == {row["checkpoint"] for row in checkpoints},
             "scope/checkpoint artifacts mismatch or duplicated")
    selected_ids = set(scope.get("atom_ids") or [])
    seen_atoms = set()
    seen_judgments = set() if _seen_judgments is None else _seen_judgments
    checked, reasons, notes, issues = [], [], [], []
    known_errors = document.get("known_judgment_errors") or []
    issues.extend({"kind": "known_judgment_error", "report": error} for error in known_errors)
    for bundle in checkpoints:
        cp = bundle["checkpoint"]
        try:
            spec = _json(bundle.get("specification"), base)
            # Structural validation still runs. Existing semantic findings are advisory;
            # the original specification and its hash remain unchanged.
            validate_rubric_specification({**spec, "review_mode": "advisory"})
            _require(spec["input"]["checkpoint"] == cp and spec["detailed_rubrics"]["checkpoint"] == cp,
                     "specification/checkpoint mismatch")
            atoms = _atoms(spec)
            selected = set(atoms) & selected_ids if selected_ids else set(atoms)
            _require(selected, "checkpoint has no selected atoms")
            seen_atoms.update(selected)
            evaluation = (_json(bundle["evaluation_plan"], base) if bundle.get("evaluation_plan")
                          else plan_specification(spec, bundle["specification"]["sha256"]))
            routes = verified_plan_rows(spec, evaluation)
            candidate = _verify_run(bundle.get("candidate"), base, spec, selected, routes, sota_model,
                                    seen_judgments=seen_judgments, strict_certification=False)
            # An identified misjudgment cannot contribute a binary score. Keep the
            # original verdict and quarantine only its scoring effect, not the task.
            scoring_cases = {(row["atom_id"], row["case_id"]): row["verdict"] for row in candidate["cases"]}
            exclusions, invalid_cases = [], set()
            for error in known_errors:
                if (not isinstance(error, dict) or error.get("atom_id") not in selected
                        or error.get("checkpoint", cp) != cp
                        or error.get("run_id", candidate["run_id"]) != candidate["run_id"]):
                    continue
                for key, status in scoring_cases.items():
                    if key[0] == error["atom_id"] and error.get("case_id", key[1]) == key[1]:
                        invalid_cases.add(key)
                        exclusions.append({"atom_id": key[0], "case_id": key[1], "original_verdict": status,
                                           "score_verdict": "UNKNOWN", "reason": error})
                        scoring_cases[key] = "UNKNOWN"
            dependency_exclusions = _exclude_unmet_prerequisites(candidate["cases"], scoring_cases)
            invalid_cases = _ineligible_score_cases(candidate["cases"], invalid_cases)
            exclusions.extend(dependency_exclusions)
            issues.extend({"checkpoint": cp, "kind": "unmet_prerequisite", **row}
                          for row in dependency_exclusions)
            scoring_statuses = {aid: _and_status([scoring_cases[aid, case] for case in _case_ids(atoms[aid][1])])
                                for aid in selected}
            checked.append({"checkpoint": cp, "atoms": sorted(selected), "candidate": candidate,
                            "scoring_statuses": scoring_statuses, "score_exclusions": exclusions,
                            "usable_signal": any(value in {"PASS", "FAIL"} for value in scoring_statuses.values()),
                            **_parent_scores(spec, {
                                "statuses": scoring_statuses, "cases": candidate["cases"],
                                "ineligible_score_atoms": [aid for aid, _ in invalid_cases],
                            }, selected)})
            audit = spec.get("joint_audit") or spec.get("semantic_review")
            if audit and (spec.get("joint_audit") or any(row.get("issues") for row in audit.get("rubrics", []))):
                notes.append({"checkpoint": cp, "kind": "specification_audit", "status": "reported", "report": audit})
            # These reports inform quality and calibration, not whether a real judgment
            # may be scored. Missing or malformed optional reports stay visible.
            for name in ("rubric_review", "validation"):
                if not bundle.get(name):
                    notes.append({"checkpoint": cp, "kind": name, "status": "not_provided"})
                    continue
                try:
                    report = _json(bundle[name], base)
                    notes.append({"checkpoint": cp, "kind": name, "status": "reported", "report": report})
                except (OSError, ValueError, TypeError, KeyError) as error:
                    notes.append({"checkpoint": cp, "kind": name, "status": "invalid", "reason": str(error)})
            controls = bundle.get("controls")
            controls = {} if controls is None else controls
            control_runs = []
            if not isinstance(controls, dict):
                notes.append({"checkpoint": cp, "kind": "controls", "status": "invalid",
                              "reason": "controls must be an object"})
            else:
                positive, negatives = controls.get("positive_control"), controls.get("negative_controls")
                if positive is not None:
                    control_runs.append(positive)
                if negatives is not None and not isinstance(negatives, list):
                    notes.append({"checkpoint": cp, "kind": "controls", "status": "invalid",
                                  "reason": "negative_controls must be a list"})
                else:
                    control_runs.extend(negatives or [])
                if positive is None and (negatives is None or negatives == []):
                    notes.append({"checkpoint": cp, "kind": "controls", "status": "not_provided"})
            for control in control_runs:
                try:
                    _require(isinstance(control, dict), "control must be an object")
                    expected = control.get("expected") or {}
                    _require(isinstance(expected, dict), "control expected verdicts must be an object")
                    control_atoms = selected & set(expected)
                    _require(control_atoms, "control has no selected claims")
                    control_seen = set(seen_judgments)
                    observed = _verify_run(control, base, spec, control_atoms, routes,
                                           seen_judgments=control_seen, strict_certification=False)
                    seen_judgments.update(control_seen)
                    control_cases = {(row["atom_id"], row["case_id"]): row["verdict"] for row in observed["cases"]}
                    control_exclusions = _exclude_unmet_prerequisites(observed["cases"], control_cases)
                    control_statuses = {
                        aid: _and_status([control_cases[aid, case] for case in _case_ids(atoms[aid][1])])
                        for aid in control_atoms}
                    mismatches = {aid: {"expected": expected[aid], "observed": control_statuses[aid]}
                                  for aid in control_atoms if expected[aid] != control_statuses[aid]}
                    notes.append({"checkpoint": cp, "kind": "control", "id": control.get("id"),
                                  "status": "disagreement" if mismatches else "matched", "mismatches": mismatches,
                                  "expected": expected, "observed": control_statuses, "cases": observed["cases"],
                                  "provider_statuses": observed["statuses"], "score_exclusions": control_exclusions,
                                  "judge_policy_matches_candidate": (observed["judge_policies"] == {
                                      aid: candidate["judge_policies"][aid] for aid in control_atoms}
                                      if observed["judge_models"] else None)})
                    if mismatches:
                        issues.append({"checkpoint": cp, "kind": "control_disagreement",
                                       "id": control.get("id"), "mismatches": mismatches})
                except (OSError, ValueError, TypeError, KeyError, InvalidAttempt) as error:
                    notes.append({"checkpoint": cp, "kind": "control", "status": "invalid", "reason": str(error)})
        except (OSError, ValueError, TypeError, KeyError, InvalidAttempt) as error:
            reasons.append(f"artifacts:cp{cp}:{error}")
    if selected_ids and selected_ids != seen_atoms:
        reasons.append("artifacts:scope_contains_unknown_or_unverified_atoms")
    full_task, scope_reasons = _practical_task_scope(document, base, checkpoints, seen_atoms)
    return {"ready": bool(checked) and not reasons, "full_task": full_task, "failed_reasons": reasons,
            "task_scope_reasons": scope_reasons, "checkpoints": checked, "quality_notes": notes,
            "evaluation_issues": issues,
            "scope": {"kind": scope.get("kind", "pilot"), "checkpoints": sorted(selected_cps),
                      "atom_ids": sorted(seen_atoms)}}


def verify_release_artifacts(document, base, sota_model, *, trusted_task_scope_sha256=None,
                             strict_certification=False):
    """Read formal archived runs; legacy diagnostic specs retain their own entry point.

    Practical policy keeps provenance and completed independent judgments mandatory
    for supported evidence. Frozen unsupported modalities may have verified processing
    dispositions; these are never judge calls or repeatability observations.
    Review packets and controls are optional reports. Explicit known_judgment_errors
    can name run_id/checkpoint/atom_id/case_id; only matching candidate score effects
    are quarantined, while original verdicts and control disagreements remain visible.
    """
    if strict_certification:
        return _verify_strict_release_artifacts(document, base, sota_model,
                                                trusted_task_scope_sha256=trusted_task_scope_sha256)
    return _verify_practical_release_artifacts(document, base, sota_model)

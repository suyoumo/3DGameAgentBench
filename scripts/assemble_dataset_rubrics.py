"""Assemble exact, reviewed Golden20 sources without reconstructing atomic contracts."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_decomposition.schema import DecompositionRequest, RubricBreakdown
from app.services.rubric_specification import specification_hash, validate_rubric_specification
from scripts.resolve_dataset_rubrics import Sources, indexed, require, selected_request, standard_parents, write_json

DEFAULT_ASSIGNMENT = "Golden20执行/分工包/2组/分组清单.json"


class References:
    """Locate an explicitly selected hash, never choose a version by filename/date."""

    def __init__(self, sources):
        self.sources = sources
        self.copies = defaultdict(list)
        self.cache = {}
        self.hash_paths = None
        root = sources.root / "Golden20执行"
        for pattern in ("复核更新/*/manifest.json", "复核更新/*/*REF-MAP.json",
                        "源审更新/*/source-copy-map.json"):
            for path in sorted(root.glob(pattern)):
                _, _, manifest, manifest_ref = sources.read(path)
                for row in manifest.get("files", []):
                    original = row.get("original_ref", {
                        "file": row.get("original_file"), "sha256": row.get("sha256")})
                    if original.get("file") and original.get("sha256") == row.get("sha256"):
                        self.copies[original["sha256"]].append(
                            (path.parent / row["file"], manifest_ref))
                for row in manifest.get("reviews", []):
                    original, staged = row["original_ref"], row["staged_ref"]
                    if original["sha256"] == staged["sha256"]:
                        self.copies[original["sha256"]].append(
                            (path.parent / Path(staged["file"]).name, manifest_ref))

    def read(self, declared):
        digest = declared["sha256"]
        if digest in self.cache:
            value, ref = self.cache[digest]
            return value, {**ref, "original_reference": declared}
        candidates = []
        try:
            path, _ = self.sources.path(declared["file"])
            candidates.append((path, None))
        except ValueError:
            pass
        candidates.extend(self.copies[digest])
        for path, manifest in candidates:
            if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == digest:
                _, _, value, ref = self.sources.read(path, expected_hash=digest)
                ref = {**ref, "transport_manifest": manifest}
                self.cache[digest] = value, ref
                return value, {**ref, "original_reference": declared}
        # Some later publications have exact copies without a copy manifest.
        # Content addressing recovers only the bytes already named by authority.
        if self.hash_paths is None:
            self.hash_paths = {}
            for directory in ("Golden20执行/复核更新", "Golden20执行/源审更新"):
                for path in sorted((self.sources.root / directory).rglob("*.json")):
                    sha = hashlib.sha256(path.read_bytes()).hexdigest()
                    self.hash_paths.setdefault(sha, path)
        if digest not in self.hash_paths:
            raise FileNotFoundError(f"Selected source bytes unavailable: {declared['file']} ({digest})")
        _, _, value, ref = self.sources.read(self.hash_paths[digest], expected_hash=digest)
        ref = {**ref, "transport": "EXACT_REFERENCED_CONTENT_HASH"}
        self.cache[digest] = value, ref
        return value, {**ref, "original_reference": declared}


def parent_alignment(before, current):
    """Allow only unique exact text/weight identity, including a renamed ID."""
    old = indexed(before["rubrics"], "id", "old parent")
    new = indexed(current["rubrics"], "id", "current parent")
    result = {}
    for pid, (_, row) in old.items():
        body = row["text"], row.get("weight")
        if pid in new:
            other = new[pid][1]
            if body == (other["text"], other.get("weight")):
                result[pid] = pid
            continue
        matches = [cid for cid, (_, other) in new.items()
                   if body == (other["text"], other.get("weight"))]
        if len(matches) == 1:
            result[pid] = matches[0]
    require(len(result.values()) == len(set(result.values())), "Parent identity mapping is ambiguous")
    return result


def context_matches(before, current, mapping, *, allow_subset=False):
    if (before["checkpoint"] != current["checkpoint"]
            or before["task_prompt"] != current["task_prompt"]
            or before["history"] != current["history"]):
        return False
    remapped = [{**row, "id": mapping.get(row["id"], row["id"])} for row in before["rubrics"]]
    references = [{**row, "id": mapping.get(row["id"], row["id"])}
                  for row in before.get("reference_rubrics", [])]
    if allow_subset:
        current_sources = [*current["rubrics"], *current.get("reference_rubrics", [])]
        return (all(row in current["rubrics"] for row in remapped)
                and all(row in current_sources for row in references))
    return remapped == current["rubrics"] and references == current.get("reference_rubrics", [])


def remap_row(row, mapping, checkpoint, atom_map=None):
    result = copy.deepcopy(row)
    result["criterion_id"] = mapping[row["criterion_id"]]
    if atom_map is not None:
        require(set(atom_map) == {a["id"] for a in row["atoms"]}, "Incomplete declared atom identity map")
        require(len(set(atom_map.values())) == len(atom_map), "Ambiguous declared atom identity map")
    for atom in result["atoms"]:
        if atom_map is not None:
            atom["id"] = atom_map[atom["id"]]
        for ref in atom["source_refs"]:
            if ref["kind"] == "rubric" and ref["checkpoint"] == checkpoint:
                ref["criterion_id"] = mapping.get(ref["criterion_id"], ref["criterion_id"])
    return result


def check_projection(standard, row):
    """Check the lossy export against the complete source; never invert it."""
    require(standard["parent_text"] == row["original_text"]
            and standard["weight"] == row["weight"], "Standard/source parent body differs")
    atoms = {a["atom_id"]: a for a in standard["atoms"]}
    matched = []
    for atom in row["atoms"]:
        require(atom["id"] in atoms, f"Source atom absent from standard: {atom['id']}")
        exported = atoms.pop(atom["id"])
        contract = atom["contract"]
        evidence = [*contract["evidence"],
                    *(e for route in contract.get("evidence_any_of", []) for e in route)]
        expected = {
            "text": atom["template"]["property"], "check": atom["template"]["observable"],
            "when": "\n".join(contract["conditions"]), "do": contract["input_or_trigger"],
            "expect": contract["expected"],
            "evidence": list(dict.fromkeys("code" if e["kind"] == "source" else e["kind"] for e in evidence)),
            "source_quote": next(ref["quote"] for ref in atom["source_refs"]
                                 if ref["purpose"] == "requirement"),
        }
        if "tolerance" in exported:
            expected["tolerance"] = contract["tolerance"].get("value") or contract["tolerance"]["basis"]
        differences = [field for field, value in expected.items() if exported.get(field) != value]
        require(not differences, f"{atom['id']}: standard projection differs at {differences}")
        matched.append({"standard_atom_id": atom["id"], "source_atom_sha256": specification_hash(atom)})
    pending = list(row["unresolved"])
    for atom in atoms.values():
        matches = [u for u in pending if atom.get("source_quote") == u["source_quote"]
                   and atom.get("check") == u["source_quote"] and atom.get("expect") == u["reason"]]
        require(atom.get("text") == "Source requirement not uniquely adjudicable"
                and atom.get("evidence") == ["other"]
                and atom.get("notes") == "Unresolved source obligation; never an invented game PASS."
                and len(matches) == 1, f"Unmapped current standard atom: {atom['atom_id']}")
        pending.remove(matches[0])
    require(not pending, "Source unresolved obligations absent from standard")
    return matched


def load_manual_verifier(sources, path):
    path, _ = sources.path(path)
    raw = path.read_bytes()
    sources.files[path] = (raw, None, {
        "file": path.relative_to(sources.root).as_posix(),
        "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)})
    spec = importlib.util.spec_from_file_location("dataset_manual_bundle_verifier", path)
    module = importlib.util.module_from_spec(spec)
    old = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = old
    return module.verify_manual_bundle_data


def load_bundle(sources, path, selected, actual, verify):
    _, _, bundle, ref = sources.read(path)
    objects = {}
    for sha, attachment in bundle["attachment_manifest"].items():
        _, _, obj, _ = sources.read(attachment["relative_file"], base=path.parent, expected_hash=sha)
        objects[sha] = obj
    result = verify(bundle, selected, actual, objects)
    return bundle, ref, result


def manual_disposition(spec, row, references):
    """Import the two existing exact-row, different-author disposition formats."""
    packet, packet_ref = references.read(spec["source_packet_ref"])
    review, review_ref = references.read(spec["actual_manual_disposition_ref"])
    require(review.get("schema") in {
        "independent_manual_source_packet_disposition_v1",
        "independent_manual_source_contract_disposition_v1"}, "Unsupported manual source disposition")
    require(spec["author_agent"] == packet["author_agent"] == review["author_agent"]
            and spec["reviewer_agent"] == review["reviewer_agent"]
            and spec["author_agent"] != spec["reviewer_agent"], "Source disposition is not independent")
    require(packet["group"]["request"] == spec["input"]
            and specification_hash(spec["input"]) == spec["full_source_request_sha256"],
            "Source disposition full context differs")
    candidates = [r for r in packet["group"]["detailed_rubrics"]["rubrics"]
                  if r["criterion_id"] == row["criterion_id"]]
    require(candidates == [row], "Source disposition packet row differs")
    items = [item for item in review["items"]
             if item["input_ref"]["sha256"] == spec["source_packet_ref"]["sha256"]]
    require(len(items) == 1, "Source disposition does not bind exact packet")
    decisions = [r for r in items[0]["parents"] if r["parent_id"] == row["criterion_id"]]
    require(len(decisions) == 1 and decisions[0]["decision"] == "ACCEPT_SOURCE_CONTRACT_REVISION"
            and decisions[0]["row_sha256"] == specification_hash(row)
            and not decisions[0].get("issues"), "Source disposition row not approved")
    return {"kind": "VERIFIED_MANUAL_SOURCE_DISPOSITION", "packet": packet_ref,
            "review": review_ref, "decision": decisions[0],
            "limits": spec.get("manual_disposition_limits", [])}


def registered_row(group, pid, current, references):
    spec, ref = references.read(group["specification"])
    require(spec.get("module") in {"rubric_decomposition", "manual_source_disposition_executable_specification"},
            "Expected a reviewed rubric_decomposition or manual source disposition")
    mapping = parent_alignment(spec["input"], current)
    old_ids = [old for old, new in mapping.items() if new == pid]
    require(len(old_ids) == 1 and context_matches(spec["input"], current, mapping, allow_subset=True),
            "Registry source prompt/history/parent context changed")
    old_pid = old_ids[0]
    rows = [r for r in spec["detailed_rubrics"]["rubrics"] if r["criterion_id"] == old_pid]
    require(len(rows) == 1, "Registry specification does not contain its selected parent exactly once")
    row = rows[0]
    assurance = spec.get("assurance_mode", "independent_review")
    if spec["module"] == "manual_source_disposition_executable_specification":
        origin = manual_disposition(spec, row, references)
        review = {"criterion_id": old_pid, "issues": []}
        assurance = "independent_review"
        joint_issues = []
    else:
        validate_rubric_specification(spec)
        review_key = "semantic_audit" if assurance == "advisory_audit" else "semantic_review"
        reviews = [r for r in spec[review_key]["rubrics"] if r["criterion_id"] == old_pid]
        require(len(reviews) == 1, "Registered review scope differs")
        review = reviews[0]
        origin = {"kind": "EXISTING_NATIVE_SPECIFICATION", "original_assurance_mode": assurance,
                  "original_review_mode": spec.get("review_mode", "strict")}
        joint_issues = spec.get("joint_audit", {}).get("issues", [])
        require(assurance == "advisory_audit" or not review["issues"],
                "A rejected legacy review cannot be converted into advisory approval")
    origin["source"] = ref
    origin["parent_identity_map"] = mapping
    # Registry overlays name exact atoms and reviewed source specifications.
    for overlay in group.get("atom_overlays", []):
        overlay_spec, overlay_ref = references.read(overlay["source_spec_ref"])
        require(overlay_spec.get("module") == "rubric_decomposition", "Expected a reviewed rubric_decomposition overlay")
        validate_rubric_specification(overlay_spec)
        require(context_matches(overlay_spec["input"], current,
                                parent_alignment(overlay_spec["input"], current), allow_subset=True),
                "Overlay context changed")
        overlay_row = next(r for r in overlay_spec["detailed_rubrics"]["rubrics"] if r["criterion_id"] == old_pid)
        atom = next(a for a in overlay_row["atoms"] if a["id"] == overlay["atom_id"])
        require(specification_hash(atom) == overlay["exact_atom_sha256"], "Registry overlay atom hash differs")
        row = copy.deepcopy(row)
        positions = [i for i, a in enumerate(row["atoms"]) if a["id"] == atom["id"]]
        require(len(positions) == 1, "Registry overlay must replace one existing atom")
        row["atoms"][positions[0]] = copy.deepcopy(atom)
        requirement = next(r for r in overlay_row["requirements"] if r["id"] == atom["requirement_id"])
        positions = [i for i, r in enumerate(row["requirements"]) if r["id"] == requirement["id"]]
        require(len(positions) == 1, "Registry overlay changed requirement identity")
        row["requirements"][positions[0]] = copy.deepcopy(requirement)
        origin.setdefault("atom_overlays", []).append(overlay_ref)
        # Preserve the actual later audit, including its open findings.
        key = "semantic_audit" if overlay_spec.get("assurance_mode") == "advisory_audit" else "semantic_review"
        overlay_review = next(r for r in overlay_spec[key]["rubrics"] if r["criterion_id"] == old_pid)
        review = copy.deepcopy(review)
        review["issues"].extend(i for i in overlay_review["issues"] if i not in review["issues"])
        if overlay_spec.get("assurance_mode") == "advisory_audit":
            assurance = "advisory_audit"
            joint_issues = [*joint_issues, *overlay_spec.get("joint_audit", {}).get("issues", [])]
    row = remap_row(row, mapping, current["checkpoint"])
    review = {**copy.deepcopy(review), "criterion_id": mapping[old_pid]}
    return row, review, assurance, origin, joint_issues


def assemble_checkpoint(current, bundle, standard, registry_groups, references):
    request = current["request"]
    require(set(standard) <= {parent["id"] for parent in request["rubrics"]},
            "Standard parents absent from selected source")
    mapping = parent_alignment(bundle["full_current_request"], request)
    manual = {mapping[rec["parent_id"]]: rec for rec in bundle["adopted_rows"]
              if rec["parent_id"] in mapping}
    shared = {mapping[r["parent_id"]]: r for r in bundle["shared_scope_references"]
              if r["parent_id"] in mapping}
    same_context = context_matches(bundle["full_current_request"], request, mapping)
    entries, rows, reviews, joint_issues = [], [], [], []
    assurance = "independent_review"
    shared_ids = []
    for parent in request["rubrics"]:
        pid = parent["id"]
        entry = {"parent_id": pid, "source_parent": parent, "status": "UNRESOLVED_SOURCE", "attempts": []}
        entries.append(entry)
        if pid in shared:
            require(same_context and pid not in standard, "Shared scope source/context changed")
            entry.update(status="VERIFIED_NONSCORING_SHARED_REFERENCE", shared_scope=shared[pid])
            shared_ids.append(pid)
            continue
        if pid not in standard:
            entry["attempts"].append({"kind": "standard", "error": "Selected parent absent from standard"})
            continue
        selected = None
        group = registry_groups.get(pid)
        if group:
            try:
                candidate = registered_row(group, pid, request, references)
                mapped = check_projection(standard[pid][0], candidate[0])
                selected = (*candidate, mapped)
            except (ValueError, KeyError, FileNotFoundError, StopIteration) as error:
                entry["attempts"].append({"kind": "current_registry", "error": str(error),
                                          "source": group["specification"]})
                # Available but changed/invalid registered contracts cannot be
                # silently replaced by an earlier review of a different body.
                if not isinstance(error, FileNotFoundError):
                    continue
        if selected is None and pid in manual:
            rec = manual[pid]
            try:
                require(same_context, "Manual review needs current-context followup")
                row = remap_row(rec["after_row"], mapping, request["checkpoint"], rec.get("atom_identity_map"))
                mapped = check_projection(standard[pid][0], row)
                origin = {"kind": "VERIFIED_MANUAL_BUNDLE", "adoption_kind": rec["adoption_kind"],
                          "manual_review_ref": rec["manual_review_ref"], "after_row_sha256": rec["after_row_sha256"],
                          "atom_identity_map": rec.get("atom_identity_map"),
                          "parent_identity_map": mapping,
                          "complete_parent_atomic_adoption": rec["complete_parent_atomic_adoption"],
                          "manual_source_limits": rec.get("manual_source_limits", [])}
                # Limits remain scoped metadata. Only actual unresolved source
                # obligations become unresolved; a caution is not a new rubric.
                selected = (row, {"criterion_id": pid, "issues": []},
                            "independent_review", origin, [], mapped)
            except ValueError as error:
                entry["attempts"].append({"kind": "manual_bundle", "error": str(error)})
        if selected is None:
            continue
        row, review, mode, origin, issues, mapped = selected
        try:
            model = DecompositionRequest.model_validate(request)
            RubricBreakdown.model_validate(row).validate_against_parent(
                next(p for p in model.rubrics if p.id == pid),
                {h.checkpoint: h for h in [*model.history, model]}, model.checkpoint,
                {a["id"] for r in rows for a in r["atoms"]},
                allow_prompt_unresolved=mode == "advisory_audit")
        except ValueError as error:
            entry["attempts"].append({"kind": "native_schema", "error": str(error)})
            continue
        if mode == "advisory_audit":
            assurance = mode
        rows.append(row)
        reviews.append(review)
        joint_issues.extend(issues)
        entry.update(status="ASSEMBLED_WITH_SOURCE_LIMITS" if row["unresolved"] else "ASSEMBLED",
                     atom_count=len(row["atoms"]), unresolved=row["unresolved"],
                     semantic_findings=review["issues"], origin=origin, atoms=mapped)
        if pid in manual:
            entry["manual_source_limits"] = manual[pid].get("manual_source_limits", [])
            entry["manual_complete_parent_atomic_adoption"] = manual[pid]["complete_parent_atomic_adoption"]
    # Shared sources retain their original text/weight for quote validation;
    # only rubrics contributes to the scored denominator.
    scored_request = copy.deepcopy(request)
    scored_request["rubrics"] = [p for p in request["rubrics"] if p["id"] not in shared_ids]
    if shared_ids:
        scored_request.setdefault("reference_rubrics", []).extend(
            copy.deepcopy(p) for p in request["rubrics"] if p["id"] in shared_ids)
    if not rows:
        return None, entries
    spec = {
        "module": "rubric_decomposition", "version": "2.0.0", "status": "SPECIFICATION_ONLY",
        "harness": "dataset_verified_source_import", "input": scored_request,
        "prompt_sha256": specification_hash(request), "review_prompt_sha256": bundle["bundle_sha256"],
        "assurance_mode": assurance, "detailed_rubrics": {"checkpoint": request["checkpoint"], "rubrics": rows},
        "review_origin": {
            "kind": "VERIFIED_EXISTING_SOURCE_IMPORT", "provider_call_performed": False,
            "formal_provider_approval_inherited": False,
            "manual_bundle_sha256": bundle["bundle_sha256"], "parents": entries,
            "original_full_request": request, "non_scoring_shared_parent_ids": shared_ids,
        },
    }
    semantic = {"rubrics": reviews}
    if assurance == "advisory_audit":
        spec["semantic_audit"] = semantic
        spec["joint_audit"] = {
            "checked_original_ids": [p["id"] for p in scored_request["rubrics"]],
            "checked_parent_ids": [r["criterion_id"] for r in rows],
            "issues": list(dict.fromkeys(joint_issues)), "semantic_audit": semantic}
    else:
        spec["semantic_review"] = semantic
    validate_rubric_specification(spec)
    return spec, entries


def assemble_dataset(dataset_root, output_dir, *, path_maps=(), assignment_file=DEFAULT_ASSIGNMENT,
                     trust_dataset_verifier=False):
    require(trust_dataset_verifier,
            "Review the dataset's validate_manual_bundles.py before using --trust-dataset-verifier")
    sources = Sources(dataset_root, path_maps)
    output_dir = Path(output_dir).resolve()
    require(not output_dir.is_relative_to(sources.root), "Output must be outside the read-only DataSet")
    require(not output_dir.exists() or not any(output_dir.iterdir()), "Output must be new or empty")
    references = References(sources)
    _, _, execution, execution_ref = sources.read("Golden20执行/execution-status.json")
    registry, registry_ref = references.read(execution["current_registry_ref"])
    require(registry["schema"] == "golden20_execution_contract_registry_v2"
            and not registry["unresolved_registry_conflicts"], "Unsupported/conflicting selected registry")
    selected_source, selection_ref = references.read(execution["current_source_selection_ref"])
    require(registry["source_selection_sha256"] == selection_ref["sha256"], "Registry/current selection differs")
    source_path, _ = sources.path(execution["current_source_selection_ref"]["file"])
    base = source_path.parent
    _, _, manual_manifest, manual_manifest_ref = sources.read(base / "manual-reviewed-selection-manifest.json")
    _, _, old_selection, _ = sources.read(manual_manifest["source_selection_file"], base=base,
                                          expected_hash=manual_manifest["source_selection_sha256"])
    verify = load_manual_verifier(sources, base / "validate_manual_bundles.py")
    _, _, assignment, assignment_ref = sources.read(assignment_file)
    groups = {}
    for group in registry["groups"]:
        for pid in group["parent_ids"]:
            key = group["task_id"], group["checkpoint"], pid
            require(key not in groups, f"Duplicate registry parent: {key}")
            groups[key] = group
    report = {"schema": "dataset_rubric_assembly/v1", "model_calls_performed": False,
              "evaluation_readiness": "NOT_ASSESSED", "execution_status_source": execution_ref,
              "current_registry": registry_ref, "current_selection": selection_ref,
              "manual_manifest": manual_manifest_ref, "assignment": assignment_ref,
              "rounds": [], "errors": []}
    exports = []
    for task in assignment["tasks"]:
        tid = task["key"]
        _, _, standard, std_ref = sources.read(Path(assignment["submission_root"]) / f"{tid}.decomposition.json")
        for cp_index, cp in enumerate(standard["rounds"]):
            checkpoint = cp["round"]
            _, selected = selected_request(selected_source, tid, checkpoint)
            _, old = selected_request(old_selection, tid, checkpoint)
            item = {"task_id": tid, "checkpoint": checkpoint, "standard_source": std_ref,
                    "request_changed": old["request"] != selected["request"]}
            report["rounds"].append(item)
            try:
                for field in ("rubric_path", "prompt_path"):
                    _, _, _, declared = sources.read(cp[field])
                    require(declared["sha256"] == selection_ref["sha256"],
                            "Latest standard source differs from the execution-status selection")
                bundle_path = base / manual_manifest["bundle_root"] / tid / f"CP{checkpoint:02d}" / "manual-reviewed-atomic-bundle.json"
                _, _, actual, _ = sources.read(base / "tasks" / tid / "requests-actual" / f"CP{checkpoint:02d}.json")
                bundle, bundle_ref, validation = load_bundle(sources, bundle_path, old, actual, verify)
                require(bundle["source_selection_ref"]["sha256"] == manual_manifest["source_selection_sha256"],
                        "Manual bundle source edition differs from its explicit manifest")
                item.update(manual_bundle=bundle_ref, manual_validation=validation)
                parents = standard_parents(cp, f"/rounds/{cp_index}")
                cp_groups = {pid: group for (t, c, pid), group in groups.items() if (t, c) == (tid, checkpoint)}
                spec, ledger = assemble_checkpoint(selected, bundle, parents, cp_groups, references)
                item["parents"] = ledger
                item["status"] = "ASSEMBLED" if spec else "NO_EXECUTABLE_PARENT"
                if spec:
                    relative = Path(tid) / f"CP{checkpoint:02d}"
                    item["rubric_input_file"] = (relative / "rubric-input.json").as_posix()
                    exports.append((relative, spec))
            except (ValueError, KeyError, OSError) as error:
                item.update(status="ASSEMBLY_ERROR", error=str(error))
                report["errors"].append({"task_id": tid, "checkpoint": checkpoint, "error": str(error)})
    parents = [p for cp in report["rounds"] for p in cp.get("parents", [])]
    restored = [p for p in parents if p["status"].startswith("ASSEMBLED")]
    report["summary"] = {
        "checkpoint_count": len(report["rounds"]), "exported_checkpoint_count": len(exports),
        "changed_request_count": sum(cp["request_changed"] for cp in report["rounds"]),
        "parent_status_counts": dict(Counter(p["status"] for p in parents)),
        "assembled_parent_count": len(restored), "assembled_atom_count": sum(p["atom_count"] for p in restored),
        "origin_counts": dict(Counter(p["origin"]["kind"] for p in restored)),
        "parents_with_semantic_findings": sum(bool(p["semantic_findings"]) for p in restored),
        "manual_limits_without_native_unresolved": sum(
            p.get("manual_complete_parent_atomic_adoption") is False and not p["unresolved"] for p in restored),
        "errors": len(report["errors"]),
    }
    sources.verify_unchanged()
    report["source_files"] = [ref for _, _, ref in sources.files.values()]
    report["source_files_unchanged"] = True
    output_dir.mkdir(parents=True, exist_ok=True)
    for relative, spec in exports:
        target = output_dir / relative
        target.mkdir(parents=True)
        write_json(target / "rubric_specification.json", spec)
        raw = (target / "rubric_specification.json").read_bytes()
        request = spec["input"]
        write_json(target / "rubric-input.json", {
            "schema": "resolved_dataset_rubric_input/v1", "evaluation_readiness": "NOT_ASSESSED",
            "checkpoint": request["checkpoint"], "prompt": request["task_prompt"],
            "criteria": [{"id": p["id"], "description": p["text"], "weight": p["weight"]} for p in request["rubrics"]],
            "history": request["history"], "frozen_rubric_input": request,
            "decomposition_harness": spec["harness"], "rubric_specification_file": "rubric_specification.json",
            "rubric_specification_file_sha256": hashlib.sha256(raw).hexdigest(),
            "rubric_specification_sha256": specification_hash(spec)})
    write_json(output_dir / "assembly.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--assignment-file", type=Path, default=DEFAULT_ASSIGNMENT,
                        help="Group assignment manifest relative to --dataset-root (default: %(default)s)")
    parser.add_argument("--trust-dataset-verifier", action="store_true", required=True,
                        help="Allow executing the dataset's validate_manual_bundles.py as local Python code")
    parser.add_argument("--path-map", action="append", default=[], metavar="OLD=NEW")
    args = parser.parse_args(argv)
    maps = []
    for value in args.path_map:
        old, separator, new = value.partition("=")
        if not separator or not old or not new:
            parser.error("--path-map requires OLD=NEW")
        maps.append((old, new))
    report = assemble_dataset(args.dataset_root, args.output_dir, path_maps=maps,
                              assignment_file=args.assignment_file,
                              trust_dataset_verifier=args.trust_dataset_verifier)
    print(json.dumps(report["summary"], ensure_ascii=False))
    return bool(report["errors"])


if __name__ == "__main__":
    raise SystemExit(main())

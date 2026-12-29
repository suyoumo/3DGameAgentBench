"""Resolve declared DataSet rubric sources offline, without reconstructing contracts."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_specification import specification_hash, validate_rubric_specification


def require(condition, message):
    if not condition:
        raise ValueError(message)


def indexed(rows, key, label):
    result = {}
    for index, row in enumerate(rows):
        identity = row[key]
        require(identity not in result, f"Duplicate {label}: {identity}")
        result[identity] = (index, row)
    return result


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")


class Sources:
    def __init__(self, root, path_maps=()):
        self.root = Path(root).resolve()
        self.path_maps = [(Path(old), Path(new).resolve()) for old, new in path_maps]
        for old, new in self.path_maps:
            require(old.is_absolute() and new.is_relative_to(self.root),
                    "Path maps require an absolute old prefix and a target inside dataset-root")
        self.files = {}

    def path(self, declared, *, base=None):
        path = Path(declared)
        relocation = None
        if path.is_absolute():
            matches = [(old, new) for old, new in self.path_maps if path.is_relative_to(old)]
            require(len(matches) <= 1, f"Ambiguous explicit path maps: {declared}")
            if matches:
                old, new = matches[0]
                path = new / path.relative_to(old)
                relocation = {"old_prefix": str(old), "new_prefix": str(new)}
        else:
            path = (base or self.root) / path
        path = path.resolve()
        require(path.is_relative_to(self.root),
                f"Source is outside dataset-root; supply an explicit --path-map: {declared}")
        return path, relocation

    def read(self, declared, *, base=None, expected_hash=None):
        path, relocation = self.path(declared, base=base)
        if path not in self.files:
            raw = path.read_bytes()
            self.files[path] = (raw, json.loads(raw), {
                "file": path.relative_to(self.root).as_posix(),
                "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)})
        raw, value, ref = self.files[path]
        require(expected_hash is None or ref["sha256"] == expected_hash,
                f"Declared file hash mismatch: {declared}")
        return path, raw, value, {**ref, "declared_path": str(declared), "relocation": relocation}

    def verify_unchanged(self):
        changed = [ref["file"] for path, (raw, _, ref) in self.files.items()
                   if path.read_bytes() != raw]
        require(not changed, f"Source files changed during resolution: {changed}")


def standard_parents(round_row, pointer):
    require(not round_row.get("hidden_parents"), "Hidden parent source resolution is not supported")
    parents = round_row["parents"]
    indexed(parents, "parent_id", "standard parent ID")
    indexed(parents, "source_point_id", "standard source parent ID")
    atom_ids = set()
    result = {}
    for index, parent in enumerate(parents):
        parent_pointer = f"{pointer}/parents/{index}"
        atoms = []
        for atom_index, atom in enumerate(parent["atoms"]):
            require(atom["atom_id"] not in atom_ids, f"Duplicate standard atom ID: {atom['atom_id']}")
            atom_ids.add(atom["atom_id"])
            require(atom["parent_id"] == parent["parent_id"],
                    f"Standard atom parent differs: {atom['atom_id']}")
            atoms.append((atom, {"standard_atom_id": atom["atom_id"],
                                "standard_pointer": f"{parent_pointer}/atoms/{atom_index}",
                                "standard_atom_sha256": specification_hash(atom)}))
        result[parent["source_point_id"]] = (
            parent, {"standard_parent_id": parent["parent_id"],
                     "standard_pointer": parent_pointer,
                     "standard_parent_sha256": specification_hash(parent)}, atoms)
    return result


def check_atom_projection(standard, native, notes):
    contract = native["contract"]
    expected = {
        "text": native["template"]["property"], "check": native["template"]["observable"],
        "when": "；".join(contract["conditions"]), "do": contract["input_or_trigger"],
        "expect": contract["expected"],
        "evidence": list(dict.fromkeys(row["kind"] for row in contract["evidence"])),
        "tolerance": contract["tolerance"].get("value") or contract["tolerance"]["basis"],
        "source_quote": native["source_refs"][0]["quote"],
    }
    for field, value in expected.items():
        require(standard.get(field) == value,
                f"{standard['atom_id']}: standard projection differs at {field}")
    metadata = {key: native[key] for key in
                ("requirement_id", "dimension", "category", "source_refs", "open_questions")}
    metadata["cases"] = contract["cases"]
    for field, value in metadata.items():
        require(notes.get(field) == value,
                f"{standard['atom_id']}: explicit native metadata differs at {field}")


def resolve_native(sources, source_path, request, source_ref, round_row, pointer):
    _, raw, spec, spec_ref = sources.read(source_path.with_name("detailed_rubrics.json"))
    require(spec.get("module") == "rubric_decomposition", "Expected a reviewed rubric_decomposition specification")
    criteria = [{"id": row["id"], "description": row["text"], "weight": row.get("weight")}
                for row in spec["input"]["rubrics"]]
    validate_rubric_specification(spec, criteria, prompt=request["task_prompt"])
    require(request == spec["input"], "Declared input.json differs from native specification input")
    require(round_row["round"] == request["checkpoint"], "Standard/native checkpoint differs")
    standard = standard_parents(round_row, pointer)
    published = indexed(spec["detailed_rubrics"]["rubrics"], "criterion_id", "native parent ID")
    require(set(standard) == set(published), "Standard/native published parent set differs")
    statuses = indexed(spec.get("parent_status", []), "criterion_id", "parent status ID")
    parents = []
    for input_index, original in enumerate(spec["input"]["rubrics"]):
        cid = original["id"]
        entry = {"source_parent_id": cid, "input_parent": original,
                 "input_pointer": f"/input/rubrics/{input_index}",
                 "parent_status": statuses.get(cid, (None, None))[1], "atoms": []}
        if cid not in published:
            entry["resolution_status"] = "UNPUBLISHED_NATIVE_PARENT"
            parents.append(entry)
            continue
        native_index, native = published[cid]
        std, mapping, atoms = standard[cid]
        require(std["parent_text"] == native["original_text"] and std["weight"] == native["weight"],
                f"{cid}: standard/native parent text or weight differs")
        native_pointer = f"/detailed_rubrics/rubrics/{native_index}"
        entry.update(mapping, resolution_status="NATIVE_PARENT_MAPPED",
                     native_pointer=native_pointer, native_parent_sha256=specification_hash(native),
                     unresolved=native.get("unresolved", []))
        native_atoms = indexed(native["atoms"], "id", "native atom ID")
        selected = set()
        for atom, atom_mapping in atoms:
            notes = json.loads(atom["notes"])
            native_id = notes["native_atom_id"]
            require(native_id in native_atoms, f"{cid}: unknown explicit native atom ID {native_id}")
            require(native_id not in selected, f"{cid}: duplicate explicit native atom mapping {native_id}")
            selected.add(native_id)
            atom_index, native_atom = native_atoms[native_id]
            check_atom_projection(atom, native_atom, notes)
            entry["atoms"].append({
                **atom_mapping, "native_atom_id": native_id,
                "native_pointer": f"{native_pointer}/atoms/{atom_index}",
                "native_atom_sha256": specification_hash(native_atom)})
        require(selected == set(native_atoms), f"{cid}: native atom mapping is incomplete")
        parents.append(entry)
    descriptor = {
        "schema": "resolved_dataset_rubric_input/v1",
        "evaluation_readiness": "NOT_ASSESSED", "checkpoint": request["checkpoint"],
        "prompt": request["task_prompt"], "criteria": criteria, "history": request["history"],
        "frozen_rubric_input": request, "decomposition_harness": spec["harness"],
        "rubric_specification_file": "rubric_specification.json",
        "rubric_specification_file_sha256": spec_ref["sha256"],
        "rubric_specification_sha256": specification_hash(spec),
    }
    return ({
        "status": "NATIVE_CONTRACT_RESOLVED", "request_source": source_ref,
        "native_specification_source": spec_ref, "specification_sha256": specification_hash(spec),
        "parents": parents, "original_parent_count": len(criteria),
        "published_parent_count": len(published),
        "unpublished_parent_count": len(criteria) - len(published),
        "native_atom_count": sum(len(parent["atoms"]) for parent in parents),
    }, (raw, descriptor))


def selected_request(selection, task_id, checkpoint):
    requests = {}
    for index, row in enumerate(selection["requests"]):
        key = row["task_id"], row["checkpoint"]
        require(key not in requests, f"Duplicate selected task/checkpoint: {key}")
        requests[key] = index, row
    require((task_id, checkpoint) in requests, f"Missing selected request: {task_id} CP{checkpoint}")
    index, row = requests[task_id, checkpoint]
    require(row["request"]["checkpoint"] == checkpoint, "Selected request checkpoint differs")
    require(specification_hash(row["request"]) == row["request_sha256"],
            f"Declared request hash mismatch: {task_id} CP{checkpoint}")
    return index, row


def related_manual_sources(sources, selection_path, task_id, checkpoint):
    base = selection_path.parent
    _, _, manual, manual_ref = sources.read("manual-reviewed-selection-manifest.json", base=base)
    require(manual["schema"] == "manual_reviewed_delivery_selection_v1", "Unsupported manual manifest")
    _, _, manual_selection, manual_selection_ref = sources.read(
        manual["source_selection_file"], base=base, expected_hash=manual["source_selection_sha256"])
    _, manual_request = selected_request(manual_selection, task_id, checkpoint)
    _, _, portal, portal_ref = sources.read("portal-current-selection-manifest.json", base=base)
    require(portal["schema"] == "portal_current_selection_v1", "Unsupported portal manifest")
    _, _, _, portal_selection_ref = sources.read(portal["file"], base=base, expected_hash=portal["sha256"])
    bundle_path = Path(manual["bundle_root"]) / task_id / f"CP{checkpoint:02d}" / "manual-reviewed-atomic-bundle.json"
    _, _, bundle, bundle_ref = sources.read(bundle_path, base=base)
    require(bundle["schema"] == "manual_reviewed_atomic_bundle_v1", "Unsupported manual bundle metadata")
    require((bundle["task_id"], bundle["checkpoint"]) == (task_id, checkpoint),
            "Manual bundle task/checkpoint differs")
    bundle_selection = bundle["source_selection_ref"]
    _, _, _, bundle_selection_ref = sources.read(
        bundle_selection["file"], base=base, expected_hash=bundle_selection["sha256"])
    require(bundle_selection_ref["sha256"] == manual_selection_ref["sha256"],
            "Manual bundle selection differs from manual manifest selection")
    require(bundle["full_current_request"] == manual_request["request"]
            and bundle["full_current_request_raw_sha256"] == manual_request["request_sha256"],
            "Manual bundle request differs from its own selected source")
    return {
        "manual_manifest": manual_ref, "manual_source_selection": manual_selection_ref,
        "manual_source_edition": manual_selection.get("source_edition"),
        "portal_manifest": portal_ref, "portal_source_selection": portal_selection_ref,
        "manual_bundle": bundle_ref, "manual_bundle_schema": bundle["schema"],
        "manual_bundle_source_selection": bundle_selection_ref,
        "manual_parent_status_counts": dict(Counter(row["status"] for row in bundle["parents"])),
        "manual_shared_scope_references": bundle["shared_scope_references"],
        "manual_adopted_parent_count": len(bundle["adopted_rows"]),
        "manual_adopted_atom_count": sum(len(row["after_row"]["atoms"]) for row in bundle["adopted_rows"]),
        "executable_assembly_status": "NOT_IMPLEMENTED",
    }


def resolve_selection(sources, source_path, selection, source_ref, task_id, round_row, pointer):
    checkpoint = round_row["round"]
    request_index, selected = selected_request(selection, task_id, checkpoint)
    original = indexed(selected["request"]["rubrics"], "id", "selected source parent ID")
    standard = standard_parents(round_row, pointer)
    require(set(standard) <= set(original), "Standard parents absent from selected source")
    related = related_manual_sources(sources, source_path, task_id, checkpoint)
    shared = {row["parent_id"]: row for row in related["manual_shared_scope_references"]}
    parents = []
    for cid, (index, parent) in original.items():
        entry = {"source_parent_id": cid, "source_parent": parent,
                 "source_pointer": f"/requests/{request_index}/request/rubrics/{index}",
                 "source_parent_sha256": specification_hash(parent), "atoms": []}
        if cid in standard:
            std, mapping, atoms = standard[cid]
            require(std["parent_text"] == parent["text"] and std["weight"] == parent["weight"],
                    f"{cid}: standard/selected parent text or weight differs")
            entry.update(mapping, resolution_status="PARENT_SOURCE_MAPPED_ATOM_SOURCE_UNRESOLVED")
            entry["atoms"] = [{**mapping, "mapping_status": "UNRESOLVED_EXECUTABLE_SOURCE"}
                              for _, mapping in atoms]
        else:
            entry["resolution_status"] = "SELECTED_SOURCE_PARENT_NOT_IN_STANDARD"
            if cid in shared:
                entry["manual_shared_scope_reference"] = shared[cid]
                entry["shared_reference_source"] = related["manual_bundle"]
        parents.append(entry)
    return {
        "status": "SOURCE_SELECTION_ONLY", "source_selection": source_ref,
        "source_edition": selection.get("source_edition"),
        "declared_formal_ranking_ready": selection.get("formal_ranking_ready"),
        "selected_request_pointer": f"/requests/{request_index}",
        "selected_request_sha256": selected["request_sha256"],
        "source_parent_count": len(original), "source_parents_not_in_standard": len(original) - len(standard),
        "parents": parents, "related_sources": related,
        "executable_assembly_status": "NOT_IMPLEMENTED",
    }


def resolve_dataset(dataset_root, output_dir, *, path_maps=()):
    sources = Sources(dataset_root, path_maps)
    output_dir = Path(output_dir).resolve()
    require(not output_dir.is_relative_to(sources.root), "Output must be outside the read-only DataSet")
    require(not output_dir.exists() or (output_dir.is_dir() and not any(output_dir.iterdir())),
            "Output directory must be new or empty; existing results are never overwritten")
    manifests = sorted((sources.root / "Golden20执行/分工包").glob("*/分组清单.json"))
    require(manifests, "No group assignment manifests found")
    report = {"schema": "dataset_rubric_resolution/v1", "dataset_root": str(sources.root),
              "evaluation_readiness": "NOT_ASSESSED", "model_calls_performed": False,
              "scope_note": "Source resolution and format validation do not establish evaluability or scores.",
              "path_maps": [{"old_prefix": str(old), "new_prefix": str(new)} for old, new in sources.path_maps],
              "assignment_manifests": [], "tasks": [], "errors": []}
    exports = []
    task_ids = set()
    for manifest_path in manifests:
        _, _, manifest, manifest_ref = sources.read(manifest_path)
        require(manifest["schema_version"] == "golden20-group-assignment/v1", "Unsupported group assignment")
        require(manifest["task_count"] == len(manifest["tasks"]), "Declared assignment task count differs")
        report["assignment_manifests"].append(manifest_ref)
        for assigned in manifest["tasks"]:
            task_id = assigned["key"]
            require(isinstance(task_id, str) and Path(task_id).name == task_id and task_id not in {".", ".."},
                    "Task key must be one path component")
            require(task_id not in task_ids, f"Duplicate assigned task: {task_id}")
            task_ids.add(task_id)
            task = {"task_id": task_id, "group": manifest["group"],
                    "assignment_manifest": manifest_ref["file"], "rounds": []}
            report["tasks"].append(task)
            try:
                _, _, standard, standard_ref = sources.read(
                    Path(manifest["submission_root"]) / f"{task_id}.decomposition.json")
                task["standard_decomposition_source"] = standard_ref
                require(standard["schema_version"] == "rubric-decomposition/v1", "Unsupported standard decomposition")
                require(standard["task_key"] == task_id, "Assignment/standard task ID differs")
                checkpoints = set()
                for index, round_row in enumerate(standard["rounds"]):
                    checkpoint = round_row.get("round") if isinstance(round_row, dict) else None
                    row = {"checkpoint": checkpoint, "standard_pointer": f"/rounds/{index}",
                           "standard_parent_count": None, "standard_atom_count": None,
                           "evaluation_readiness": "NOT_ASSESSED"}
                    task["rounds"].append(row)
                    try:
                        require(type(checkpoint) is int and checkpoint > 0, "Checkpoint must be a positive integer")
                        require(checkpoint not in checkpoints, f"Duplicate standard checkpoint: {checkpoint}")
                        checkpoints.add(checkpoint)
                        row.update(
                            standard_parent_count=len(round_row["parents"]),
                            standard_atom_count=sum(len(p["atoms"]) for p in round_row["parents"]))
                        row.update(declared_rubric_path=round_row["rubric_path"],
                                   declared_prompt_path=round_row["prompt_path"])
                        source_path, _, source, source_ref = sources.read(round_row["rubric_path"])
                        prompt_path, _, _, prompt_ref = sources.read(round_row["prompt_path"])
                        row["prompt_source"] = prompt_ref
                        require(prompt_path == source_path, "Separate prompt and rubric sources are not supported")
                        if source_path.name == "input.json":
                            resolved, export = resolve_native(
                                sources, source_path, source, source_ref, round_row, row["standard_pointer"])
                            output_relative = Path(task_id) / f"CP{checkpoint:02d}"
                            row["rubric_input_file"] = (output_relative / "rubric-input.json").as_posix()
                            exports.append((output_relative, *export))
                        elif source.get("schema") == "explicit_current_source_selection_v1":
                            resolved = resolve_selection(
                                sources, source_path, source, source_ref, task_id, round_row, row["standard_pointer"])
                        else:
                            raise ValueError("Unsupported declared rubric source format")
                        row.update(resolved)
                    except (ValueError, KeyError, TypeError, OSError, IndexError) as error:
                        row.update(status="RESOLUTION_ERROR", error=f"{type(error).__name__}: {error}")
                        report["errors"].append({"task_id": task_id, "checkpoint": checkpoint, "error": row["error"]})
            except (ValueError, KeyError, TypeError, OSError, IndexError) as error:
                task["error"] = f"{type(error).__name__}: {error}"
                report["errors"].append({"task_id": task_id, "error": task["error"]})
    rounds = [row for task in report["tasks"] for row in task["rounds"]]
    native = [row for row in rounds if row["status"] == "NATIVE_CONTRACT_RESOLVED"]
    selection = [row for row in rounds if row["status"] == "SOURCE_SELECTION_ONLY"]
    missing = [parent for row in native for parent in row["parents"]
               if parent["resolution_status"] == "UNPUBLISHED_NATIVE_PARENT"]
    report["summary"] = {
        "task_count": len(report["tasks"]), "checkpoint_count": len(rounds),
        "checkpoint_status_counts": dict(Counter(row["status"] for row in rounds)),
        "standard_parent_count": sum(row["standard_parent_count"] or 0 for row in rounds),
        "standard_atom_count": sum(row["standard_atom_count"] or 0 for row in rounds),
        "unreadable_standard_checkpoint_count": sum(
            row["standard_parent_count"] is None or row["standard_atom_count"] is None for row in rounds),
        "native_original_parent_count": sum(row["original_parent_count"] for row in native),
        "native_published_parent_count": sum(row["published_parent_count"] for row in native),
        "native_atom_count": sum(row["native_atom_count"] for row in native),
        "native_unpublished_parent_count": len(missing),
        "native_unpublished_status_counts": dict(Counter(
            (parent["parent_status"] or {}).get("status", "NO_DECLARED_STATUS") for parent in missing)),
        "selection_only_source_parent_count": sum(row["source_parent_count"] for row in selection),
        "selection_only_standard_parent_count": sum(row["standard_parent_count"] for row in selection),
        "selection_only_standard_atom_count": sum(row["standard_atom_count"] for row in selection),
        "selection_only_source_parents_not_in_standard": sum(row["source_parents_not_in_standard"] for row in selection),
        "resolution_error_count": len(report["errors"]),
    }
    sources.verify_unchanged()
    report["source_files"] = [ref for _, _, ref in sources.files.values()]
    report["source_files_unchanged"] = True
    output_dir.mkdir(parents=True, exist_ok=True)
    for relative, raw, descriptor in exports:
        destination = output_dir / relative
        destination.mkdir(parents=True)
        (destination / "rubric_specification.json").write_bytes(raw)
        write_json(destination / "rubric-input.json", descriptor)
    write_json(output_dir / "resolution.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--path-map", action="append", default=[], metavar="OLD=NEW",
                        help="Explicit absolute prefix relocation, recorded in the report; may be repeated")
    args = parser.parse_args(argv)
    path_maps = []
    for value in args.path_map:
        old, separator, new = value.partition("=")
        if not separator or not old or not new:
            parser.error("--path-map requires OLD=NEW")
        path_maps.append((old, new))
    try:
        report = resolve_dataset(args.dataset_root, args.output_dir, path_maps=path_maps)
    except (ValueError, OSError) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps(report["summary"], ensure_ascii=False))
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from app.services.rubric_specification import specification_hash, validate_rubric_specification
from scripts.resolve_dataset_rubrics import resolve_dataset
from test_rubric_specification import specification


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=3) + "\n", encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def standard_parent(native):
    atoms = []
    for index, atom in enumerate(native["atoms"]):
        contract = atom["contract"]
        notes = {key: atom[key] for key in
                 ("requirement_id", "dimension", "category", "source_refs", "open_questions")}
        notes.update(native_atom_id=atom["id"], cases=contract["cases"])
        atoms.append({
            "atom_id": f"standard-{index}", "parent_id": "standard-parent",
            "text": atom["template"]["property"], "check": atom["template"]["observable"],
            "when": "；".join(contract["conditions"]), "do": contract["input_or_trigger"],
            "expect": contract["expected"],
            "evidence": list(dict.fromkeys(row["kind"] for row in contract["evidence"])),
            "tolerance": contract["tolerance"].get("value") or contract["tolerance"]["basis"],
            "source_quote": atom["source_refs"][0]["quote"], "notes": json.dumps(notes, ensure_ascii=False),
        })
    return {"parent_id": "standard-parent", "source_point_id": native["criterion_id"],
            "parent_text": native["original_text"], "weight": native["weight"], "atoms": atoms}


@pytest.fixture
def native_dataset(tmp_path):
    root = tmp_path / "dataset"
    spec = specification()
    # Neither standard nor native IDs encode the task or the selected revision.
    spec["input"]["rubrics"].extend([
        {"id": "missing-infra", "text": "Unpublished infrastructure parent", "weight": 2},
        {"id": "missing-semantic", "text": "Unpublished rejected parent", "weight": 5},
    ])
    spec["publication"] = "partial"
    spec["parent_status"] = [
        {"criterion_id": "r1", "status": "PUBLISHED"},
        {"criterion_id": "missing-infra", "status": "INFRA_FAILED", "reason": "Saved infrastructure failure"},
        {"criterion_id": "missing-semantic", "status": "SEMANTIC_REJECTED", "reason": "Saved review rejection"},
    ]
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["contract"]["conditions"].append("Second original condition")
    atom["contract"]["evidence"].append(deepcopy(atom["contract"]["evidence"][0]))
    atom["contract"]["cases"] = ["Original case retained"]
    selected = root / "specs/arbitrary-task/cp2-p0demo-v2"
    save(selected / "input.json", spec["input"])
    save(selected / "detailed_rubrics.json", spec)
    save(root / "specs/arbitrary-task/cp2-r99/detailed_rubrics.json", {"do_not_select": True})
    relative = (selected / "input.json").relative_to(root).as_posix()
    standard = {"schema_version": "rubric-decomposition/v1", "task_key": "arbitrary-task",
                "rounds": [{"round": 2, "prompt_path": relative, "rubric_path": relative,
                            "parents": [standard_parent(spec["detailed_rubrics"]["rubrics"][0])],
                            "hidden_parents": []}]}
    standard_path = root / "submissions/arbitrary-task.decomposition.json"
    save(standard_path, standard)
    save(root / "Golden20执行/分工包/any-group/分组清单.json", {
        "schema_version": "golden20-group-assignment/v1", "group": "any-group",
        "task_count": 1, "submission_root": "submissions", "tasks": [{"key": "arbitrary-task"}]})
    return root, tmp_path / "resolved", spec, selected, standard, standard_path


def test_native_exact_bytes_full_denominator_and_explicit_revision(native_dataset):
    root, output, spec, selected, _, _ = native_dataset
    before = {path: path.read_bytes() for path in root.rglob("*.json")}
    report = resolve_dataset(root, output)
    assert not report["errors"]
    summary = report["summary"]
    assert summary["native_original_parent_count"] == 3
    assert summary["native_published_parent_count"] == 1
    assert summary["native_unpublished_status_counts"] == {"INFRA_FAILED": 1, "SEMANTIC_REJECTED": 1}
    row = report["tasks"][0]["rounds"][0]
    descriptor_path = output / row["rubric_input_file"]
    descriptor = json.loads(descriptor_path.read_text())
    exported = descriptor_path.parent / descriptor["rubric_specification_file"]
    assert exported.read_bytes() == (selected / "detailed_rubrics.json").read_bytes()
    assert json.loads(exported.read_bytes()) == spec
    assert validate_rubric_specification(spec, descriptor["criteria"], prompt=descriptor["prompt"]) == spec
    assert descriptor["frozen_rubric_input"] == spec["input"]
    assert descriptor["history"] == spec["input"]["history"]
    assert descriptor["evaluation_readiness"] == "NOT_ASSESSED"
    assert len(descriptor["criteria"]) == 3
    from scripts.run_folder_trajectory import validate_checkpoint_specification
    assert descriptor["decomposition_harness"] == spec["harness"]
    assert validate_checkpoint_specification(descriptor, json.loads(exported.read_bytes())) == spec
    mapping = row["parents"][0]["atoms"][0]
    assert mapping["native_atom_id"] == "r1.a1"
    assert mapping["standard_atom_id"] == "standard-0"
    assert mapping["native_atom_sha256"] == specification_hash(spec["detailed_rubrics"]["rubrics"][0]["atoms"][0])
    assert row["parents"][1]["parent_status"]["reason"] == "Saved infrastructure failure"
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.parametrize("defect", [
    "expected", "evidence", "metadata", "duplicate_mapping", "missing_atom", "missing_parent",
    "wrong_parent", "input_drift", "missing_native", "unknown_native_id", "duplicate_standard_id",
])
def test_bad_native_mapping_records_error_and_exports_no_spec(native_dataset, defect):
    root, output, _, selected, standard, standard_path = native_dataset
    parent = standard["rounds"][0]["parents"][0]
    atom = parent["atoms"][0]
    if defect == "expected":
        atom["expect"] = "Changed expectation"
    elif defect == "evidence":
        atom["evidence"] = ["image"]
    elif defect in {"metadata", "unknown_native_id"}:
        notes = json.loads(atom["notes"])
        notes["cases" if defect == "metadata" else "native_atom_id"] = [] if defect == "metadata" else "invented"
        atom["notes"] = json.dumps(notes)
    elif defect in {"duplicate_mapping", "duplicate_standard_id"}:
        duplicate = deepcopy(atom)
        if defect == "duplicate_mapping":
            duplicate["atom_id"] = "second-standard-id"
        parent["atoms"].append(duplicate)
    elif defect == "missing_atom":
        parent["atoms"] = []
    elif defect == "missing_parent":
        standard["rounds"][0]["parents"] = []
    elif defect == "wrong_parent":
        atom["parent_id"] = "other"
    elif defect == "input_drift":
        request = json.loads((selected / "input.json").read_text())
        request["task_prompt"] += "Changed prompt"
        save(selected / "input.json", request)
    elif defect == "missing_native":
        (selected / "detailed_rubrics.json").unlink()
    save(standard_path, standard)
    report = resolve_dataset(root, output)
    assert report["summary"]["resolution_error_count"] == 1
    assert report["tasks"][0]["rounds"][0]["status"] == "RESOLUTION_ERROR"
    assert not list(output.rglob("rubric_specification.json"))
    assert (output / "resolution.json").exists()


def test_failed_checkpoint_stays_in_global_report_without_losing_successful_sibling(native_dataset):
    root, output, _, _, standard, standard_path = native_dataset
    failed = deepcopy(standard["rounds"][0])
    failed.update(round=3, rubric_path="missing/input.json", prompt_path="missing/input.json")
    standard["rounds"].append(failed)
    save(standard_path, standard)
    report = resolve_dataset(root, output)
    assert report["summary"]["checkpoint_count"] == 2
    assert report["summary"]["checkpoint_status_counts"] == {
        "NATIVE_CONTRACT_RESOLVED": 1, "RESOLUTION_ERROR": 1}
    assert report["errors"][0]["checkpoint"] == 3
    assert len(list(output.rglob("rubric_specification.json"))) == 1


@pytest.mark.parametrize("missing", ["rubric_path", "prompt_path", "round", "parents"])
def test_malformed_round_is_counted_and_later_round_still_exports(native_dataset, missing):
    root, output, _, _, standard, standard_path = native_dataset
    failed = deepcopy(standard["rounds"][0])
    failed["round"] = 3
    del failed[missing]
    standard["rounds"].insert(0, failed)
    save(standard_path, standard)
    report = resolve_dataset(root, output)
    assert report["summary"]["checkpoint_count"] == 2
    assert report["summary"]["resolution_error_count"] == 1
    rows = report["tasks"][0]["rounds"]
    assert rows[0]["status"] == "RESOLUTION_ERROR"
    assert rows[1]["status"] == "NATIVE_CONTRACT_RESOLVED"
    assert (output / rows[1]["rubric_input_file"]).exists()
    if missing in {"round", "parents"}:
        assert rows[0]["standard_parent_count"] is None
        assert report["summary"]["unreadable_standard_checkpoint_count"] == 1


def make_selection_dataset(native_dataset):
    root, output, spec, _, standard, standard_path = native_dataset
    task = standard["task_key"]
    request = deepcopy(spec["input"])
    request["rubrics"] = request["rubrics"][:1]
    request["rubrics"].append({"id": "shared-reference", "text": "Shared non-scoring reference", "weight": 1})
    base = root / "reviewed"
    old_prefix = Path("/old-dataset")
    def selection(req, edition):
        return {"schema": "explicit_current_source_selection_v1", "source_edition": edition,
                "formal_ranking_ready": False,
                "requests": [{"task_id": task, "checkpoint": 2,
                              "request": req, "request_sha256": specification_hash(req)}]}
    manual_request = deepcopy(request)
    manual_request["rubrics"][0]["text"] += " Previous edition"
    manual_selection_hash = save(base / "selection-w175.json", selection(manual_request, "W175"))
    save(base / "selection-w176.json", selection(request, "W176"))
    save(base / "manual-reviewed-selection-manifest.json", {
        "schema": "manual_reviewed_delivery_selection_v1", "source_selection_file": "selection-w175.json",
        "source_selection_sha256": manual_selection_hash, "bundle_root": "manual-bundles"})
    save(base / "portal-current-selection-manifest.json", {
        "schema": "portal_current_selection_v1", "file": "selection-w175.json", "sha256": manual_selection_hash})
    bundle_path = base / f"manual-bundles/{task}/CP02/manual-reviewed-atomic-bundle.json"
    save(bundle_path, {
        "schema": "manual_reviewed_atomic_bundle_v1", "task_id": task, "checkpoint": 2,
        "source_selection_ref": {"file": str(old_prefix / "reviewed/selection-w175.json"),
                                 "sha256": manual_selection_hash},
        "full_current_request": manual_request, "full_current_request_raw_sha256": specification_hash(manual_request),
        "parents": [{"parent_id": "r1", "status": "MANUAL_ROW_ADOPTED_COMPLETE"},
                    {"parent_id": "shared-reference", "status": "MANUAL_SHARED_SCOPE_REFERENCE"}],
        "shared_scope_references": [{"parent_id": "shared-reference", "extra_scoring_weight_applied": False}],
        "adopted_rows": [{"parent_id": "r1", "after_row": spec["detailed_rubrics"]["rubrics"][0]}],
    })
    for field in ("rubric_path", "prompt_path"):
        standard["rounds"][0][field] = str(old_prefix / "reviewed/selection-w176.json")
    # No native ID metadata is required or inferred for selection-only sources.
    standard["rounds"][0]["parents"][0]["atoms"][0]["notes"] = "Unassembled source"
    save(standard_path, standard)
    return root, output, base, bundle_path, [(old_prefix, root)]


def test_selection_only_keeps_w176_and_manual_w175_distinct(native_dataset):
    root, output, _, _, maps = make_selection_dataset(native_dataset)
    report = resolve_dataset(root, output, path_maps=maps)
    assert not report["errors"]
    row = report["tasks"][0]["rounds"][0]
    assert row["status"] == "SOURCE_SELECTION_ONLY"
    assert row["source_edition"] == "W176"
    assert row["related_sources"]["manual_source_edition"] == "W175"
    assert row["source_selection"]["sha256"] != row["related_sources"]["manual_source_selection"]["sha256"]
    assert row["source_selection"]["relocation"]["old_prefix"] == "/old-dataset"
    assert row["parents"][0]["atoms"][0]["mapping_status"] == "UNRESOLVED_EXECUTABLE_SOURCE"
    assert row["parents"][1]["manual_shared_scope_reference"]["extra_scoring_weight_applied"] is False
    assert row["source_parents_not_in_standard"] == 1
    assert row["evaluation_readiness"] == "NOT_ASSESSED"
    assert "rubric_input_file" not in row
    assert not list(output.rglob("rubric_specification.json"))


@pytest.mark.parametrize("defect", ["no_path_map", "manual_hash", "manual_request", "request_hash", "duplicate_request"])
def test_selection_failures_do_not_create_executable_inputs(native_dataset, defect):
    root, output, base, bundle_path, maps = make_selection_dataset(native_dataset)
    if defect == "no_path_map":
        maps = []
    elif defect == "manual_hash":
        path = base / "manual-reviewed-selection-manifest.json"
        data = json.loads(path.read_text())
        data["source_selection_sha256"] = "0" * 64
        save(path, data)
    elif defect == "manual_request":
        data = json.loads(bundle_path.read_text())
        data["full_current_request"]["task_prompt"] += "Changed"
        save(bundle_path, data)
    else:
        path = base / "selection-w176.json"
        data = json.loads(path.read_text())
        if defect == "request_hash":
            data["requests"][0]["request_sha256"] = "0" * 64
        else:
            data["requests"].append(deepcopy(data["requests"][0]))
        save(path, data)
    report = resolve_dataset(root, output, path_maps=maps)
    assert report["summary"]["resolution_error_count"] == 1
    assert not list(output.rglob("rubric_specification.json"))


def test_cannot_write_into_dataset_or_overwrite_existing_results(native_dataset):
    root, output, *_ = native_dataset
    with pytest.raises(ValueError, match="outside"):
        resolve_dataset(root, root / "output")
    output.mkdir()
    (output / "keep.txt").write_text("existing")
    with pytest.raises(ValueError, match="never overwritten"):
        resolve_dataset(root, output)
    assert (output / "keep.txt").read_text() == "existing"

from copy import deepcopy
import hashlib
import json

import pytest

from app.services.rubric_specification import (
    CANDIDATE_SCHEMA, bind_frozen_pack, specification_hash, validate_rubric_specification,
)
from scripts.assemble_dataset_rubrics import (
    References, assemble_checkpoint, assemble_dataset, check_projection, context_matches, load_bundle,
    manual_disposition, parent_alignment, registered_row, remap_row,
)
from scripts.resolve_dataset_rubrics import Sources, resolve_native, standard_parents
from test_rubric_specification import specification


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    return {"file": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def exported(row):
    atoms = []
    for atom in row["atoms"]:
        contract = atom["contract"]
        evidence = [*contract["evidence"],
                    *(e for route in contract.get("evidence_any_of", []) for e in route)]
        atoms.append({
            "atom_id": atom["id"], "parent_id": row["criterion_id"],
            "text": atom["template"]["property"], "check": atom["template"]["observable"],
            "when": "\n".join(contract["conditions"]), "do": contract["input_or_trigger"],
            "expect": contract["expected"],
            "evidence": list(dict.fromkeys("code" if e["kind"] == "source" else e["kind"] for e in evidence)),
            "source_quote": next(r["quote"] for r in atom["source_refs"] if r["purpose"] == "requirement"),
        })
    for index, unresolved in enumerate(row["unresolved"]):
        atoms.append({"atom_id": f"explicit-unresolved-{index}", "parent_id": row["criterion_id"],
                      "text": "Source requirement not uniquely adjudicable", "evidence": ["other"],
                      "check": unresolved["source_quote"], "source_quote": unresolved["source_quote"],
                      "expect": unresolved["reason"],
                      "notes": "Unresolved source obligation; never an invented game PASS."})
    return {"parent_id": row["criterion_id"], "source_point_id": row["criterion_id"],
            "parent_text": row["original_text"], "weight": row["weight"], "atoms": atoms}


def setup_rows():
    native = specification()
    row = native["detailed_rubrics"]["rubrics"][0]
    ids = {a["id"]: "explicit-namespace::" + a["id"] for a in row["atoms"]}
    mapped = remap_row(row, {"r1": "r1"}, 2, ids)
    bundle = {
        "full_current_request": deepcopy(native["input"]), "bundle_sha256": "c" * 64,
        "adopted_rows": [{"parent_id": "r1", "after_row": deepcopy(row),
                          "after_row_sha256": specification_hash(row), "atom_identity_map": ids,
                          "manual_review_ref": {"file": "verified-review.json", "sha256": "d" * 64},
                          "adoption_kind": "unchanged_independent_manual_audit",
                          "complete_parent_atomic_adoption": True, "manual_source_limits": []}],
        "shared_scope_references": [],
    }
    return native, bundle, mapped


def standards(*rows):
    return standard_parents({"parents": [exported(r) for r in rows]}, "/rounds/0")


def test_manual_import_preserves_contract_cases_and_scored_denominator():
    _, bundle, row = setup_rows()
    bundle["full_current_request"]["rubrics"].append({"id": "missing", "text": "Not yet published", "weight": 3})
    original = deepcopy(row)
    spec, ledger = assemble_checkpoint({"request": bundle["full_current_request"]}, bundle,
                                      standards(row), {}, None)
    assert len(spec["input"]["rubrics"]) == 2
    assert spec["detailed_rubrics"]["rubrics"] == [original]
    assert spec["assurance_mode"] == "independent_review"
    assert spec["harness"] == "dataset_verified_source_import"
    assert spec["review_origin"]["formal_provider_approval_inherited"] is False
    assert ledger[1]["status"] == "UNRESOLVED_SOURCE"
    assert validate_rubric_specification(spec) == spec
    from scripts.run_folder_trajectory import validate_checkpoint_specification
    descriptor = {"prompt": spec["input"]["task_prompt"], "frozen_rubric_input": spec["input"],
                  "criteria": [{"id": p["id"], "description": p["text"], "weight": p["weight"]}
                               for p in spec["input"]["rubrics"]]}
    assert validate_checkpoint_specification(descriptor, spec) == spec


def test_standard_parent_absent_from_selected_request_is_rejected():
    native, bundle, row = setup_rows()
    extra = remap_row(row, {"r1": "standard-only"}, native["input"]["checkpoint"],
                      {atom["id"]: "extra::" + atom["id"] for atom in row["atoms"]})
    with pytest.raises(ValueError, match="Standard parents absent from selected source"):
        assemble_checkpoint({"request": native["input"]}, bundle, standards(row, extra), {}, None)


def test_unique_exact_parent_rename_updates_current_refs_without_inference():
    _, bundle, row = setup_rows()
    current = deepcopy(bundle["full_current_request"])
    current["rubrics"][0]["id"] = "arbitrary-renamed-id"
    mapping = parent_alignment(bundle["full_current_request"], current)
    assert mapping == {"r1": "arbitrary-renamed-id"}
    assert context_matches(bundle["full_current_request"], current, mapping)
    renamed = remap_row(row, mapping, 2)
    spec, ledger = assemble_checkpoint({"request": current}, bundle, standards(renamed), {}, None)
    assert spec["detailed_rubrics"]["rubrics"] == [renamed]
    assert ledger[0]["origin"]["parent_identity_map"] == mapping
    assert all(ref["criterion_id"] == "arbitrary-renamed-id"
               for atom in renamed["atoms"] for ref in atom["source_refs"]
               if ref["purpose"] == "requirement")
    ambiguous = deepcopy(current)
    ambiguous["rubrics"].append({**current["rubrics"][0], "id": "second-equally-plausible-id"})
    assert parent_alignment(bundle["full_current_request"], ambiguous) == {}


def test_changed_sibling_requires_real_context_followup_but_unchanged_cp_works():
    _, bundle, row = setup_rows()
    bundle["full_current_request"]["rubrics"].append({"id": "sibling", "text": "Before", "weight": 1})
    current = deepcopy(bundle["full_current_request"])
    current["rubrics"][-1]["text"] = "Expanded requirements"
    spec, ledger = assemble_checkpoint({"request": current}, bundle, standards(row), {}, None)
    assert spec is None
    assert "current-context followup" in ledger[0]["attempts"][0]["error"]
    spec, _ = assemble_checkpoint({"request": bundle["full_current_request"]}, bundle, standards(row), {}, None)
    assert spec is not None


def test_native_parent_rename_is_unique_body_mapping_and_preserves_full_atom(tmp_path):
    native, _, _ = setup_rows()
    current = deepcopy(native["input"])
    current["rubrics"][0]["id"] = "renamed"
    ref = save(tmp_path / "native.json", native)
    row, review, _, origin, _ = registered_row(
        {"specification": ref}, "renamed", current, References(Sources(tmp_path)))
    expected = remap_row(native["detailed_rubrics"]["rubrics"][0], {"r1": "renamed"}, 2)
    assert row == expected
    assert review["criterion_id"] == "renamed"
    assert origin["parent_identity_map"] == {"r1": "renamed"}


def test_source_limits_are_scoped_metadata_and_real_unresolved_is_preserved():
    _, bundle, row = setup_rows()
    rec = bundle["adopted_rows"][0]
    rec.update(complete_parent_atomic_adoption=False,
               adoption_kind="unchanged_independent_manual_limited_audit",
               manual_source_limits=["Ordinary cases remain measurable; do not invent a boundary threshold."])
    spec, ledger = assemble_checkpoint({"request": bundle["full_current_request"]}, bundle, standards(row), {}, None)
    assert not spec["detailed_rubrics"]["rubrics"][0]["unresolved"]
    assert ledger[0]["manual_source_limits"] == rec["manual_source_limits"]
    issue = {"source_quote": row["original_text"], "reason": "Actual source definition is missing"}
    rec["after_row"]["unresolved"] = [issue]
    row["unresolved"] = [issue]
    spec, ledger = assemble_checkpoint({"request": bundle["full_current_request"]}, bundle, standards(row), {}, None)
    assert spec["detailed_rubrics"]["rubrics"][0]["unresolved"] == [issue]
    assert ledger[0]["status"] == "ASSEMBLED_WITH_SOURCE_LIMITS"
    bad = exported(row)
    bad["atoms"][-1]["expect"] = "Invented resolution"
    with pytest.raises(ValueError, match="Unmapped"):
        check_projection(bad, row)


def test_existing_advisory_retains_real_findings_and_or_contract(tmp_path):
    native, bundle, _ = setup_rows()
    row = native["detailed_rubrics"]["rubrics"][0]
    row["atoms"][0]["contract"]["evidence_any_of"] = [
        [{"kind": "state", "requirement": "Real matching state"}],
        [{"kind": "source", "requirement": "Complete invoked source path"}],
    ]
    issue = {"kind": "OMITTED_REQUIREMENT", "atom_ids": [], "source_quote": row["original_text"],
             "explanation": "Actual preserved finding", "counterexample": "An unchecked source case"}
    semantic = {"rubrics": [{"criterion_id": "r1", "issues": [issue]}]}
    native.pop("semantic_review")
    native.update(assurance_mode="advisory_audit", semantic_audit=semantic,
                  joint_audit={"checked_original_ids": ["r1"], "checked_parent_ids": ["r1"],
                               "issues": ["Real open audit finding"], "semantic_audit": semantic})
    ref = save(tmp_path / "native.json", native)
    spec, ledger = assemble_checkpoint({"request": native["input"]}, bundle, standards(row),
                                      {"r1": {"specification": ref}}, References(Sources(tmp_path)))
    assert spec["assurance_mode"] == "advisory_audit"
    assert spec["semantic_audit"] == semantic
    assert spec["joint_audit"]["issues"] == ["Real open audit finding"]
    assert spec["detailed_rubrics"]["rubrics"] == [row]
    assert ledger[0]["origin"]["original_assurance_mode"] == "advisory_audit"
    validate_rubric_specification(spec)


def test_legacy_rejection_cannot_be_relabelled_advisory_or_replaced_by_old_manual(tmp_path):
    native, bundle, row = setup_rows()
    native["semantic_review"]["rubrics"][0]["issues"] = [{
        "kind": "OMITTED_REQUIREMENT", "atom_ids": [], "source_quote": row["original_text"],
        "explanation": "Original rejection", "counterexample": "Missing required behavior"}]
    ref = save(tmp_path / "rejected.json", native)
    spec, ledger = assemble_checkpoint({"request": native["input"]}, bundle, standards(row),
                                      {"r1": {"specification": ref}}, References(Sources(tmp_path)))
    assert spec is None
    assert "rejections" in ledger[0]["attempts"][0]["error"]


def test_missing_registered_bytes_can_reuse_verified_manual_but_changed_body_cannot(tmp_path):
    native, bundle, row = setup_rows()
    refs = References(Sources(tmp_path))
    group = {"specification": {"file": "/unavailable/source.json", "sha256": "f" * 64}}
    spec, _ = assemble_checkpoint({"request": native["input"]}, bundle, standards(row), {"r1": group}, refs)
    assert spec is not None
    native["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["expected"] += " Changed"
    group["specification"] = save(tmp_path / "changed.json", native)
    spec, ledger = assemble_checkpoint({"request": native["input"]}, bundle, standards(row), {"r1": group}, refs)
    assert spec is None
    assert ledger[0]["attempts"][0]["kind"] == "current_registry"


def test_shared_scope_exclusion_preserves_original_source_and_owners():
    _, bundle, row = setup_rows()
    shared = {"id": "shared", "text": "Shared reference", "weight": 1}
    bundle["full_current_request"]["rubrics"].append(shared)
    source_ref = {"kind": "rubric", "checkpoint": 2, "criterion_id": "shared",
                  "quote": "Shared reference", "purpose": "definition", "supports": "Definition only"}
    row["atoms"][0]["source_refs"].append(deepcopy(source_ref))
    bundle["adopted_rows"][0]["after_row"]["atoms"][0]["source_refs"].append(source_ref)
    disposition = {"parent_id": "shared", "owner_parent_ids": ["r1"], "extra_scoring_weight_applied": False}
    bundle["shared_scope_references"] = [disposition]
    spec, ledger = assemble_checkpoint({"request": bundle["full_current_request"]}, bundle, standards(row), {}, None)
    assert [p["id"] for p in spec["input"]["rubrics"]] == ["r1"]
    assert spec["input"]["reference_rubrics"] == [shared]
    assert spec["detailed_rubrics"]["rubrics"] == [row]
    assert [p["id"] for p in spec["review_origin"]["original_full_request"]["rubrics"]] == ["r1", "shared"]
    assert ledger[-1]["status"] == "VERIFIED_NONSCORING_SHARED_REFERENCE"
    assert ledger[-1]["shared_scope"] == disposition
    assert validate_rubric_specification(spec) == spec


def test_registered_reference_context_must_match_current_source(tmp_path):
    native, _, _ = setup_rows()
    shared = {"id": "shared", "text": "Shared reference", "weight": 1}
    native["input"]["reference_rubrics"] = [shared]
    current = deepcopy(native["input"])
    current.pop("reference_rubrics")
    current["rubrics"].append(deepcopy(shared))
    ref = save(tmp_path / "native.json", native)
    group = {"specification": ref}
    assert registered_row(group, "r1", current, References(Sources(tmp_path)))[0] == native["detailed_rubrics"]["rubrics"][0]
    for field, value in [("text", "Altered reference"), ("weight", 2)]:
        changed = deepcopy(current)
        changed["rubrics"][-1][field] = value
        with pytest.raises(ValueError, match="context changed"):
            registered_row(group, "r1", changed, References(Sources(tmp_path)))


def test_portable_reference_uses_exact_hash_not_highest_version(tmp_path):
    expected = {"version": "old-but-explicitly-selected"}
    exact = save(tmp_path / "Golden20执行/复核更新/v12/renamed.json", expected)
    save(tmp_path / "Golden20执行/复核更新/v999/source.json", {"wrong": "newer"})
    refs = References(Sources(tmp_path))
    value, provenance = refs.read({"file": "/old/source.json", "sha256": exact["sha256"]})
    assert value == expected
    assert provenance["file"].endswith("/v12/renamed.json")
    with pytest.raises(FileNotFoundError):
        refs.read({"file": "/old/source.json", "sha256": "a" * 64})


def test_bundle_checks_attachment_bytes_before_invoking_original_verifier(tmp_path):
    attachment = save(tmp_path / "receipt.json", {"actual_independent_review": True})
    bundle_path = tmp_path / "bundle.json"
    save(bundle_path, {"attachment_manifest": {attachment["sha256"]: {"relative_file": "receipt.json"}}})
    called = []
    def verify(bundle, selected, actual, objects):
        called.append((selected, actual, objects))
        return {"status": "MANUAL_BUNDLE_INTEGRITY_VALID"}
    _, _, result = load_bundle(Sources(tmp_path), bundle_path, {"selected": True}, {"actual": True}, verify)
    assert result["status"] == "MANUAL_BUNDLE_INTEGRITY_VALID"
    assert called[0][2][attachment["sha256"]] == {"actual_independent_review": True}
    save(tmp_path / "receipt.json", {"actual_independent_review": False})
    with pytest.raises(ValueError, match="hash mismatch"):
        load_bundle(Sources(tmp_path), bundle_path, {}, {}, verify)
    assert len(called) == 1


@pytest.mark.parametrize("defect", [None, "same_author", "row_hash", "packet_body"])
def test_manual_disposition_binds_actual_review_to_exact_full_context_and_row(tmp_path, defect):
    native, _, row = setup_rows()
    packet = {"author_agent": "author", "group": {
        "request": native["input"], "detailed_rubrics": {"rubrics": [row]}}}
    if defect == "packet_body":
        packet["group"]["request"] = {**native["input"], "task_prompt": "Changed"}
    packet_ref = save(tmp_path / "packet.json", packet)
    reviewer = "author" if defect == "same_author" else "different-reviewer"
    review = {"schema": "independent_manual_source_packet_disposition_v1", "author_agent": "author",
              "reviewer_agent": reviewer, "items": [{"input_ref": packet_ref, "parents": [
                  {"parent_id": "r1", "row_sha256": "0" * 64 if defect == "row_hash" else specification_hash(row),
                   "decision": "ACCEPT_SOURCE_CONTRACT_REVISION"}]}]}
    review_ref = save(tmp_path / "review.json", review)
    spec = {"source_packet_ref": packet_ref, "actual_manual_disposition_ref": review_ref,
            "author_agent": "author", "reviewer_agent": reviewer, "input": native["input"],
            "full_source_request_sha256": specification_hash(native["input"])}
    refs = References(Sources(tmp_path))
    if defect:
        with pytest.raises(ValueError):
            manual_disposition(spec, row, refs)
    else:
        assert manual_disposition(spec, row, refs)["kind"] == "VERIFIED_MANUAL_SOURCE_DISPOSITION"


def test_assembly_rejects_external_verifier_without_explicit_trust(tmp_path):
    output = tmp_path / "assembled"
    with pytest.raises(ValueError, match="--trust-dataset-verifier"):
        assemble_dataset(tmp_path, output)
    assert not output.exists()


@pytest.mark.parametrize("source", ["native", "registry", "overlay"])
def test_frozen_pack_is_not_a_reviewed_dataset_source(tmp_path, source):
    original = specification()
    request = original["input"]
    row = request["rubrics"][0]
    criteria = [{"id": row["id"], "description": row["text"], "weight": row["weight"],
                 "rubric_track": "public"}]
    candidate = {
        "schema": CANDIDATE_SCHEMA,
        "source": {"schema": "rubric-decomposition/v1", "task": "synthetic", "sha256": "1" * 64},
        "input_sha256": specification_hash({"request": request, "parent_tracks": {row["id"]: "public"}}),
        "detailed_rubrics": original["detailed_rubrics"],
    }
    frozen = bind_frozen_pack(candidate, request, criteria)
    ref = save(tmp_path / "detailed_rubrics.json", frozen)
    sources = Sources(tmp_path)
    group = {"specification": ref}
    if source == "overlay":
        group = {"specification": save(tmp_path / "reviewed.json", original),
                 "atom_overlays": [{"source_spec_ref": ref}]}
    with pytest.raises(ValueError, match="Expected a reviewed rubric_decomposition"):
        if source == "native":
            resolve_native(sources, tmp_path / "input.json", request, {}, {}, "/rounds/0")
        else:
            registered_row(group, row["id"], request, References(sources))

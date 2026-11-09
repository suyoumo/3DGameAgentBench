import copy
import json
from pathlib import Path

import pytest

from scripts import run_parent_completeness_pilot as pilot


def native_inputs():
    atom = {"id": pilot.CHILD_IDS[2], "dimension": "LOGIC", "contract": {
        "expected": "elapsed time increases", "evidence": [
            {"kind": "state", "requirement": "actual elapsed_time"},
            {"kind": "image", "requirement": "original browser view", "temporal_role": "context"}]}}
    plan = {"scenarios": [{"id": "start", "source_evidence": ["LOCAL_SOURCE_SENTINEL"]}]}
    runtime = [{"id": "start", "actions": [
        {"action_index": 0, "action": {"kind": "press", "key": "Enter"}, "input_edges": [{"kind": "press"}]},
        {"action_index": 1, "action": {"kind": "wait", "ms": 700}, "input_edges": []}],
        "events": [
            {"stage": "original", "state": {"elapsed_time": 0}, "screenshot": "before.png"},
            {"stage": "action", "action_index": 0, "state": {"elapsed_time": 1}, "screenshot": "after.png"},
            {"stage": "action", "action_index": 1, "state": {}},
            {"stage": "action", "action_index": 9, "state": None},
            {"stage": "prepared", "action_index": 0, "state": ""}],
        "samples": [{"state": {"elapsed_time": 2}}, {"state": {}}]}]
    return atom, plan, runtime


def scoped_spec():
    return {"detailed_rubrics": {"rubrics": [{"criterion_id": "C1#1",
        "atoms": [{"id": atom_id} for atom_id in pilot.CHILD_IDS]}]}}


def test_native_prompt_exposes_only_actual_legal_refs_without_sending_source_or_labels():
    atom, plan, runtime = native_inputs()
    originals = copy.deepcopy((atom, plan, runtime))
    prompt, images, legal = pilot.build_native_prompt(atom, "Timer increases after Enter", plan, runtime)
    payload = json.loads(prompt.split("EVIDENCE JSON:\n", 1)[1])
    assert legal == [
        {"kind": "state", "event_index": 0}, {"kind": "image", "event_index": 0},
        {"kind": "state", "event_index": 1}, {"kind": "image", "event_index": 1},
        {"kind": "event", "event_index": 1}, {"kind": "event", "event_index": 2},
        {"kind": "state", "sample_index": 0}]
    assert payload["legal_evidence_refs"] == legal
    assert images == [(0, "before.png"), (1, "after.png")]
    assert {"source", "source_projections", "omitted_files", "reference_labels", "variant"}.isdisjoint(payload)
    assert "LOCAL_SOURCE_SENTINEL" not in prompt
    assert payload["atom"]["contract"]["evidence"][1]["temporal_role"] == "context"
    assert (atom, plan, runtime) == originals
    assert "action_index is a runtime association, NOT a reference key" in prompt
    assert "all scoped scenarios" not in prompt and "valid=false" not in prompt
    assert "actual signed values in time order" in prompt
    assert "other image roles and all video require rendered_sequence" in prompt


@pytest.mark.parametrize("records,field", [("events", "event_index"), ("samples", "sample_index")])
@pytest.mark.parametrize("value", [9, False, 0.0])
def test_prompt_index_annotations_cannot_overwrite_conflicting_archived_indices(records, field, value):
    atom, plan, runtime = native_inputs()
    runtime[0][records][0][field] = value
    with pytest.raises(ValueError, match="conflicts with its actual array position"):
        pilot.build_native_prompt(atom, "Timer", plan, runtime)


def test_prompt_labels_actual_indices_without_mutating_runtime_or_forcing_context_image_proof():
    atom, plan, runtime = native_inputs()
    atom["template"] = {"temporal_mode": "sequence", "throughout": False}
    original = copy.deepcopy(runtime)
    prompt, _, _ = pilot.build_native_prompt(atom, "Timer", plan, runtime)
    payload = json.loads(prompt.split("EVIDENCE JSON:\n", 1)[1])
    assert runtime == original
    assert [e["event_index"] for e in payload["runtime"][0]["events"]] == list(range(5))
    assert [s["sample_index"] for s in payload["runtime"][0]["samples"]] == [0, 1]
    assert "ATOM-SPECIFIC EVIDENCE RULE" not in prompt


def test_temporal_visual_prompt_requires_inspecting_world_not_constant_state():
    atom, plan, runtime = native_inputs()
    atom["template"] = {"temporal_mode": None, "throughout": True}
    atom["contract"]["evidence"][1].pop("temporal_role")
    prompt, _, _ = pilot.build_native_prompt(atom, "World stationary", plan, runtime)
    assert "ATOM-SPECIFIC EVIDENCE RULE" in prompt
    assert "does not require a video container" in prompt
    assert "cannot replace inspecting the visual target" in prompt
    assert "including the intermediate captures" in prompt
    assert "literal video or every-frame obligation" in prompt


@pytest.mark.parametrize("extra", [
    {"failure_basis": "source_proven_missing"},
    {"missing_feature_evidence": {"scope": "necessary_behavior_absent"}},
    {"temporal_evidence": {"basis": "source_runtime"}},
    {"evidence_refs": [{"kind": "source", "path": "index.html", "quote": "elapsed = 0"}]}])
def test_source_routes_are_rejected_even_with_a_native_atom_identity(extra):
    atom, plan, runtime = native_inputs()
    _, _, legal = pilot.build_native_prompt(atom, "Timer", plan, runtime)
    response = {"atom_id": atom["id"], "case_id": "default", "status": "FAIL", "evidence_refs": []}
    response.update(extra)
    with pytest.raises(ValueError, match="source|Source|reference"):
        pilot.validate_native_response(response, atom["id"], legal)


@pytest.mark.parametrize("reference", [
    {"kind": "event", "action_index": 0}, {"kind": "event", "event_index": 0},
    {"kind": "event", "event_index": 3}, {"kind": "event", "event_index": 4},
    {"kind": "state", "event_index": 2}, {"kind": "state", "sample_index": 1},
    {"kind": "image", "sample_index": 0}, {"kind": "image", "event_index": 2},
    {"kind": "state", "event_index": False}, {"kind": "state", "sample_index": 0.0}])
def test_refs_cannot_invent_states_images_actions_or_use_action_index(reference):
    atom, plan, runtime = native_inputs()
    _, _, legal = pilot.build_native_prompt(atom, "Timer", plan, runtime)
    response = {"atom_id": atom["id"], "case_id": "default", "evidence_refs": [reference]}
    with pytest.raises(ValueError, match="reference"):
        pilot.validate_native_response(response, atom["id"], legal)


def test_native_unknown_is_completed_without_fabricated_refs():
    response = {"valid": True, "issues": [], "scenario_id": "start",
                "atom_id": pilot.CHILD_IDS[0], "case_id": "default", "status": "UNKNOWN",
                "unknown_reason": "insufficient evidence in the frozen window", "evidence_refs": []}
    pilot.validate_native_response(response, pilot.CHILD_IDS[0], [])


@pytest.mark.parametrize("variants", [[], ["candidate", "candidate"], ["other"], [None],
                                      "candidate", ["candidate", 3], None])
def test_variant_scope_requires_nonempty_unique_known_names(variants):
    with pytest.raises(ValueError, match="nonempty, unique"):
        pilot.protocol_variants({"variants": variants, "planned_judgments": 16})


@pytest.mark.parametrize("count", [0, 8, 15, 32, 16.0, True, None])
def test_two_variant_protocol_rejects_forged_or_incomplete_slot_counts(count):
    with pytest.raises(ValueError, match="all four siblings and both repeats"):
        pilot.protocol_variants({"variants": ["candidate", "decreasing_timer"], "planned_judgments": count})


def test_two_variants_keep_all_four_children_and_legacy_scope_defaults_to_four_variants():
    variants = pilot.protocol_variants({"variants": ["candidate", "decreasing_timer"], "planned_judgments": 16})
    assert variants == ("candidate", "decreasing_timer")
    jobs = pilot.judgment_jobs(scoped_spec(), variants)
    assert len(jobs) == 16
    assert {(variant, atom["id"], repeat) for variant, atom, repeat in jobs} == {
        (variant, atom_id, repeat) for variant in variants for atom_id in pilot.CHILD_IDS for repeat in (1, 2)}
    assert pilot.protocol_variants({"planned_judgments": 32}) == pilot.VARIANTS


@pytest.mark.parametrize("defect", ["missing", "duplicate", "unknown", "wrong_parent", "extra_parent"])
def test_specification_cannot_omit_or_replace_siblings(defect):
    spec = scoped_spec()
    parent = spec["detailed_rubrics"]["rubrics"][0]
    if defect == "missing":
        parent["atoms"].pop()
    elif defect == "duplicate":
        parent["atoms"][-1] = parent["atoms"][0].copy()
    elif defect == "unknown":
        parent["atoms"][-1]["id"] = "invented"
    elif defect == "wrong_parent":
        parent["criterion_id"] = "C2#1"
    else:
        spec["detailed_rubrics"]["rubrics"].append(copy.deepcopy(parent))
    with pytest.raises(ValueError, match="all four original"):
        pilot.atoms(spec)


def test_frozen_scope_checks_only_selected_captures_but_never_skips_siblings(tmp_path, monkeypatch):
    spec = scoped_spec()
    specification = tmp_path / "specification.json"
    specification.write_text(json.dumps(spec))
    monkeypatch.setattr(pilot, "evaluator_fingerprint", lambda: ({}, "test-evaluator"))
    selected = ["candidate", "decreasing_timer"]
    for name in selected:
        work = tmp_path / name
        work.mkdir()
        (work / "runtime.json").write_text("[]")
        (work / "capture-manifest.json").write_text(json.dumps({
            "runtime.json": pilot.file_sha256(work / "runtime.json")}))
    protocol = {"variants": selected, "planned_judgments": 16, "policy": pilot.POLICY,
        "evaluator_code_sha256": "test-evaluator", "runner_sha256": pilot.file_sha256(Path(pilot.__file__)),
        "specification_sha256": pilot.file_sha256(specification)}
    (tmp_path / "protocol.json").write_text(json.dumps(protocol))
    assert pilot.check_frozen(tmp_path) == tuple(selected)
    spec["detailed_rubrics"]["rubrics"][0]["atoms"].pop()
    specification.write_text(json.dumps(spec))
    protocol["specification_sha256"] = pilot.file_sha256(specification)
    (tmp_path / "protocol.json").write_text(json.dumps(protocol))
    with pytest.raises(ValueError, match="all four original"):
        pilot.check_frozen(tmp_path)


def reviewed_capture(tmp_path):
    (tmp_path / "protocol.json").write_text('{"variants":["candidate"]}')
    work = tmp_path / "candidate"
    work.mkdir()
    (work / "runtime.json").write_text('{"observed":"original"}')
    (work / "capture-manifest.json").write_text(json.dumps({
        "runtime.json": pilot.file_sha256(work / "runtime.json")}))
    review = {"status": "reviewed", "reviewer": "independent-reviewer",
        "protocol_sha256": pilot.file_sha256(tmp_path / "protocol.json"),
        "per_variant": {"candidate": {"capture_manifest": {
            "sha256": pilot.file_sha256(work / "capture-manifest.json")}}}}
    (tmp_path / "reference-review.json").write_text(json.dumps(review))
    return work


def test_reduced_manifest_cannot_hide_changed_capture_from_review(tmp_path):
    work = reviewed_capture(tmp_path)
    pilot.check_review(tmp_path, ("candidate",))
    (work / "runtime.json").write_text('{"observed":"changed"}')
    (work / "capture-manifest.json").write_text("{}")
    # A manifest-only check would miss the changed runtime after the entry is removed.
    pilot.verify(work, pilot.read(work / "capture-manifest.json"))
    with pytest.raises(ValueError, match="Reviewed capture manifest changed"):
        pilot.check_review(tmp_path, ("candidate",))


def test_review_must_cover_every_frozen_variant(tmp_path):
    reviewed_capture(tmp_path)
    with pytest.raises(ValueError, match="exactly the frozen variants"):
        pilot.check_review(tmp_path, ("candidate", "decreasing_timer"))

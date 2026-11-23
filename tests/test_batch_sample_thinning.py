"""Deterministic sample thinning of a batch judgment: each scene declares its own omission."""
import copy
import json

import pytest

from app.services.judgment_sample_visibility import sample_visibility, validate_check_visibility
from app.services.scene_payload import fit_judgment_samples


def samples(count, action_span=100):
    return [{"stage": "sample", "action_index": i // action_span, "t_ms": 25 * i,
             "state": {"observation": str(i).zfill(4) * 120}} for i in range(count)]


def scene_material(scenes):
    """A judged batch: one plan scene and one runtime row per entry, each with its own samples."""
    specification = {"detailed_rubrics": {"rubrics": [{"criterion_id": f"C{index}", "weight": 1,
        "atoms": [{"id": f"a{index}", "dimension": "LOGIC",
                   "template": {"throughout": False, "temporal_mode": None},
                   "contract": {"evidence": [{"kind": "state", "requirement": "count"}],
                                "expected": "the count"}}]}
        for index, _ in enumerate(scenes, 1)]}}
    plan = {"insertions": [], "scenarios": [{
        "id": f"scene-{index}", "criterion_id": f"C{index}", "depends_on": [], "prepare_js": "null",
        "actions": [{"kind": "wait", "ms": 100}],
        "atomic_checks": [{"atom_id": f"a{index}", "case_id": "default"}]}
        for index, _ in enumerate(scenes, 1)]}
    runtime = [{"id": f"scene-{index}", "atomic_checks": [{"atom_id": f"a{index}", "case_id": "default"}],
                "errors": [], "console_errors": [], "samples": samples(count),
                "events": [{"stage": "action", "t_ms": 1, "state": {"count": index},
                            "screenshot": f"screenshots/{index}.png"}],
                "actions": [{"action_index": 0, "action": {"kind": "wait", "ms": 100}, "input_edges": []}]}
               for index, count in enumerate(scenes, 1)]
    return {"request.json": {"entry": "index.html", "rubric_specification": specification},
            "plan.json": plan, "runtime.json": runtime, "interventions.json": [],
            "screenshot_files": [f"screenshots/{index}.png" for index in range(1, len(scenes) + 1)]}


def test_a_batch_thins_every_scene_and_declares_each_omission():
    material = scene_material([3000, 6000])
    fitted = fit_judgment_samples(material, budget=150_000)
    assert fitted is not None and fitted != material
    declarations = fitted["judgment_sample_thinning"]
    assert isinstance(declarations, list) and [d["scenario_id"] for d in declarations] == ["scene-1", "scene-2"]
    for declaration, original in zip(declarations, (3000, 6000)):
        assert declaration["schema"] == "deterministic-sample-thinning/v1"
        assert declaration["original_sample_count"] == original
        assert declaration["supplied_sample_count"] < original
        assert declaration["omitted_sample_ranges"]
    # The bigger scene keeps more samples, and both keep their first and last sample.
    assert declarations[1]["supplied_sample_count"] > declarations[0]["supplied_sample_count"]
    for index, declaration in enumerate(declarations, 1):
        kept = _kept(fitted, f"scene-{index}")
        assert kept[0] == 0 and kept[-1] == declaration["original_sample_count"] - 1
    # Nothing else about the scene changes.
    for original, thinned in zip(material["runtime.json"], fitted["runtime.json"]):
        assert thinned["events"] == original["events"] and thinned["actions"] == original["actions"]
    # The declaration and the supplied rows agree, scene by scene.
    visibility = sample_visibility(fitted)
    assert [item["scenario_id"] for item in visibility] == ["scene-1", "scene-2"]
    for index, item in enumerate(visibility, 1):
        kept = _kept(fitted, f"scene-{index}")
        assert item["visible_indices"] == frozenset(kept)
        check = {"atom_id": f"a{index}", "case_id": "default",
                 "evidence_refs": [{"kind": "state", "sample_index": kept[len(kept) // 2]}]}
        validate_check_visibility(visibility, f"scene-{index}", check, original_count=item["original_sample_count"])
        omitted = next(i for i in range(item["original_sample_count"]) if i not in item["visible_indices"])
        with pytest.raises(ValueError, match="not supplied"):
            validate_check_visibility(visibility, f"scene-{index}", {
                "atom_id": f"a{index}", "case_id": "default",
                "evidence_refs": [{"kind": "state", "sample_index": omitted}]})


def _kept(material, scenario_id):
    row = next(row for row in material["runtime.json"] if row["id"] == scenario_id)
    blocks = material["runtime_observation_blocks"]
    table = blocks["tables"][row["samples"][blocks["reference_key"]]]
    return [entry["row_index"] for block in table["blocks"] for entry in block["rows"]]


def test_a_batch_whose_scenes_cannot_all_be_readably_thinned_is_left_whole():
    material = scene_material([3000, 6000])
    # A scene with an unfrozen check (no eligible frozen atom) cannot be thinned safely.
    material["plan.json"]["scenarios"][1]["atomic_checks"].append({"atom_id": "invented", "case_id": "default"})
    assert fit_judgment_samples(material, budget=150_000) is None
    material = scene_material([3000, 6000])
    material["runtime.json"][1]["samples"] = []                       # no samples: nothing to thin
    assert fit_judgment_samples(material, budget=150_000) is None
    material = scene_material([3000, 6000])
    del material["runtime.json"][0]["samples"]                        # a scene without a samples table
    assert fit_judgment_samples(material, budget=150_000) is None


def test_a_batch_that_already_fits_is_transported_unchanged():
    material = scene_material([40, 40])
    fitted = fit_judgment_samples(material, budget=950_000)
    assert fitted is not None and "judgment_sample_thinning" not in fitted
    # It is the compacted transport of the same evidence, with every sample still supplied.
    for index, row in enumerate(material["runtime.json"], 1):
        assert len(_kept(fitted, row["id"])) == len(row["samples"])


def test_one_scene_keeps_the_single_declaration_shape():
    material = scene_material([3000])
    fitted = fit_judgment_samples(material, budget=80_000)
    assert isinstance(fitted["judgment_sample_thinning"], dict)
    assert sample_visibility(fitted)["scenario_id"] == "scene-1"
    # A single declaration still refuses another scenario's checks.
    with pytest.raises(ValueError, match="does not match"):
        validate_check_visibility(sample_visibility(fitted), "scene-2", {"evidence_refs": []})


def test_a_batch_declaration_must_name_each_scene_once():
    material = scene_material([3000, 6000])
    fitted = fit_judgment_samples(material, budget=150_000)
    duplicated = copy.deepcopy(fitted)
    duplicated["judgment_sample_thinning"][1]["scenario_id"] = duplicated["judgment_sample_thinning"][0]["scenario_id"]
    with pytest.raises(ValueError, match="thinning scope"):
        sample_visibility(duplicated)
    undeclared = copy.deepcopy(fitted)
    undeclared["judgment_sample_thinning"].pop()
    with pytest.raises(ValueError, match="undeclared omissions"):
        sample_visibility(undeclared)
    wrong_ranges = copy.deepcopy(fitted)
    wrong_ranges["judgment_sample_thinning"][0]["omitted_sample_ranges"] = [[1, 2]]
    with pytest.raises(ValueError, match="differs from supplied rows"):
        sample_visibility(wrong_ranges)


def test_a_scene_the_batch_did_not_thin_is_not_constrained():
    material = scene_material([3000, 6000])
    fitted = fit_judgment_samples(material, budget=150_000)
    visibility = sample_visibility(fitted)
    # A check of an undeclared scene is not rejected by the declarations of the others.
    validate_check_visibility(visibility + [], "scene-3", {"evidence_refs": [{"kind": "state", "sample_index": 0}]})
    # And a supplied row outside the kept ones is still refused for a declared scene.
    omitted = next(i for i in range(3000) if i not in visibility[0]["visible_indices"])
    with pytest.raises(ValueError, match="not supplied"):
        validate_check_visibility(visibility, "scene-1", {
            "atom_id": "a1", "case_id": "default",
            "evidence_refs": [{"kind": "state", "sample_index": omitted}]})

"""Offline tests of sample fitting; no judgment dispatch or archive rewriting."""
from copy import deepcopy
import json

import pytest

from app.services.frame_state_observer import SOURCE
from app.services.scene_payload import accepts_sparse_samples, fit_judgment_samples


def size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def material(frame=False):
    samples = []
    for i in range(180):
        action = i // 90
        sample = {"stage": "sample", "action_index": action, "t_ms": i * 10 + action * 100_000,
                  "state": {"tag": "same acquisition metadata " * 14, "value": f"{i:04d}" * 35},
                  "read_errors": {}}
        if frame:
            sample.update(source=SOURCE, t_ms=500, frame_index=i % 90,
                          page_clock={"time_origin_ms": 1000 + action, "now_ms": (i % 90) * 4})
        samples.append(sample)
    samples[37]["read_errors"] = {"x": "accessor_not_read"}
    samples[131]["error"] = "observation failed"
    atom = {"id": "A", "template": {"throughout": False, "temporal_mode": None}}
    other = {"id": "B", "template": {"throughout": True, "temporal_mode": "duration"}}
    return {
        "request.json": {"rubric_specification": {"detailed_rubrics": {"rubrics": [{"atoms": [atom, other]}]}}},
        "plan.json": {"scenarios": [
            {"id": "prerequisite", "atomic_checks": [{"atom_id": "B", "case_id": "default"}]},
            {"id": "selected", "atomic_checks": [{"atom_id": "A", "case_id": "default"}]}]},
        "runtime.json": [{"id": "selected", "samples": samples, "events": [{"screenshot": "0.png"}],
                          "actions": [{"condition_wait": {"checks": [{"satisfied": True}]}}]}],
        "source_files": {"game.js": "original"}, "screenshot_aliases": {"1.png": "0.png"},
    }


def supplied(result):
    blocks = result["runtime_observation_blocks"]
    table = blocks["tables"][result["runtime.json"][0]["samples"][blocks["reference_key"]]]
    return [row["row_index"] for block in table["blocks"] for row in block["rows"]]


@pytest.mark.parametrize("frame", [False, True])
def test_only_sample_rows_are_removed_and_disclosed(tmp_path, frame):
    value = material(frame)
    original = deepcopy(value)
    archive = tmp_path / "runtime.json"
    raw = json.dumps(value["runtime.json"]).encode()
    archive.write_bytes(raw)

    def finish(payload):
        payload["transport_note"] = "extra prompt characters " * 40
        return payload

    full = fit_judgment_samples(value, size(value), finish)
    assert "judgment_sample_thinning" not in full
    budget = size(full) * 2 // 3
    result = fit_judgment_samples(value, budget, finish)
    assert result == fit_judgment_samples(value, budget, finish)
    assert value == original and archive.read_bytes() == raw and size(result) <= budget
    kept = supplied(result)
    assert kept == sorted(set(kept)) and {0, 37, 89, 90, 131, 179} <= set(kept)
    info = result["judgment_sample_thinning"]
    assert info["schema"] == "deterministic-sample-thinning/v1" and info["scenario_id"] == "selected"
    assert "For this scenario's samples only" in info["notice"]
    assert "overrides any default scope or transport notice claiming complete" in info["notice"]
    assert "omitted_sample_ranges" in info["notice"]
    assert (info["original_sample_count"], info["supplied_sample_count"]) == (180, len(kept))
    missing = [i for a, b in info["omitted_sample_ranges"] for i in range(a, b + 1)]
    assert missing == sorted(set(range(180)) - set(kept)) and missing
    assert info["max_supplied_gap_ms_within_action"] == max(
        (b - a) * (4 if frame else 10) for a, b in zip(kept, kept[1:]) if a // 90 == b // 90)
    # Check each complete block (including fixed fields), not merely the index list.
    expected = deepcopy(full)
    table = expected["runtime_observation_blocks"]["tables"][0]
    for block in table["blocks"]:
        block["rows"] = [r for r in block["rows"] if r["row_index"] in kept]
    table["blocks"] = [b for b in table["blocks"] if b["rows"]]
    assert result == {**expected, "judgment_sample_thinning": info}
    assert fit_judgment_samples(value, 1, finish) is None


@pytest.mark.parametrize("invalid", [
    "no checks", "unbound atom", "duplicate atom", "no scene", "duplicate scene", "no case",
    "another runtime", "mixed checks", "missing throughout", "missing temporal_mode", "invalid case",
    "implicit false", "duration", "action_response", "input_duration",
    "navigation_deadline_ms", "observe_before_action",
])
def test_only_explicit_bound_single_point_checks_are_eligible(invalid):
    value = material()
    plan = value["plan.json"]["scenarios"]
    scene = plan[1]
    check, = scene["atomic_checks"]
    atoms = value["request.json"]["rubric_specification"]["detailed_rubrics"]["rubrics"][0]["atoms"]
    template = atoms[0]["template"]
    if invalid == "no checks":
        scene["atomic_checks"] = []
    elif invalid == "unbound atom":
        check["atom_id"] = "missing"
    elif invalid == "duplicate atom":
        atoms.append(deepcopy(atoms[0]))
    elif invalid == "no scene":
        plan.pop()
    elif invalid == "duplicate scene":
        plan.append(scene)
    elif invalid == "no case":
        del check["case_id"]
    elif invalid == "invalid case":
        check["case_id"] = True
    elif invalid == "another runtime":
        value["runtime.json"].append({"id": "prerequisite"})
    elif invalid == "mixed checks":
        scene["atomic_checks"].extend(plan[0]["atomic_checks"])
    elif invalid.startswith("missing "):
        template.pop(invalid.split()[1])
    elif invalid == "implicit false":
        template["throughout"] = 0
    elif invalid == "duration":
        template["temporal_mode"] = "duration"
    else:
        check[invalid] = 0 if invalid in ("navigation_deadline_ms", "observe_before_action") else {}
    assert fit_judgment_samples(value, 16_000) is None


def test_multiple_point_checks_in_selected_scene_can_fit_without_checking_other_scenes():
    value = material()
    scene = value["plan.json"]["scenarios"][1]
    atoms = value["request.json"]["rubric_specification"]["detailed_rubrics"]["rubrics"][0]["atoms"]
    atoms.append({**atoms[0], "id": "C"})
    scene["atomic_checks"].append({"atom_id": "C", "case_id": "default"})
    result = fit_judgment_samples(value, 18_000)
    assert result["judgment_sample_thinning"]["scenario_id"] == scene["id"]
    assert result["plan.json"] == value["plan.json"]


@pytest.mark.parametrize("contract", [
    {"evidence": [{"kind": "image"}, {"kind": "video"}]},
    {"evidence": [{"kind": "state"}],
     "evidence_any_of": [[{"kind": "image"}], [{"kind": "event"}, {"kind": "video"}]]},
], ids=["common", "later-alternative"])
def test_video_in_any_selected_contract_rules_out_thinning(contract):
    value = material()
    atoms = value["request.json"]["rubric_specification"]["detailed_rubrics"]["rubrics"][0]["atoms"]
    atoms.append({**atoms[0], "id": "V", "contract": contract})
    scenes = value["plan.json"]["scenarios"]
    binding = {"atom_id": "V", "case_id": "default"}
    assert accepts_sparse_samples(atoms[-1], binding) is False
    scenes[0]["atomic_checks"].append(binding)
    assert "judgment_sample_thinning" in fit_judgment_samples(value, 18_000)
    scenes[1]["atomic_checks"].append(binding)
    assert fit_judgment_samples(value, 18_000) is None


def test_shared_predicate_uses_frozen_atom_and_plan_binding_without_transport():
    atom = {"id": "A", "template": {"throughout": False, "temporal_mode": None},
            "contract": {"evidence": [{"kind": "image"}], "evidence_any_of": [[{"kind": "geometry"}]]}}
    check = {"atom_id": "A", "case_id": "default"}
    assert accepts_sparse_samples(atom, check) is True
    assert accepts_sparse_samples(atom, {**check, "atom_id": "B"}) is False
    assert accepts_sparse_samples(atom, {"atom_id": "A"}) is False
    for template in ({"throughout": False}, {"temporal_mode": None},
                     {"throughout": True, "temporal_mode": None}, {"throughout": False, "temporal_mode": "interval"}):
        assert accepts_sparse_samples({**atom, "template": template}, check) is False
    for field in ("action_response", "input_duration", "navigation_deadline_ms", "observe_before_action"):
        assert accepts_sparse_samples(atom, {**check, field: 0}) is False


@pytest.mark.parametrize("frame,bad", [
    (False, None), (False, True), (False, float("nan")), (False, float("inf")), (False, -1),
    (True, "missing"), (True, "another document"), (True, "reversed"),
])
def test_unknown_gap_is_null_not_zero_or_partial_maximum(frame, bad):
    value = material(frame)
    first = value["runtime.json"][0]["samples"][0]
    if not frame:
        first["t_ms"] = bad
    elif bad == "missing":
        del first["page_clock"]["now_ms"]
    elif bad == "another document":
        first["page_clock"]["time_origin_ms"] += 1
    else:
        first["page_clock"]["now_ms"] = 100_000
    result = fit_judgment_samples(value, 18_000)
    assert result["judgment_sample_thinning"]["max_supplied_gap_ms_within_action"] is None


def test_no_table_or_no_removable_rows_refuses_instead_of_trimming_other_evidence():
    value = material()
    samples = value["runtime.json"][0]["samples"]
    for i, sample in enumerate(samples):
        sample["action_index"] = i
    assert fit_judgment_samples(value, 12_000) is None
    value["runtime.json"][0]["samples"] = [{"v": i} for i in range(50)]
    assert fit_judgment_samples(value, 500) is None

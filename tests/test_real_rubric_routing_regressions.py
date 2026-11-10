"""Exact archived rubric regressions plus explicit passive/endpoint controls.

These are protocol tests, not model accuracy estimates. The fixture preserves the
24 independently audited original atoms and their archive identities.
"""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from app.services.diagnostic_coverage import required_native_inputs, validate_coverage
from app.services.evidence_contract import canonical_hash
from scripts.plan_evaluation import atom_plan
from scripts.plan_visual_actions import plan_visual_actions

CASES = {row["sample_id"]: row for row in json.loads(
    (Path(__file__).parent / "fixtures/real_rubric_routing_audit_20261108.json").read_text())["cases"]}


def plan_actions(atom):
    return plan_visual_actions({"detailed_rubrics": {"rubrics": [{"criterion_id": "control", "atoms": [atom]}]}})


def control(trigger="观察页面", expected="标题显示 Ready", kinds=("image",)):
    return {"id": "control", "contract": {"input_or_trigger": trigger, "expected": expected,
            "conditions": ["已加载页面"], "evidence": [{"kind": kind} for kind in kinds]}}


@pytest.mark.parametrize("sample_id", list(CASES))
def test_exact_archived_atoms_retain_obligations_and_other_routes(sample_id):
    row = CASES[sample_id]
    assert canonical_hash(row["atom"]) == row["atom_sha256"]
    planned = atom_plan(row["parent"], row["atom"])
    assert planned["selected_evidence"] == row["baseline_selected_evidence"]
    assert planned["route"] == ("runtime_state" if sample_id in {"T108-04", "T001-02"} else row["baseline_route"])
    assert planned["claim_type"] == "declared_evidence"
    if sample_id in {"T108-04", "T001-02"}:
        assert planned["static_code_required"] is True
    assert canonical_hash(row["atom"]) == row["atom_sha256"]


@pytest.mark.parametrize("expected", ["刻印的精确位置匹配目标", "刻印相对朝向与挂点一致", "刻印坐标为(1, 2)"])
def test_sigil_coordinate_words_do_not_override_state_evidence(expected):
    planned = atom_plan({"criterion_id": "C1"}, control(expected=expected, kinds=("state",)))
    assert planned["route"] == "runtime_state"
    measured = atom_plan({"criterion_id": "C1"}, control(expected=expected, kinds=("state", "geometry")))
    assert measured["route"] == "runtime_unsupported"


def test_original_optional_lane_key_is_uncovered_without_a_frozen_branch():
    atom = CASES["T003-04"]["atom"]
    plan = plan_actions(atom)
    assert plan["actions"] == []
    assert plan["atom_coverage"][0]["reason"] == "alternative_inputs_require_explicit_branch"
    with pytest.raises(ValueError, match="alternative_inputs"):
        required_native_inputs(atom)


@pytest.mark.parametrize("trigger", ["按 A 或 D", "按 A 或者 D", "press A or D", "press A OR D", "press Enter or Space"])
def test_alternative_keys_are_not_silently_linearized(trigger):
    plan = plan_actions(control(trigger))
    assert plan["actions"] == []
    assert plan["atom_coverage"][0]["status"] == "uncovered"
    with pytest.raises(ValueError, match="alternative_inputs"):
        required_native_inputs(control(trigger))


@pytest.mark.parametrize("trigger,keys", [("按 A，再按 D", ["A", "D"]),
    ("press A, then press D", ["A", "D"]), ("本次选择A分支，按 A", ["A"])])
def test_explicit_sequences_and_selected_single_branch_remain_supported(trigger, keys):
    assert [row["key"] for row in required_native_inputs(control(trigger))] == keys


@pytest.mark.parametrize("sample_id", ["T001-01", "T005-01"])
def test_original_movement_does_not_fall_through_to_passive_observation(sample_id):
    atom = CASES[sample_id]["atom"]
    assert plan_actions(atom)["atom_coverage"][0]["reason"] == "unmapped_movement_or_conditional_acquisition"
    with pytest.raises(ValueError, match="unmapped_movement"):
        required_native_inputs(atom)


@pytest.mark.parametrize("trigger", ["走入7米内后观察骑士", "观察全景并沿路原生驾驶", "walk into range then inspect the enemy",
    "drive around the bend and observe", "获得道具后截图", "按 Q，进入路口后观察", "after collecting the item, inspect the HUD"])
def test_hidden_movement_or_conditional_acquisition_is_uncovered(trigger):
    with pytest.raises(ValueError, match="unmapped_movement|unsupported action"):
        required_native_inputs(control(trigger))


@pytest.mark.parametrize("trigger,expected", [("观察页面", []), ("读取当前HP字段", []),
    ("Inspect the visible title", []), ("比较当前截图中的两种颜色", []),
    ("按 R，观察重置后的标题", [{"kind": "press", "key": "R"}]),
    ("按住 W 2秒，观察位置", [{"kind": "hold", "key": "W", "ms": 2000}]),
    ("press Q, observe the red or blue flag", [{"kind": "press", "key": "Q"}]),
    ("打开页面，观察标题", [{"kind": "navigation"}])])
def test_legitimate_passive_observation_and_endpoint_controls(trigger, expected):
    assert required_native_inputs(control(trigger)) == expected


@pytest.mark.parametrize("sample_id", ["T003-04", "T005-02", "T005-03", "T122-01", "T122-04"])
def test_temporal_risk_requires_structured_metadata_without_rewriting_archive(sample_id):
    row = CASES[sample_id]
    assert "temporal_coverage" not in atom_plan(row["parent"], row["atom"])["risks"]
    annotated = deepcopy(row["atom"])
    annotated.setdefault("template", {})["throughout"] = True
    assert "temporal_coverage" in atom_plan(row["parent"], annotated)["risks"]
    assert canonical_hash(row["atom"]) == row["atom_sha256"]


@pytest.mark.parametrize("sample_id", ["T005-01", "T108-02", "T001-03"])
def test_original_spatial_scene_and_single_endpoint_claims_do_not_gain_continuity_risk(sample_id):
    row = CASES[sample_id]
    assert "temporal_coverage" not in atom_plan(row["parent"], row["atom"])["risks"]


@pytest.mark.parametrize("sample_id,kinds", [("T122-01", ["image"]), ("T122-04", ["state"])])
def test_structured_risk_drives_existing_host_gate_without_accepting_sparse_endpoints(sample_id, kinds):
    # Isolate the coverage gate using an explicit passive acquisition control;
    # the untouched archived trigger is separately checked above/in the fixture.
    atom = deepcopy(CASES[sample_id]["atom"])
    atom["contract"]["input_or_trigger"] = "观察已采集的过程"
    atom.setdefault("template", {})["throughout"] = True
    planned = atom_plan(CASES[sample_id]["parent"], atom)
    evidence = {"inputs": [], "snapshots": [{"label": "after", "path": "after.jpg", "state": {"ammo": 2}}],
                "capture_capabilities": {"continuous_visual": False, "continuous_state": False}}
    result = {"verdict": "PASS", "evidence_snapshots": ["after"], "reasoning": "Observed endpoint.",
              "coverage": {"trigger": "not_required", "branch": "observed", "window": "complete",
                           "witness": "observed_fact", "input_indices": [], "snapshot_labels": ["after"], "missing": []}}
    with pytest.raises(ValueError, match="sparse|absence cannot falsify"):
        validate_coverage(atom, result, evidence, kinds, planned["risks"])
    # An actual observed contradiction still supports FAIL without claiming
    # complete coverage of all instants; absence by itself is not a contradiction.
    result["verdict"] = "FAIL"
    result["coverage"]["witness"] = "observed_counterexample"
    result["failure_evidence"] = {
        "basis": "observed_counterexample", "contract_quote": atom["contract"]["expected"],
        "observed_violation": "A contrary value is present in the snapshot.",
        "preconditions": "Passive acquisition of the required branch.",
        "why_not_pending": "This is an actual contradiction rather than an absence claim."}
    validate_coverage(atom, result, evidence, kinds, planned["risks"])
    result["coverage"]["witness"] = "complete_absence"
    with pytest.raises(ValueError, match="sparse|absence cannot falsify|complete_absence needs a verified required window"):
        validate_coverage(atom, result, evidence, kinds, planned["risks"])

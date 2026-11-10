"""Classification regressions only; these are not actual game judgments."""
from copy import deepcopy
import json
from pathlib import Path

import pytest
from app.services.evidence_contract import canonical_hash
from scripts.plan_evaluation import atom_plan

FIXTURES = Path(__file__).parent / "fixtures"
REVIEWED = json.loads((FIXTURES / "t016_ready_clock_metadata_20261109.json").read_text())
PARENT = REVIEWED["parent"]
# This archived atom is a routing fixture, not a new verdict about seeded randomness.
STATIC = next(row for row in json.loads(
    (FIXTURES / "real_rubric_routing_audit_20261108.json").read_text()
)["cases"] if row["sample_id"] == "T108-01")


def reviewed_atom(index):
    atom = PARENT["atoms"][index]
    assert canonical_hash(atom) == REVIEWED["provenance"]["atom_sha256"][atom["id"]]
    return deepcopy(atom)


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("dimension", ["VISUAL", "LOGIC"])
@pytest.mark.parametrize("clock", [None, "Host monotonic acquisition clock", "performance.now()"])
def test_reviewed_title_controls_do_not_gain_temporal_duties_from_capture_clock(index, dimension, clock):
    value = reviewed_atom(index)
    value["dimension"] = dimension
    value["contract"]["observation"]["clock"] = clock
    original = deepcopy(value)
    row = atom_plan(PARENT, value)
    assert row["claim_type"] == "declared_evidence"
    assert row["route"] == "native_visual"
    assert row["selected_evidence"] == ["image"]
    assert "temporal_coverage" not in row["risks"]
    assert value == original


@pytest.mark.parametrize("index", [2, 3])
@pytest.mark.parametrize("clock", [None, "Host monotonic acquisition clock"])
def test_reviewed_freeze_and_enter_sequence_retain_real_temporal_duties(index, clock):
    value = reviewed_atom(index)
    value["contract"]["observation"]["clock"] = clock
    row = atom_plan(PARENT, value)
    assert row["claim_type"] == "declared_evidence"
    assert row["route"] == "runtime_state"
    assert "temporal_coverage" in row["risks"]
    assert set(row["selected_evidence"]) >= {"state", "event", "image"}


@pytest.mark.parametrize("dimension", ["VISUAL", "LOGIC"])
def test_real_source_only_atom_is_not_quarantined_by_added_acquisition_clock(dimension):
    value = deepcopy(STATIC["atom"])
    value["dimension"] = dimension
    value["contract"]["observation"]["clock"] = "Host timestamp of source inspection"
    row = atom_plan(STATIC["parent"], value)
    assert row["claim_type"] == "declared_evidence"
    assert row["route"] == "static_source"
    assert row["errors"] == []
    assert "temporal_coverage" not in row["risks"]


@pytest.mark.parametrize("expected", [
    "每帧导出字段 snapshot",
    "The source exports snapshot on every frame.",
    "换道轨迹连续而非瞬移",
    "按 J 后 HP 减少 10",
    "源码包含按Q后玩家移动的分支",
    "刷新后localStorage保留得分",
])
@pytest.mark.parametrize("clock", [None, "Host timestamp"])
def test_code_only_runtime_facts_do_not_gain_admission_after_clock_fix(expected, clock):
    value = {
        "id": "regression", "dimension": "LOGIC", "claim_type": "runtime_behavior",
        "template": {"observable": expected, "temporal_mode": None, "throughout": False},
        "contract": {"expected": expected, "input_or_trigger": "观察原生运行",
                     "conditions": ["已加载"], "evidence": [{"kind": "source"}],
                     "observation": {"clock": clock}},
    }
    row = atom_plan({"criterion_id": "regression"}, value)
    assert row["route"] == "static_source"
    assert "semantic_evidence_mismatch" in row["errors"]


def test_actual_source_constant_remains_a_source_fact_with_capture_clock():
    value = {
        "id": "regression", "dimension": "LOGIC", "claim_type": "static_fact",
        "contract": {"expected": "源码定义常量 MAX_HP = 100", "input_or_trigger": "检查源码",
                     "conditions": ["源码已提供"], "evidence": [{"kind": "source"}],
                     "observation": {"clock": "Host timestamp"}},
    }
    row = atom_plan({"criterion_id": "regression"}, value)
    assert row["claim_type"] == "static_fact"
    assert row["route"] == "static_source"
    assert "temporal_coverage" not in row["risks"]

"""Offline contract regressions; these fixtures are not a model-accuracy benchmark."""
import copy

import pytest

from app.services.atomic_scene import _evidence_gap
from app.services.evidence_contract import attach_evidence_contracts
from scripts.evidence_routing import evidence_selection, needs_static_code
from scripts.import_legacy_decomposition import import_atom
from scripts.plan_evaluation import plan_specification, preserve_reviewed_overrides, verified_plan_rows


def atom(expected, kinds=("source",), alternatives=(), dimension="LOGIC", atom_id="T999.cp1.C1.a1"):
    return {"id": atom_id, "dimension": dimension,
            "template": {"observable": "", "throughout": False, "temporal_mode": None},
            "source_refs": [{"kind": "dataset_atom", "quote": expected}],
            "contract": {"expected": expected, "conditions": ["target context"],
                         "input_or_trigger": "inspect the authorized evidence",
                         "evidence": [{"kind": kind} for kind in kinds],
                         "evidence_any_of": [[{"kind": kind} for kind in branch] for branch in alternatives]}}


def spec(*atoms):
    return {"detailed_rubrics": {"rubrics": [{"criterion_id": "C1", "atoms": list(atoms)}]}}


@pytest.mark.parametrize("dimension", ["LOGIC", "VISUAL"])
@pytest.mark.parametrize("expected,kinds,route", [
    ("源码定义常量 MAX_HP = 100", ("source",), "static_source"),
    ("The source declares MAX_HP = 100", ("code",), "static_source"),
    ("源码使用localStorage接口", ("source",), "static_source"),
    ("The source uses the localStorage API", ("code",), "static_source"),
    ("源码声明 audioEnabled 字段", ("source",), "static_source"),
    ("The source declares the audioEnabled field", ("code",), "static_source"),
    ("源码定义坐标常量 ORIGIN = (1,2)", ("source",), "static_source"),
    ("教程卡显示坐标文本 (13.3,0)", ("image",), "native_visual"),
    ("教程卡实际呈现的锚例前置点坐标为(13.3,0)", ("image",), "native_visual"),
    ("The label displays coordinate text (13.3,0)", ("image",), "native_visual"),
    ("角色向左移动", ("source",), "runtime_unsupported"),
    ("Player moves left after pressing A", ("source",), "runtime_unsupported"),
    ("按 J 后 HP 减少 10", ("code",), "runtime_unsupported"),
    ("The player loses 10 HP after pressing J", ("code",), "runtime_unsupported"),
    ("源码包含按Q后玩家移动的分支", ("source",), "runtime_unsupported"),
    ("The source says the player moves after pressing Q", ("source",), "runtime_unsupported"),
    ("按Q后播放音效", ("image",), "runtime_unsupported"),
    ("A sound plays after pressing Q", ("state",), "runtime_unsupported"),
    ("角色局部坐标精确为(1,2)", ("image",), "runtime_unsupported"),
    ("Player local coordinates equal (1,2)", ("state",), "runtime_unsupported"),
    ("显示红色标题", ("image", "source"), "native_visual"),
    ("source declares a field", ("source", "audio"), "runtime_unsupported"),
    ("源码证实玩家血量为100", ("source",), "runtime_unsupported"),
    ("The source proves player health is 100", ("source",), "runtime_unsupported"),
    ("刷新后localStorage保留得分", ("source",), "runtime_unsupported"),
])
def test_declared_obligations_and_claim_semantics_not_labels_decide_route(dimension, expected, kinds, route):
    value = atom(expected, kinds, dimension=dimension)
    row = plan_specification(spec(value), "s")["atoms"][0]
    assert row["route"] == route
    # Merely changing a semantic label must not change selection or capability.
    other = copy.deepcopy(value)
    other["dimension"] = "VISUAL" if dimension == "LOGIC" else "LOGIC"
    assert evidence_selection(other) == evidence_selection(value)


def test_same_channel_review_selects_and_preserves_an_exact_or_branch(tmp_path):
    value = atom("count observed", ("source",), (("event",), ("state",)))
    document = spec(value)
    plan = plan_specification(document, "s")
    row = plan["atoms"][0]
    row.update(selected_evidence_route=1, selected_evidence=["source", "state"],
               reviewed_by="reviewer", override_reason="state is the reviewed alternative")
    verified = verified_plan_rows(document, plan)[value["id"]]
    assert verified["selected_evidence_route"] == 1
    assert verified["selected_evidence"] == ["source", "state"]
    assert needs_static_code(value, verified)
    import json
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    regenerated = plan_specification(document, "s")
    preserve_reviewed_overrides(regenerated, path)
    assert verified_plan_rows(document, regenerated)[value["id"]]["selected_evidence_route"] == 1


def test_cross_channel_or_static_companion_consumes_frozen_selection():
    value = atom("source declares a field", (), (("image",), ("source", "state")))
    document = spec(value)
    plan = plan_specification(document, "s")
    plan["atoms"][0].update(route="runtime_state", selected_evidence_route=1,
                            selected_evidence=["source", "state"],
                            reviewed_by="reviewer", override_reason="state branch")
    row = verified_plan_rows(document, plan)[value["id"]]
    assert not needs_static_code(value)
    assert needs_static_code(value, row)


@pytest.mark.parametrize("edit", [
    {"selected_evidence_route": True}, {"selected_evidence_route": 5},
    {"selected_evidence_route": None}, {"selected_evidence": ["state"]},
])
def test_invalid_or_mismatched_branch_edits_are_rejected(edit):
    value = atom("source declares a field", ("source",), (("event",), ("state",)))
    document = spec(value)
    plan = plan_specification(document, "s")
    plan["atoms"][0].update(edit, reviewed_by="reviewer", override_reason="reviewed")
    with pytest.raises(ValueError):
        verified_plan_rows(document, plan)


def test_same_route_branch_change_still_requires_review():
    value = atom("source declares a field", (), (("event",), ("state",)))
    document = spec(value)
    plan = plan_specification(document, "s")
    plan["atoms"][0].update(selected_evidence_route=1, selected_evidence=["state"])
    with pytest.raises(ValueError, match="requires override_reason"):
        verified_plan_rows(document, plan)


def test_legacy_unresolved_isolated_without_discarding_other_atoms():
    legacy = {"atom_id": "T999.cp1.C1::unresolved-1", "expect": "原文 across 方向未决",
              "evidence": ["other"], "when": "target context", "do": "review original source"}
    imported = import_atom(legacy)
    assert imported["contract"]["legacy_evidence"] == [{"kind": "other"}]
    assert imported["contract"]["unresolved_reason"]
    regular = atom("source declares a field")
    document = spec(imported, regular)
    rows = plan_specification(document, "s")
    assert rows["route_counts"] == {"runtime_unsupported": 1, "static_source": 1}
    assert len(verified_plan_rows(document, rows)) == 2
    # Already-exported historical placeholders have the same isolation semantics.
    original = atom("unresolved", ("other",), atom_id=legacy["atom_id"])
    assert plan_specification(spec(original, regular), "s")["route_counts"] == rows["route_counts"]
    with pytest.raises(ValueError, match="unknown or missing"):
        plan_specification(spec(atom("ordinary typo", ("other",))), "s")


@pytest.mark.parametrize("dimension", ["LOGIC", "VISUAL"])
def test_formal_source_alternative_and_static_fact_do_not_require_unselected_images(tmp_path, dimension):
    value = atom("source declares a field", (), (("source",), ("image",)), dimension)
    ref = {"kind": "source", "path": "index.html", "sha256": "a" * 64, "quote": "const ready = true;"}
    assert _evidence_gap(value, [(ref, {"stage": "source"})], "PASS", evidence_route=0) is None
    (tmp_path / "plan.json").write_text("{}")
    (tmp_path / "runtime.json").write_text("[]")
    rows = [{"diagnostics": [{"status": "PASS", "dimension": dimension,
                              "contract": value["contract"], "evidence_route": 0,
                              "evidence_refs": [ref], "unknown_reason": None}]}]
    attach_evidence_contracts(rows, work=tmp_path, harness_id="offline-test", spec_sha256="b" * 64,
                             source_hashes={"index.html": "a" * 64},
                             plan_path=tmp_path / "plan.json", runtime_path=tmp_path / "runtime.json")
    contract = rows[0]["diagnostics"][0]["evidence_contract"]
    assert contract["required_evidence"] == ["source"]
    assert contract["selected_evidence_route"] == 0


@pytest.mark.parametrize("expected", ["角色向左移动", "Player moves after pressing A", "按Q后播放声音"])
def test_formal_source_only_runtime_claims_are_rejected_even_without_visual_label(expected):
    value = atom(expected)
    ref = {"kind": "source", "path": "index.html", "sha256": "a" * 64, "quote": "const ready = true;"}
    assert "Source-only evidence cannot" in _evidence_gap(value, [(ref, {"stage": "source"})], "PASS")

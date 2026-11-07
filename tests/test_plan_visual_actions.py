import hashlib
import json
import sys

import pytest

import scripts.plan_visual_actions as planner


def make_atom(atom_id, trigger="", conditions=(), expected=""):
    return {"id": atom_id, "dimension": "VISUAL",
            "contract": {"input_or_trigger": trigger, "conditions": list(conditions),
                         "expected": expected}}


def make_spec(*atoms):
    return {"detailed_rubrics": {"rubrics": [{"criterion_id": "C1", "atoms": list(atoms)}]}}


def action_signatures(plan):
    return [(action["kind"], action.get("key"), action.get("ms")) for action in plan["actions"]]


def coverage_rows(plan):
    return {row["atom_id"]: row for row in plan["atom_coverage"]}


def test_plan_preserves_order_sources_hold_tap_wait_and_reset():
    document = make_spec(
        make_atom("a1", "按Enter开始，持续按住W 2秒，按Q，等待约1秒。",
                  ["按空格并观察", "再按A"], "按E后显示反馈"),
        make_atom("a2", "持续按住W 2秒，再按Q，原生点按/长按J，长按R至少1秒"),
    )
    plan = planner.plan_visual_actions(document)
    assert action_signatures(plan) == [
        ("press", "Enter", None), ("hold", "W", 2000), ("press", "Q", None),
        ("wait", None, 1000), ("hold", "W", 2000), ("press", "Q", None),
        ("press", "J", None), ("hold", "J", 600), ("hold", "R", 1000),
    ]
    assert plan["actions"][1]["source_atom_ids"] == ["a1"]
    assert plan["actions"][4]["source_atom_ids"] == ["a2"]
    assert coverage_rows(plan) == {
        "a1": {"atom_id": "a1", "status": "covered", "covered_action_indices": [0, 1, 2, 3]},
        "a2": {"atom_id": "a2", "status": "covered", "covered_action_indices": [4, 5, 6, 7, 8]},
    }
    assert plan["formal_ranking"] is False


def test_key_groups_expand_and_wait_only_atom_is_partial():
    plan = planner.plan_visual_actions(make_spec(
        make_atom("a1", "按WASD，再按数字键1、2、3"),
        make_atom("a2", "等待2秒，仅拖动鼠标或使用方向键", expected="分数增加100"),
    ))
    assert action_signatures(plan) == [
        ("press", key, None) for key in ("W", "A", "S", "D", "1", "2", "3")
    ] + [("wait", None, 2000)]
    assert coverage_rows(plan)["a2"] == {
        "atom_id": "a2", "status": "partial", "covered_action_indices": [7], "reason": "wait_only"}


def test_no_implicit_start_reset_or_actions_from_preconditions_and_expectations():
    plan = planner.plan_visual_actions(make_spec(make_atom(
        "a1", "仅观察标题画面", conditions=["按Q后"], expected="按R后出现标题")))
    assert plan["actions"] == []
    assert plan["atom_coverage"] == [{"atom_id": "a1", "status": "uncovered",
                                    "covered_action_indices": [], "reason": "no_explicit_native_key"}]


@pytest.mark.parametrize("text", ["振幅 A = 2，系数 Q=0.5，参数 R 取 3", "分数增加100，坐标 x=1.5"])
def test_formula_quantities_and_number_fragments_are_not_single_keys(text):
    plan = planner.plan_visual_actions(make_spec(make_atom("a1", text)))
    assert plan["actions"] == []
    assert plan["uncovered_count"] == 1


def test_explicit_single_key_contexts_preserve_all_mentions_across_atoms():
    plan = planner.plan_visual_actions(make_spec(
        make_atom("a1", "按 A"), make_atom("a2", "A/D"), make_atom("a3", "WASD"),
        make_atom("a4", "press W"), make_atom("a5", "hold J")))
    assert action_signatures(plan) == [("press", key, None) for key in
                                      ("A", "A", "D", "W", "A", "S", "D", "W")] + [("hold", "J", 600)]
    assert all(row["status"] == "covered" for row in plan["atom_coverage"])


def test_arrow_aliases_and_modifiers_are_explicit_trigger_actions():
    plan = planner.plan_visual_actions(make_spec(make_atom(
        "a1", "分别按ArrowLeft、ArrowDown、ArrowUp、ArrowRight，再按Shift、Tab、Space、Esc，按左/右方向键与↑")))
    assert action_signatures(plan) == [("press", key, None) for key in
                                      ("ArrowLeft", "ArrowDown", "ArrowUp", "ArrowRight", "Shift", "Tab",
                                       "Space", "Escape", "ArrowLeft", "ArrowRight", "ArrowUp")]


def test_negated_keys_and_release_events_do_not_create_actions():
    plan = planner.plan_visual_actions(make_spec(make_atom(
        "a1", "不按Q、Tab或R，持续按住S 2秒；松开S", expected="不按Space")))
    assert action_signatures(plan) == [("hold", "S", 2000)]
    assert plan["uncovered"] == []


@pytest.mark.parametrize("trigger,expected", [
    ("按Q，等待1秒，再按Q，等待1秒", [("press", "Q", None), ("wait", None, 1000)] * 2),
    ("按R，再按Q", [("press", "R", None), ("press", "Q", None)]),
    ("按Q两次", [("press", "Q", None)] * 2),
    ("press Q twice", [("press", "Q", None)] * 2),
    ("press Q 3 times", [("press", "Q", None)] * 3),
    ("按回车两次", [("press", "Enter", None)] * 2),
])
def test_order_and_bounded_repetition_survive_planning(trigger, expected):
    plan = planner.plan_visual_actions(make_spec(make_atom("a1", trigger)))
    assert action_signatures(plan) == expected
    assert plan["atom_coverage"][0]["status"] == "covered"


@pytest.mark.parametrize("trigger", ["按住W，同时按Q，随后松开W", "hold W while pressing Q", "hold W and press Q", "press Shift+Q"])
def test_concurrent_inputs_are_not_falsely_mapped_to_sequential_execution(trigger):
    plan = planner.plan_visual_actions(make_spec(make_atom("a1", trigger)))
    assert plan["actions"] == []
    assert plan["atom_coverage"][0]["reason"] == "concurrent_inputs_unsupported"
    assert plan["atom_coverage"][0]["status"] == "uncovered"


def test_plan_cap_marks_all_truncated_atoms_and_hash_is_deterministic():
    atoms = [make_atom(f"a{index}", f"按{key}") for index, key in enumerate("ABCDEFGHIJK")]
    atoms += [make_atom("a11", "按Q，再按Q"), make_atom("a12", "按R")]
    document = make_spec(*atoms)
    plan = planner.plan_visual_actions(document)
    assert len(plan["actions"]) == planner.MAX_ACTIONS == 12
    assert [action.get("key") for action in plan["actions"]] == list("ABCDEFGHIJKQ")
    assert plan["truncated"] is True
    assert plan["omitted_action_count"] == 2
    coverage = coverage_rows(plan)
    assert all(coverage[f"a{index}"]["status"] == "covered" for index in range(11))
    assert coverage["a11"] == {"atom_id": "a11", "status": "partial",
                              "covered_action_indices": [11], "reason": "actions_truncated"}
    assert coverage["a12"]["status"] == "partial"
    assert planner.plan_visual_actions(document) == plan
    hashed = dict(plan)
    digest = hashed.pop("plan_sha256")
    canonical = json.dumps(hashed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert digest == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    document["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["input_or_trigger"] = "按Z"
    assert planner.plan_visual_actions(document)["plan_sha256"] != digest


def test_cli_reads_frozen_spec_and_writes_hashed_json(tmp_path, monkeypatch, capsys):
    specification, output = tmp_path / "frozen.json", tmp_path / "plan.json"
    raw = ("\ufeff" + json.dumps(make_spec(make_atom("a1", "按F")), ensure_ascii=False)).encode("utf-8")
    specification.write_bytes(raw)
    monkeypatch.setattr(sys, "argv", ["plan_visual_actions.py", "--specification", str(specification),
                                    "--output", str(output)])
    planner.main()
    document = json.loads(output.read_text(encoding="utf-8"))
    summary = json.loads(capsys.readouterr().out)
    assert document["spec_sha256"] == hashlib.sha256(raw).hexdigest()
    assert [action.get("key") for action in document["actions"]] == ["F"]
    assert document["atom_coverage"] == [{"atom_id": "a1", "status": "covered", "covered_action_indices": [0]}]
    assert summary["plan_sha256"] == document["plan_sha256"]

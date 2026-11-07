import hashlib
import json
import sys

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
        ("wait", None, 1000), ("press", "Space", None), ("press", "A", None),
        ("press", "E", None), ("press", "J", None), ("hold", "J", 600),
        ("hold", "R", 1000),
    ]
    assert plan["actions"][1]["source_atom_ids"] == ["a1", "a2"]
    assert [ref["field"] for ref in plan["actions"][1]["input_text_refs"]] == [
        "contract.input_or_trigger", "contract.input_or_trigger"]
    assert plan["actions"][4]["input_text_refs"][0]["field"] == "contract.conditions[0]"
    assert plan["actions"][6]["input_text_refs"][0]["field"] == "contract.expected"
    assert plan["actions"][-1]["source_atom_ids"] == ["a2"]
    assert coverage_rows(plan) == {
        "a1": {"atom_id": "a1", "status": "covered",
               "covered_action_indices": [0, 1, 2, 3, 4, 5, 6]},
        "a2": {"atom_id": "a2", "status": "covered",
               "covered_action_indices": [1, 2, 7, 8, 9]},
    }
    assert plan["uncovered"] == []
    assert plan["formal_ranking"] is False


def test_key_groups_expand_and_wait_only_atom_is_partial():
    document = make_spec(
        make_atom("a1", "按WASD，再按数字键1、2、3"),
        make_atom("a2", "等待2秒，仅拖动鼠标或使用方向键", expected="分数增加100"),
    )
    plan = planner.plan_visual_actions(document)

    assert action_signatures(plan) == [
        ("press", "Enter", None),
        ("press", "W", None), ("press", "A", None),
        ("press", "S", None), ("press", "D", None),
        ("press", "1", None), ("press", "2", None), ("press", "3", None),
        ("wait", None, 2000), ("press", "R", None),
    ]
    assert coverage_rows(plan)["a2"] == {
        "atom_id": "a2", "status": "partial", "covered_action_indices": [8],
        "reason": "wait_only"}
    assert plan["uncovered"] == []
    assert plan["uncovered_count"] == 0
    assert plan["actions"][0]["source_atom_ids"] == []
    assert plan["actions"][-1]["source_atom_ids"] == []


def test_atom_without_native_key_or_wait_is_uncovered():
    document = make_spec(make_atom("a1", "仅观察标题画面", expected="分数增加100"))
    plan = planner.plan_visual_actions(document)

    assert action_signatures(plan) == [("press", "Enter", None), ("press", "R", None)]
    assert plan["atom_coverage"] == [{
        "atom_id": "a1", "status": "uncovered", "covered_action_indices": [],
        "reason": "no_explicit_native_key"}]
    assert plan["uncovered"][0]["atom_id"] == "a1"
    assert plan["uncovered"][0]["reason"] == "no_explicit_native_key"
    assert plan["uncovered_count"] == 1


def test_formula_quantities_and_number_fragments_are_not_single_keys():
    document = make_spec(
        make_atom("formula", "推摆前振幅 A 满足 A+8°≤80°",
                  expected="参数 B、系数 C 和常数 K 仅用于计算"),
        make_atom("impulse", "按 e.85 等质量冲量对账；按 V.1 版本号对账"),
    )
    plan = planner.plan_visual_actions(document)

    assert action_signatures(plan) == [("press", "Enter", None), ("press", "R", None)]
    assert plan["uncovered_count"] == 2
    assert all(row["status"] == "uncovered" and row["covered_action_indices"] == []
               for row in plan["atom_coverage"])


def test_explicit_single_key_contexts_are_preserved():
    document = make_spec(
        make_atom("a1", "按 A"),
        make_atom("a2", "A/D"),
        make_atom("a3", "WASD"),
        make_atom("a4", "press W"),
        make_atom("a5", "hold J"),
    )
    plan = planner.plan_visual_actions(document)

    assert action_signatures(plan) == [
        ("press", "Enter", None), ("press", "A", None), ("press", "D", None),
        ("press", "W", None), ("press", "S", None), ("hold", "J", 600),
        ("press", "R", None),
    ]
    assert all(row["status"] == "covered" for row in plan["atom_coverage"])
    assert plan["uncovered"] == []


def test_arrow_aliases_modifiers_and_duplicate_mentions_are_deduplicated():
    document = make_spec(make_atom(
        "a1", "分别按ArrowLeft、ArrowDown、ArrowUp、ArrowRight",
        ["按Shift、Tab、Space、Esc"], "再按左/右方向键与↑"))
    plan = planner.plan_visual_actions(document)

    assert action_signatures(plan) == [
        ("press", "Enter", None),
        ("press", "ArrowLeft", None), ("press", "ArrowDown", None),
        ("press", "ArrowUp", None), ("press", "ArrowRight", None),
        ("press", "Shift", None), ("press", "Tab", None),
        ("press", "Space", None), ("press", "Escape", None),
        ("press", "R", None),
    ]


def test_negated_keys_and_release_events_do_not_create_actions():
    document = make_spec(make_atom(
        "a1", "不按Q、Tab或R，持续按住S 2秒；松开S", expected="不按Space"))
    plan = planner.plan_visual_actions(document)

    assert action_signatures(plan) == [
        ("press", "Enter", None), ("hold", "S", 2000), ("press", "R", None)]
    assert plan["actions"][-1]["source_atom_ids"] == []
    assert plan["uncovered"] == []


def test_plan_cap_marks_all_truncated_atoms_and_hash_is_deterministic():
    atoms = [make_atom(f"a{index}", f"按{key}") for index, key in enumerate(
        ["A", "B", "C", "D", "F", "G", "H", "I", "J"])]
    atoms.append(make_atom("a9", "按K，再按L"))
    atoms.extend(make_atom(f"a{index}", f"按{key}") for index, key in enumerate(
        ["M", "N", "O"], 10))
    document = make_spec(*atoms)
    plan = planner.plan_visual_actions(document)

    assert len(plan["actions"]) == planner.MAX_ACTIONS == 12
    assert [action.get("key") for action in plan["actions"]] == [
        "Enter", "A", "B", "C", "D", "F", "G", "H", "I", "J", "K", "R"]
    assert len(set(action_signatures(plan))) == len(plan["actions"])
    assert plan["truncated"] is True
    assert plan["omitted_action_count"] == 4
    coverage = coverage_rows(plan)
    assert set(coverage) == {atom["id"] for atom in atoms}
    assert all(coverage[f"a{index}"]["status"] == "covered" for index in range(9))
    assert coverage["a9"] == {
        "atom_id": "a9", "status": "partial", "covered_action_indices": [10],
        "reason": "actions_truncated"}
    assert coverage["a10"] == {
        "atom_id": "a10", "status": "partial", "covered_action_indices": [],
        "reason": "actions_truncated"}
    assert all(coverage[f"a{index}"]["status"] == "partial" for index in range(9, 13))
    assert planner.plan_visual_actions(document) == plan

    hashed = dict(plan)
    digest = hashed.pop("plan_sha256")
    canonical = json.dumps(hashed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert digest == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    document["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["input_or_trigger"] = "按Z"
    assert planner.plan_visual_actions(document)["plan_sha256"] != digest


def test_cli_reads_frozen_spec_and_writes_hashed_json(tmp_path, monkeypatch, capsys):
    specification = tmp_path / "frozen.json"
    output = tmp_path / "plan.json"
    raw = ("\ufeff" + json.dumps(make_spec(make_atom("a1", "按F")), ensure_ascii=False)).encode("utf-8")
    specification.write_bytes(raw)
    monkeypatch.setattr(sys, "argv", [
        "plan_visual_actions.py", "--specification", str(specification), "--output", str(output)])

    planner.main()

    document = json.loads(output.read_text(encoding="utf-8"))
    summary = json.loads(capsys.readouterr().out)
    assert document["schema"] == "visual-action-plan/v1"
    assert document["spec_sha256"] == hashlib.sha256(raw).hexdigest()
    assert [action.get("key") for action in document["actions"]] == ["Enter", "F", "R"]
    assert document["atom_coverage"] == [{
        "atom_id": "a1", "status": "covered", "covered_action_indices": [1]}]
    assert document["formal_ranking"] is False
    assert summary["plan_sha256"] == document["plan_sha256"]

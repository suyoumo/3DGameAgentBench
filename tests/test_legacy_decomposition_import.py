from scripts.import_legacy_decomposition import import_task


def test_legacy_decomposition_preserves_atoms_and_observable_contracts():
    decomposition = {"task_key": "T001", "rounds": [{"round": 1, "parents": [{
        "parent_id": "C1#1", "parent_text": "场景可运行", "weight": 1,
        "atoms": [{"atom_id": "T001.cp1.C1#1.a01", "text": "玩家可见", "check": "玩家首屏呈现情况",
                   "when": "首次打开", "do": "打开页面", "expect": "画面中能辨认玩家",
                   "evidence": ["state", "image"], "tolerance": "无额外容差", "source_quote": "玩家可见"}]}],
        "hidden_parents": []}]}
    spec = import_task(decomposition)[0]
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    assert atom["dimension"] == "VISUAL"
    assert atom["contract"]["expected"] == "画面中能辨认玩家"
    assert atom["contract"]["input_or_trigger"] == "打开页面"
    assert atom["contract"]["evidence"] == [{"kind": "state"}, {"kind": "image"}]
    assert atom["source_refs"][0]["quote"] == "玩家可见"
    assert spec["input"] == {"task": "T001", "checkpoint": 1}

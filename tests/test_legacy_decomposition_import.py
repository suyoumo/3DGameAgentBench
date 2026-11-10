from copy import deepcopy

import pytest

from scripts.import_legacy_decomposition import import_atom, import_task


def test_legacy_decomposition_preserves_atoms_and_observable_contracts():
    decomposition = {"task_key": "T001", "rounds": [{"round": 1, "parents": [{
        "parent_id": "C1#1", "parent_text": "场景可运行", "weight": 1,
        "atoms": [{"atom_id": "T001.cp1.C1#1.a01", "text": "玩家可见", "check": "玩家首屏呈现情况",
                   "when": "首次打开", "do": "打开页面", "expect": "画面中能辨认玩家",
                   "evidence": ["state", "image"], "tolerance": "无额外容差", "source_quote": "玩家可见"}]}],
        "hidden_parents": []}]}
    spec = import_task(decomposition)[0]
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    assert atom["dimension"] is None
    assert atom["contract"]["expected"] == "画面中能辨认玩家"
    assert atom["contract"]["input_or_trigger"] == "打开页面"
    assert atom["contract"]["evidence"] == [{"kind": "state"}, {"kind": "image"}]
    assert atom["source_refs"][0]["quote"] == "玩家可见"
    assert spec["input"] == {"task": "T001", "checkpoint": 1}


@pytest.mark.parametrize("dimension", [None, "LOGIC", "VISUAL"])
@pytest.mark.parametrize("expected", ["玩家可见", "画面显示音频关闭", "Player coordinates are visible"])
def test_legacy_dimension_is_preserved_without_text_classification(dimension, expected):
    legacy = {"atom_id": "T001.cp1.C1.a1", "expect": expected,
              "do": "观察画面", "when": "已加载", "evidence": ["image"]}
    if dimension is not None:
        legacy["dimension"] = dimension
    before = deepcopy(legacy)
    imported = import_atom(legacy)
    assert imported["dimension"] == dimension
    assert imported.get("claim_type") is None
    assert legacy == before

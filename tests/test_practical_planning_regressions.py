"""Planning regressions from archived rubrics; not a model accuracy benchmark."""
from copy import deepcopy

import pytest

from scripts.native_visual_judge import scope_evidence_for_atom
from scripts.plan_evaluation import plan_specification, verified_plan_rows
from scripts.plan_visual_actions import plan_visual_actions


def spec(expected="画面显示标题", observable="", kinds=("image",), dimension="VISUAL"):
    return {"detailed_rubrics": {"rubrics": [{
        "criterion_id": "C1", "weight": 1, "original_text": expected,
        "atoms": [{"id": "T001.cp1.C1.a1", "dimension": dimension,
                   "template": {"observable": observable},
                   "source_refs": [{"quote": expected}],
                   "contract": {"expected": expected, "conditions": ["页面已加载"],
                                "input_or_trigger": "观察画面",
                                "evidence": [{"kind": kind} for kind in kinds]}}]}]}}


# Literal expectations and observables from the four archived golden20 atoms.
@pytest.mark.parametrize("expected,observable,dimension", [
    ("关灯时 Hollow 几何呈近黑剪影；开灯时，锥外几何仍呈近黑外观。",
     "Hollow 未被头灯锥照亮的几何外观", "VISUAL"),
    ("画面中能够辨读并连续追踪 1 号机的转向段和随后飞行段，不与其他对象轨迹混淆；"
     "本原子不重复判定角速度或直线几何精度。",
     "1 号机运动轨迹的画面可辨读性", "LOGIC"),
    ("玩家整体呈现可辨认的养护员人物，不以箱体或胶囊作为人物替身；"
     "不禁止使用基础几何构成具体身体部件。",
     "养护员整体模型是否采用可辨认人物而非箱体或胶囊替身", "LOGIC"),
    ("蚜虫具有可辨认的风格化梨形身体；每只瓢虫具有可辨认的拱起圆顶状壳形。"
     "两个物种按各自轮廓判断，不要求统一模型或具体几何实现。",
     "新增昆虫实际渲染的主体轮廓", "VISUAL"),
])
def test_archived_geometry_appearance_does_not_require_measurement(expected, observable, dimension):
    row = plan_specification(spec(expected, observable, dimension=dimension), "s")["atoms"][0]
    assert row["route"] == "native_visual"
    assert row["claim_type"] == "declared_evidence"
    assert "temporal_coverage" not in row["risks"]


@pytest.mark.parametrize("expected", [
    "保留原 local 挂点坐标与邻接拓扑",
    "可见物体不得更改拓扑",
    "画面中物体的几何精度误差必须小于 0.01",
    "画面中几何轮廓与参考完全相同，轮廓误差小于 0.01",
    "几何外观必须达到精度要求",
    "可见物体必须保持原几何不变",
    "The visible object must retain its exact geometry.",
    "The visible object's geometric precision must match the reference.",
    "不要求统一模型，但须保持挂点坐标不变",
    "不重复判定颜色；需要检查几何精度",
    "不要求贴图但必须保持拓扑不变，画面可见完整模型",
    "不要求贴图但必须保持坐标不变，画面可见完整模型",
    "不要求贴图然而物体拓扑必须保持一致，画面可见完整模型",
    "不要求统一材质且保持原挂点坐标，画面可见完整模型",
    "不检查贴图仍须保持拓扑，画面可见完整模型",
    "不评估颜色必须测量几何精度，画面可见完整模型",
])
def test_geometry_words_do_not_add_an_undeclared_measurement_channel(expected):
    document = spec(expected)
    row = plan_specification(document, "s")["atoms"][0]
    assert row["claim_type"] == "declared_evidence"
    assert row["route"] == "native_visual"
    document["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"].append(
        {"kind": "geometry"})
    row = plan_specification(document, "s")["atoms"][0]
    assert row["route"] == "runtime_unsupported"


@pytest.mark.parametrize("expected,observable", [
    ("判定随每次接触几何变化，同回合可先弱后强", "判定随每次接触几何变化，同回合可先弱后强"),
    ("球不会从实心胸部无效穿出；允许避让、判罚、挡落或其他有效接触处理",
     "真实几何与活球状态联合检验"),
    ("球拍与网体接触必须得到处理", "实际球拍网格与网体三角面/平面的几何交点"),
    ("引导矩形位于照片框中心，其宽度为照片框宽度的 60%，高度为照片框高度的 60%。",
     "引导矩形相对照片框的渲染几何"),
])
def test_contact_and_measurement_text_preserves_declared_image_and_state(expected, observable):
    row = plan_specification(spec(expected, observable, kinds=("image", "state")), "s")["atoms"][0]
    assert row["route"] == "runtime_state"
    assert row["selected_evidence"] == ["image", "state"]


def test_declared_geometry_evidence_cannot_be_waived_by_appearance_text():
    row = plan_specification(spec("几何外观呈红色", kinds=("image", "geometry")), "s")["atoms"][0]
    assert row["route"] == "runtime_unsupported"
    assert row["selected_evidence"] == ["geometry", "image"]


def test_observable_wording_cannot_add_an_undeclared_geometry_requirement():
    row = plan_specification(spec("画面可辨读，本原子不重复判定角速度", "物体的几何精度"), "s")["atoms"][0]
    assert row["route"] == "native_visual"


def test_excluded_coordinates_do_not_waive_remaining_state_window():
    document = spec(
        "当前球保持待发状态，直到玩家给出原生发射输入；不能自行发射或提前进入已发射球流程。"
        "本原子不要求球在槽内的坐标绝对不变。",
        "首次 Enter 后至发射输入之间球的待发状态", kinds=("state",))
    document["detailed_rubrics"]["rubrics"][0]["atoms"][0]["template"]["throughout"] = True
    row = plan_specification(document, "s")["atoms"][0]
    assert row["route"] == "runtime_state"
    assert "temporal_coverage" in row["risks"]


@pytest.mark.parametrize("missing_parents", [False, True])
def test_empty_decomposition_is_not_ready(missing_parents):
    document = spec()
    if missing_parents:
        document["detailed_rubrics"]["rubrics"] = []
    else:
        document["detailed_rubrics"]["rubrics"][0]["atoms"] = []
    original = deepcopy(document)
    plan = plan_specification(document, "s")
    assert plan["atom_count"] == 0
    assert plan["ready_for_evaluation"] is False
    assert plan["empty_parent_ids"] == ([] if missing_parents else ["C1"])
    assert document == original


def test_empty_parent_is_reported_while_defined_siblings_remain_executable():
    document = spec()
    document["detailed_rubrics"]["rubrics"].append(
        {"criterion_id": "C2", "weight": 3, "original_text": "原始要求尚未拆分", "atoms": []})
    original = deepcopy(document)
    plan = plan_specification(document, "s")
    assert plan["ready_for_evaluation"] is False
    assert plan["empty_parent_ids"] == ["C2"]
    assert plan["atom_count"] == 1
    assert plan["route_counts"] == {"native_visual": 1}
    assert list(verified_plan_rows(document, plan)) == ["T001.cp1.C1.a1"]
    assert document == original  # No parent, weight or denominator repair.


@pytest.mark.parametrize("indexed", [False, True], ids=["legacy-labels", "explicit-indices"])
@pytest.mark.parametrize("index", [0, 1, 2], ids=["first", "middle", "last"])
def test_generated_action_indices_preserve_target_and_previous_snapshot(index, indexed):
    document = spec()
    parent = document["detailed_rubrics"]["rubrics"][0]
    atoms = []
    for i, key in enumerate(("Enter", "Q", "R")):
        atom = deepcopy(parent["atoms"][0])
        atom["id"] = f"a{i}"
        atom["contract"]["input_or_trigger"] = f"按下 {key}"
        atoms.append(atom)
    parent["atoms"] = atoms
    plan = plan_visual_actions(document)
    assert [row["covered_action_indices"] for row in plan["atom_coverage"]] == [[0], [1], [2]]
    labels = [f"capture-{i}" if indexed else f"action-{i + 1:02d}" for i in range(3)]
    evidence = {"evidence_sha256": "e" * 64, "snapshots": [
        {"label": "file-title"}, {"label": "started"},
        *[{"label": label, **({"action_plan_index": i} if indexed else {})}
          for i, label in enumerate(labels)], {"label": "reset"}]}
    original = deepcopy(evidence)
    scoped, scope = scope_evidence_for_atom(
        f"a{index}", evidence, {"action_plan_atom_coverage": plan["atom_coverage"]}, enabled=True)
    expected_labels = ["file-title", "started", *labels[max(index - 1, 0):index + 1], "reset"]
    assert [row["label"] for row in scoped["snapshots"]] == expected_labels
    assert scope["snapshot_labels"] == expected_labels
    assert scope["covered_action_indices"] == [index]
    assert evidence == original

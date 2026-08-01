"""taxonomy_lint 的单测：taxonomy 元数据校验（R15 口径）与配比起草的纯函数行为。

覆盖：合法块 / 缺块 / 非法枚举 / 必填缺失 / counted 与 role 一致性 / exemplar 豁免 /
suite_role 默认值 / fleet_report 的分布统计与缺口计算。
"""
import probe_longhorizon.taxonomy_lint as tl


def _suite(tax=None, changes=True):
    s = {"prompts": [{"changes": [] if changes else None}]}
    if not changes:
        s["prompts"][0] = {"milestones": []}
    if tax is not None:
        s["taxonomy"] = tax
    return s


VALID_TASK = {"category": "G6", "change_profile": "L4", "input_mode": "K",
              "difficulty_target": "hard", "role": "task", "counted_in_116": True}


def test_valid_task_block_passes():
    assert tl.validate_suite("x", _suite(VALID_TASK)) == []


def test_missing_block_is_error():
    errs = tl.validate_suite("x", _suite(None))
    assert len(errs) == 1 and "缺 taxonomy" in errs[0]


def test_legacy_missing_block_exempt():
    # legacy 题（milestone/one-shot）在分级处置落地前免 taxonomy（R15 只管 change 体系）
    assert tl.validate_suite("legacy_x", _suite(None, changes=False)) == []


def test_invalid_enums_flagged():
    bad = dict(VALID_TASK, category="G99", input_mode="X")
    errs = tl.validate_suite("x", _suite(bad))
    assert any("category 非法" in e for e in errs)
    assert any("input_mode 非法" in e for e in errs)


def test_task_role_requires_all_fields():
    bad = {k: v for k, v in VALID_TASK.items() if k != "input_mode"}
    errs = tl.validate_suite("x", _suite(bad))
    assert any("input_mode 必填" in e for e in errs)


def test_counted_true_requires_task_role():
    bad = dict(VALID_TASK, role="retrofit", counted_in_116=True)
    errs = tl.validate_suite("x", _suite(bad))
    assert any("仅允许 role=task" in e for e in errs)


def test_exemplar_exempt_from_required_fields():
    tax = {"category": "G4", "change_profile": None, "input_mode": None,
           "difficulty_target": None, "role": "exemplar", "counted_in_116": False}
    assert tl.validate_suite("aether_sanctum", _suite(tax)) == []


def test_suite_role_defaults():
    assert tl.suite_role(_suite(None, changes=True)) == "task"     # change 题缺块按 task 待（再报 E）
    assert tl.suite_role(_suite(None, changes=False)) == "seed"    # legacy 默认种子库
    assert tl.suite_role(_suite({"role": "deprecated"}, changes=False)) == "deprecated"


def test_fleet_report_distribution_and_gaps():
    fleet = {
        "a": {"role": "task", "kind": "change", "counted": True, "taxonomy": VALID_TASK, "errors": []},
        "b": {"role": "task", "kind": "change", "counted": True, "errors": [],
              "taxonomy": dict(VALID_TASK, category="G1", change_profile="L2", input_mode="M")},
        "c": {"role": "protocol_sample", "kind": "change", "counted": False,
              "taxonomy": dict(VALID_TASK, role="protocol_sample", counted_in_116=False), "errors": []},
        "d": {"role": "exemplar", "kind": "change", "counted": False,
              "taxonomy": {"role": "exemplar", "counted_in_116": False}, "errors": []},
    }
    rep = tl.fleet_report(fleet)
    assert rep["n_counted"] == 2
    assert rep["by"]["category"] == {"G6": 1, "G1": 1}
    assert rep["by"]["change_profile"] == {"L4": 1, "L2": 1}
    assert rep["by"]["input_mode"] == {"K": 1, "M": 1}
    assert rep["category_gaps"]["G6"] == tl.CATEGORY_TARGETS["G6"] - 1
    assert rep["category_gaps"]["G3"] == tl.CATEGORY_TARGETS["G3"]
    assert rep["excluded"] == {"c": "protocol_sample", "d": "exemplar"}

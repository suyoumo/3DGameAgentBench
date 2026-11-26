"""容量型未覆盖声明：规划量超出单次能力时，允许部分覆盖并把其余记为 UNKNOWN。

背景见仓库根目录《评估器死结修改计划_20261125.md》。
"""
import pytest

from app.services.atomic_scene import atomic_cases
from app.services.scene_harness import InvalidAttempt, Plan
from test_atomic_scene import candidate, criteria, specification

REASON = ("Planning capacity: this checkpoint has more frozen cases than one planning pass "
          "can bind to reproducible native input sequences.")


def partial_plan(spec, *, cause="capacity", reason=REASON, keep_first=True):
    raw = candidate(spec)
    rows = atomic_cases(spec)
    kept, dropped = (rows[0], rows[1]) if keep_first else (rows[1], rows[0])
    raw["scenarios"][0]["atomic_checks"] = [
        {"atom_id": kept["atom_id"], "case_id": kept["case_id"]}
    ]
    declaration = {"atom_id": dropped["atom_id"], "case_id": dropped["case_id"], "reason": reason}
    if cause is not None:
        declaration["cause"] = cause
    raw["unplannable"] = [declaration]
    return raw


def test_capacity_declaration_lets_partial_plan_pass():
    """改动前失败：cause 字段不存在，模型校验直接崩；改动后应通过。"""
    spec = specification(cases=["standing", "moving"])
    Plan.model_validate(partial_plan(spec)).check_coverage(criteria(spec), spec)


def test_capacity_without_any_scenario_is_still_rejected():
    """护栏：不能一条都不测就宣布覆盖不全。"""
    spec = specification(cases=["standing", "moving"])
    raw = partial_plan(spec)
    raw["scenarios"] = []
    with pytest.raises(InvalidAttempt):
        Plan.model_validate(raw).check_coverage(criteria(spec), spec)


def test_capacity_reason_must_not_be_empty():
    """护栏：声明必须写清理由。"""
    spec = specification(cases=["standing", "moving"])
    with pytest.raises(Exception):
        Plan.model_validate(partial_plan(spec, reason=""))


def test_unknown_cause_is_rejected():
    """cause 只能是 infeasible 或 capacity。"""
    spec = specification(cases=["standing", "moving"])
    with pytest.raises(Exception):
        Plan.model_validate(partial_plan(spec, cause="lazy"))


def test_default_cause_keeps_legacy_semantics():
    """不带 cause 的旧方案行为不变：仍当作不可行，照常通过。"""
    spec = specification(cases=["standing", "moving"])
    Plan.model_validate(partial_plan(spec, cause=None)).check_coverage(criteria(spec), spec)


def test_full_coverage_unaffected():
    """完整覆盖的既有路径不受影响。"""
    spec = specification(cases=["standing", "moving"])
    Plan.model_validate(candidate(spec)).check_coverage(criteria(spec), spec)

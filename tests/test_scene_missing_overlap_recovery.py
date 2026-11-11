"""Named recovery must preserve obligations and cannot turn an unavailable claim into PASS."""
import copy
from pathlib import Path
import runpy

import pytest

from app.services.atomic_scene import aggregate_atomic
from app.services.scene_advisory import (
    prepare_missing_overlap_recovery, safe_subplan, validate_scene_audit,
)
from app.services.scene_harness import Plan


fixtures = runpy.run_path(str(Path(__file__).with_name("test_scene_advisory.py")))
atomic = fixtures["fixtures"]


def overlapping_plan():
    spec, plan = fixtures["two_scene_spec"]()
    payload = plan.model_dump(mode="json")
    first = payload["scenarios"][0]
    first.update(actions=[], missing_reason="Builder claims no native route")
    payload["unplannable"] = [{"atom_id": "C1.a1", "case_id": "case-1",
                              "reason": "Builder claim may be false; not host-endorsed."}]
    return spec, Plan.model_validate(payload)


def clean_audit(plan):
    return validate_scene_audit({
        "checked_scenario_ids": [s.id for s in plan.scenarios],
        "bridge_safety": "inert", "bridge_reason": "Independently inspected all original insertions",
        "issues": [],
    }, plan)


def test_original_remains_invalid_and_only_named_projection_preserves_all_obligations():
    spec, original = overlapping_plan()
    before = original.model_dump(mode="json")
    with pytest.raises(Exception, match="both planned and declared unplannable"):
        original.check_coverage(atomic["criteria"](spec), spec)
    binding = prepare_missing_overlap_recovery(original, atomic["criteria"](spec), spec)
    safe, blocked = safe_subplan(original, clean_audit(original), missing_overlap_recovery=binding)
    safe.check_coverage(atomic["criteria"](spec), spec, blocked_cases=blocked)
    assert original.model_dump(mode="json") == before
    assert [s.id for s in safe.scenarios] == ["second"]
    assert not safe.unplannable and len(blocked) == 1
    assert blocked[0]["cause"] == "evaluator_error"
    assert "unverified" in blocked[0]["reason"]
    runtime = atomic["records"]()
    runtime[0]["id"] = "second"
    raw = atomic["verdict"](spec)
    raw["scenarios"][0].update(id="second", checks=[raw["scenarios"][0]["checks"][1]])
    result = aggregate_atomic(safe, raw, atomic["criteria"](spec), spec, runtime, blocked_cases=blocked)[0]
    assert result["scene_status"] == "EVALUATION_BLOCKED"
    assert len(result["atoms"][0]["cases"]) == 2
    assert {row["status"] for row in result["diagnostics"]} == {"PASS", "BLOCKED_ADAPTER"}


def test_default_safe_subplan_does_not_enable_the_recovery():
    spec, plan = overlapping_plan()
    safe, blocked = safe_subplan(plan, clean_audit(plan))
    assert safe == plan and blocked == []
    with pytest.raises(Exception, match="both planned and declared unplannable"):
        safe.check_coverage(atomic["criteria"](spec), spec)


@pytest.mark.parametrize("change", ["actions", "no_missing_reason", "mixed_cases", "duplicate_scenario"])
def test_active_mixed_or_duplicate_coverage_is_not_silently_removed(change):
    spec, plan = overlapping_plan()
    payload = plan.model_dump(mode="json")
    scene = payload["scenarios"][0]
    if change == "actions":
        scene["actions"] = [{"kind": "wait", "ms": 100}]
    elif change == "no_missing_reason":
        scene["missing_reason"] = ""
    elif change == "mixed_cases":
        scene["atomic_checks"].extend(payload["scenarios"][1]["atomic_checks"])
        payload["scenarios"].pop()
    else:
        extra = copy.deepcopy(scene)
        extra["id"] = "duplicate"
        payload["scenarios"].append(extra)
    with pytest.raises(ValueError, match="recovery"):
        prepare_missing_overlap_recovery(Plan.model_validate(payload), atomic["criteria"](spec), spec)


def test_unknown_and_wrong_parent_binding_are_not_hidden_by_the_projection():
    spec, plan = overlapping_plan()
    payload = plan.model_dump(mode="json")
    payload["scenarios"][0]["atomic_checks"][0]["criterion_id"] = "other"
    with pytest.raises(ValueError, match="wrong-parent"):
        prepare_missing_overlap_recovery(Plan.model_validate(payload), atomic["criteria"](spec), spec)


def test_strict_contract_is_not_silently_converted_to_advisory():
    spec, plan = overlapping_plan()
    spec.pop("assurance_mode")
    with pytest.raises(ValueError, match="original advisory"):
        prepare_missing_overlap_recovery(plan, atomic["criteria"](spec), spec)


def test_missing_obligation_still_fails_coverage():
    spec, plan = overlapping_plan()
    payload = plan.model_dump(mode="json")
    payload["scenarios"].pop()
    with pytest.raises(Exception, match="plan has no scenarios|omitted atom/cases"):
        prepare_missing_overlap_recovery(Plan.model_validate(payload), atomic["criteria"](spec), spec)


def test_changed_candidate_or_incomplete_audit_cannot_replay_binding():
    spec, plan = overlapping_plan()
    binding = prepare_missing_overlap_recovery(plan, atomic["criteria"](spec), spec)
    changed = plan.model_copy(update={"summary": "Changed original response"})
    with pytest.raises(ValueError, match="binding differs"):
        safe_subplan(changed, clean_audit(changed), missing_overlap_recovery=binding)
    audit = clean_audit(plan).model_copy(update={"checked_scenario_ids": ["second"]})
    with pytest.raises(ValueError, match="every scenario"):
        safe_subplan(plan, audit, missing_overlap_recovery=binding)


@pytest.mark.parametrize("unsafe", [False, True])
def test_independent_reviewer_can_still_withhold_safe_siblings_or_global_bridge(unsafe):
    spec, plan = overlapping_plan()
    binding = prepare_missing_overlap_recovery(plan, atomic["criteria"](spec), spec)
    audit = clean_audit(plan)
    if unsafe:
        audit.bridge_safety = "unsafe"
    else:
        audit = validate_scene_audit({
            **audit.model_dump(), "issues": [
                {"kind": "adapter", "scenario_ids": ["second"], "reason": "Real sibling adapter defect"}],
        }, plan)
    safe, blocked = safe_subplan(plan, audit, missing_overlap_recovery=binding)
    safe.check_coverage(atomic["criteria"](spec), spec, blocked_cases=blocked)
    assert not safe.scenarios and len(blocked) == 2
    assert not safe.unplannable
    if unsafe:
        assert not safe.insertions

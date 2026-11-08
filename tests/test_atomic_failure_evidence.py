import pytest

from app.services.atomic_scene import aggregate_atomic
from app.services.scene_harness import InvalidAttempt, Plan
from test_atomic_scene import candidate, criteria, failure_evidence, records, specification, verdict


def evaluate(spec, raw, runtime=None, plan=None):
    return aggregate_atomic(Plan.model_validate(plan or candidate(spec)), raw,
                            criteria(spec), spec, runtime or records())[0]


def test_unbounded_event_not_seen_yet_is_not_a_supported_fail():
    spec = specification()
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["contract"]["expected"] = "Enter changes ready to running"
    raw = verdict(spec)
    check = raw["scenarios"][0]["checks"][0]
    check.update(status="FAIL", reasoning="Still ready after 700ms, so start failed.")
    with pytest.raises(InvalidAttempt, match="failure_evidence"):
        evaluate(spec, raw)
    check["failure_evidence"] = {"basis": "complete_absence"}
    with pytest.raises(InvalidAttempt, match="finite absence alone is UNKNOWN"):
        evaluate(spec, raw)
    check.update(status="UNKNOWN", unknown_reason="no_response_deadline",
                 reasoning="The response may occur after the short capture window.")
    assert evaluate(spec, raw)["scene_status"] == "UNKNOWN"


@pytest.mark.parametrize("defect", ["missing_preconditions", "invented_obligation", "missing_channel"])
def test_counterexample_requires_exact_obligation_and_selected_evidence(defect):
    spec = specification()
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    raw = verdict(spec)
    check = raw["scenarios"][0]["checks"][0]
    check.update(status="FAIL", failure_evidence=failure_evidence(spec))
    if defect == "missing_preconditions":
        del check["failure_evidence"]["preconditions"]
    elif defect == "invented_obligation":
        check["failure_evidence"]["contract_quote"] = "within an invented 700ms deadline"
    else:
        atom["contract"]["evidence"].append({"kind": "event", "requirement": "native trigger"})
    with pytest.raises(InvalidAttempt):
        evaluate(spec, raw)


def test_failed_parent_preserves_unplanned_sibling_in_completion_ledger():
    spec = specification(visual=True)
    raw_plan = candidate(spec)
    raw_plan["scenarios"][0]["atomic_checks"].pop()
    raw_plan["unplannable"] = [{"atom_id": "C1.a2", "case_id": "default",
                               "reason": "Native camera acquisition is still unavailable."}]
    raw = verdict(spec)
    checks = raw["scenarios"][0]["checks"]
    checks.pop()
    checks[0].update(status="FAIL", failure_evidence=failure_evidence(spec))
    row = evaluate(spec, raw, plan=raw_plan)
    assert row["scene_status"] == "FAIL"
    assert row["judgments_completed"] is False
    assert row["completed_case_count"] == 1 and row["required_case_count"] == 2
    assert row["missing_case_ids"] == ["C1.a2/default"]
    assert row["diagnostics"][0]["failure_evidence"] == checks[0]["failure_evidence"]


def test_failed_parent_with_valid_unknown_sibling_is_fully_judged_not_fully_decided():
    spec = specification(visual=True)
    raw = verdict(spec)
    first, second = raw["scenarios"][0]["checks"]
    first.update(status="FAIL", failure_evidence=failure_evidence(spec))
    second.update(status="UNKNOWN", unknown_reason="occluded", reasoning="Image cannot resolve the appearance.")
    row = evaluate(spec, raw)
    assert row["scene_status"] == "FAIL" and row["judgments_completed"] is True
    assert row["missing_case_ids"] == [] and row["unknown_case_ids"] == ["C1.a2/default"]
    assert row["all_cases_decisive"] is False

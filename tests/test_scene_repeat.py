import copy

import pytest

from app.services.scene_harness import InvalidAttempt, Plan
from app.services.scene_repeat import fusion_repeat_judgments
from test_atomic_scene import candidate, criteria, failure_evidence, missing_feature_case, records, specification, verdict
from test_scene_advisory import audit, fixtures, two_scene_spec
from app.services.scene_advisory import safe_subplan


def judgment(spec, statuses):
    raw = verdict(spec)
    for index, (check, status) in enumerate(zip(raw["scenarios"][0]["checks"], statuses, strict=True)):
        check.update(status=status, unknown_reason="insufficient_evidence" if status == "UNKNOWN" else None)
        if status == "FAIL":
            check["failure_evidence"] = failure_evidence(spec, index)
    return raw


def fuse(spec, accepted, **kwargs):
    return fusion_repeat_judgments(
        Plan.model_validate(candidate(spec)), accepted, criteria(spec), spec, records(), **kwargs)


@pytest.mark.parametrize("statuses,expected,completed", [
    (["PASS", "PASS"], "PASS", True),
    (["FAIL", "FAIL"], "FAIL", True),
    (["UNKNOWN", "UNKNOWN"], "UNKNOWN", True),
    (["PASS", "FAIL"], "UNKNOWN", True),
    (["PASS", "UNKNOWN"], "UNKNOWN", True),
    (["FAIL", None], "UNKNOWN", False),
    ([None, "PASS"], "UNKNOWN", False),
])
def test_two_judgments_require_agreement_and_completion(statuses, expected, completed):
    spec = specification()
    accepted = [judgment(spec, [status]) if status else None for status in statuses]
    before = copy.deepcopy(accepted)
    rows, merged, summary = fuse(spec, accepted)
    diagnostic = rows[0]["diagnostics"][0]
    assert diagnostic["status"] == rows[0]["scene_status"] == expected
    assert diagnostic["role"] is None
    assert diagnostic["judgment_completed"] is rows[0]["judgments_completed"] is completed
    assert rows[0]["required_case_count"] == 1
    assert rows[0]["completed_case_count"] == int(completed)
    assert len(diagnostic["repeat_judgments"]) == 2
    assert summary["successful_judgments"] == sum(status is not None for status in statuses)
    assert accepted == before
    assert merged["host_fusion"]["expected_repeats"] == 2
    assert "formal_ranking" not in summary


def test_different_failed_children_cannot_create_stable_parent_failure():
    spec = specification(visual=True)
    rows, merged, summary = fuse(spec, [
        judgment(spec, ["FAIL", "PASS"]), judgment(spec, ["PASS", "FAIL"])])
    assert rows[0]["scene_status"] == "UNKNOWN"
    assert [part["status"] for part in rows[0]["diagnostics"]] == ["UNKNOWN", "UNKNOWN"]
    assert summary["stable_atom_count"] == 0 and summary["fully_judged_atoms"] == 2
    for check in merged["scenarios"][0]["checks"]:
        assert "failure_evidence" not in check and check["evidence_refs"] == []


def test_summary_compatibility_atom_counts_use_case_denominator():
    spec = specification(cases=["first", "second"])
    _, _, summary = fuse(spec, [verdict(spec), verdict(spec)])
    assert summary["unit"] == "atom_case"
    assert summary["atom_count"] == summary["fully_judged_atoms"] == 2
    assert len({case["atom_id"] for case in summary["cases"]}) == 1
    assert summary["expected_judgments"] == 4


def test_disagreement_clears_single_judgment_source_missing_proof(tmp_path):
    spec, plan, first, runtime = missing_feature_case(tmp_path)
    second = copy.deepcopy(first)
    original = first["scenarios"][0]["checks"][0]
    second["scenarios"][0]["checks"][0] = {
        "atom_id": original["atom_id"], "case_id": original["case_id"], "status": "UNKNOWN",
        "unknown_reason": "no_runtime_capture", "reasoning": "No runtime capture.",
        "evidence_refs": []}
    rows, merged, _ = fusion_repeat_judgments(
        plan, [first, second], criteria(spec), spec, runtime, tmp_path)
    check = merged["scenarios"][0]["checks"][0]
    assert check["status"] == "UNKNOWN"
    assert "failure_basis" not in check and "missing_feature_evidence" not in check
    raw = rows[0]["diagnostics"][0]["repeat_judgments"][0]["raw_judgment"]
    assert raw["failure_basis"] == "source_proven_missing"
    assert raw["missing_feature_evidence"]["checked_source_paths"] == ["index.html"]


def test_stable_child_failure_retains_flipped_sibling_and_all_raw_judgments():
    spec = specification(visual=True)
    rows, _, summary = fuse(spec, [
        judgment(spec, ["FAIL", "PASS"]), judgment(spec, ["FAIL", "FAIL"])])
    assert rows[0]["scene_status"] == "FAIL" and rows[0]["judgments_completed"]
    assert [part["status"] for part in rows[0]["diagnostics"]] == ["FAIL", "UNKNOWN"]
    assert rows[0]["completed_case_count"] == rows[0]["required_case_count"] == 2
    assert len(rows[0]["atoms"]) == 2
    assert summary["stable_atom_count"] == 1
    second = rows[0]["diagnostics"][1]["repeat_judgments"]
    assert [record["raw_judgment"]["status"] for record in second] == ["PASS", "FAIL"]


@pytest.mark.parametrize("dependency", ["case", "scenario"])
@pytest.mark.parametrize("assurance", ["independent_review", "advisory_audit"])
def test_dependencies_use_fused_predecessor_and_retain_own_judgment(dependency, assurance):
    spec = specification(cases=["prerequisite", "dependent"])
    spec["assurance_mode"] = assurance
    raw = candidate(spec)
    first = raw["scenarios"][0]
    second = copy.deepcopy(first)
    first["atomic_checks"] = first["atomic_checks"][:1]
    second.update(id="dependent", atomic_checks=second["atomic_checks"][1:])
    if dependency == "case":
        second["atomic_checks"][0]["prerequisites"] = [{"atom_id": "C1.a1", "case_id": "case-1"}]
    else:
        second["depends_on"] = ["shot"]
    raw["scenarios"].append(second)
    accepted = [judgment(spec, ["PASS", "FAIL"]), judgment(spec, ["FAIL", "FAIL"])]
    for answer in accepted:
        checks = answer["scenarios"][0]["checks"]
        answer["scenarios"] = [{"id": "shot", "checks": checks[:1]}, {"id": "dependent", "checks": checks[1:]}]
    runtime = records()
    runtime.append({**copy.deepcopy(runtime[0]), "id": "dependent"})
    rows, _, _ = fusion_repeat_judgments(
        Plan.model_validate(raw), accepted, criteria(spec), spec, runtime)
    assert rows[0]["scene_status"] == "UNKNOWN"
    downstream = rows[0]["diagnostics"][1]
    assert downstream["status"] == downstream["observed_status"] == "FAIL"
    assert downstream["score_status"] == "UNKNOWN" and downstream["judgment_completed"]
    assert downstream["score_exclusion_reason"] == "unmet_prerequisite"


def test_repair_is_not_an_additional_repeat_or_successful_first_attempt():
    spec = specification()
    rows, _, summary = fuse(
        spec, [verdict(spec), verdict(spec)],
        attempts=[{"accepted_attempt": 3, "first_valid": False},
                  {"accepted_attempt": 1, "first_valid": True}])
    assert summary["independent_judgments"] == 2
    assert summary["successful_judgments"] == 2
    assert summary["first_attempt_valid_judgments"] == 1
    assert summary["first_attempt_fully_judged_atoms"] == 0
    assert summary["repair_assisted_repeats"] == 1
    assert rows[0]["diagnostics"][0]["repeat_summary"]["first_attempt_verdicts"] == [None, "PASS"]


def test_missing_first_attempt_metadata_stays_unknown():
    spec = specification()
    _, _, summary = fuse(spec, [verdict(spec), verdict(spec)])
    assert summary["first_attempt_validity_rate"] is None
    assert summary["first_attempt_recorded_judgments"] == 0


@pytest.mark.parametrize("status", ["PASS", "FAIL"])
def test_unresolved_requirements_are_retained_once_outside_judge_repeat_counts(status):
    spec = specification(unresolved=True)
    rows, _, summary = fuse(spec, [judgment(spec, [status]), judgment(spec, [status])])
    assert rows[0]["scene_status"] == ("UNKNOWN" if status == "PASS" else "FAIL")
    assert rows[0]["unresolved_requirement_count"] == 1
    assert rows[0]["judgments_completed"] is False
    assert len(rows[0]["diagnostics"]) == 2
    assert rows[0]["diagnostics"][1]["unknown_reason"] == "unresolved_specification"
    assert "repeat_judgments" not in rows[0]["diagnostics"][1]
    assert summary["expected_judgments"] == 2


def test_advisory_blocked_case_is_not_fabricated_as_two_judge_unknowns():
    spec, plan = two_scene_spec()
    safe, blocked = safe_subplan(plan, audit(plan))
    runtime = records()
    runtime[0]["id"] = "second"
    raw = fixtures["verdict"](spec)
    raw["scenarios"][0].update(id="second", checks=[raw["scenarios"][0]["checks"][1]])
    rows, _, summary = fusion_repeat_judgments(
        safe, [raw, copy.deepcopy(raw)], criteria(spec), spec, runtime, blocked_cases=blocked)
    assert rows[0]["scene_status"] == "EVALUATION_BLOCKED"
    assert rows[0]["required_case_count"] == 2 and rows[0]["completed_case_count"] == 1
    assert rows[0]["judgments_completed"] is False
    assert [part["status"] for part in rows[0]["diagnostics"]] == ["PASS", "BLOCKED_ADAPTER"]
    assert "repeat_judgments" not in rows[0]["diagnostics"][1]
    assert summary["expected_judgments"] == 2


def test_all_blocked_plan_has_no_fake_judge_observations():
    spec, plan = two_scene_spec()
    safe, blocked = safe_subplan(plan, audit(plan, unsafe=True))
    rows, _, summary = fusion_repeat_judgments(
        safe, [{"valid": True, "scenarios": []}, None], criteria(spec), spec, [],
        blocked_cases=blocked)
    assert rows[0]["scene_status"] == "EVALUATION_BLOCKED"
    assert summary["independent_judgments"] == summary["expected_judgments"] == 0
    assert summary["stability"] is None


def test_no_accepted_judgment_or_invalid_provided_judgment_is_not_synthesized():
    spec = specification()
    with pytest.raises(InvalidAttempt, match="neither"):
        fuse(spec, [None, None])
    bad = verdict(spec)
    bad["scenarios"][0]["checks"] = []
    with pytest.raises(InvalidAttempt, match="omitted"):
        fuse(spec, [verdict(spec), bad])


@pytest.mark.parametrize("missing", [False, True])
def test_legacy_scenarios_fuse_and_propagate_dependencies(missing):
    raw = candidate(specification())
    first = raw["scenarios"][0]
    first["atomic_checks"] = []
    second = copy.deepcopy(first)
    second.update(id="dependent", depends_on=["shot"])
    raw["scenarios"].append(second)
    plan = Plan.model_validate(raw)
    accepted = [
        {"valid": True, "scenarios": [
            {"id": "shot", "status": status, "reasoning": "own evidence"},
            {"id": "dependent", "status": "FAIL", "reasoning": "own evidence"}]}
        for status in ("PASS", "FAIL")]
    if missing:
        accepted[1] = None
    rows, _, summary = fusion_repeat_judgments(
        plan, accepted, [{"id": "C1"}], None, [])
    assert rows[0]["scene_status"] == "UNDISCOVER"
    assert rows[0]["diagnostics"][1]["score_status"] == "UNDISCOVER"
    assert rows[0]["judgments_completed"] is (not missing)
    assert summary["unit"] == "scenario"


def test_legacy_raw_score_status_cannot_override_fused_own_status():
    raw = candidate(specification())
    raw["scenarios"][0]["atomic_checks"] = []
    answer = {"valid": True, "scenarios": [
        {"id": "shot", "status": "FAIL", "reasoning": "own failure", "score_status": "PASS"}]}
    rows, _, _ = fusion_repeat_judgments(
        Plan.model_validate(raw), [answer, copy.deepcopy(answer)], [{"id": "C1"}], None, [])
    assert rows[0]["scene_status"] == "FAIL"

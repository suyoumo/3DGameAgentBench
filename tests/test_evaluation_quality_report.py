import copy

import pytest

from app.services.evaluation_quality_report import assess_quality


def pair(atom, first, second, *, expected=None, variant="candidate", case="default"):
    return [{"atom_id": atom, "variant": variant, "case_id": case, "repeat": repeat,
             "judgment_completed": verdict is not None, "verdict": verdict,
             "reviewed_expected": expected}
            for repeat, verdict in enumerate((first, second), 1)]


def test_unknown_is_a_completed_abstention_not_a_correct_binary_answer_or_missing_call():
    rows = pair("a", "UNKNOWN", "UNKNOWN", expected="PASS") + pair("b", None, None, expected="FAIL")
    report = assess_quality(rows)
    assert (report["planned_slots"], report["completed_slots"], report["missing_slots"]) == (4, 2, 2)
    assert report["repeatability"]["stable_unknown_groups"] == 1
    assert report["repeatability"]["three_state_agreement"]["rate"] == 1
    assert report["repeatability"]["all_planned_stable"]["rate"] == .5
    assert report["repeatability"]["decisive_agreement"]["rate"] is None
    assert report["reference"]["binary_accuracy"]["rate"] is None
    assert report["reference"]["binary_reference_decision_coverage"]["rate"] == 0
    assert report["reference"]["false_fail"]["over_all_reviewed_slots"] == {
        "numerator": 0, "denominator": 2, "rate": 0, "percent": 0}
    assert report["reference"]["false_fail"]["unknown_slots"] == 2
    assert report["reference"]["false_pass"]["missing_slots"] == 2
    assert report["reference"]["true_error_detection"]["rate"] == 0
    assert report["reference"]["normal_implementation_pass"]["rate"] == 0
    assert report["advisory_only"] is True
    assert report["population_accuracy_certified"] is False
    assert "status" not in report and "ready" not in report and "quality_score" not in report


def test_reference_metrics_expose_error_and_abstention_denominators():
    rows = (pair("a", "PASS", "UNKNOWN", expected="FAIL")
            + pair("b", "FAIL", None, expected="PASS")
            + pair("c", "PASS", "PASS", expected="PASS")
            + pair("d", "UNKNOWN", "UNKNOWN", expected="UNKNOWN")
            + pair("e", "PASS", "PASS"))
    reference = assess_quality(rows)["reference"]
    assert reference["reference_coverage"]["rate"] == .8
    assert reference["binary_accuracy"] == {"numerator": 2, "denominator": 4, "rate": .5, "percent": 50}
    assert reference["binary_reference_slots"] == 6
    assert reference["binary_reference_unknown_slots"] == reference["binary_reference_missing_slots"] == 1
    assert reference["unknown_reference_slots"] == 2
    assert reference["false_pass"]["over_all_reviewed_slots"]["rate"] == .5
    assert reference["false_pass"]["among_decisive_slots"]["rate"] == 1
    assert reference["false_fail"]["over_all_reviewed_slots"]["rate"] == .25
    assert reference["false_fail"]["among_decisive_slots"]["rate"] == pytest.approx(1 / 3)


def test_error_detection_and_normal_pass_keep_unknown_and_missing_in_their_denominators():
    rows = (pair("bad", "FAIL", "UNKNOWN", expected="FAIL")
            + pair("good", "PASS", None, expected="PASS"))
    reference = assess_quality(rows)["reference"]
    assert reference["binary_accuracy"]["rate"] == 1
    assert reference["true_error_detection"] == {
        "numerator": 1, "denominator": 2, "rate": .5, "percent": 50}
    assert reference["normal_implementation_pass"] == {
        "numerator": 1, "denominator": 2, "rate": .5, "percent": 50}


def test_all_unknown_on_known_bad_implementations_is_zero_detection_not_perfect_quality():
    reference = assess_quality(pair("bad", "UNKNOWN", "UNKNOWN", expected="FAIL"))["reference"]
    assert reference["false_pass"]["over_all_reviewed_slots"]["rate"] == 0
    assert reference["true_error_detection"]["rate"] == 0
    assert reference["binary_accuracy"]["rate"] is None
    assert reference["normal_implementation_pass"]["rate"] is None


def test_flip_stays_unknown_while_valid_parent_failure_determines_zero_and_siblings_remain_visible():
    rows = pair("a", "FAIL", "FAIL") + pair("b", "PASS", "FAIL") + pair("c", None, None)
    parents = [{"parent_id": "P", "atom_ids": ["a", "b", "c"]}]
    report = assess_quality(rows, parents=parents)
    assert report["groups"][1]["verdict"] == "UNKNOWN"
    assert report["repeatability"]["three_state_agreement"]["rate"] == .5
    result = report["parent_scores"]["candidate"]
    assert result["score"] == result["score_lower"] == result["score_upper"] == 0
    assert result["parent_decision_coverage"]["rate"] == 1
    assert result["judgment_completed"] is False
    assert result["parents"][0]["completion"]["numerator"] == 4
    assert result["parents"][0]["completion"]["denominator"] == 6
    assert result["parents"][0]["unknown_atom_ids"] == ["b", "c"]


def test_stable_fail_and_completed_unknown_sibling_can_have_a_complete_determinate_parent():
    rows = pair("a", "FAIL", "FAIL") + pair("b", "UNKNOWN", "UNKNOWN")
    result = assess_quality(rows, parents=[{"parent_id": "P", "atom_ids": ["a", "b"]}])["parent_scores"]["candidate"]
    assert result["score"] == 0
    assert result["judgment_completed"] is True
    assert result["parents"][0]["unknown_atom_ids"] == ["b"]


def test_weighted_bounds_do_not_turn_unknown_into_a_zero_score():
    rows = pair("a", "PASS", "PASS") + pair("b", "UNKNOWN", "UNKNOWN")
    parents = [{"parent_id": "P1", "atom_ids": ["a"], "weight": 1},
               {"parent_id": "P2", "atom_ids": ["b"], "weight": 3}]
    result = assess_quality(rows, parents=parents)["parent_scores"]["candidate"]
    assert result["score"] is None
    assert (result["score_lower"], result["score_upper"]) == (.25, 1)
    assert result["parent_decision_coverage"]["percent"] == 25


def test_cases_and_variants_are_separate_and_every_case_participates_in_parent_and():
    rows = (pair("a", "PASS", "PASS", case="left")
            + pair("a", "UNKNOWN", "UNKNOWN", case="right")
            + pair("a", "FAIL", "FAIL", case="left", variant="negative")
            + pair("a", "PASS", "PASS", case="right", variant="negative"))
    report = assess_quality(rows, parents=[{"parent_id": "P", "atom_ids": ["a"]}])
    assert report["planned_slots"] == 8
    assert report["parent_scores"]["candidate"]["score"] is None
    assert report["parent_scores"]["negative"]["score"] == 0


def test_absent_repeat_and_legacy_failure_unknown_are_missing_not_valid_votes():
    rows = pair("a", "PASS", "PASS", expected="PASS")[:1]
    rows += pair("b", None, None)
    rows[-1]["verdict"] = "UNKNOWN"
    report = assess_quality(rows)
    assert (report["planned_slots"], report["completed_slots"], report["missing_slots"]) == (4, 1, 3)
    assert report["groups"][0]["verdicts"] == ["PASS", None]
    assert report["groups"][0]["verdict"] == "UNKNOWN"
    assert report["outcomes"]["UNKNOWN"] == 0
    assert report["reference"]["binary_reference_missing_slots"] == 1


@pytest.mark.parametrize("change", [
    {"repeat": True}, {"repeat": 3}, {"repeat": 1.0}, {"verdict": "INVALID"},
    {"judgment_completed": 1}, {"judgment_completed": False, "verdict": "PASS"},
    {"reviewed_expected": "MAYBE"}, {"variant": ""}, {"case_id": ""}, {"atom_id": None},
])
def test_invalid_slot_cannot_claim_a_valid_observation(change):
    rows = pair("a", "PASS", "PASS")
    rows[0].update(change)
    with pytest.raises(ValueError):
        assess_quality(rows)


def test_duplicates_and_conflicting_references_are_rejected():
    rows = pair("a", "PASS", "PASS", expected="PASS")
    with pytest.raises(ValueError, match="duplicate planned slot"):
        assess_quality(rows + [copy.deepcopy(rows[0])])
    rows[1]["reviewed_expected"] = "FAIL"
    with pytest.raises(ValueError, match="conflicting"):
        assess_quality(rows)


@pytest.mark.parametrize("parents", [
    [{"parent_id": "P", "atom_ids": ["a", "missing"]}],
    [{"parent_id": "P", "atom_ids": ["a"], "weight": 0}],
    [{"parent_id": "P", "atom_ids": ["a"], "weight": float("nan")}],
    [{"parent_id": "P", "atom_ids": ["a"], "weight": True}],
    [{"parent_id": "P", "atom_ids": ["a"]}, {"parent_id": "Q", "atom_ids": ["a"]}],
])
def test_parent_mapping_cannot_hide_missing_atoms_or_forge_weights(parents):
    with pytest.raises(ValueError):
        assess_quality(pair("a", "PASS", "PASS"), parents=parents)


def test_input_is_unchanged_and_empty_evidence_never_looks_perfect():
    rows = pair("a", "PASS", "PASS", expected="PASS")
    original = copy.deepcopy(rows)
    assess_quality(rows)
    assert rows == original
    empty = assess_quality([])
    assert empty["planned_slots"] == 0
    assert empty["completion"]["rate"] is None
    assert empty["repeatability"]["three_state_agreement"]["percent"] is None
    assert empty["reference"]["binary_accuracy"]["percent"] is None

import pytest

from app.services.judge_repeat_metrics import summarize_atoms, summarize_repeats


def observation(verdict, *, first=None, attempt=1, completed=True):
    return {"verdict": verdict, "judgment_completed": completed,
            "first_attempt": first, "accepted_attempt": attempt}


def test_failed_unknown_pair_is_not_a_stable_observation():
    pair = summarize_repeats([observation("UNKNOWN", completed=False)] * 2)
    report = summarize_atoms([pair])
    assert pair["judgments_completed"] is False
    assert report["stability"] is None
    assert report["stable_atom_count"] == 0
    assert report["missing_judgment_rate"] == 1
    assert report["first_attempt_validity_rate"] is None


def test_valid_unknown_pair_is_stable_but_not_decisive():
    pair = summarize_repeats([observation("UNKNOWN", first={"valid": True, "verdict": "UNKNOWN"})] * 2)
    report = summarize_atoms([pair])
    assert report["stability"] == 1
    assert report["definitive_stability"] is None
    assert report["first_attempt_stability"] == 1
    assert report["missing_judgments"] == 0


def test_repair_success_does_not_rewrite_initial_failure():
    pair = summarize_repeats([
        observation("PASS", first={"valid": False}, attempt=2),
        observation("PASS", first={"valid": True, "verdict": "PASS"}),
    ])
    report = summarize_atoms([pair])
    assert pair["first_attempt_verdicts"] == [None, "PASS"]
    assert report["final_stability"] == 1
    assert report["first_attempt_validity_rate"] == .5
    assert report["first_attempt_stability"] is None
    assert report["first_attempt_pair_completion_rate"] == 0
    assert report["repair_assisted_repeats"] == 1


def test_flips_and_missing_repeats_keep_planned_denominators():
    flip = summarize_repeats([observation("PASS"), observation("FAIL")])
    partial = summarize_repeats([observation("PASS")], expected_repeats=3)
    report = summarize_atoms([flip, partial])
    assert report["expected_judgments"] == 5
    assert report["successful_judgments"] == 3
    assert report["missing_judgments"] == 2
    assert report["fully_judged_atoms"] == 1
    assert report["stability"] == 0
    assert report["all_planned_stable_rate"] == 0


def test_legacy_initial_metadata_is_not_inferred_from_final_passes():
    pair = summarize_repeats([observation("PASS")] * 2)
    assert pair["all_state_agreement"] is True
    assert pair["first_attempt_validity_rate"] is None
    assert pair["first_attempt_recorded_repeats"] == 0
    assert summarize_atoms([])["stability"] is None


@pytest.mark.parametrize("expected", [True, 1, 0, 2.5])
def test_invalid_repeat_budget_is_rejected(expected):
    with pytest.raises(ValueError, match="expected_repeats"):
        summarize_repeats([], expected)

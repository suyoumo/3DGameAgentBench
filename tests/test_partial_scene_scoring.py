import pytest

from app.services.scoring import JudgeUnmeasurable, score_run


@pytest.mark.parametrize("statuses,measured_score,judged,bounds", [
    (["scene_harness", "undiscover", "spec_unavailable"], 1.0, 1, (1 / 12, 1)),
    (["undiscover", "spec_unavailable", "spec_unavailable"], None, 0, (0, 1)),
    (["scene_harness", "scene_harness", "spec_unavailable"], 0.25, 2, (1 / 12, 9 / 12)),
])
def test_unknowns_keep_original_weight_and_measured_score_is_only_diagnostic(statuses, measured_score, judged, bounds):
    criteria = [{"id": f"r{i}", "weight": w} for i, w in enumerate([1, 3, 8])]
    results = [{"criterion_id": c["id"], "passed": i == 0 and status == "scene_harness", "evidence_type": status}
               for i, (c, status) in enumerate(zip(criteria, statuses))]
    outcome, stored = score_run(criteria, results)
    assert outcome.score is None
    assert outcome.measured_score == measured_score
    assert (outcome.score_lower, outcome.score_upper) == bounds
    assert outcome.evaluation_completed is False
    assert outcome.judged == judged
    assert outcome.coverage == judged / 3
    assert len(outcome.not_evaluated) == 3 - judged
    assert stored == results  # Keep the two distinct unknown causes auditable.


def test_valid_unknown_can_complete_without_claiming_an_exact_score():
    rows = [{"criterion_id": "r1", "passed": False, "evidence_type": "undiscover",
             "judgments_completed": True}]
    outcome, _ = score_run([{"id": "r1"}], rows)
    assert outcome.evaluation_completed is True
    assert outcome.score == 0 and outcome.score_exact is False
    assert outcome.grading_policy == "pass_only_unknown_zero"
    assert outcome.as_metrics()["score_available"] is True
    assert (outcome.score_lower, outcome.score_upper) == (0, 1)


def test_all_withheld_parents_are_unjudged_scene_results():
    criteria = [{"id": "a"}, {"id": "b"}]
    rows = [{"criterion_id": c["id"], "passed": False, "evidence_type": "adapter_withheld",
             "judgments_completed": True} for c in criteria]
    outcome, stored = score_run(criteria, rows)
    assert stored == rows
    assert outcome.judged == 0 and outcome.not_evaluated == ["a", "b"]
    assert outcome.evaluation_completed is False and outcome.score is None
    assert (outcome.score_lower, outcome.score_upper) == (0, 1)


def test_parent_zero_keeps_missing_sibling_pending():
    rows = [{"criterion_id": "r1", "passed": False, "evidence_type": "scene_harness",
             "judgments_completed": False, "missing_case_ids": ["r1.a2/default"]}]
    outcome, _ = score_run([{"id": "r1"}], rows)
    assert (outcome.score_lower, outcome.score_upper) == (0, 0)
    assert outcome.score is None and outcome.evaluation_completed is False
    assert outcome.missing_case_ids == ["r1.a2/default"]


@pytest.mark.parametrize("declared_complete", [None, True])
def test_case_counts_cannot_hide_an_unreported_sibling(declared_complete):
    row = {"criterion_id": "r1", "passed": False, "evidence_type": "scene_harness",
           "required_case_count": 2, "completed_case_count": 1,
           "diagnostics": [{"atom_id": "r1.a1", "judgment_completed": True}]}
    if declared_complete is not None:
        row["judgments_completed"] = declared_complete
    outcome, _ = score_run([{"id": "r1"}], [row])
    assert outcome.as_metrics()["judgment_coverage"] == .5
    assert outcome.score_lower == outcome.score_upper == 0
    assert outcome.score is None and not outcome.score_exact
    assert not outcome.evaluation_completed


@pytest.mark.parametrize("weights", [[0.3, 0.3, 0.4], [0.1, 0.2, 0.3]])
def test_decimal_weights_do_not_make_a_complete_decisive_score_inexact(weights):
    criteria = [{"id": f"r{i}", "weight": weight} for i, weight in enumerate(weights)]
    rows = [{"criterion_id": row["id"], "passed": i == 0, "evidence_type": "scene_harness",
             "judgments_completed": True} for i, row in enumerate(criteria)]
    outcome, _ = score_run(criteria, rows)
    assert outcome.evaluation_completed is True and outcome.score_exact is True
    assert outcome.score_lower == outcome.score_upper == outcome.score
    assert outcome.score == pytest.approx(weights[0] / sum(weights))


def test_small_unknown_weight_cannot_be_rounded_into_an_exact_score():
    criteria = [{"id": "r1", "weight": 1}, {"id": "r2", "weight": 1e-20}]
    rows = [{"criterion_id": "r1", "passed": True, "evidence_type": "scene_harness",
             "judgments_completed": True},
            {"criterion_id": "r2", "passed": False, "evidence_type": "undiscover",
             "judgments_completed": True}]
    outcome, _ = score_run(criteria, rows)
    assert outcome.evaluation_completed is True
    assert outcome.score_exact is False and outcome.score == 1
    assert outcome.grading_policy == "pass_only_unknown_zero"
    assert outcome.score_tracks["combined"]["unknown_weight"] > 0


def test_frozen_default_weight_and_all_tracks_share_the_same_calculation():
    criteria = [{"id": "public", "weight": None}, {"id": "hidden", "weight": 3}]
    spec = {"input": {"rubrics": criteria},
            "parent_tracks": {"public": "public", "hidden": "hidden"}}
    rows = [{"criterion_id": criterion["id"], "passed": index == 0,
             "evidence_type": "scene_harness", "judgments_completed": True}
            for index, criterion in enumerate(criteria)]
    outcome, _ = score_run(criteria, rows, rubric_specification=spec)
    assert outcome.score == .25
    assert outcome.score_tracks["public"]["score"] == 1
    assert outcome.score_tracks["hidden"]["score"] == 0
    combined = outcome.score_tracks["combined"]
    assert (outcome.score, outcome.score_lower, outcome.score_upper, outcome.score_exact) == (
        combined["score"], combined["score_lower"], combined["score_upper"], combined["score_exact"])
    assert outcome.as_metrics()["score_tracks"] == outcome.score_tracks


@pytest.mark.parametrize("supplied", [
    [{"id": "public", "weight": 1}],
    [{"id": "public", "weight": 1}, {"id": "hidden", "weight": 1}],
    [{"id": "public", "weight": 1}, {"id": "public", "weight": 3}],
])
def test_frozen_parent_scope_cannot_be_replaced_by_a_subset_or_reweighted(supplied):
    spec = {"input": {"rubrics": [{"id": "public", "weight": 1},
                                  {"id": "hidden", "weight": 3}]}}
    rows = [{"criterion_id": criterion["id"], "passed": True, "evidence_type": "scene_harness"}
            for criterion in supplied]
    with pytest.raises(JudgeUnmeasurable) as caught:
        score_run(supplied, rows, rubric_specification=spec)
    assert caught.value.kind == "invalid_scoring_scope"


@pytest.mark.parametrize("weight", [0, -1, float("inf"), "invalid"])
def test_invalid_weight_is_an_unmeasurable_run(weight):
    with pytest.raises(JudgeUnmeasurable) as caught:
        score_run([{"id": "p", "weight": weight}],
                  [{"criterion_id": "p", "passed": True, "evidence_type": "scene_harness"}])
    assert caught.value.kind == "invalid_weights"


def test_failed_required_case_settles_the_clause_despite_a_missing_sibling():
    """一条必需条件已判失败，条款就定了；缺的兄弟项只可能加分，救不回这条。

    改动前：missing_case_ids 让整条停在未完成，只能给区间分。
    """
    rows = [{"criterion_id": "r1", "passed": False, "evidence_type": "scene_harness",
             "judgments_completed": False, "missing_case_ids": ["r1.a2/default"],
             "required_case_count": 2, "completed_case_count": 1,
             "decided_by_required_failure": True}]
    outcome, _ = score_run([{"id": "r1"}], rows)
    assert outcome.evaluation_completed is True
    assert outcome.score == 0 and outcome.score_available is True
    assert outcome.score_exact is True
    assert (outcome.score_lower, outcome.score_upper) == (0, 0)


def test_missing_sibling_still_blocks_a_parent_that_has_not_failed():
    rows = [{"criterion_id": "r1", "passed": False, "evidence_type": "undiscover",
             "judgments_completed": False, "missing_case_ids": ["r1.a2/default"],
             "required_case_count": 2, "completed_case_count": 1}]
    outcome, _ = score_run([{"id": "r1"}], rows)
    assert outcome.evaluation_completed is False and outcome.score is None
    assert (outcome.score_lower, outcome.score_upper) == (0, 1)


def test_decided_failure_only_completes_a_failed_verdict_in_round_summaries():
    from app.services.trajectory_eval import _judgments_completed
    row = {"criterion_id": "r1", "passed": False, "evidence_type": "scene_harness",
           "decided_by_required_failure": True, "missing_case_ids": ["r1.a2/default"]}
    assert _judgments_completed(row, "FAIL") is True
    assert _judgments_completed(row, "UNKNOWN") is False

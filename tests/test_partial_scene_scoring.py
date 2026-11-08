import pytest

from app.services.scoring import score_run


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
    assert outcome.score is None and outcome.score_exact is False
    assert (outcome.score_lower, outcome.score_upper) == (0, 1)


def test_parent_zero_keeps_missing_sibling_pending():
    rows = [{"criterion_id": "r1", "passed": False, "evidence_type": "scene_harness",
             "judgments_completed": False, "missing_case_ids": ["r1.a2/default"]}]
    outcome, _ = score_run([{"id": "r1"}], rows)
    assert (outcome.score_lower, outcome.score_upper) == (0, 0)
    assert outcome.score is None and outcome.evaluation_completed is False
    assert outcome.missing_case_ids == ["r1.a2/default"]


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
    assert outcome.score_exact is False and outcome.score is None

import pytest

from app.services.scoring import score_run


@pytest.mark.parametrize("statuses,expected_score,judged", [
    (["scene_harness", "undiscover", "spec_unavailable"], 1.0, 1),
    (["undiscover", "spec_unavailable", "spec_unavailable"], None, 0),
    (["scene_harness", "scene_harness", "spec_unavailable"], 0.25, 2),
])
def test_unpublished_specs_never_enter_the_judged_weight_denominator(statuses, expected_score, judged):
    criteria = [{"id": f"r{i}", "weight": w} for i, w in enumerate([1, 3, 8])]
    results = [{"criterion_id": c["id"], "passed": i == 0 and status == "scene_harness", "evidence_type": status}
               for i, (c, status) in enumerate(zip(criteria, statuses))]
    outcome, stored = score_run(criteria, results)
    assert outcome.score == expected_score
    assert outcome.judged == judged
    assert outcome.coverage == judged / 3
    assert len(outcome.not_evaluated) == 3 - judged
    assert stored == results  # Keep the two distinct unknown causes auditable.

import pytest

from app.services.scoring import JudgeUnmeasurable, score_run


CRITERIA = [{"id": "a", "weight": 2}, {"id": "b", "weight": 1}, {"id": "c", "weight": 4}]


def row(cid, passed, evidence_type):
    return {"criterion_id": cid, "passed": passed, "evidence_type": evidence_type}


@pytest.mark.parametrize("evaluator", ["scene_harness", "checkpoint_judge"])
def test_scene_preserves_unknown_weight_while_checkpoint_is_archive_compatibility(evaluator):
    results = [row("a", True, evaluator), row("b", False, evaluator), row("c", False, "undiscover")]

    outcome, stored = score_run(CRITERIA, results)

    if evaluator == "checkpoint_judge":
        assert outcome.score == pytest.approx(2 / 3)
    else:
        assert outcome.score is None
        assert (outcome.score_lower, outcome.score_upper) == pytest.approx((2 / 7, 6 / 7))
        assert outcome.measured_score == pytest.approx(2 / 3)
    assert (outcome.passed, outcome.judged, outcome.declared) == (1, 2, 3)
    assert outcome.not_evaluated == ["c"]
    assert stored == results


@pytest.mark.parametrize("evaluator", ["scene_harness", "checkpoint_judge"])
def test_weighted_modes_require_exactly_one_row_per_criterion(evaluator):
    results = [row("a", True, evaluator), row("a", False, evaluator),
               row("b", False, evaluator), row("c", False, "undiscover")]
    with pytest.raises(JudgeUnmeasurable, match="cover every original rubric exactly once"):
        score_run(CRITERIA, results)


@pytest.mark.parametrize("other", ["scene_harness", "agent_judgment", "not_evaluated"])
def test_checkpoint_results_never_mix_with_other_evaluators(other):
    results = [row("a", True, "checkpoint_judge"), row("b", False, other), row("c", False, "undiscover")]
    with pytest.raises(JudgeUnmeasurable) as raised:
        score_run(CRITERIA, results)
    assert raised.value.kind == "mixed_evaluators"


def test_all_checkpoint_unknowns_have_no_score_or_weight_denominator():
    results = [row(c["id"], False, "undiscover") for c in CRITERIA]
    outcome, _ = score_run(CRITERIA, results)
    assert outcome.score is None and outcome.judged == 0
    assert outcome.not_evaluated == ["a", "b", "c"]


def test_legacy_agent_scoring_remains_unweighted():
    criteria = [{"id": "a", "weight": 100}, {"id": "b", "weight": 1}]
    results = [row("a", True, "agent_judgment"), row("b", False, "agent_judgment")]
    outcome, stored = score_run(criteria, results)
    assert outcome.score == 0.5 and outcome.judged == 2
    assert stored == results


def test_legacy_not_evaluated_behavior_is_unchanged():
    criteria = [{"id": "a"}, {"id": "b"}]
    results = [row("a", True, "agent_judgment"), row("b", False, "not_evaluated")]
    outcome, _ = score_run(criteria, results)
    assert outcome.score == 1.0 and outcome.judged == 1
    assert outcome.not_evaluated == ["b"]

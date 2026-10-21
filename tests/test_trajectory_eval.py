import pytest

from app.services.trajectory_eval import compile_rounds, summarize


def fixture_rounds():
    return compile_rounds({"rounds": [
        {"entry": "cp1/index.html", "introduce": [{"id": "a"}, {"id": "b"}]},
        {"entry": "cp2/index.html", "introduce": [{"id": "c"}]},
        {"entry": "cp3/index.html", "retire": ["a"], "introduce": [{"id": "a_v2"}],
         "absence": [{"id": "absent_a", "level": "behavior"}]}]})


def judged(rounds, outcomes):
    for item, values in zip(rounds, outcomes):
        item.update(task_status="completed", run={"status": "completed", "score": 0.5,
                    "judge_results": [{"criterion_id": cid, "passed": passed, "confidence": .2,
                                       "failure_category": "incomplete"} for cid, passed in values.items()]})
    return summarize(rounds)


def test_components_events_and_replacement():
    rounds = fixture_rounds()
    result = judged(rounds, [{"a": True, "b": False}, {"a": False, "b": True, "c": True},
                             {"b": True, "c": True, "a_v2": True, "absent_a": True}])
    assert result["rounds"][1]["counts"]["reg"] == {"passed": 1, "evaluated": 2, "total": 2, "rate": .5}
    assert result["regression_events"] == [{"round": 2, "criterion_id": "a", "touched": None}]
    assert result["survival"][1]["rate"] == 0
    assert result["survival"][2]["retired"] == 1
    assert result["rounds"][2]["rem"] == 1
    assert result["rounds"][2]["counts"]["rem_field"]["rate"] is None
    assert result["tax"] is result["pass_n"] is None


def test_missing_and_infrastructure_are_not_failures():
    rounds = fixture_rounds()
    result = judged(rounds, [{"a": True}, {}, {}])
    assert result["survival"][1]["rate"] is None
    assert result["survival"][1]["total"] == 1
    rounds[0]["run"]["score"] = None
    result = summarize(rounds)
    assert result["rounds"][0]["score"] is None
    assert result["regression_events"] == []


def test_not_evaluated_and_duplicate_rows():
    rounds = fixture_rounds()
    judged(rounds, [{"a": True, "b": False}, {}, {}])
    rounds[0]["run"]["judge_results"][1]["evidence_type"] = "not_evaluated"
    rounds[0]["run"]["judge_results"].append({"criterion_id": "a", "passed": False})
    assert summarize(rounds)["rounds"][0]["counts"]["new"]["evaluated"] == 1


def test_survival_can_recover_not_absorbing():
    rounds = fixture_rounds()
    result = judged(rounds, [{"b": True}, {"b": False}, {"b": True}])
    assert [x["rate"] for x in result["survival"][:3]] == [1, 0, 1]


def test_invalid_reuse_rejected():
    with pytest.raises(ValueError):
        compile_rounds({"rounds": [{"entry": "1", "introduce": [{"id": "a"}, {"id": "a"}]}]})


def test_unmeasurable_is_terminal_and_never_zero():
    rounds = fixture_rounds()[:1]
    rounds[0].update(task_status="unmeasurable", run={"status": "unmeasurable", "score": None})
    result = summarize(rounds)
    assert result["complete"] and result["final"] is None
    assert result["rounds"][0]["counts"]["new"]["evaluated"] == 0


def rubric_rounds():
    return compile_rounds({"scoring_protocol": "rubric_cp_v1", "rounds": [
        {"checkpoint": 1, "entry": "cp1/index.html", "prompt": "First round", "criteria": [
            {"id": "a", "description": "A", "weight": 3},
            {"id": "b", "description": "B", "weight": None},
            {"id": "c", "description": "C"}]},
        {"checkpoint": 2, "entry": "cp2/index.html", "prompt": "Second round", "criteria": [
            {"id": "d", "description": "D"}]}]})


def test_checkpoint_rubrics_are_not_cumulative_and_history_is_context_only():
    rounds = rubric_rounds()
    assert [c["id"] for c in rounds[1]["criteria"]] == ["d"]
    assert [c["id"] for c in rounds[1]["decomposition_request"]["rubrics"]] == ["d"]
    assert rounds[1]["decomposition_request"]["history"][0]["rubrics"][0]["id"] == "a"
    assert rounds[0]["criteria"][1]["weight"] == rounds[0]["criteria"][2]["weight"] == 1


def test_checkpoint_score_is_weighted_unknown_excluded_and_trajectory_equal_weighted():
    rounds = rubric_rounds()
    judged(rounds, [{"a": True, "b": False, "c": False}, {"d": False}])
    rounds[0]["run"]["judge_results"][2].update(evidence_type="undiscover", judge_reasoning="Target unreachable")
    result = summarize(rounds)
    assert result["rounds"][0]["score"] == .75
    assert result["rounds"][0]["coverage"] == pytest.approx(2 / 3)
    assert result["rounds"][0]["weighted_coverage"] == .8
    assert result["rounds"][0]["counts"] == {"passed": 1, "failed": 1, "unknown": 1,
                                             "spec_unavailable": 0, "evaluated": 2, "total": 3}
    assert result["rounds"][0]["rubrics"][2]["status"] == "unknown"
    assert result["rounds"][0]["rubrics"][2]["reason"] == "Target unreachable"
    assert result["complete"] and result["finished"]
    assert result["trajectory"] == .375 and result["final"] == 0


@pytest.mark.parametrize("missing", ["queued", "failed", "unmeasurable", "all_unknown"])
def test_missing_or_all_unknown_checkpoint_blocks_complete_score(missing):
    rounds = rubric_rounds()
    judged(rounds, [{"a": True, "b": True, "c": True}, {"d": True}])
    if missing == "all_unknown":
        rounds[1]["run"]["judge_results"][0]["evidence_type"] = "undiscover"
        rounds[1]["run"]["score"] = None
    else:
        rounds[1]["task_status"] = missing
    result = summarize(rounds)
    assert result["trajectory"] is result["final"] is None
    assert not result["complete"]
    assert result["per_checkpoint"] == [1, None]
    assert result["missing_checkpoints"] == [2]


def test_final_checkpoint_is_reported_when_earlier_checkpoint_is_missing():
    rounds = rubric_rounds()
    judged(rounds, [{}, {"d": True}])
    result = summarize(rounds)
    assert result["trajectory"] is None and result["final"] == 1
    assert result["rounds"][0]["score"] is None


@pytest.mark.parametrize("weight", [0, -1, float("nan"), float("inf")])
def test_rubric_checkpoint_invalid_weights_rejected(weight):
    with pytest.raises(ValueError, match="weights"):
        compile_rounds({"scoring_protocol": "rubric_cp_v1", "rounds": [
            {"checkpoint": 1, "entry": "cp1/index.html", "prompt": "P", "criteria": [
                {"id": "a", "description": "A", "weight": weight}]}]})


def test_checkpoint_gap_and_human_scores():
    manifest = {"scoring_protocol": "rubric_cp_v1", "rounds": [
        {"checkpoint": 2, "entry": "cp2/index.html", "prompt": "P", "criteria": [
            {"id": "a", "description": "A", "human_score": 1, "passed": True}]}]}
    with pytest.raises(ValueError, match="consecutive"):
        compile_rounds(manifest)
    manifest["rounds"][0]["checkpoint"] = 1
    compiled = compile_rounds(manifest)[0]
    assert "human_score" not in compiled["criteria"][0]
    assert "passed" not in compiled["decomposition_request"]["rubrics"][0]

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
    # PR #218 R3-014: an unmeasurable round has no usable score, so complete is False
    # and missing_checkpoints records the unmeasured round rather than hiding it.
    assert result["complete"] is False
    assert result["missing_checkpoints"] == [1]
    assert result["final"] is None
    assert result["trajectory"] is None
    assert result["rounds"][0]["counts"]["new"]["evaluated"] == 0


def rubric_rounds():
    return compile_rounds({"scoring_protocol": "rubric_cp_v1", "final_checkpoint": 2, "rounds": [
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


def test_checkpoint_unknown_keeps_original_weight_and_blocks_exact_trajectory():
    rounds = rubric_rounds()
    judged(rounds, [{"a": True, "b": False, "c": False}, {"d": False}])
    rounds[0]["run"]["judge_results"][2].update(evidence_type="undiscover", judge_reasoning="Target unreachable")
    result = summarize(rounds)
    assert result["rounds"][0]["score"] is None
    assert result["rounds"][0]["measured_score"] == .75
    assert result["rounds"][0]["score_lower"] == .6
    assert result["rounds"][0]["score_upper"] == .8
    assert result["rounds"][0]["coverage"] == pytest.approx(2 / 3)
    assert result["rounds"][0]["weighted_coverage"] == .8
    assert result["rounds"][0]["counts"] == {"passed": 1, "failed": 1, "unknown": 1,
                                             "spec_unavailable": 0, "adapter_withheld": 0, "evaluated": 2, "total": 3}
    assert result["rounds"][0]["rubrics"][2]["status"] == "unknown"
    assert result["rounds"][0]["rubrics"][2]["reason"] == "Target unreachable"
    assert not result["complete"] and result["finished"]
    assert result["trajectory"] is None and result["final"] == 0


def test_only_genuinely_missing_spec_weight_is_removed_from_judged_denominator():
    rounds = rubric_rounds()
    judged(rounds, [{"a": False, "b": False, "c": True}, {"d": True}])
    blocked, missing, _ = rounds[0]["run"]["judge_results"]
    blocked.update(evidence_type="adapter_withheld", judgments_completed=True)
    missing.update(evidence_type="spec_unavailable")
    cp = summarize(rounds)["rounds"][0]
    assert cp["spec_unavailable_weight"] == 1
    assert cp["unknown_weight"] == 3
    assert cp["spec_coverage"] == 4 / 5
    assert cp["judged_coverage"] == 1 / 4
    assert cp["evaluation_completed"] is False
    assert cp["counts"] == {"passed": 1, "failed": 0, "unknown": 2, "spec_unavailable": 1,
                            "adapter_withheld": 1, "evaluated": 1, "total": 3}
    assert [(r["cause"], r["status"], r["judgments_completed"]) for r in cp["rubrics"]] == [
        ("adapter_withheld", "unknown", False), ("spec_unavailable", "unknown", False), (None, "pass", True)]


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


def test_checkpoint_track_metadata_survives_compilation_and_combines_parent_weights():
    manifest = {"scoring_protocol": "rubric_cp_v1", "final_checkpoint": 1, "rounds": [
        {"checkpoint": 1, "entry": "index.html", "prompt": "Task", "criteria": [
            {"id": "P", "description": "Public", "weight": 3, "rubric_track": "public"},
            {"id": "H", "description": "Hidden", "weight": 1, "rubric_track": "hidden"}]}]}
    rounds = compile_rounds(manifest)
    assert [c["rubric_track"] for c in rounds[0]["criteria"]] == ["public", "hidden"]
    assert "rubric_track" not in rounds[0]["decomposition_request"]["rubrics"][0]
    result = judged(rounds, [{"P": True, "H": False}])
    tracks = result["rounds"][0]["score_tracks"]
    assert tracks["public"]["score"] == 1
    assert tracks["hidden"]["score"] == 0
    assert tracks["combined"]["score"] == .75
    assert result["final_scores"] == tracks
    assert result["trajectory_scores"]["combined"]["score"] == .75
    assert result["formal_ranking"] is False


def test_checkpoint_frozen_hidden_track_is_respected_without_guessing_ids():
    rounds = rubric_rounds()
    rounds[1]["rubric_specification"] = {"rubric_track": "hidden"}
    result = judged(rounds, [{"a": True, "b": True, "c": True}, {"d": False}])
    assert result["rounds"][0]["score_tracks"]["hidden"]["applicable"] is False
    assert result["rounds"][1]["score_tracks"]["hidden"]["score"] == 0
    assert result["trajectory_scores"]["hidden"]["applicable_rounds"] == 1
    assert result["trajectory_scores"]["public"]["score"] == 1
    rounds[1]["criteria"][0]["rubric_track"] = "public"
    with pytest.raises(ValueError, match="frozen specification"):
        summarize(rounds)


@pytest.mark.parametrize("declared_complete", [None, True])
def test_trajectory_keeps_missing_siblings_reported_only_by_counts(declared_complete):
    rounds = compile_rounds({"scoring_protocol": "rubric_cp_v1", "final_checkpoint": 1, "rounds": [
        {"checkpoint": 1, "entry": "index.html", "prompt": "Task", "criteria": [
            {"id": "P", "description": "Parent"}]}]})
    row = {"criterion_id": "P", "passed": False, "evidence_type": "scene_harness",
           "required_case_count": 2, "completed_case_count": 1,
           "diagnostics": [{"atom_id": "P.a1", "judgment_completed": True}]}
    if declared_complete is not None:
        row["judgments_completed"] = declared_complete
    rounds[0].update(task_status="completed", run={"status": "completed", "judge_results": [row]})
    result = summarize(rounds)
    assert result["final_scores"]["combined"]["score_bounds"] == {"lower": 0, "upper": 0}
    assert result["final"] is result["trajectory"] is None
    assert result["complete"] is False


def test_declared_final_cannot_be_replaced_by_a_completed_prefix():
    rounds = rubric_rounds()[:1]
    result = judged(rounds, [{"a": True, "b": True, "c": True}])
    assert result["rounds"][0]["score"] == 1
    assert result["final"] is None and result["final_scores"] is None
    assert result["final_checkpoint"] == 2
    assert result["rounds"][1]["status"] == "missing"
    assert result["missing_checkpoints"] == [2]
    assert result["trajectory"] is None and not result["complete"]


def test_undeclared_final_is_not_inferred_from_latest_checkpoint():
    rounds = rubric_rounds()
    for row in rounds:
        row.pop("final_checkpoint")
    result = judged(rounds, [{"a": True, "b": True, "c": True}, {"d": True}])
    assert result["final"] is None and result["final_scores"] is None
    assert result["final_checkpoint_declared"] is False
    assert result["trajectory"] is None and not result["complete"]
    assert summarize(rounds, final_checkpoint=2)["final"] == 1


@pytest.mark.parametrize("completed", [True, False])
def test_parent_fail_does_not_hide_sibling_completion(completed):
    rounds = rubric_rounds()
    judged(rounds, [{"a": False, "b": True, "c": True}, {"d": True}])
    row = rounds[0]["run"]["judge_results"][0]
    row["fusion"] = {"diagnostics": [
        {"atom_id": "a/1", "status": "FAIL", "judgment_completed": True},
        {"atom_id": "a/2", "status": "UNKNOWN", "judgment_completed": completed}]}
    if not completed:
        rounds[0]["task_status"] = rounds[0]["run"]["status"] = "unmeasurable"
    result = summarize(rounds)
    score = result["rounds"][0]
    assert score["counts"]["failed"] == 1  # Real FAIL remains in diagnostic counts.
    assert score["score_lower"] == score["score_upper"] == .4
    assert score["evaluation_completed"] is completed
    assert score["score"] == (.4 if completed else None)
    assert result["complete"] is completed


def test_completed_unknown_has_completed_processing_but_no_exact_score():
    rounds = rubric_rounds()
    judged(rounds, [{"a": True, "b": True, "c": True}, {"d": False}])
    rounds[1]["run"]["judge_results"][0].update(evidence_type="undiscover", fusion={"diagnostics": [
        {"atom_id": "d/1", "status": "UNKNOWN", "judgment_completed": True}]})
    result = summarize(rounds)
    assert result["rounds"][1]["evaluation_completed"] is True
    assert result["rounds"][1]["score"] == 0
    assert result["rounds"][1]["score_available"] is True
    assert result["rounds"][1]["score_exact"] is False
    assert result["complete"] is True and result["missing_checkpoints"] == []
    assert result["final"] == 0 and result["trajectory"] == .5
    assert result["grading_policy"] == "pass_only_unknown_zero"
    assert result["final_scores"]["combined"]["score_bounds"] == {"lower": 0, "upper": 1}


def test_duplicate_parent_does_not_select_the_first_verdict():
    rounds = rubric_rounds()
    judged(rounds, [{"a": True, "b": True, "c": True}, {"d": True}])
    rounds[1]["run"]["judge_results"].append({"criterion_id": "d", "passed": False})
    assert summarize(rounds)["final"] is None


@pytest.mark.parametrize("final", [0, -1, True, "2", 1])
def test_invalid_final_declaration_is_rejected(final):
    rounds = rubric_rounds()
    manifest = {"scoring_protocol": "rubric_cp_v1", "final_checkpoint": final,
                "rounds": [{key: row[key] for key in ["checkpoint", "entry", "prompt", "criteria"]}
                           for row in rounds]}
    with pytest.raises(ValueError, match="final checkpoint|final_checkpoint"):
        compile_rounds(manifest)

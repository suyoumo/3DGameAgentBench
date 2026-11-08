import pytest

from app.services.score_statistics import criterion_tracks, score_tracks, summarize_round_scores


def parent(cid, verdict="PASS", weight=1, track="public", complete=True, judged=True):
    return {"criterion_id": cid, "verdict": verdict, "weight": weight, "rubric_track": track,
            "processing_completed": complete, "judgments_completed": judged}


def test_combined_weights_parents_not_track_means():
    result = score_tracks([parent("p1", weight=3), parent("p2", "FAIL"),
                           parent("h", "FAIL", 9, "hidden")])
    assert result["public"]["score"] == .75
    assert result["hidden"]["score"] == 0
    assert result["combined"]["score"] == pytest.approx(3 / 13)
    assert result["combined"]["total_weight"] == 13
    assert result["combined"]["criterion_ids"] == ["p1", "p2", "h"]


def test_unknown_keeps_weight_and_independent_track_scores():
    result = score_tracks([parent("p", weight=3), parent("h", "UNKNOWN", 1, "hidden")])
    assert result["public"]["score"] == 1
    assert result["hidden"]["score"] is result["combined"]["score"] is None
    assert result["combined"]["score_bounds"] == {"lower": .75, "upper": 1}
    assert result["combined"]["measured_score"] == 1
    assert result["combined"]["processing_completed"]


def test_settled_fail_does_not_hide_a_missing_sibling():
    stats = score_tracks([parent("p", "FAIL", complete=False, judged=False)])["public"]
    assert stats["score_lower"] == stats["score_upper"] == 0
    assert stats["score"] is None and not stats["score_exact"]
    assert not stats["processing_completed"]
    # A verified capability disposition is processed without fabricated judge calls.
    stats = score_tracks([parent("p", "FAIL", judged=False)])["public"]
    assert stats["score"] == 0 and stats["processing_completed"]
    assert not stats["judgments_completed"]


def test_empty_hidden_is_not_zero_or_one():
    stats = score_tracks([parent("p")])["hidden"]
    assert not stats["applicable"] and stats["declared"] == 0
    assert stats["score"] is stats["score_lower"] is stats["score_upper"] is None


def test_tiny_unknown_never_becomes_exact_by_rounding():
    stats = score_tracks([parent("p"), parent("h", "UNKNOWN", 1e-30, "hidden")])["combined"]
    assert stats["score_lower"] == stats["score_upper"] == 1
    assert stats["unknown_weight"] > 0 and not stats["score_exact"]
    assert stats["score"] is None


@pytest.mark.parametrize("weight", [0, -1, float("nan"), float("inf"), True])
def test_invalid_weights(weight):
    with pytest.raises(ValueError, match="weights"):
        score_tracks([parent("p", weight=weight)])


def test_duplicate_and_unknown_track_rejected():
    with pytest.raises(ValueError, match="duplicate"):
        score_tracks([parent("p"), parent("p", "FAIL")])
    with pytest.raises(ValueError, match="rubric_track"):
        score_tracks([parent("p", track="hiden")])


def test_tracks_come_from_frozen_metadata_not_id_prefix():
    criteria = [{"id": "H1"}, {"id": "P1"}]
    assert criterion_tracks(criteria) == {"H1": "public", "P1": "public"}
    assert criterion_tracks(criteria, {"rubric_track": "hidden"}) == {"H1": "hidden", "P1": "hidden"}
    spec = {"parent_tracks": {"H1": "public", "P1": "hidden"}}
    assert criterion_tracks(criteria, spec) == spec["parent_tracks"]
    with pytest.raises(ValueError, match="exactly"):
        criterion_tracks(criteria, {"parent_tracks": {"H1": "hidden"}})
    with pytest.raises(ValueError, match="differs"):
        criterion_tracks([{"id": "H1", "rubric_track": "public"}], {"rubric_track": "hidden"})


def test_archived_origin_metadata_keeps_real_hidden_weights_classifiable():
    spec = {"detailed_rubrics": {"rubrics": [
        {"criterion_id": "H-looking", "origin": "original"},
        {"criterion_id": "anything", "origin": "hidden"}]}}
    criteria = [{"id": "H-looking"}, {"id": "anything"}]
    assert criterion_tracks(criteria, spec) == {"H-looking": "public", "anything": "hidden"}
    with pytest.raises(ValueError, match="origin differs"):
        criterion_tracks(criteria, {**spec, "rubric_track": "public"})


def test_final_is_declared_checkpoint_not_last_in_file_or_latest_completed():
    one = {"checkpoint": 1, "score_tracks": score_tracks([parent("p1")])}
    two = {"checkpoint": 2, "score_tracks": score_tracks([parent("p2", "FAIL")])}
    report = summarize_round_scores([two, one], 3)
    assert report["final_scores"] is None and report["missing_checkpoints"] == [3]
    assert report["rounds"][2]["status"] == "MISSING"
    assert report["trajectory_scores"]["combined"]["score"] is None
    assert summarize_round_scores([two, one], 2)["final_scores"]["combined"]["score"] == 0
    assert summarize_round_scores([one], None)["final_scores"] is None


def test_trajectory_separates_round_average_from_final_and_skips_only_empty_tracks():
    one = {"checkpoint": 1, "score_tracks": score_tracks([parent("p1", weight=10)])}
    two = {"checkpoint": 2, "score_tracks": score_tracks([
        parent("p2", "FAIL"), parent("h2", "PASS", 3, "hidden")])}
    report = summarize_round_scores([one, two], 2)
    assert report["final_scores"]["public"]["score"] == 0
    assert report["final_scores"]["hidden"]["score"] == 1
    assert report["final_scores"]["combined"]["score"] == .75
    assert report["trajectory_scores"]["public"]["score"] == .5
    assert report["trajectory_scores"]["hidden"]["score"] == 1
    assert report["trajectory_scores"]["combined"]["score"] == .875
    assert report["trajectory_scores"]["hidden"]["applicable_rounds"] == 1


def test_round_identity_validation():
    row = {"checkpoint": 1, "score_tracks": score_tracks([parent("p")])}
    with pytest.raises(ValueError, match="distinct"):
        summarize_round_scores([row, row], 1)
    with pytest.raises(ValueError, match="exceeds"):
        summarize_round_scores([{**row, "checkpoint": 2}], 1)

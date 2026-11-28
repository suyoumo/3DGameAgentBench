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
    assert result["hidden"]["score"] == 0
    assert result["combined"]["score"] == .75
    assert result["combined"]["score_bounds"] == {"lower": .75, "upper": 1}
    assert result["combined"]["measured_score"] == 1
    assert result["combined"]["processing_completed"]
    assert result["combined"]["score_available"] and not result["combined"]["score_exact"]
    assert result["combined"]["unknown"] == 1 and result["combined"]["failed"] == 0
    assert result["combined"]["unknown_weight"] == 1
    assert all(stats["grading_policy"] == "pass_only_unknown_zero" for stats in result.values())


@pytest.mark.parametrize("eligibility", [{}, {"score_eligible": True}])
def test_valid_unknown_has_zero_actual_score_without_becoming_fail(eligibility):
    stats = score_tracks([{**parent("p", "UNKNOWN"), **eligibility}])["public"]
    assert stats["score"] == 0 and stats["score_available"]
    assert not stats["score_exact"]
    assert stats["score_lower"] == 0 and stats["score_upper"] == 1
    assert stats["unknown"] == 1 and stats["failed"] == stats["passed"] == 0
    assert stats["judged"] == 0 and stats["coverage"] == 0
    assert stats["measured_score"] is None and stats["not_evaluated"] == ["p"]
    assert stats["processing_completed"] and stats["judgments_completed"]


@pytest.mark.parametrize("verdict", ["PASS", "FAIL", "UNKNOWN"])
def test_unfinished_parent_never_produces_actual_score(verdict):
    stats = score_tracks([parent("ready"), parent("unfinished", verdict, complete=False)])["public"]
    assert stats["score"] is None and not stats["score_available"]
    assert not stats["score_exact"] and not stats["processing_completed"]


@pytest.mark.parametrize("processed", [False, True])
def test_missing_judgment_or_processed_capability_gap_is_not_zero(processed):
    result = score_tracks([parent("p", "FAIL"),
                           parent("gap", "UNKNOWN", 3, "hidden", complete=processed, judged=False)])
    assert result["public"]["score"] == 0 and result["public"]["score_available"]
    for name in ("hidden", "combined"):
        stats = result[name]
        assert stats["score"] is None and not stats["score_available"]
        assert not stats["score_exact"] and not stats["judgments_completed"]
        assert stats["unknown"] == 1 and stats["unknown_weight"] == 3
    assert result["combined"]["failed"] == 1
    assert result["combined"]["score_bounds"] == {"lower": 0, "upper": .75}


@pytest.mark.parametrize("eligibility", [False, None, 1, "true"])
def test_quarantined_or_unresolved_unknown_is_not_available(eligibility):
    stats = score_tracks([{**parent("p", "UNKNOWN"), "score_eligible": eligibility}])["public"]
    assert stats["score"] is None and not stats["score_available"]
    assert not stats["score_exact"] and stats["judgments_completed"]
    assert stats["unknown"] == 1 and stats["failed"] == 0
    assert stats["score_bounds"] == {"lower": 0, "upper": 1}


def test_settled_fail_does_not_hide_a_missing_sibling():
    stats = score_tracks([parent("p", "FAIL", complete=False, judged=False)])["public"]
    assert stats["score_lower"] == stats["score_upper"] == 0
    assert stats["score"] is None and not stats["score_exact"]
    assert not stats["processing_completed"]
    # A verified capability disposition is processed without fabricated judge calls.
    stats = score_tracks([parent("p", "FAIL", judged=False)])["public"]
    assert stats["score"] == 0 and stats["processing_completed"]
    assert not stats["judgments_completed"]
    assert stats["score_available"] and stats["score_exact"]
    # A decisive parent FAIL remains zero even with an ineligible sibling child.
    stats = score_tracks([{**parent("p", "FAIL", judged=False), "score_eligible": False}])["public"]
    assert stats["score"] == 0 and stats["score_available"] and stats["score_exact"]


def test_empty_hidden_is_not_zero_or_one():
    stats = score_tracks([parent("p")])["hidden"]
    assert not stats["applicable"] and stats["declared"] == 0
    assert stats["score"] is stats["score_lower"] is stats["score_upper"] is None
    assert not stats["score_available"]


def test_tiny_unknown_never_becomes_exact_by_rounding():
    stats = score_tracks([parent("p"), parent("h", "UNKNOWN", 1e-30, "hidden")])["combined"]
    assert stats["score_lower"] == stats["score_upper"] == 1
    assert stats["unknown_weight"] > 0 and not stats["score_exact"]
    assert stats["score"] == 1 and stats["score_available"]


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
    assert not report["trajectory_scores"]["combined"]["score_available"]
    assert summarize_round_scores([two, one], 2)["final_scores"]["combined"]["score"] == 0
    assert summarize_round_scores([one], None)["final_scores"] is None
    assert not summarize_round_scores([one], None)["trajectory_scores"]["combined"]["score_available"]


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


def test_trajectory_uses_available_unknown_zero_scores_without_claiming_exactness():
    one = {"checkpoint": 1, "score_tracks": score_tracks([
        parent("p1", weight=3), parent("h1", "UNKNOWN", 1, "hidden")])}
    two = {"checkpoint": 2, "score_tracks": score_tracks([
        parent("p2", "FAIL"), parent("h2", "PASS", 3, "hidden")])}
    report = summarize_round_scores([two, one], 2)
    first = report["rounds"][0]["score_tracks"]
    assert first["hidden"]["score"] == 0 and first["hidden"]["score_available"]
    assert not first["hidden"]["score_exact"] and first["hidden"]["unknown"] == 1
    assert report["final_scores"]["combined"]["score"] == .75
    assert report["final_scores"]["combined"]["score_available"]
    for name, expected in (("public", .5), ("hidden", .5), ("combined", .75)):
        stats = report["trajectory_scores"][name]
        assert stats["score"] == expected and stats["score_available"]
        assert stats["grading_policy"] == "pass_only_unknown_zero"
    assert report["trajectory_scores"]["public"]["score_exact"]
    for name in ("hidden", "combined"):
        assert not report["trajectory_scores"][name]["score_exact"]
    assert report["trajectory_scores"]["combined"]["score_lower"] == .75
    assert report["trajectory_scores"]["combined"]["score_upper"] == .875


@pytest.mark.parametrize("gap", [
    parent("gap", "UNKNOWN", complete=False, judged=False),
    parent("gap", "UNKNOWN", judged=False),
    {**parent("gap", "UNKNOWN"), "score_eligible": False},
    parent("gap", "FAIL", complete=False, judged=False),
])
def test_trajectory_does_not_fill_unavailable_round_with_zero(gap):
    one = {"checkpoint": 1, "score_tracks": score_tracks([parent("p")])}
    two = {"checkpoint": 2, "score_tracks": score_tracks([gap])}
    report = summarize_round_scores([one, two], 2)
    assert report["final_scores"]["public"]["score"] is None
    assert not report["final_scores"]["public"]["score_available"]
    for name in ("public", "combined"):
        stats = report["trajectory_scores"][name]
        assert stats["score"] is None and not stats["score_available"]
        assert not stats["score_exact"]


@pytest.mark.parametrize("legacy_exact", [False, True])
def test_trajectory_falls_back_to_exactness_only_for_legacy_availability(legacy_exact):
    tracks = score_tracks([parent("p", "FAIL" if legacy_exact else "UNKNOWN", judged=legacy_exact)])
    for stats in tracks.values():
        stats.pop("score_available", None)
        stats.pop("grading_policy", None)
    report = summarize_round_scores([{"checkpoint": 1, "score_tracks": tracks}], 1)
    stats = report["trajectory_scores"]["public"]
    assert stats["score_available"] is legacy_exact
    assert stats["score_exact"] is legacy_exact
    assert stats["score"] == (0 if legacy_exact else None)


def test_explicit_score_unavailability_overrides_exactness_for_trajectory():
    tracks = score_tracks([parent("p")])
    tracks["public"]["score_available"] = False
    stats = summarize_round_scores([{"checkpoint": 1, "score_tracks": tracks}], 1)["trajectory_scores"]["public"]
    assert stats["score"] is None and not stats["score_available"]
    assert stats["score_exact"]


def test_round_identity_validation():
    row = {"checkpoint": 1, "score_tracks": score_tracks([parent("p")])}
    with pytest.raises(ValueError, match="distinct"):
        summarize_round_scores([row, row], 1)
    with pytest.raises(ValueError, match="exceeds"):
        summarize_round_scores([{**row, "checkpoint": 2}], 1)


def judged(cid, status, weight=1, track="public", judged_cases=1, undecided=0):
    return {"criterion_id": cid, "weight": weight, "rubric_track": track,
            "judged_only_status": status, "judged_atom_cases": judged_cases,
            "undecided_atom_cases": undecided}


def test_judged_only_excludes_undecided_parents_instead_of_scoring_them_zero():
    """A parent with 160 undecided atoms must not read as "no result" when 3 were judged.

    The strict reading of the same set is 0: the point of the parallel track is to say what the
    judged atoms establish, and to report the coverage that statement rests on.
    """
    from app.services.score_statistics import judged_only_track
    result = judged_only_track([judged("p1", "PASS", weight=3, judged_cases=3, undecided=160),
                                judged("p2", None, weight=1, judged_cases=0, undecided=5)])["public"]
    assert result["score"] == 1.0
    assert (result["declared"], result["decided"]) == (2, 1)
    assert result["coverage"] == 0.75
    assert result["not_decided"] == ["p2"]
    assert result["undecided_atom_cases"] == 165 and result["judged_atom_cases"] == 3


def test_judged_only_never_turns_an_unjudged_parent_into_a_pass():
    from app.services.score_statistics import judged_only_track
    result = judged_only_track([judged("p", None, judged_cases=0, undecided=9)])["public"]
    assert result["score"] is None and result["decided"] == 0 and result["coverage"] == 0
    assert result["not_decided"] == ["p"]


def test_judged_only_counts_a_failure_as_failure_with_the_failed_parent_weight():
    from app.services.score_statistics import judged_only_track
    result = judged_only_track([judged("p", "FAIL", weight=3, judged_cases=2, undecided=1),
                                judged("q", "PASS", weight=1)])["combined"]
    assert result["score"] == 0.25 and (result["passed"], result["failed"]) == (1, 1)
    assert result["coverage"] == 1.0

from app.services.evidence_groups import annotate_screenshots


CRITERIA = [{"id": "cp7_1"}, {"id": "cp7_2"}, {"id": "cp7_10"}]


def capture(name, criteria, t=10):
    return {"cmd": "screenshot", "criteria": criteria, "t_ms": t, "result": {"path": f"C:\\shots\\{name}"}}


def test_multiple_images_per_rubric_and_shared_marks_are_preserved():
    names = ["before.png", "after.png", "shared.png"]
    result = annotate_screenshots([{"name": n} for n in names],
        [capture(names[0], ["cp7_1"], 10), capture(names[1], ["cp7_1"], 20),
         capture(names[2], ["cp7_1", "cp7_2"], 30)], CRITERIA)
    assert [s["criterion_ids"] for s in result] == [["cp7_1"], ["cp7_1"], ["cp7_1", "cp7_2"]]
    assert all(s["association_source"] == "judge_mark" for s in result)
    assert [s["command_index"] for s in result] == [0, 1, 2]


def test_all_rubrics_mark_does_not_assign_every_screenshot_to_every_rubric():
    ids = [c["id"] for c in CRITERIA]
    result = annotate_screenshots([{"name": "cp7_10_after.png"}, {"name": "initial.png"}],
        [capture("cp7_10_after.png", ids), capture("initial.png", ids)], CRITERIA)
    assert result[0]["criterion_ids"] == ["cp7_10"]  # not cp7_1
    assert result[0]["association_source"] == "filename_id"
    assert result[1]["criterion_ids"] == []
    assert result[1]["association_source"] == "global_mark"


def test_missing_logs_use_only_literal_filename_id_not_semantic_guessing():
    result = annotate_screenshots([{"name": n} for n in ["cp7_2_after.png", "victory.png", "cp7_20_after.png"]], [], CRITERIA)
    by_name = {s["name"]: s for s in result}
    assert by_name["cp7_2_after.png"]["criterion_ids"] == ["cp7_2"]
    assert by_name["victory.png"]["criterion_ids"] == []
    assert by_name["cp7_20_after.png"]["criterion_ids"] == []
    assert all(s["t_ms"] is None for s in result)


def test_last_capture_and_specific_mark_override_filename_guess():
    result = annotate_screenshots([{"name": "cp7_1_after.png"}],
        [capture("cp7_1_after.png", ["cp7_1"]), capture("cp7_1_after.png", ["cp7_2"], 40)], CRITERIA)[0]
    assert result["criterion_ids"] == ["cp7_2"]
    assert result["association_source"] == "judge_mark"
    assert result["command_index"] == 1
    assert result["capture_count"] == 2
    assert result["t_ms"] == 40


def test_sequence_capture_and_single_criterion_mark():
    result = annotate_screenshots([{"name": "test.png"}],
        [{"cmd": "play_sequence", "criteria": ["C1"], "t_ms": 0,
          "result": {"results": [{"path": "/shots/test.png"}]}}], [{"id": "C1"}])[0]
    assert result["criterion_ids"] == ["C1"]
    assert result["association_source"] == "judge_mark"


def test_arbitrary_eval_paths_are_not_screenshot_captures():
    command = capture("victory.png", ["cp7_1"])
    command["cmd"] = "eval"
    result = annotate_screenshots([{"name": "victory.png"}], [command], CRITERIA)[0]
    assert result["criterion_ids"] == []
    assert result["command_index"] is None


def test_longest_literal_id_wins_and_regex_punctuation_is_escaped():
    result = annotate_screenshots([{"name": "C.1_after.png"}], [], [{"id": "C"}, {"id": "C.1"}, {"id": "C+1"}])[0]
    assert result["criterion_ids"] == ["C.1"]

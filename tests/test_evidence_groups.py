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


def test_calibration_groups_follow_acquisition_routes_not_parent_adjacency():
    from copy import deepcopy
    from app.services.evidence_groups import calibration_evidence_groups
    contract = {'target': {'description': 'ball', 'identity_rule': 'same ball'},
                'conditions': ['ready'], 'input_or_trigger': 'press Space',
                'observation': {'start': 'before', 'end': 'after'}, 'cases': []}
    def parent(cid, trigger='press Space', shared=None):
        own = deepcopy(contract)
        own['input_or_trigger'] = trigger
        return {'criterion_id': cid, 'atoms': [{'id': cid + '.a1', 'shared_execution_id': shared, 'contract': own}]}
    rows = [parent('p1'), parent('p2', 'press R'), parent('p3')]
    spec = {'detailed_rubrics': {'rubrics': rows}}
    groups = calibration_evidence_groups(spec, ['p1', 'p2', 'p3'], 2)
    assert [g['parent_ids'] for g in groups] == [['p1', 'p3'], ['p2']]
    assert [g['parent_ids'] for g in calibration_evidence_groups(spec, ['p1', 'p3'], 1)] == [['p1'], ['p3']]
    rows[2]['atoms'][0]['contract']['observation']['end'] = 'later'
    assert len(calibration_evidence_groups(spec, ['p1', 'p3'], 2)) == 2


def test_explicit_shared_cycle_is_only_a_planning_candidate_for_different_triggers():
    from app.services.evidence_groups import calibration_evidence_groups
    def parent(cid, trigger):
        return {'criterion_id': cid, 'atoms': [{'id': cid + '.a1', 'shared_execution_id': 'cycle',
            'contract': {'conditions': [], 'input_or_trigger': trigger,
                         'observation': {}, 'cases': [], 'target': cid}}]}
    spec = {'detailed_rubrics': {'rubrics': [parent('a', 'Space'), parent('b', 'R')]}}
    from copy import deepcopy
    original = deepcopy(spec)
    groups = calibration_evidence_groups(spec, ['a', 'b'], 2)
    assert groups[0]['parent_ids'] == ['a', 'b']
    assert groups[0]['basis'] == 'shared_execution_candidate'
    assert groups[0]['acquisition_routes'] == []
    assert groups[0]['shared_execution_candidates'][0]['atoms'] == [
        {'parent_id': 'a', 'atom_id': 'a.a1'}, {'parent_id': 'b', 'atom_id': 'b.a1'}]
    assert spec == original


def test_parents_can_share_one_route_without_all_their_atoms_matching():
    from copy import deepcopy
    from app.services.evidence_groups import calibration_evidence_groups
    common = {'id': 'common', 'shared_execution_id': 'cycle', 'contract': {
        'conditions': [], 'input_or_trigger': 'Space', 'observation': {}, 'cases': [], 'target': 'same'}}
    other = deepcopy(common)
    other['contract']['input_or_trigger'] = 'R'
    spec = {'detailed_rubrics': {'rubrics': [
        {'criterion_id': 'a', 'atoms': [common, other]},
        {'criterion_id': 'b', 'atoms': [common]}]}}
    assert [g['parent_ids'] for g in calibration_evidence_groups(spec, ['a', 'b'], 3)] == [['a', 'b']]


def test_candidate_groups_keep_capacity_and_do_not_force_unrelated_parents():
    from app.services.evidence_groups import calibration_evidence_groups
    def parent(index, shared):
        return {'criterion_id': str(index), 'atoms': [{'id': f'{index}.a1',
            'shared_execution_id': shared, 'contract': {'target': str(index),
                'conditions': [], 'input_or_trigger': str(index),
                'observation': {}, 'cases': []}}]}
    rows = [parent(i, 'cycle') for i in range(4)] + [parent(4, None)]
    spec = {'detailed_rubrics': {'rubrics': rows}}
    groups = calibration_evidence_groups(spec, [r['criterion_id'] for r in rows], 3)
    assert [g['parent_ids'] for g in groups] == [['0', '1', '2'], ['3'], ['4']]

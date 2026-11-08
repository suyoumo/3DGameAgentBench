import asyncio
import json
from pathlib import Path
import runpy

import pytest

from app.services.rubric_design.direct_authoring import author_atomic_rubrics
from app.services.rubric_design.direct_calibration import calibrate_authored, select_parent
from app.services.rubric_specification import validate_rubric_specification
from app.services.scoring import JudgeUnmeasurable


@pytest.fixture
def authored(tmp_path):
    fixtures = runpy.run_path(str(Path(__file__).with_name('test_direct_rubric_authoring.py')))
    folder = tmp_path / 'authored'
    asyncio.run(author_atomic_rubrics(fixtures['request'](), folder, task_id='T001',
        model_call=fixtures['worker'](), max_attempts=1))
    return json.loads((folder / 'detailed_rubrics.json').read_text())


def share_native_cycle(authored):
    for parent in authored['detailed_rubrics']['rubrics']:
        parent['atoms'][0]['shared_execution_id'] = 'one-native-cycle'


def test_selection_preserves_full_request_and_real_audit_findings(authored):
    ids = [r['id'] for r in authored['input']['rubrics']]
    selected = select_parent(authored, ids[1])
    assert validate_rubric_specification(selected)
    assert selected['input'] == authored['input']
    assert selected['publication'] == 'partial'
    assert selected['calibration_selection']['excluded_parent_ids'] == [ids[0]]
    assert [r['criterion_id'] for r in selected['detailed_rubrics']['rubrics']] == [ids[1]]
    assert [r['criterion_id'] for r in selected['semantic_audit']['rubrics']] == [ids[1]]
    with pytest.raises(ValueError, match='not authored'):
        select_parent(authored, 'invented')


@pytest.mark.parametrize('harness', [None, 'codex+gpt-6.1-sol'])
def test_failed_parent_does_not_erase_independent_native_result(authored, tmp_path, harness):
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('<html>original</html>')
    ids = [r['id'] for r in authored['input']['rubrics']]
    calls = []
    async def evaluate(**kwargs):
        cid = kwargs['rubric_specification']['detailed_rubrics']['rubrics'][0]['criterion_id']
        calls.append(cid)
        assert len(kwargs['criteria']) == 2
        assert kwargs['harness_id'] == (harness or 'codex+gpt-6-astra')
        if cid == ids[0]:
            raise RuntimeError('adapter could not acquire the required trigger')
        return [{'criterion_id': cid, 'passed': True, 'evidence_type': 'scene_harness'}], {'directory': 'native'}
    report = asyncio.run(calibrate_authored(authored, source=source, entry='index.html',
        destination=tmp_path / 'pilot', evaluator=evaluate,
        **({'harness_id': harness} if harness else {})))
    assert calls == ids
    assert report['judge_harness'] == (harness or 'codex+gpt-6-astra')
    assert 'evaluation_scope' not in report
    assert report['execution_finished'] and not report['all_selected_measured']
    assert report['trials'][0]['status'] == 'CALIBRATION_NOT_SCORED'
    assert report['trials'][0]['game_failure'] is False
    assert report['scoring']['score'] is None and report['scoring']['coverage'] == .5
    assert report['scoring']['measured_score'] == 1
    assert report['scoring']['score_lower'] == .5 and report['scoring']['score_upper'] == 1
    assert report['scoring']['evaluation_completed'] is False
    assert report['score_bounds'] == {'lower': .5, 'upper': 1.0}
    assert report['results'][0]['evidence_type'] == 'spec_unavailable'
    assert report['formal_ranking_ready'] is False


def test_native_unknown_is_not_counted_as_measured(authored, tmp_path):
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('<html>original</html>')
    cid = authored['input']['rubrics'][0]['id']
    async def evaluate(**kwargs):
        return [{'criterion_id': cid, 'passed': False, 'evidence_type': 'undiscover'}], {}
    report = asyncio.run(calibrate_authored(authored, source=source, entry='index.html',
        destination=tmp_path / 'pilot', parent_ids=[cid], evaluator=evaluate))
    assert report['native_result_parents'] == 1
    assert not report['all_selected_measured']
    assert report['scoring']['score'] is None
    assert report['score_bounds'] == {'lower': 0.0, 'upper': 1.0}


def test_changed_original_invalidates_combined_calibration(authored, tmp_path):
    source = tmp_path / 'game'
    source.mkdir()
    entry = source / 'index.html'
    entry.write_text('<html>original</html>')
    async def evaluate(**kwargs):
        entry.write_text('<html>changed</html>')
        cid = kwargs['rubric_specification']['detailed_rubrics']['rubrics'][0]['criterion_id']
        return [{'criterion_id': cid, 'passed': True, 'evidence_type': 'scene_harness'}], {}
    report = asyncio.run(calibrate_authored(authored, source=source, entry='index.html',
        destination=tmp_path / 'pilot', evaluator=evaluate))
    assert report['status'] == 'CHANGED_INPUT_NOT_SCORED'
    assert report['scoring']['score'] is None
    assert report['source_unchanged'] is False
    assert not report['all_selected_measured']


def test_decisive_parent_fail_does_not_hide_unmeasured_children(authored, tmp_path):
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('<html>original</html>')
    cid = authored['input']['rubrics'][0]['id']
    async def evaluate(**kwargs):
        return [{'criterion_id': cid, 'passed': False, 'evidence_type': 'scene_harness',
            'diagnostics': [
                {'atom_id': 'a1', 'case_id': 'default', 'status': 'FAIL'},
                {'atom_id': 'a2', 'case_id': 'default', 'status': 'BLOCKED_ADAPTER',
                 'reasoning': 'generated adapter writes the tested outcome'},
                {'atom_id': None, 'case_id': None, 'status': 'UNKNOWN',
                 'unknown_reason': 'unresolved_specification', 'reasoning': 'two conflicting conditions'},
            ]}], {}
    report = asyncio.run(calibrate_authored(authored, source=source, entry='index.html',
        destination=tmp_path / 'pilot', parent_ids=[cid], evaluator=evaluate))
    assert report['all_selected_parents_decided']
    assert not report['all_selected_measured']
    feedback = report['measurement_feedback']
    assert feedback['case_status_counts'] == {'PASS': 0, 'FAIL': 1, 'UNKNOWN': 1, 'BLOCKED_ADAPTER': 1}
    assert [r['route'] for r in feedback['findings']] == ['evaluator_adapter', 'rubric_interpretation']
    assert not any(r['criterion_invalid_inferred'] for r in feedback['findings'])


@pytest.mark.parametrize('group_fails', [False, True])
def test_grouped_collection_preserves_denominator_and_isolates_failures(authored, tmp_path, group_fails):
    share_native_cycle(authored)
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('<html>original</html>')
    ids = [r['id'] for r in authored['input']['rubrics']]
    calls = []
    async def evaluate(**kwargs):
        selected = [r['criterion_id'] for r in kwargs['rubric_specification']['detailed_rubrics']['rubrics']]
        calls.append(selected)
        assert validate_rubric_specification(kwargs['rubric_specification'])
        assert kwargs['max_attempts'] == 2  # Shared collection keeps the one bounded adapter repair.
        assert len(kwargs['criteria']) == 2
        if group_fails and len(selected) > 1:
            raise RuntimeError('combined adapter is invalid')
        return [{'criterion_id': cid, 'passed': cid == ids[0], 'evidence_type': 'scene_harness'}
                for cid in selected], {'directory': str(kwargs['destination'])}
    report = asyncio.run(calibrate_authored(authored, source=source, entry='index.html',
        destination=tmp_path / 'pilot', evaluator=evaluate, group_size=2))
    assert calls == ([ids, [ids[0]], [ids[1]]] if group_fails else [ids])
    assert report['execution_finished'] and report['all_selected_measured']
    assert report['scoring']['coverage'] == 1 and report['scoring']['score'] == .5
    assert len(report['trials']) == 2 and len(report['group_failures']) == int(group_fails)
    assert all(t['shared_collection'] is not group_fails for t in report['trials'])


def test_duplicate_group_results_cannot_replace_a_missing_parent(authored, tmp_path):
    share_native_cycle(authored)
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('original')
    calls = []
    async def evaluate(**kwargs):
        ids = [r['criterion_id'] for r in kwargs['rubric_specification']['detailed_rubrics']['rubrics']]
        calls.append(ids)
        if len(ids) > 1:
            ids = [ids[0], ids[0]]
        return [{'criterion_id': cid, 'passed': True, 'evidence_type': 'scene_harness'} for cid in ids], {}
    report = asyncio.run(calibrate_authored(authored, source=source, entry='index.html',
        destination=tmp_path / 'pilot', evaluator=evaluate, group_size=2))
    assert len(calls) == 3 and len(report['group_failures']) == 1
    assert report['all_selected_measured'] and report['scoring']['judged'] == 2


@pytest.mark.parametrize('group_size', [1, 2])
def test_infrastructure_denial_stops_without_group_fallback_or_remaining_calls(authored, tmp_path, group_size):
    share_native_cycle(authored)
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('original')
    calls = []
    async def evaluate(**kwargs):
        calls.append(kwargs)
        raise JudgeUnmeasurable('access_denied', 'HTTP 403 Forbidden')
    report = asyncio.run(calibrate_authored(authored, source=source, entry='index.html',
        destination=tmp_path / 'pilot', evaluator=evaluate, group_size=group_size))
    assert len(calls) == 1
    assert report['execution_status'] == 'blocked_infrastructure'
    assert report['infrastructure_blocker']['kind'] == 'access_denied'
    assert not report['execution_finished'] and not report['all_selected_measured']
    assert report['scoring']['score'] is None and report['scoring']['declared'] == 2
    assert report['native_result_parents'] == 0
    assert len(report['parents_without_native_result']) == 2
    assert report['measurement_feedback']['findings'][0]['route'] == 'infrastructure'
    assert all(r['evidence_type'] == 'spec_unavailable' for r in report['results'])
    if group_size > 1:
        assert report['group_failures'][0]['fallback'] == 'stop_infrastructure'


def test_infrastructure_stop_preserves_prior_native_evidence(authored, tmp_path):
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('original')
    ids = [r['id'] for r in authored['input']['rubrics']]
    async def evaluate(**kwargs):
        cid = kwargs['rubric_specification']['detailed_rubrics']['rubrics'][0]['criterion_id']
        if cid == ids[1]:
            raise JudgeUnmeasurable('quota', 'quota exceeded')
        return [{'criterion_id': cid, 'passed': False, 'evidence_type': 'scene_harness',
                 'diagnostics': [{'atom_id': 'a1', 'case_id': 'default', 'status': 'FAIL'}]}], {}
    report = asyncio.run(calibrate_authored(authored, source=source, entry='index.html',
        destination=tmp_path / 'pilot', evaluator=evaluate))
    assert report['execution_status'] == 'blocked_infrastructure'
    assert report['native_result_parents'] == 1
    assert report['results'][0]['diagnostics'][0]['status'] == 'FAIL'
    assert report['scoring']['judged'] == 1 and report['scoring']['declared'] == 2
    assert report['parents_without_native_result'] == [ids[1]]


def test_zero_native_results_are_not_reported_as_calibrated_with_gaps(authored, tmp_path):
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('original')
    async def evaluate(**kwargs):
        raise RuntimeError('adapter could not acquire trigger')
    report = asyncio.run(calibrate_authored(authored, source=source, entry='index.html',
        destination=tmp_path / 'pilot', evaluator=evaluate))
    assert report['execution_status'] == 'no_native_result'
    assert report['execution_finished'] and not report['infrastructure_blocker']
    assert len(report['trials']) == 2 and report['scoring']['score'] is None


@pytest.mark.parametrize('row', [{'criterion_id': 'placeholder'},
    {'criterion_id': 'placeholder', 'passed': 1, 'evidence_type': 'scene_harness'},
    {'criterion_id': 'placeholder', 'passed': True, 'evidence_type': 'invented'}, None])
def test_malformed_native_rows_are_not_scored(authored, tmp_path, row):
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('original')
    async def evaluate(**kwargs):
        return [dict(row, criterion_id=kwargs['rubric_specification']['detailed_rubrics']['rubrics'][0]['criterion_id'])
                if row else row], {}
    report = asyncio.run(calibrate_authored(authored, source=source, entry='index.html',
        destination=tmp_path / 'pilot', evaluator=evaluate))
    assert report['native_result_parents'] == 0
    assert report['scoring']['score'] is None

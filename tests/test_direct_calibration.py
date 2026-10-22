import asyncio
import json
from pathlib import Path
import runpy

import pytest

from app.services.rubric_design.direct_authoring import author_atomic_rubrics
from app.services.rubric_design.direct_calibration import calibrate_authored, select_parent
from app.services.rubric_specification import validate_rubric_specification


@pytest.fixture
def authored(tmp_path):
    fixtures = runpy.run_path(str(Path(__file__).with_name('test_direct_rubric_authoring.py')))
    folder = tmp_path / 'authored'
    asyncio.run(author_atomic_rubrics(fixtures['request'](), folder, task_id='T001',
        model_call=fixtures['worker'](), max_attempts=1))
    return json.loads((folder / 'detailed_rubrics.json').read_text())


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


def test_failed_parent_does_not_erase_independent_native_result(authored, tmp_path):
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('<html>original</html>')
    ids = [r['id'] for r in authored['input']['rubrics']]
    calls = []
    async def evaluate(**kwargs):
        cid = kwargs['rubric_specification']['detailed_rubrics']['rubrics'][0]['criterion_id']
        calls.append(cid)
        assert len(kwargs['criteria']) == 2
        if cid == ids[0]:
            raise RuntimeError('adapter could not acquire the required trigger')
        return [{'criterion_id': cid, 'passed': True, 'evidence_type': 'scene_harness'}], {'directory': 'native'}
    report = asyncio.run(calibrate_authored(authored, source=source, entry='index.html',
        destination=tmp_path / 'pilot', evaluator=evaluate))
    assert calls == ids
    assert report['execution_finished'] and not report['all_selected_measured']
    assert report['trials'][0]['status'] == 'CALIBRATION_NOT_SCORED'
    assert report['trials'][0]['game_failure'] is False
    assert report['scoring']['score'] == 1 and report['scoring']['coverage'] == .5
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

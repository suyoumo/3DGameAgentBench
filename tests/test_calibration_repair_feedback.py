import asyncio
import json

import pytest

from test_direct_calibration import authored
from app.services.rubric_design.direct_calibration import calibrate_authored
from app.services.scene_harness import evaluate_scenes


def prior_calibration(authored, tmp_path):
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('<html>unchanged original</html>')
    ids = [r['id'] for r in authored['input']['rubrics']]
    async def evaluate(**kwargs):
        cid = kwargs['rubric_specification']['detailed_rubrics']['rubrics'][0]['criterion_id']
        return [{'criterion_id': cid, 'passed': False, 'evidence_type': 'undiscover',
                 'diagnostics': [{'atom_id': None, 'case_id': None, 'status': 'UNKNOWN',
                     'unknown_reason': 'insufficient_evidence',
                     'reasoning': 'Use the real guide button' if cid == ids[0] else 'Other parent gap'}]}], {}
    folder = tmp_path / 'prior'
    asyncio.run(calibrate_authored(authored, source=source, entry='index.html',
        destination=folder, evaluator=evaluate))
    return source, ids, folder


def test_bound_diagnostics_reach_first_build_filtered_without_reusing_verdict(authored, tmp_path):
    source, ids, prior = prior_calibration(authored, tmp_path)
    calls = []
    async def model(work, prompt, name, *args, **kwargs):
        calls.append(name)
        request = json.loads((work / 'request.json').read_text())
        feedback = request['repair_feedback']
        assert name == 'build'
        assert [f['reason'] for f in feedback[0]['findings']] == ['Use the real guide button']
        assert all(f['parent_id'] == ids[0] for f in feedback[0]['findings'])
        assert 'Other parent gap' not in json.dumps(feedback)
        assert 'UNKNOWN does not authorize' in prompt
        assert 'fresh native evidence' in prompt
        # No old native verdict is returned when the fresh attempt cannot finish.
        raise RuntimeError('fresh route intentionally stopped before model/browser')
    async def evaluate(**kwargs):
        return await evaluate_scenes(**kwargs, model_call=model)
    report = asyncio.run(calibrate_authored(authored, source=source, entry='index.html',
        destination=tmp_path / 'new', parent_ids=[ids[0]], evaluator=evaluate,
        max_attempts=1, feedback_from=prior))
    assert calls == ['build']
    assert report['native_result_parents'] == 0
    assert report['scoring']['score'] is None
    assert report['trials'][0]['status'] == 'CALIBRATION_NOT_SCORED'
    archive = json.loads((tmp_path / 'new/calibration-input.json').read_text())
    refs = archive['repair_feedback_source']
    assert len(refs['files']) == 3
    assert refs['evaluator_code_sha256']
    assert refs['judge_harness'] == 'codex+gpt-6-astra'


@pytest.mark.parametrize('change', ['source_hashes', 'source', 'entry', 'spec', 'trials', 'result', 'unchanged'])
def test_wrong_or_inconsistent_feedback_rejected_before_evaluation(authored, tmp_path, change):
    source, ids, prior = prior_calibration(authored, tmp_path)
    name = 'calibration-input.json' if change in {'source_hashes', 'source', 'entry', 'spec'} else 'result.json'
    data = json.loads((prior / name).read_text())
    if change == 'source_hashes':
        data['source_hashes'] = {}
    elif change == 'source':
        data['source'] = str(tmp_path / 'other')
    elif change == 'entry':
        data['entry'] = 'other.html'
    elif change == 'spec':
        data['specification']['prompt_sha256'] = 'f' * 64
    elif change == 'trials':
        data['trials'] = []
    elif change == 'result':
        data['results'][0]['judge_reasoning'] = 'unbound changed result'
    else:
        data['source_unchanged'] = False
    (prior / name).write_text(json.dumps(data))
    async def unexpected(**kwargs):
        pytest.fail('invalid prior feedback must not call evaluator')
    with pytest.raises(ValueError, match='feedback'):
        asyncio.run(calibrate_authored(authored, source=source, entry='index.html',
            destination=tmp_path / 'new', feedback_from=prior, evaluator=unexpected))
    assert not (tmp_path / 'new').exists()


def test_default_does_not_add_feedback_argument_and_changed_evaluator_is_allowed(authored, tmp_path):
    source, ids, prior = prior_calibration(authored, tmp_path)
    # Old evaluator identity is internally bound but need not equal the new version.
    for name in ['calibration-input.json', 'result.json']:
        data = json.loads((prior / name).read_text())
        data['evaluator_code_sha256'] = {'old.py': 'a' * 64}
        (prior / name).write_text(json.dumps(data))
    seen = []
    async def evaluate(**kwargs):
        seen.append(kwargs)
        return [{'criterion_id': ids[0], 'passed': True, 'evidence_type': 'scene_harness'}], {}
    for feedback, name in [(None, 'default'), (prior, 'continued')]:
        report = asyncio.run(calibrate_authored(authored, source=source, entry='index.html',
            destination=tmp_path / name, parent_ids=[ids[0]], feedback_from=feedback, evaluator=evaluate,
            harness_id='codex+gpt-6.1-sol'))
        assert report['native_result_parents'] == 1
        assert report['judge_harness'] == 'codex+gpt-6.1-sol'
    assert 'initial_repair_feedback' not in seen[0]
    assert seen[1]['initial_repair_feedback'][0]['provenance']['evaluator_code_sha256'] == {'old.py': 'a' * 64}
    assert seen[1]['initial_repair_feedback'][0]['provenance']['judge_harness'] == 'codex+gpt-6-astra'


def test_prior_fail_is_diagnostic_only_and_fresh_result_decides(authored, tmp_path):
    source, ids, prior = prior_calibration(authored, tmp_path)
    report = json.loads((prior / 'result.json').read_text())
    trial = report['trials'][0]
    result = trial['result']
    result.update(evidence_type='scene_harness', scene_status='FAIL')
    result['diagnostics'] = [{'status': 'FAIL', 'atom_id': None, 'case_id': None,
                              'reasoning': 'A prior observed violation, recheck it'}]
    report['results'][0] = result
    # Report and standalone trials must remain identical, but the old FAIL is never scored anew.
    (prior / 'result.json').write_text(json.dumps(report))
    (prior / 'trials.json').write_text(json.dumps(report['trials']))
    async def evaluate(**kwargs):
        findings = kwargs['initial_repair_feedback'][0]['findings']
        assert len(findings) == 1
        assert findings[0]['reason'] == 'A prior observed violation, recheck it'
        assert findings[0]['route'] == 'prior_observed_violation'
        assert 'result' not in kwargs['initial_repair_feedback'][0]
        return [{'criterion_id': ids[0], 'passed': True, 'evidence_type': 'scene_harness'}], {}
    fresh = asyncio.run(calibrate_authored(authored, source=source, entry='index.html',
        destination=tmp_path / 'fresh', parent_ids=[ids[0]], feedback_from=prior, evaluator=evaluate))
    assert fresh['results'][0]['passed'] is True
    assert fresh['scoring']['passed'] == 1

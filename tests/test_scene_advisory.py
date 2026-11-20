import asyncio
import copy
import json
from pathlib import Path
import runpy

import pytest

from app.services.atomic_scene import aggregate_atomic
from app.services.scene_advisory import safe_subplan, validate_scene_audit
from app.services.scene_harness import Plan, evaluate_scenes


fixtures = runpy.run_path(str(Path(__file__).with_name('test_atomic_scene.py')))


def two_scene_spec():
    spec = fixtures['specification'](cases=['first input', 'second input'])
    review = spec.pop('semantic_review')
    spec.update(assurance_mode='advisory_audit', semantic_audit=review,
                joint_audit={'checked_original_ids': ['C1'], 'checked_parent_ids': ['C1'],
                             'issues': [], 'semantic_audit': review})
    raw = fixtures['candidate'](spec)
    scene = raw['scenarios'][0]
    second = copy.deepcopy(scene)
    scene['atomic_checks'] = [scene['atomic_checks'][0]]
    scene['id'] = 'first'
    second.update(id='second', atomic_checks=[second['atomic_checks'][1]])
    raw['scenarios'].append(second)
    return spec, Plan.model_validate(raw)


def audit(plan, *, unsafe=False, kind='adapter'):
    return validate_scene_audit({'checked_scenario_ids': [s.id for s in plan.scenarios],
        'bridge_safety': 'unsafe' if unsafe else 'inert', 'bridge_reason': 'source inspected',
        'issues': [{'kind': kind, 'scenario_ids': ['first'], 'reason': 'wrong native input binding'}]}, plan)


def test_scoped_block_preserves_safe_scene_and_full_case_denominator():
    spec, plan = two_scene_spec()
    safe, blocked = safe_subplan(plan, audit(plan))
    safe.check_coverage(fixtures['criteria'](spec), spec, blocked_cases=blocked)
    assert [s.id for s in safe.scenarios] == ['second']
    runtime = fixtures['records']()
    runtime[0]['id'] = 'second'
    raw = fixtures['verdict'](spec)
    raw['scenarios'][0].update(id='second', checks=[raw['scenarios'][0]['checks'][1]])
    results = aggregate_atomic(safe, raw, fixtures['criteria'](spec), spec, runtime, blocked_cases=blocked)
    assert results[0]['scene_status'] == 'EVALUATION_BLOCKED'
    assert results[0]['evidence_type'] == 'spec_unavailable'
    assert [d['status'] for d in results[0]['diagnostics']] == ['PASS', 'BLOCKED_ADAPTER']
    assert len(results[0]['atoms'][0]['cases']) == 2


def test_unsafe_bridge_withholds_all_scenes_and_insertions():
    _, plan = two_scene_spec()
    safe, blocked = safe_subplan(plan, audit(plan, unsafe=True))
    assert not safe.scenarios and not safe.insertions
    assert len(blocked) == 2


def test_necessary_case_dependency_is_not_erased_to_manufacture_pass():
    _, plan = two_scene_spec()
    raw = plan.model_dump()
    raw['scenarios'][1]['atomic_checks'][0]['prerequisites'] = [
        {'atom_id': 'C1.a1', 'case_id': 'case-1'}]
    plan = Plan.model_validate(raw)
    safe, blocked = safe_subplan(plan, audit(plan))
    assert not safe.scenarios and len(blocked) == 2


@pytest.mark.parametrize('kind', ['measurement', 'specification'])
def test_non_adapter_findings_remain_advisory(kind):
    _, plan = two_scene_spec()
    safe, blocked = safe_subplan(plan, audit(plan, kind=kind))
    assert len(safe.scenarios) == 2 and not blocked


def test_bounded_adapter_repair_executes_only_safe_scenes(tmp_path, monkeypatch):
    from app.services.atomic_scene import REVIEW_RULES
    spec, plan = two_scene_spec()
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('original')
    calls, reviewed = [], []

    async def model(work, prompt, name, *args):
        calls.append(name)
        if name == 'build':
            return plan.model_dump()
        if name == 'review':
            assert REVIEW_RULES not in prompt
            reviewed.append([s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']])
            return audit(plan).model_dump()
        assert [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']] == ['second']
        raw = fixtures['verdict'](spec)
        raw['scenarios'][0].update(id='second', checks=[raw['scenarios'][0]['checks'][1]])
        return raw

    async def execute(source, entry, safe, work, record_video, *, judge_harness):
        assert judge_harness == 'mock'
        assert [s.id for s in safe.scenarios] == ['second']
        runtime = fixtures['records']()
        runtime[0]['id'] = 'second'
        return runtime

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = asyncio.run(evaluate_scenes(source=source, entry='index.html',
        criteria=fixtures['criteria'](spec), prompt=spec['input']['task_prompt'],
        destination=tmp_path / 'attempts', rubric_specification=spec,
        model_call=model, harness_id='mock', max_attempts=8))
    # One complete build, then targeted repairs of 'first' only; 'second' was accepted once and
    # is never re-audited. When repairs run out, 'first' is withheld and 'second' runs.
    assert calls == ['build', 'review', 'build', 'review', 'build', 'review', 'judgment', 'judgment']
    assert reviewed == [['first', 'second'], ['first'], ['first']]
    assert proof['attempt'] == 3 and results[0]['scene_status'] == 'EVALUATION_BLOCKED'
    work = tmp_path / 'attempts' / proof['directory']
    assert json.loads((work / 'blocked-adapter.json').read_text())['cases'][0]['cause'] == 'evaluator_error'
    assert len(json.loads((work / 'candidate-plan.json').read_text())['scenarios']) == 2


def test_all_unplannable_cases_are_reported_without_dummy_execution(tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('original')
    calls = []
    async def model(work, prompt, name, *args):
        calls.append(name)
        if name == 'build':
            return {'summary': 'Two genuine native acquisition limits', 'scenarios': [],
                'unplannable': [{'atom_id': 'C1.a1', 'case_id': f'case-{i}',
                                'reason': 'Native route needs an unsupported sustained controller'} for i in (1, 2)]}
        assert name == 'review' and 'unplannable' in prompt
        return {'checked_scenario_ids': [], 'bridge_safety': 'inert',
                'bridge_reason': 'No insertions', 'issues': [{'kind': 'measurement',
                'scenario_ids': [], 'reason': 'Controller capability needs improvement; preserve requirements'}]}
    async def forbidden(*args, **kwargs):
        raise AssertionError('No fabricated dummy test may be executed')
    monkeypatch.setattr('app.services.scene_harness.execute_plan', forbidden)
    results, _ = asyncio.run(evaluate_scenes(source=source, entry='index.html',
        criteria=fixtures['criteria'](spec), prompt=spec['input']['task_prompt'],
        destination=tmp_path / 'attempts', rubric_specification=spec,
        model_call=model, harness_id='mock', max_attempts=1))
    assert calls == ['build', 'review']
    assert results[0]['scene_status'] == 'UNKNOWN'
    assert len(results[0]['diagnostics']) == 2
    assert all(r['unknown_reason'] == 'unplannable_adapter_route' for r in results[0]['diagnostics'])


def test_adapter_repair_feedback_carries_the_complete_review(tmp_path, monkeypatch):
    """A review longer than JudgeUnmeasurable's 2000-character detail cap reaches the repair build whole."""
    spec, plan = two_scene_spec()
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('original')
    long_reason = 'wrong native input binding; ' + 'x' * 6000 + ' END-OF-REVIEW'
    first_review = {'checked_scenario_ids': [s.id for s in plan.scenarios], 'bridge_safety': 'inert',
                    'bridge_reason': 'source inspected',
                    'issues': [{'kind': 'adapter', 'scenario_ids': ['first'], 'reason': long_reason}]}
    builds = []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(json.loads((work / 'request.json').read_text()))
            return plan.model_dump()
        if name == 'review':
            return first_review if len(builds) == 1 else audit(plan).model_dump()
        raw = fixtures['verdict'](spec)
        raw['scenarios'][0].update(id='second', checks=[raw['scenarios'][0]['checks'][1]])
        return raw

    async def execute(source, entry, safe, work, record_video, *, judge_harness):
        runtime = fixtures['records']()
        runtime[0]['id'] = 'second'
        return runtime

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    asyncio.run(evaluate_scenes(source=source, entry='index.html',
        criteria=fixtures['criteria'](spec), prompt=spec['input']['task_prompt'],
        destination=tmp_path / 'attempts', rubric_specification=spec,
        model_call=model, harness_id='mock', max_attempts=8))
    feedback = builds[1]['repair_feedback']
    # Every repair build still points at the game's entry file, not at a feedback record.
    assert len(builds) >= 2 and {b['entry'] for b in builds} == {'index.html'}
    assert feedback[0]['review'] == first_review
    assert feedback[0]['review']['issues'][0]['reason'].endswith('END-OF-REVIEW')
    assert 'Advisory adapter repair required' in feedback[0]['error']
    saved = json.loads(next((tmp_path / 'attempts').glob('attempt-1-*/invalid.json')).read_text())
    assert saved['review'] == first_review


def test_restarted_evaluation_reloads_the_complete_saved_review(tmp_path):
    """After a worker restart the saved invalid.json still supplies the whole review."""
    from app.services.scene_harness import InvalidAttempt
    source, destination = tmp_path / 'source', tmp_path / 'attempts'
    source.mkdir()
    (source / 'index.html').write_text('original')
    previous = destination / 'attempt-1-old'
    previous.mkdir(parents=True)
    review = {'issues': [{'kind': 'adapter', 'scenario_ids': ['a'], 'reason': 'y' * 5000 + ' END'}]}
    (previous / 'invalid.json').write_text(json.dumps({'error': 'invalid_scene_attempt: Advisory adapter '
                                                       'repair required', 'review': review}))
    seen, entries = [], []

    async def build(work, prompt, name, *args):
        request = json.loads((work / 'request.json').read_text())
        seen.append(request['repair_feedback'])
        entries.append(request['entry'])
        return {}

    with pytest.raises(InvalidAttempt, match='no result updated'):
        asyncio.run(evaluate_scenes(source=source, entry='index.html', criteria=[{'id': 'C1'}],
                                   prompt='move', destination=destination, harness_id='mock',
                                   model_call=build, max_attempts=1))
    assert seen[0][0]['review'] == review
    assert entries == ['index.html']

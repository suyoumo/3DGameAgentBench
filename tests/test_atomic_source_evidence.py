import copy
import hashlib
import json
from pathlib import Path
import runpy

import pytest

from app.services.atomic_scene import aggregate_atomic
from app.services.scene_harness import InvalidAttempt, Plan

fixtures = runpy.run_path(str(Path(__file__).with_name('test_atomic_scene.py')))


def source_case(tmp_path):
    (tmp_path / 'source').mkdir()
    text = '<script src="assets/_shared/three/build/three.min.js"></script>'
    (tmp_path / 'source/index.html').write_text(text)
    (tmp_path / 'request.json').write_text(json.dumps({'entry': 'index.html'}))
    spec = fixtures['specification']()
    atom = spec['detailed_rubrics']['rubrics'][0]['atoms'][0]
    atom['contract']['evidence'] = [{'kind': 'source', 'requirement': 'Original ordinary script tag'}]
    atom['contract']['expected'] = 'Original source imports the ordinary script tag'
    atom['template']['observable'] = 'source script import'
    raw = fixtures['verdict'](spec)
    ref = {'kind': 'source', 'path': 'index.html', 'sha256': hashlib.sha256(text.encode()).hexdigest(),
           'quote': text}
    raw['scenarios'][0]['checks'][0]['evidence_refs'] = [ref]
    return spec, raw


def evaluate(spec, raw, tmp_path):
    return aggregate_atomic(Plan.model_validate(fixtures['candidate'](spec)), raw,
        fixtures['criteria'](spec), spec, fixtures['records'](), tmp_path)


def test_static_contract_uses_verified_original_source_without_fake_runtime_field(tmp_path):
    spec, raw = source_case(tmp_path)
    row = evaluate(spec, raw, tmp_path)[0]
    assert row['passed']
    assert row['diagnostics'][0]['evidence_refs'][0]['kind'] == 'source'


@pytest.mark.parametrize('defect', ['hash', 'quote', 'outside', 'generated', 'omitted'])
def test_fabricated_or_unprovided_source_reference_is_rejected(tmp_path, defect):
    spec, raw = source_case(tmp_path)
    ref = raw['scenarios'][0]['checks'][0]['evidence_refs'][0]
    if defect == 'hash': ref['sha256'] = '0' * 64
    if defect == 'quote': ref['quote'] = 'fabricated source'
    if defect == 'outside': ref['path'] = '../secret.txt'
    if defect == 'generated':
        (tmp_path / 'game').mkdir()
        (tmp_path / 'game/index.html').write_text('generated adapter')
        ref.update(path='../game/index.html', quote='generated adapter')
    if defect == 'omitted':
        (tmp_path / 'source/unreferenced.html').write_text('unprovided code')
        ref.update(path='unreferenced.html', quote='unprovided code',
                   sha256=hashlib.sha256(b'unprovided code').hexdigest())
    message = {
        'hash': 'sha256 differs', 'quote': 'quote is not an exact contiguous excerpt',
        'outside': 'path was not supplied', 'generated': 'path was not supplied',
        'omitted': 'path was not supplied',
    }[defect]
    with pytest.raises(InvalidAttempt, match=message):
        evaluate(spec, raw, tmp_path)


@pytest.mark.parametrize('defect', ['not_authorized', 'runtime', 'visual', 'temporal'])
def test_source_does_not_replace_behavior_or_visual_measurement(tmp_path, defect):
    spec, raw = source_case(tmp_path)
    atom = spec['detailed_rubrics']['rubrics'][0]['atoms'][0]
    if defect == 'not_authorized': atom['contract']['evidence'] = [{'kind': 'state', 'requirement': 'count'}]
    if defect == 'runtime': atom['contract']['evidence'].append({'kind': 'state', 'requirement': 'actual moving position'})
    if defect == 'visual':
        atom['contract']['evidence'].append({'kind': 'image', 'requirement': 'Actual rendered appearance'})
    if defect == 'temporal': atom['template']['throughout'] = True
    with pytest.raises(InvalidAttempt, match='unsupported PASS'):
        evaluate(spec, raw, tmp_path)


def joint_case(tmp_path):
    spec, raw = source_case(tmp_path)
    atom = spec['detailed_rubrics']['rubrics'][0]['atoms'][0]
    atom['template']['throughout'] = True
    atom['contract']['evidence'] = [
        {'kind': 'source', 'requirement': 'All position writes and their phase guards'},
        {'kind': 'state', 'requirement': 'Actual player position during Ready'}]
    source = 'function update(dt) { if (phase === "running") player.x += speed * dt; }'
    (tmp_path / 'source/index.html').write_text(source)
    check = raw['scenarios'][0]['checks'][0]
    check['evidence_refs'][0].update(quote=source, sha256=hashlib.sha256(source.encode()).hexdigest())
    check['evidence_refs'] += [{'kind': 'state', 'event_index': i} for i in range(2)]
    check['temporal_evidence'] = {
        'basis': 'source_runtime', 'reasoning': 'Ready guard and observed live player agree.',
        'execution_path': 'The supplied update is the only position writer and is phase-guarded.',
        'invariant': 'Ready executes no player position write.',
        'interval_scope': 'Two native waits while Ready; no start input.',
        'runtime_binding': 'Both observations read the actual player.x and phase used by update.'}
    runtime = fixtures['records']()
    runtime[0]['events'] = [
        {'stage': 'action', 't_ms': t, 'state': {'phase': 'ready', 'playerX': 0}}
        for t in (100, 500)]
    return spec, raw, runtime


def judge_joint(spec, raw, runtime, tmp_path):
    return aggregate_atomic(Plan.model_validate(fixtures['candidate'](spec)), raw,
        fixtures['criteria'](spec), spec, runtime, tmp_path)


def test_source_supported_runtime_invariant_does_not_require_fabricated_native_history(tmp_path):
    spec, raw, runtime = joint_case(tmp_path)
    assert judge_joint(spec, raw, runtime, tmp_path)[0]['passed']


@pytest.mark.parametrize('defect', ['no_source', 'no_runtime', 'one_time', 'different_clocks',
                                  'missing_path', 'missing_binding', 'prepared_only', 'visual'])
def test_joint_basis_cannot_pass_without_bound_original_source_and_timed_runtime(tmp_path, defect):
    spec, raw, runtime = joint_case(tmp_path)
    check = raw['scenarios'][0]['checks'][0]
    if defect == 'no_source': check['evidence_refs'].pop(0)
    if defect == 'no_runtime': check['evidence_refs'] = check['evidence_refs'][:1]
    if defect == 'one_time': runtime[0]['events'][1]['t_ms'] = 100
    if defect == 'different_clocks':
        for i, event in enumerate(runtime[0]['events']):
            event['page_clock'] = {'time_origin_ms': i * 1000, 'now_ms': 100}
    if defect == 'missing_path': check['temporal_evidence'].pop('execution_path')
    if defect == 'missing_binding': check['temporal_evidence']['runtime_binding'] = ' '
    if defect == 'prepared_only':
        for event in runtime[0]['events']: event['stage'] = 'prepared'
    if defect == 'visual':
        spec['detailed_rubrics']['rubrics'][0]['atoms'][0]['contract']['evidence'].append(
            {'kind': 'image', 'requirement': 'Actual rendered appearance'})
    with pytest.raises(InvalidAttempt, match='unsupported PASS'):
        judge_joint(spec, raw, runtime, tmp_path)


def visual_stage_case(tmp_path, frames=3):
    spec, raw, runtime = joint_case(tmp_path)
    atom = spec['detailed_rubrics']['rubrics'][0]['atoms'][0]
    atom['dimension'] = 'VISUAL'
    atom['contract']['evidence'] = [
        {'kind': 'source', 'requirement': 'Bind the actual rendered object identity, not unseen appearance.'},
        {'kind': 'image', 'requirement': 'Recognizable player at the contract-selected stages.'}]
    atom['contract']['observation']['sampling'] = 'Representative start, intermediate and end-stage images; no every-frame claim.'
    (tmp_path / 'screenshots').mkdir()
    runtime[0]['events'] = []
    check = raw['scenarios'][0]['checks'][0]
    check['evidence_refs'] = check['evidence_refs'][:1]
    for index in range(frames):
        screenshot = f'screenshots/stage-{index}.png'
        (tmp_path / screenshot).write_bytes(b'fixture rendered stage')
        runtime[0]['events'].append({'stage': 'action', 't_ms': 100 + index * 200,
            'state': {'playerId': 'actual-player'}, 'screenshot': screenshot})
        check['evidence_refs'].append({'kind': 'image', 'event_index': index})
    check['temporal_evidence'] = {'basis': 'rendered_sequence',
        'reasoning': 'All explicitly selected stages have rendered images. Source binds identity only; no between-image appearance is inferred.'}
    return spec, raw, runtime


def test_source_and_state_cannot_replace_missing_intermediate_visual_frame(tmp_path):
    spec, raw, runtime = visual_stage_case(tmp_path, frames=2)
    check = raw['scenarios'][0]['checks'][0]
    runtime[0]['samples'] = [{'stage': 'sample', 't_ms': t, 'state': {'playerId': 'actual-player'}}
                             for t in (150, 200, 250)]
    check['evidence_refs'] += [{'kind': 'state', 'sample_index': i} for i in range(3)]
    with pytest.raises(InvalidAttempt, match='intermediate'):
        judge_joint(spec, raw, runtime, tmp_path)
    check.update(status='UNKNOWN', unknown_reason='insufficient_evidence',
                 reasoning='No rendered intermediate image exists; source guards and state cannot fill it.')
    result = judge_joint(spec, raw, runtime, tmp_path)[0]
    assert result['scene_status'] == 'UNKNOWN'


def test_explicit_stage_sampling_is_not_silently_replaced_by_every_frame_obligation(tmp_path):
    spec, raw, runtime = visual_stage_case(tmp_path)
    assert judge_joint(spec, raw, runtime, tmp_path)[0]['passed']


def test_literal_continuous_visual_gap_can_remain_unknown_despite_source_and_three_frames(tmp_path):
    spec, raw, runtime = visual_stage_case(tmp_path)
    contract = spec['detailed_rubrics']['rubrics'][0]['atoms'][0]['contract']
    contract['observation']['sampling'] = 'Every rendered frame, without disappearance anywhere in the interval.'
    check = raw['scenarios'][0]['checks'][0]
    check.update(status='UNKNOWN', unknown_reason='insufficient_evidence',
        reasoning='Three screenshots do not cover every rendered frame; source cannot prove unseen visual appearance.')
    result = judge_joint(spec, raw, runtime, tmp_path)[0]
    assert result['scene_status'] == 'UNKNOWN'
    assert result['diagnostics'][0]['contract'] == contract


def alternative_case(tmp_path):
    spec, raw, runtime = joint_case(tmp_path)
    contract = spec['detailed_rubrics']['rubrics'][0]['atoms'][0]['contract']
    source, state = contract['evidence']
    contract['evidence'] = [state]
    contract['evidence_any_of'] = [
        [{'kind': 'event', 'requirement': 'Complete original timestamped position history'}], [source]]
    return spec, raw, runtime


@pytest.mark.parametrize('route', [0, 1])
def test_frozen_alternative_accepts_either_complete_route_without_requiring_the_other(tmp_path, route):
    spec, raw, runtime = alternative_case(tmp_path)
    check = raw['scenarios'][0]['checks'][0]
    check['evidence_route'] = route
    if route == 0:
        check['evidence_refs'].pop(0)  # Native history needs no source-only prerequisite.
        check['evidence_refs'].append({'kind': 'event', 'event_index': 1})
        runtime[0]['events'][1]['state']['native_history'] = [
            {'t': 100, 'x': 0}, {'t': 200, 'x': 0}, {'t': 500, 'x': 0}]
        check['temporal_evidence'] = {'basis': 'native_log', 'reasoning': 'Complete original history and actual state agree.'}
    result = judge_joint(spec, raw, runtime, tmp_path)[0]
    assert result['passed']
    assert result['diagnostics'][0]['evidence_route'] == route


@pytest.mark.parametrize('defect', ['missing_choice', 'invalid_choice', 'bool_choice',
                                  'missing_selected_kind', 'missing_common_kind', 'wrong_basis'])
def test_alternatives_do_not_allow_incomplete_routes_or_change_common_requirements(tmp_path, defect):
    spec, raw, runtime = alternative_case(tmp_path)
    check = raw['scenarios'][0]['checks'][0]
    check['evidence_route'] = 1
    if defect == 'missing_choice': check.pop('evidence_route')
    if defect == 'invalid_choice': check['evidence_route'] = 2
    if defect == 'bool_choice': check['evidence_route'] = True
    if defect == 'missing_selected_kind': check['evidence_refs'].pop(0)
    if defect == 'missing_common_kind':
        check['evidence_refs'] = check['evidence_refs'][:1] + [{'kind': 'event', 'event_index': 1}]
    if defect == 'wrong_basis':
        check['evidence_route'] = 0
        check['evidence_refs'].append({'kind': 'event', 'event_index': 1})
    with pytest.raises(InvalidAttempt, match='unsupported PASS'):
        judge_joint(spec, raw, runtime, tmp_path)


def test_old_contract_cannot_be_silently_given_a_new_route(tmp_path):
    spec, raw, runtime = joint_case(tmp_path)
    raw['scenarios'][0]['checks'][0]['evidence_route'] = 0
    with pytest.raises(InvalidAttempt, match='no alternative evidence routes'):
        judge_joint(spec, raw, runtime, tmp_path)


def test_old_contract_serialization_is_unchanged_and_empty_routes_are_invalid():
    from app.services.rubric_decomposition.schema import Contract
    old = fixtures['specification']()['detailed_rubrics']['rubrics'][0]['atoms'][0]['contract']
    assert Contract.model_validate(old).model_dump(mode='json') == old
    with pytest.raises(ValueError):
        Contract.model_validate({**old, 'evidence_any_of': [[]]})

"""Temporal evidence routes must actually contain the modality they claim to use."""
import copy
from pathlib import Path
import runpy

import pytest

from app.services.atomic_scene import aggregate_atomic
from app.services.scene_harness import InvalidAttempt, Plan


fixtures = runpy.run_path(str(Path(__file__).with_name('test_atomic_scene.py')))


def temporal_case(basis, *, mode='duration'):
    spec = fixtures['specification']()
    atom = spec['detailed_rubrics']['rubrics'][0]['atoms'][0]
    atom['template']['temporal_mode'] = mode
    raw = fixtures['verdict'](spec)
    raw['scenarios'][0]['checks'][0]['temporal_evidence'] = {
        'basis': basis, 'reasoning': 'The referenced observations establish the frozen interval.'}
    return spec, raw, fixtures['records']()


def evaluate(spec, raw, runtime):
    return aggregate_atomic(Plan.model_validate(fixtures['candidate'](spec)), raw,
                            fixtures['criteria'](spec), spec, runtime)


def test_legacy_visual_video_contract_still_needs_judged_rendered_frames():
    spec, raw, runtime = temporal_case('rendered_sequence')
    atom = spec['detailed_rubrics']['rubrics'][0]['atoms'][0]
    atom['dimension'] = 'VISUAL'
    atom['contract']['evidence'] = [{'kind': 'video', 'requirement': 'Actual rendered process'}]
    # A legacy contract may name video, but a filename is not judged evidence.
    runtime[0]['video'] = 'archived-only.webm'
    with pytest.raises(InvalidAttempt, match='Image/video obligations require rendered evidence'):
        evaluate(spec, raw, runtime)
    raw['scenarios'][0]['checks'][0]['evidence_refs'] = [
        {'kind': 'image', 'event_index': index} for index in (0, 1)]
    assert evaluate(spec, raw, runtime)[0]['scene_status'] == 'PASS'


@pytest.mark.parametrize('defect', ['one_image', 'same_image_twice', 'same_time'])
def test_non_temporal_video_pass_requires_distinct_cited_frames_with_actionable_feedback(defect):
    spec, raw, runtime = temporal_case('rendered_sequence', mode=None)
    atom = spec['detailed_rubrics']['rubrics'][0]['atoms'][0]
    atom['dimension'] = 'VISUAL'
    atom['contract']['evidence'] = [{'kind': 'video', 'requirement': 'Actual rendered process'}]
    check = raw['scenarios'][0]['checks'][0]
    check.pop('temporal_evidence')
    check['evidence_refs'] = [{'kind': 'image', 'event_index': i} for i in (0, 1)]
    if defect == 'one_image':
        check['evidence_refs'].pop(0)
    elif defect == 'same_image_twice':
        check['evidence_refs'][0] = dict(check['evidence_refs'][1])
    else:
        runtime[0]['events'][0]['t_ms'] = runtime[0]['events'][1]['t_ms']
    with pytest.raises(InvalidAttempt, match='Video contract requires a judged sequence') as error:
        evaluate(spec, raw, runtime)
    assert all(text in str(error.value) for text in ('>=2', 'event_index', 'evidence_refs', 'UNKNOWN'))
    check.update(status='UNKNOWN', unknown_reason='insufficient_evidence')
    assert evaluate(spec, raw, runtime)[0]['scene_status'] == 'UNKNOWN'
    runtime[0]['events'][0]['t_ms'] = 0
    check.update(status='PASS', unknown_reason=None,
                 evidence_refs=[{'kind': 'image', 'event_index': i} for i in (0, 1)])
    assert evaluate(spec, raw, runtime)[0]['scene_status'] == 'PASS'


@pytest.mark.parametrize('mode', ['duration', 'response_delay', 'interval', 'sequence'])
def test_rendered_temporal_route_cannot_pass_with_zero_image_references(mode):
    spec, raw, runtime = temporal_case('rendered_sequence', mode=mode)
    with pytest.raises(InvalidAttempt, match='rendered_sequence'):
        evaluate(spec, raw, runtime)


@pytest.mark.parametrize('defect', ['one_image', 'same_image_twice', 'uncorrelated_documents', 'invalid_time'])
def test_rendered_temporal_route_requires_distinct_images_on_a_common_clock(defect):
    spec, raw, runtime = temporal_case('rendered_sequence')
    check = raw['scenarios'][0]['checks'][0]
    images = [{'kind': 'image', 'event_index': i} for i in (0, 1)]
    if defect == 'one_image':
        images.pop(0)
    elif defect == 'same_image_twice':
        images[0] = dict(images[1])
    elif defect == 'uncorrelated_documents':
        for i, event in enumerate(runtime[0]['events']):
            del event['t_ms']
            event['capture'] = {'screenshot': {'page_clock_after': {'time_origin_ms': i * 1000, 'now_ms': 100}}}
    else:
        runtime[0]['events'][0]['t_ms'] = float('nan')
    check['evidence_refs'] += images
    with pytest.raises(InvalidAttempt, match='rendered_sequence'):
        evaluate(spec, raw, runtime)


@pytest.mark.parametrize('defect', ['one_state', 'same_state_twice', 'images_only'])
def test_sampled_state_route_cannot_pass_without_distinct_actual_state_observations(defect):
    spec, raw, runtime = temporal_case('sampled_state')
    check = raw['scenarios'][0]['checks'][0]
    if defect == 'same_state_twice':
        check['evidence_refs'] *= 2
    elif defect == 'images_only':
        spec['detailed_rubrics']['rubrics'][0]['atoms'][0]['contract']['evidence'] = [
            {'kind': 'image', 'requirement': 'rendered position'}]
        check['evidence_refs'] = [{'kind': 'image', 'event_index': i} for i in (0, 1)]
    with pytest.raises(InvalidAttempt, match='rendered_sequence' if defect == 'images_only' else 'sampled_state'):
        evaluate(spec, raw, runtime)


@pytest.mark.parametrize('missing_history', [None, [], [{'not_a_log': 0}, None], [0, 1]])
def test_throughout_native_log_cannot_use_a_snapshot_as_history(missing_history):
    spec, raw, runtime = temporal_case('native_log')
    spec['detailed_rubrics']['rubrics'][0]['atoms'][0]['template']['throughout'] = True
    state = runtime[0]['events'][1]['state']
    state['native_history'] = missing_history
    with pytest.raises(InvalidAttempt, match='native_log needs a cited original'):
        evaluate(spec, raw, runtime)
    state['native_history'] = [{'t_ms': t, 'count': 1} for t in (0, 50, 100)]
    assert evaluate(spec, raw, runtime)[0]['scene_status'] == 'PASS'


def test_host_error_log_cannot_substitute_for_an_interval_of_native_state():
    spec, raw, runtime = temporal_case('native_log')
    runtime[0]['error_collection'] = {
        'completed': True, 'source': 'playwright.pageerror',
        'start': {'monotonic_ms': 0, 'wall_time_ms': 10000},
        'end': {'monotonic_ms': 200, 'wall_time_ms': 10200},
    }
    runtime[0]['error_events'] = []
    raw['scenarios'][0]['checks'][0]['evidence_refs'].append(
        {'kind': 'event', 'record': 'pageerror_collection'})
    with pytest.raises(InvalidAttempt, match='native_log needs a cited original'):
        evaluate(spec, raw, runtime)


@pytest.mark.parametrize('basis', ['rendered_sequence', 'sampled_state'])
def test_valid_temporal_modalities_keep_their_distinct_timed_evidence(basis):
    spec, raw, runtime = temporal_case(basis)
    check = raw['scenarios'][0]['checks'][0]
    if basis == 'rendered_sequence':
        check['evidence_refs'] += [{'kind': 'image', 'event_index': i} for i in (0, 1)]
    else:
        runtime[0]['events'].append({'stage': 'action', 't_ms': 200, 'state': {'count': 1}})
        check['evidence_refs'].append({'kind': 'state', 'event_index': 2})
    assert evaluate(spec, raw, runtime)[0]['scene_status'] == 'PASS'


def test_native_reload_images_can_share_the_real_host_clock_across_documents():
    spec, raw, runtime = temporal_case('rendered_sequence', mode='sequence')
    check = raw['scenarios'][0]['checks'][0]
    check['evidence_refs'] += [{'kind': 'image', 'event_index': i} for i in (0, 1)]
    for i, event in enumerate(runtime[0]['events']):
        event['capture'] = {'screenshot': {'page_clock_after': {'time_origin_ms': i * 1000, 'now_ms': 100}}}
    runtime[0]['events'][1]['action'] = {'kind': 'reload'}
    assert evaluate(spec, raw, runtime)[0]['scene_status'] == 'PASS'


@pytest.mark.parametrize('defect', ['different_documents', 'invalid_clock', 'nonfinite_time', 'prepared_only'])
def test_sampled_state_route_does_not_mix_clocks_or_count_prepared_state_as_actual_trials(defect):
    spec, raw, runtime = temporal_case('sampled_state')
    second = copy.deepcopy(runtime[0]['events'][1])
    second['t_ms'] = 200
    runtime[0]['events'].append(second)
    raw['scenarios'][0]['checks'][0]['evidence_refs'].append({'kind': 'state', 'event_index': 2})
    if defect == 'different_documents':
        for i, event in enumerate(runtime[0]['events'][1:]):
            event['page_clock'] = {'time_origin_ms': i * 1000, 'now_ms': 100}
    elif defect == 'invalid_clock':
        second['page_clock'] = {'time_origin_ms': 0, 'now_ms': float('nan')}
    elif defect == 'nonfinite_time':
        second['t_ms'] = float('inf')
    else:
        second['stage'] = 'prepared'
    with pytest.raises(InvalidAttempt, match='sampled_state'):
        evaluate(spec, raw, runtime)


@pytest.mark.parametrize('basis', ['rendered_sequence', 'sampled_state'])
def test_incomplete_temporal_observations_can_remain_unknown_instead_of_becoming_fail(basis):
    spec, raw, runtime = temporal_case(basis)
    raw['scenarios'][0]['checks'][0].update(status='UNKNOWN', unknown_reason='insufficient_evidence',
        reasoning='The actual observations do not resolve the frozen interval.')
    result = evaluate(spec, raw, runtime)[0]
    assert result['scene_status'] == 'UNKNOWN'
    assert result['diagnostics'][0]['unknown_reason'] == 'insufficient_evidence'


def test_actual_counterexample_does_not_require_full_temporal_coverage():
    spec, raw, runtime = temporal_case('rendered_sequence')
    check = raw['scenarios'][0]['checks'][0]
    check.update(status='FAIL', reasoning='The actual state contains two projectiles, violating count one.')
    check["failure_evidence"] = fixtures["failure_evidence"](spec)
    runtime[0]['events'][1]['state']['count'] = 2
    assert evaluate(spec, raw, runtime)[0]['scene_status'] == 'FAIL'


@pytest.mark.parametrize('different_reason', [False, True])
def test_duplicate_unplannable_case_is_rejected_before_diagnostics_are_counted(different_reason):
    spec = fixtures['specification']()
    spec['assurance_mode'] = 'advisory_audit'
    declaration = {'atom_id': 'C1.a1', 'case_id': 'default', 'reason': 'No safe native route.'}
    duplicate = {**declaration, 'reason': 'Another explanation.'} if different_reason else dict(declaration)
    plan = Plan.model_validate({'summary': 'unplanned', 'scenarios': [],
                                'unplannable': [declaration, duplicate]})
    with pytest.raises(InvalidAttempt, match='duplicate.*unplannable'):
        aggregate_atomic(plan, {'valid': True, 'issues': [], 'scenarios': []},
                         fixtures['criteria'](spec), spec, [])


def test_unique_unplannable_case_retains_one_unknown_diagnostic():
    spec = fixtures['specification']()
    spec['assurance_mode'] = 'advisory_audit'
    plan = Plan.model_validate({'summary': 'unplanned', 'scenarios': [], 'unplannable': [
        {'atom_id': 'C1.a1', 'case_id': 'default', 'reason': 'No safe native route.'}]})
    result = aggregate_atomic(plan, {'valid': True, 'issues': [], 'scenarios': []},
                             fixtures['criteria'](spec), spec, [])[0]
    assert result['scene_status'] == 'UNKNOWN'
    assert len(result['diagnostics']) == len(result['atoms'][0]['cases']) == 1

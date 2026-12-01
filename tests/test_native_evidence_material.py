from copy import deepcopy
import hashlib
import json

import pytest

from app.services.scene_payload import (
    _compact_readable_runtime, label_judgment_events,
    project_native_evidence_material, scope_atomic_judgment_material,
)
from test_scene_payload import expand
from test_single_image_material import material


def native():
    value = material()
    atom = value['request.json']['rubric_specification']['detailed_rubrics']['rubrics'][0]['atoms'][0]
    atom['contract']['evidence'] = [{'kind': 'state'}, {'kind': 'event'}]
    atom['contract']['expected'] = 'Keep the property throughout the complete observed interval.'
    atom['template'].update(throughout=True, temporal_mode='throughout')
    return value


def test_native_source_projection_preserves_every_observation_and_full_contract():
    value = native()
    before = deepcopy(value)
    projected = project_native_evidence_material(value)
    assert projected is not value and value == before
    assert projected['evidence_projection']['schema'] == 'batch-native-evidence-source-transport/v1'
    assert projected['runtime.json'] == value['runtime.json']
    for field in ('request.json', 'plan.json', 'source_file_sha256', 'screenshot_files', 'screenshot_aliases'):
        assert projected[field] == value[field]
    assert all(field not in projected for field in ('source_files', 'source_line_references', 'source_projections'))
    assert projected['source_inventory']['files']['index.html']['source_text_supplied'] is False
    assert projected['source_inventory']['files']['index.html']['omission'] == 'native_evidence_transport'
    assert project_native_evidence_material(projected) is projected


@pytest.mark.parametrize('kind', ['source', 'code', 'geometry', 'audio', 'video', 'unknown'])
@pytest.mark.parametrize('alternative', [False, True])
def test_every_code_or_unsupported_alternative_keeps_original_source(kind, alternative):
    value = native()
    atom = value['request.json']['rubric_specification']['detailed_rubrics']['rubrics'][0]['atoms'][0]
    if alternative:
        atom['contract']['evidence_any_of'] = [[{'kind': 'state'}], [{'kind': kind}]]
    else:
        atom['contract']['evidence'].append({'kind': kind})
    assert project_native_evidence_material(value) is value


@pytest.mark.parametrize('path,value', [
    (('plan.json', 'insertions'), [{'code': 'injected'}]),
    (('interventions.json',), [{'code': 'injected'}]),
    (('request.json', 'atomic_plugin'), {'active': True}),
    (('plan.json', 'scenarios', 0, 'prepare_js'), 'window.state=1'),
    (('plan.json', 'scenarios', 0, 'depends_on'), ['setup']),
    (('plan.json', 'scenarios', 0, 'atomic_checks', 0, 'action_response'), {'pending_snapshot': {}}),
    (('runtime.json', 0, 'preparation', 'validated'), False),
    (('runtime.json', 0, 'preparation', 'expression'), 'window.state=1'),
    (('runtime.json', 0, 'plugin_preparation'), {'invoked': True}),
    (('runtime.json', 0, 'errors'), ['failure']),
    (('runtime.json', 0, 'console_errors'), ['failure']),
    (('runtime_observation_blocks',), {'foreign': True}),
])
def test_native_projection_keeps_existing_injection_and_identity_guards(path, value):
    original = native()
    current = original
    for key in path[:-1]:
        current = current[key]
    current[path[-1]] = value
    assert project_native_evidence_material(original) is original


def test_target_snapshot_is_exact_selected_atom_not_its_neighbor():
    value = native()
    scene = value['plan.json']['scenarios'][0]
    check = scene['atomic_checks'][0]
    scoped = scope_atomic_judgment_material(value, scene['id'], check['atom_id'], check['case_id'])
    expected = value['request.json']['rubric_specification']['detailed_rubrics']['rubrics'][0]['atoms'][0]
    target = scoped['judgment_atomic_scope']
    assert target['atom_snapshot'] == expected and target['atom_snapshot'] is not expected
    assert target['atom_snapshot_sha256'] == hashlib.sha256(json.dumps(
        expected, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    assert scoped['request.json'] == value['request.json']


def test_direct_blocks_preserve_literals_types_events_clocks_and_collision_markers():
    samples = [{'sample_index': i, 't_ms': i + 0.123456789012345,
                'state': {'a.b': i, 'a': {'b': -0.0}, 'nullable': [None, True, 1, 1.0][i % 4]},
                'capture': {'clock': 1794212355747.0 + i / 16},
                'literal': {'$arena_observation_blocks': 0, '$arena_observation_blocks_': 1},
                'errors': {}, 'constant': 'exact common observation metadata ' * 8} for i in range(140)]
    events = [{'state': {'food': 17, 'leg': 3}, 'capture': {'host_end': 123.987654321},
               'screenshot': 'original.png'}]
    original = {'runtime.json': [{'events': events, 'samples': samples, 'actions': [
        {'input_edges': [{'key': 'Enter', 'kind': 'keydown'}], 'condition_wait': {'checks': samples}}]}]}
    before = deepcopy(original)
    compact = _compact_readable_runtime(original)
    assert original == before
    assert compact['runtime.json'][0]['events'] == events
    meta = compact['runtime_observation_blocks']
    assert meta['reference_key'] not in ('$arena_observation_blocks', '$arena_observation_blocks_')
    assert json.dumps(expand(compact)) == json.dumps(original['runtime.json'])
    assert 'number_prefix' not in json.dumps(meta) and 'record_schemas' not in json.dumps(meta)
    assert _compact_readable_runtime(compact) is compact


@pytest.mark.parametrize('compressible', [False, True])
def test_single_atom_never_falls_back_to_pooling_event_states(compressible):
    from app.services.scene_payload import compact_judgment_material
    events = [{'state': {'geometry': {'points': list(range(1000))}},
               'capture': {'wall_time_ms': 1794212355747.0}, 'screenshot': f'{i}.png'} for i in range(20)]
    samples = ([{'i': i, 'constant': 'repeated acquisition metadata ' * 20} for i in range(100)]
               if compressible else [{'i': 1}])
    original = {'judgment_atomic_scope': {'atom_id': 'a', 'case_id': 'case-1'},
                'source_files': {'index.html': 'full required original source'},
                'runtime.json': [{'id': 's', 'events': events, 'samples': samples}]}
    compact = compact_judgment_material(original)
    assert compact['runtime.json'][0]['events'] == events
    assert compact['source_files'] == original['source_files']
    assert 'runtime_value_pool' not in compact and 'runtime_row_tables' not in compact
    assert json.dumps(expand(compact)) == json.dumps(original['runtime.json'])


def test_event_labels_use_original_indices_not_action_indices_and_keep_every_field():
    original = {'runtime.json': [
        {'id': 'first', 'events': [
            {'kind': 'original', '$arena_event_index': 'original data', 'state': {'food': 12}},
            {'kind': 'prepared', '$arena_event_index_': None, 'state': {'food': 12}},
            {'action_index': 0, 'state': {'food': 7}, 'screenshot': 'third.png'},
            {'action_index': 1, 'state': {'food': 7}, 'screenshot': 'fourth.png'}]},
        {'id': 'second', 'events': [{'kind': 'original', 'state': {'food': 20}}]},
    ]}
    before = deepcopy(original)
    labeled = label_judgment_events(original)
    label = labeled['runtime_event_indices']['label_key']
    assert label == '$arena_event_index__'
    assert original == before
    for old_row, row in zip(original['runtime.json'], labeled['runtime.json'], strict=True):
        for index, (old, event) in enumerate(zip(old_row['events'], row['events'], strict=True)):
            assert event[label] == index
            assert json.dumps({key: value for key, value in event.items() if key != label}) == json.dumps(old)
    assert labeled['runtime.json'][0]['events'][2][label] == 2
    assert labeled['runtime.json'][1]['events'][0][label] == 0
    assert label_judgment_events(labeled) is labeled


def test_event_labels_compose_with_lossless_sample_blocks():
    original = {'runtime.json': [{'events': [{'state': {'food': 7}}],
                                 'samples': [{'t_ms': i, 'state': {'food': 7},
                                              'metadata': 'same original metadata ' * 20}
                                             for i in range(200)]}]}
    labeled = label_judgment_events(_compact_readable_runtime(original))
    restored = expand(labeled)
    label = labeled['runtime_event_indices']['label_key']
    assert restored[0]['events'][0].pop(label) == 0
    assert json.dumps(restored) == json.dumps(original['runtime.json'])


def test_judgment_history_is_dropped_only_in_the_transport_copy():
    from app.services.scene_payload import drop_judgment_history
    value = native()
    value['request.json']['rubric_specification']['input']['history'] = [
        {"checkpoint": 1, "task_prompt": "round one prompt", "rubrics": []},
        {"checkpoint": 2, "task_prompt": "round two prompt", "rubrics": []}]
    before = deepcopy(value)
    dropped = drop_judgment_history(value)
    assert value == before                                            # frozen input untouched
    assert dropped['request.json']['rubric_specification']['input']['history'] == []
    assert dropped['judgment_history_omitted']['rounds'] == [1, 2]
    # Nothing to drop -> the same object comes back, so callers can skip the work.
    # No history at all -> the same object comes back, so callers can skip the work.
    clean = native()
    clean['request.json']['rubric_specification']['input']['history'] = []
    assert drop_judgment_history(clean) is clean


def test_index_ranges_state_the_original_bounds_per_scenario():
    original = {'runtime.json': [
        {'id': 'ready', 'events': [{'state': {}}, {'state': {}}], 'samples': [{'t_ms': i} for i in range(36)]},
        {'id': 'play', 'events': [{'state': {}}], 'samples': []},
        {'id': 'silent', 'events': [{'state': {}}]},
    ]}
    before = deepcopy(original)
    labeled = label_judgment_events(original)
    ranges = labeled['runtime_event_indices']['scenario_index_ranges']
    assert ranges == [{'scenario_id': 'ready', 'events': 2, 'samples': 36},
                      {'scenario_id': 'play', 'events': 1, 'samples': 0},
                      {'scenario_id': 'silent', 'events': 1, 'samples': None}]
    assert original == before
    assert labeled['runtime.json'][0]['samples'] == before['runtime.json'][0]['samples']
    assert 'below that scenario' in labeled['runtime_event_indices']['notice']


def test_index_ranges_read_table_encoded_sample_counts():
    samples = [{'t_ms': i} for i in range(100)]
    original = {'runtime.json': [{'id': 's', 'events': [{'state': {}}],
                                  'samples': {'$arena_sample_table': 0}}],
                'runtime_sample_tables': {'reference_key': '$arena_sample_table',
                                          'tables': [{'schemas': [['t_ms']],
                                                      'records': [[0, [0]] for _ in samples],
                                                      'values': []}]}}
    labeled = label_judgment_events(original)
    assert labeled['runtime_event_indices']['scenario_index_ranges'] == [
        {'scenario_id': 's', 'events': 1, 'samples': 100}]
    assert labeled['runtime.json'][0]['samples'] == {'$arena_sample_table': 0}

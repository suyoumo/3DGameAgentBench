import copy
import json

from app.services.scene_payload import compact_judgment_material, scope_judgment_material


def expand(material):
    pool = material.get('runtime_value_pool')
    key = pool['reference_key'] if pool else None
    def decode(value):
        if isinstance(value, dict):
            if pool and set(value) == {key}:
                return decode(pool['values'][value[key]])
            return {k: decode(v) for k, v in value.items()}
        if isinstance(value, list):
            return [decode(v) for v in value]
        return value
    runtime = decode(material['runtime.json'])
    tables = material.get('runtime_sample_tables')
    if tables:
        for row in runtime:
            marker = row.get('samples')
            if isinstance(marker, dict) and set(marker) == {tables['reference_key']}:
                table = tables['tables'][marker[tables['reference_key']]]
                row['samples'] = [dict(zip(table['schemas'][schema],
                    [table['values'][index] for index in indices]))
                    for schema, indices in table['records']]
    return runtime


def test_repeated_geometry_is_lossless_without_dropping_events_times_or_evidence_indices():
    geometry = {'meshes': [{'id': i, 'xyz': [i, 0, 0]} for i in range(100)]}
    events = [{'stage': 'action', 't_ms': i, 'state': {'phase': str(i), 'geometry': geometry},
               'screenshot': f'{i}.png'} for i in range(30)]
    original = {'runtime.json': [{'id': 's1', 'events': events, 'samples': copy.deepcopy(events)}],
                'plan.json': {'scenarios': [{'id': 's1'}]}}
    before = copy.deepcopy(original)
    compact = compact_judgment_material(original)
    assert original == before
    assert compact['plan.json'] == original['plan.json']
    assert expand(compact) == original['runtime.json']
    assert len(json.dumps(compact)) < len(json.dumps(original)) / 3


def test_reference_key_cannot_collide_with_game_data_and_nested_pools_expand_exactly():
    shared = {'$arena_runtime_ref': 2, 'data': 'x' * 3000}
    original = {'runtime.json': [{'state': {'a': shared, 'b': shared}}] * 3}
    compact = compact_judgment_material(original)
    assert compact['runtime_value_pool']['reference_key'] != '$arena_runtime_ref'
    assert expand(compact) == original['runtime.json']


def test_small_or_nonrepeated_payload_is_unchanged():
    for material in [{}, {'runtime.json': []}, {'runtime.json': [{'data': 'a' * 3000}]},
                     {'runtime.json': [{'a': 1}] * 5}]:
        assert compact_judgment_material(material) is material


def test_plan_projection_keeps_transitive_prerequisites_and_all_frozen_contracts():
    plan = {'insertions': [{'code': 'original bridge'}], 'scenarios': [
        {'id': 'setup', 'depends_on': []}, {'id': 'middle', 'depends_on': ['setup']},
        {'id': 'target', 'depends_on': ['middle'], 'atomic_checks': ['unchanged']},
        {'id': 'other', 'depends_on': []}]}
    original = {'plan.json': plan, 'request.json': {'rubric_specification': 'complete'},
                'runtime.json': [{'id': s['id'], 'events': [1, 2, 3]} for s in plan['scenarios']]}
    before = copy.deepcopy(original)
    scoped = scope_judgment_material(original, ['target'])
    assert original == before
    assert scoped['plan.json']['scenarios'] == plan['scenarios'][:3]
    assert scoped['plan.json']['insertions'] == plan['insertions']
    assert scoped['request.json'] == original['request.json']
    assert scoped['runtime.json'] == [original['runtime.json'][2]]


def test_sample_table_preserves_missing_null_exact_times_errors_and_literal_markers():
    samples = []
    for i in range(1000):
        sample = {'t_ms': i + 0.1234567890123, 'state': {}, 'read_errors': {'phase': 'accessor_not_read'},
                  'capture': {'scope': 'whole_collection_not_individual_frame', 'bounds': [123.25, 456.75]},
                  'literal': {'$arena_runtime_ref': 0, '$arena_sample_table': 0},
                  'numeric': [1, 1.0, True, None], 'source': 'page_raf_readonly_data_v1'}
        if i % 2:
            sample['optional'] = None
        samples.append(sample)
    geometry = {'points': list(range(500))}
    original = {'runtime.json': [{'id': 's', 'samples': samples,
                'events': [{'state': geometry, 'screenshot': 'a.png'}, {'state': geometry}]}]}
    before = copy.deepcopy(original)
    compact = compact_judgment_material(original)
    assert 'runtime_sample_tables' in compact and 'runtime_value_pool' in compact
    assert compact['runtime_sample_tables']['reference_key'] != '$arena_sample_table'
    restored = expand(json.loads(json.dumps(compact)))
    assert json.dumps(restored) == json.dumps(original['runtime.json'])
    assert original == before
    assert len(json.dumps(compact)) < len(json.dumps(original)) / 2
    assert compact_judgment_material(compact) is compact


def test_existing_transport_metadata_is_literal_and_never_overwritten():
    for field in ['runtime_sample_tables', 'runtime_value_pool']:
        material = {'runtime.json': [{'samples': [{'state': 'x' * 500}] * 10}], field: {'literal': 42}}
        assert compact_judgment_material(material) is material


def test_samples_with_non_object_entries_or_unprofitable_tables_remain_literal():
    material = {'runtime.json': [{'samples': [None, {'x': 1}]}, {'samples': [{'x': 1}]}]}
    assert compact_judgment_material(material) is material

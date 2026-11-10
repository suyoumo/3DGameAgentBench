import copy
import json

from app.services.scene_payload import compact_judgment_material, scope_judgment_material


def expand(material):
    blocks = material.get('runtime_observation_blocks')
    def decode_blocks(value):
        if isinstance(value, dict):
            if blocks and set(value) == {blocks['reference_key']}:
                table = blocks['tables'][value[blocks['reference_key']]]
                rows = []
                def leaves(obj, path=()):
                    if isinstance(obj, dict) and obj:
                        return {p: v for key, child in obj.items() for p, v in leaves(child, (*path, key)).items()}
                    return {path: obj}
                for block in table['blocks']:
                    assert block['rows_inclusive'] == [len(rows), len(rows) + len(block['rows']) - 1]
                    for encoded_row in block['rows']:
                        if blocks['encoding'] == 'literal_numeric_rows_with_fixed_fields_v2':
                            assert encoded_row['row_index'] == len(rows)
                            values = encoded_row['values']
                        else:
                            values = encoded_row
                        fields = leaves(block['fixed'])
                        fields.update(zip(map(tuple, block['columns']), values, strict=True))
                        row = {}
                        for path in block['field_order']:
                            if not path:
                                row = fields[()]
                                continue
                            target = row
                            for key in path[:-1]:
                                target = target.setdefault(key, {})
                            target[path[-1]] = fields[tuple(path)]
                        rows.append(row)
                assert len(rows) == table['row_count']
                return rows
            return {key: decode_blocks(child) for key, child in value.items()}
        if isinstance(value, list):
            return [decode_blocks(child) for child in value]
        return value
    tables = material.get('runtime_row_tables')
    def row_fields(value, path=()):
        if isinstance(value, dict) and value:
            return {key: item for name, child in value.items()
                    for key, item in row_fields(child, (*path, name)).items()}
        return {path: value}
    def table_rows(table):
        columns = []
        for vector in table['vectors']:
            values = (vector['values'] if 'values' in vector else
                      [json.loads(vector['number_prefix'] + suffix) for suffix in vector['suffixes']])
            columns.append([values[i] for i in vector['indices']] if 'indices' in vector else values)
        rows, seen = [], {}
        for schema_index in table['record_schemas']:
            row_index = seen.get(schema_index, 0)
            seen[schema_index] = row_index + 1
            schema = table['schemas'][schema_index]
            fields = row_fields(schema['fixed'])
            for path, index in zip(schema['columns'], schema['vector_indices'], strict=True):
                fields[tuple(path)] = columns[index][row_index]
            row = {}
            for path in schema['field_order']:
                if not path:
                    row = fields[()]
                    continue
                current = row
                for name in path[:-1]:
                    current = current.setdefault(name, {})
                current[path[-1]] = fields[tuple(path)]
            rows.append(row)
        return rows
    decoded = [table_rows(table) for table in tables['tables']] if tables else []
    def decode_rows(value):
        if isinstance(value, dict):
            if tables and set(value) == {tables['reference_key']}:
                reference = value[tables['reference_key']]
                return copy.deepcopy(decoded[reference] if isinstance(reference, int)
                                     else decoded[reference[0]][reference[1]])
            return {key: decode_rows(child) for key, child in value.items()}
        if isinstance(value, list):
            return [decode_rows(child) for child in value]
        return value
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
    runtime = decode(decode_rows(decode_blocks(material['runtime.json'])))
    legacy_tables = material.get('runtime_sample_tables')
    if legacy_tables:
        for row in runtime:
            marker = row.get('samples')
            if isinstance(marker, dict) and set(marker) == {legacy_tables['reference_key']}:
                table = legacy_tables['tables'][marker[legacy_tables['reference_key']]]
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
    assert 'runtime_sample_tables' in compact or 'runtime_row_tables' in compact
    if 'runtime_sample_tables' in compact:
        assert compact['runtime_sample_tables']['reference_key'] != '$arena_sample_table'
    restored = expand(json.loads(json.dumps(compact)))
    assert json.dumps(restored) == json.dumps(original['runtime.json'])
    assert original == before
    assert len(json.dumps(compact)) < len(json.dumps(original)) / 2
    assert compact_judgment_material(compact) is compact


def test_existing_transport_metadata_is_literal_and_never_overwritten():
    for field in ['runtime_sample_tables', 'runtime_value_pool', 'runtime_row_tables']:
        material = {'runtime.json': [{'samples': [{'state': 'x' * 500}] * 10}], field: {'literal': 42}}
        assert compact_judgment_material(material) is material


def test_samples_with_non_object_entries_or_unprofitable_tables_remain_literal():
    material = {'runtime.json': [{'samples': [None, {'x': 1}]}, {'samples': [{'x': 1}]}]}
    assert compact_judgment_material(material) is material


def test_named_runtime_columns_preserve_types_path_collisions_and_nested_key_order():
    samples = []
    for i in range(600):
        state = {'a.b': i, 'a': {'b': -0.0, '': {'nested': []}},
                 'precise': 0.123456789012345 + i / 7, 'same_clock': 0.123456789012345 + i / 7,
                 'literal': {'$arena_rows': [0, 1], '$arena_rows_': 0},
                 'types': [1, 1.0, True, False, None, {}, [], {'nullable': None}],
                 'text': 'captured text ' * (1 + i % 3)}
        if i % 2:
            state['optional_field'] = None
        samples.append({'sample_index': i, 'state': state, 'empty': {},
                        'wall_time_ms': 1794212355747.0 + i / 16,
                        'read_errors': {} if i % 3 else {'a': 'accessor_not_read'}})
    original = {'runtime.json': [{'id': 's', 'samples': samples}],
                'request.json': {'rubric_specification': {'keep_all': True}},
                'source_files': {'game.js': 'exact code'}, 'plan.json': {'scenarios': []}}
    before = copy.deepcopy(original)
    compact = compact_judgment_material(original)
    metadata = compact['runtime_row_tables']
    assert metadata['encoding'] == 'lossless_named_columns_v1'
    assert metadata['reference_key'] not in ('$arena_rows', '$arena_rows_')
    assert any('number_prefix' in vector for table in metadata['tables'] for vector in table['vectors'])
    assert any('indices' in vector for table in metadata['tables'] for vector in table['vectors'])
    restored = expand(json.loads(json.dumps(compact, ensure_ascii=False)))
    assert json.dumps(restored, ensure_ascii=False) == json.dumps(original['runtime.json'], ensure_ascii=False)
    assert original == before
    for key in ('request.json', 'source_files', 'plan.json'):
        assert compact[key] == original[key]
    assert compact_judgment_material(compact) is compact


def test_long_wait_checks_and_event_state_keep_all_input_edges_and_screenshots():
    checks = [{'satisfied': i == 799, 'capture': {
        'host_start': {'monotonic_ms': 40000.25 + i / 16, 'wall_time_ms': 1794212355747.0 + i / 16},
        'host_end': {'monotonic_ms': 40001.75 + i / 16, 'wall_time_ms': 1794212355748.5 + i / 16}}}
        for i in range(800)]
    events = [{'event_index': i, 'screenshot': f'screenshots/s_{i}.png',
               'state': {'clock': i + 0.123456789012345, 'dom': {'text': 'long repeated captured text ' * 25}},
               'capture': copy.deepcopy(checks[i]['capture'])} for i in range(40)]
    action = {'kind': 'key', 'key': 'ArrowUp', 'input_edges': [
        {'event': 'keydown', 't_ms': 123.125}, {'event': 'keyup', 't_ms': 345.875}],
        'condition_wait': {'checks': checks, 'status': 'satisfied'}}
    original = {'runtime.json': [{'id': 's', 'events': events, 'actions': [action]}]}
    compact = compact_judgment_material(original)
    assert 'runtime_row_tables' in compact
    observed = compact['runtime.json'][0]
    assert observed['actions'][0]['input_edges'] == action['input_edges']
    assert [(event['event_index'], event['screenshot']) for event in observed['events']] == [
        (event['event_index'], event['screenshot']) for event in events]
    assert json.dumps(expand(compact)) == json.dumps(original['runtime.json'])
    assert len(json.dumps(compact)) < len(json.dumps(original)) / 2


def test_named_columns_preserve_alternating_integer_float_boolean_and_null():
    from app.services.scene_payload import _compact_runtime_rows
    samples = [{'typed': value, 'clock': i, 'literal': {'value': [0, 1]}, 'padding': 'constant ' * 30}
               for i, value in enumerate([1, 1.0, True, None, -0.0, 0, False, 1e-100] * 100)]
    original = {'runtime.json': [{'samples': samples}]}
    compact = _compact_runtime_rows(original)
    assert json.dumps(expand(compact)) == json.dumps(original['runtime.json'])
    assert 'runtime_row_tables' in compact

import copy
import json

from app.services.scene_payload import (_array_object_vector, _compact_runtime_rows,
                                          compact_judgment_material, scope_judgment_material)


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
                        if blocks['encoding'] in ('literal_numeric_rows_with_fixed_fields_v2',
                                                  'literal_numeric_rows_with_fixed_fields_v3'):
                            assert encoded_row['row_index'] == len(rows)
                            values = encoded_row['values']
                        else:
                            values = encoded_row
                        fields = {} if blocks['encoding'].endswith('_v3') else leaves(block['fixed'])
                        fields.update(zip(map(tuple, block['columns']), values, strict=True))
                        if blocks['encoding'].endswith('_v3'):
                            for path in block['field_order']:
                                if tuple(path) not in fields:
                                    value = block['fixed']
                                    for key in path:
                                        value = value[str(key)]
                                    fields[tuple(path)] = value
                        row = {}
                        for path in block['field_order']:
                            if not path:
                                row = fields[()]
                                continue
                            target = row
                            for key, next_key in zip(path[:-1], path[1:]):
                                empty = [] if type(next_key) is int else {}
                                if isinstance(target, list):
                                    if key == len(target):
                                        target.append(empty)
                                    target = target[key]
                                else:
                                    target = target.setdefault(key, empty)
                            if isinstance(target, list) and path[-1] == len(target):
                                target.append(fields[tuple(path)])
                            else:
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


def test_atomic_object_array_samples_share_fields_without_pooling_observations():
    samples = [{
        'stage': 'sample', 'action_index': i // 9, 't_ms': i * 1000.123456789,
        'state': {'phase': 'sailing', 'boats': [{
            'id': name, 'name': name.title(), 'x': i / 7 + j, 'z': i / 11 - j,
            'speed': i / 13, 'headingDeg': i / 17, 'tack': 'starboard',
            'nextMark': 0, 'marksRounded': 0, 'wrongSideCount': 0,
            'stalled': False, 'stallTime': 0, 'sailed': i / 19,
            'distanceToNext': 400 - i / 23, 'finished': False, 'finishTime': None,
        } for j, name in enumerate(('GALE', 'SQUALL', 'BREEZE'))]},
        'capture': {'host_start': 1794320081764.677 + i / 16},
    } for i in range(359)]
    original = {'judgment_atomic_scope': {'atom_id': 'a', 'case_id': 'default'},
                'source_files': {'index.html': 'complete custom implementation'},
                'runtime.json': [{'events': [copy.deepcopy(samples[0])], 'samples': samples,
                                  'actions': [{'input_edges': [{'kind': 'keydown'}]}]}]}
    before = copy.deepcopy(original)
    compact = compact_judgment_material(original)
    metadata = compact['runtime_observation_blocks']
    assert metadata['encoding'] == 'literal_numeric_rows_with_fixed_fields_v3'
    assert ['state', 'boats', 0, 'x'] in metadata['tables'][0]['blocks'][0]['columns']
    assert metadata['tables'][0]['blocks'][0]['fixed']['state']['boats']['0']['id'] == 'GALE'
    restored = expand(json.loads(json.dumps(compact)))
    assert json.dumps(restored) == json.dumps(original['runtime.json'])
    assert original == before
    assert compact['source_files'] == original['source_files']
    assert compact['runtime.json'][0]['events'] == original['runtime.json'][0]['events']
    assert compact['runtime.json'][0]['actions'] == original['runtime.json'][0]['actions']
    assert not any(key in compact for key in ('runtime_value_pool', 'runtime_row_tables'))
    assert len(json.dumps(compact)) < len(json.dumps(original)) * 0.65


def test_indexed_sample_columns_restore_array_shapes_literal_keys_order_and_types():
    from app.services.scene_payload import _compact_readable_runtime
    samples = []
    typed = [None, 1, 1.0, True, False, -0.0, 5e-324, 10**70]
    for i in range(257):
        entities = [{
            'id': f'entity-{(j + i // 8) % 3}', '0': {'': typed[i % len(typed)]},
            'position': [{'axis': 'x', 'value': i / 7}, {}, {'axis': 'y', 'value': -0.0}],
            'literal_array': [1, 1.0, True, None, {}, []],
            'unchanged': 'recorded metadata ' * 8,
        } for j in range(3 if i < 192 else 2)]
        if 64 <= i < 128:
            entities[1]['optional'] = None
        samples.append({
            'row_index': 'original field', 'values': {'literal': i},
            'state': {'entities': entities, '0': {'entities': []}, 'empty_records': [{}, {}]},
            'literal': {'$arena_observation_blocks': 0, 'a.b': {}, '': []},
            'clock': 1794320081764.677 + i / 16,
        })
    original = {'runtime.json': [{'samples': samples, 'events': [copy.deepcopy(samples[20])],
                                 'actions': [{'condition_wait': {'checks': copy.deepcopy(samples[:70])}}]}]}
    before = copy.deepcopy(original)
    compact = _compact_readable_runtime(original)
    metadata = compact['runtime_observation_blocks']
    assert metadata['encoding'].endswith('_v3')
    assert metadata['reference_key'] != '$arena_observation_blocks'
    for table in metadata['tables']:
        assert [row['row_index'] for block in table['blocks'] for row in block['rows']] == list(range(table['row_count']))
    assert json.dumps(expand(json.loads(json.dumps(compact)))) == json.dumps(original['runtime.json'])
    assert json.dumps(original) == json.dumps(before)
    assert compact['runtime.json'][0]['events'] == original['runtime.json'][0]['events']
    assert _compact_readable_runtime(compact) is compact


def test_identical_record_arrays_keep_the_smaller_literal_array_encoding():
    from app.services.scene_payload import _compact_readable_runtime
    original = {'runtime.json': [{'samples': [
        {'i': i, 'records': [{'id': str(j), 'name': 'exact recorded name'} for j in range(100)]}
        for i in range(128)]}]}
    compact = _compact_readable_runtime(original)
    assert compact['runtime_observation_blocks']['encoding'].endswith('_v2')
    assert json.dumps(expand(compact)) == json.dumps(original['runtime.json'])


def _decode_array_object_vector(vector):
    columns = vector['array_object_columns']
    values = [
        [{key: column['value'] if 'value' in column else column['values'][row]
          for key, column in zip(columns['keys'], slot, strict=True)}
         for slot in columns['array_slots']]
        for row in range(columns['row_count'])
    ]
    return [values[index] for index in vector['indices']] if 'indices' in vector else values


def test_array_object_columns_preserve_shape_order_keys_and_negative_zero():
    values = [
        [{'id': 'A', 'distance': position, 'z': -0.0 if position % 2 else 0.0},
         {'id': 'B', 'distance': None, 'z': 2.0}]
        for position in range(8)
    ]
    vector = _array_object_vector(values, json.dumps)
    assert json.dumps(_decode_array_object_vector(vector)) == json.dumps(values)
    # Different key order or shape must fall back to the existing encoding.
    assert _array_object_vector([[{'x': 1, 'y': 2}], [{'y': 2, 'x': 1}]], json.dumps) is None
    assert _array_object_vector([[{'x': 1}], []], json.dumps) is None


def test_runtime_rows_use_array_columns_only_when_shorter_and_stay_lossless():
    rows = [
        [{'long_repeated_field_name': 'horse', 'position': position + 0.123456789,
          'steady_field': ['same value'] * 5}]
        for position in range(10)
    ]
    expected = rows * 18
    material = {'runtime.json': [{'samples': [{'actors': actors} for actors in expected]}]}
    compact = _compact_runtime_rows(material)
    assert material == {'runtime.json': [{'samples': [{'actors': actors} for actors in expected]}]}
    assert len(json.dumps(compact)) < len(json.dumps(material))
    table, = compact['runtime_row_tables']['tables']
    vector, = [v for v in table['vectors'] if 'array_object_columns' in v]
    assert 'indices' in vector
    assert json.dumps(_decode_array_object_vector(vector)) == json.dumps(expected)

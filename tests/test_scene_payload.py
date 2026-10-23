import copy
import json

from app.services.scene_payload import compact_judgment_material, scope_judgment_material


def expand(material):
    pool = material['runtime_value_pool']
    key = pool['reference_key']
    def decode(value):
        if isinstance(value, dict):
            if set(value) == {key}:
                return decode(pool['values'][value[key]])
            return {k: decode(v) for k, v in value.items()}
        if isinstance(value, list):
            return [decode(v) for v in value]
        return value
    return decode(material['runtime.json'])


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

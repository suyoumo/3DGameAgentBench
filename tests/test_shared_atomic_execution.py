import copy
from pathlib import Path
import runpy

import pytest

from app.services.atomic_scene import aggregate_atomic
from app.services.scene_advisory import safe_subplan, validate_scene_audit
from app.services.scene_harness import InvalidAttempt, Plan


fixtures = runpy.run_path(str(Path(__file__).with_name('test_atomic_scene.py')))


def shared_spec_and_plan():
    spec = fixtures['specification'](visual=True)
    first = spec['detailed_rubrics']['rubrics'][0]
    second = copy.deepcopy(first)
    second.update(criterion_id='C2', atoms=[first['atoms'].pop()],
                  requirements=[first['requirements'].pop()])
    second['atoms'][0].update(id='C2.a1', requirement_id='C2.q1')
    second['requirements'][0]['id'] = 'C2.q1'
    second['atoms'][0]['source_refs'][0]['criterion_id'] = 'C2'
    spec['detailed_rubrics']['rubrics'].append(second)
    spec['input']['rubrics'].append({**spec['input']['rubrics'][0], 'id': 'C2'})
    spec['semantic_review']['rubrics'].append({'criterion_id': 'C2', 'issues': []})
    raw = fixtures['candidate'](spec)
    raw['scenarios'][0]['atomic_checks'][1]['criterion_id'] = 'C2'
    return spec, raw


def test_one_native_scene_returns_independent_results_to_its_two_frozen_parents():
    spec, raw = shared_spec_and_plan()
    plan = Plan.model_validate(raw)
    plan.check_coverage(fixtures['criteria'](spec), spec)
    verdict = fixtures['verdict'](spec)
    verdict['scenarios'][0]['checks'][0]['status'] = 'FAIL'
    verdict['scenarios'][0]['checks'][0]['failure_evidence'] = fixtures['failure_evidence'](spec)
    rows = aggregate_atomic(plan, verdict, fixtures['criteria'](spec), spec, fixtures['records']())
    assert [(r['criterion_id'], r['scene_status']) for r in rows] == [('C1', 'FAIL'), ('C2', 'PASS')]
    assert [r['diagnostics'][0]['atom_id'] for r in rows] == ['C1.a1', 'C2.a1']
    assert all(r['diagnostics'][0]['evidence_refs'][0]['scenario_id'] == 'shot' for r in rows)
    assert len(plan.scenarios) == 1


@pytest.mark.parametrize('defect', ['implicit_other_parent', 'false_owner', 'unused_primary', 'duplicate'])
def test_shared_execution_cannot_change_ownership_or_coverage(defect):
    spec, raw = shared_spec_and_plan()
    scene = raw['scenarios'][0]
    if defect == 'implicit_other_parent':
        scene['atomic_checks'][1].pop('criterion_id')
    elif defect == 'false_owner':
        scene['atomic_checks'][1]['criterion_id'] = 'invented'
    elif defect == 'unused_primary':
        scene['atomic_checks'][0]['criterion_id'] = 'C1'
        scene['criterion_id'] = 'invented'
    else:
        scene['atomic_checks'].append(copy.deepcopy(scene['atomic_checks'][1]))
    with pytest.raises(InvalidAttempt):
        Plan.model_validate(raw).check_coverage(fixtures['criteria'](spec), spec)


def test_withheld_shared_scene_keeps_both_parent_denominators():
    spec, raw = shared_spec_and_plan()
    spec['assurance_mode'] = 'advisory_audit'
    plan = Plan.model_validate(raw)
    audit = validate_scene_audit({'checked_scenario_ids': ['shot'], 'bridge_safety': 'inert',
        'bridge_reason': 'Original source checked.', 'issues': [{'kind': 'adapter',
        'scenario_ids': ['shot'], 'reason': 'Native trigger was not established.'}]}, plan)
    safe, blocked = safe_subplan(plan, audit)
    safe.check_coverage(fixtures['criteria'](spec), spec, blocked_cases=blocked)
    assert [row['criterion_id'] for row in blocked] == ['C1', 'C2']
    results = aggregate_atomic(safe, {'valid': True, 'scenarios': []},
        fixtures['criteria'](spec), spec, [], blocked_cases=blocked)
    assert len(results) == 2
    assert all(r['diagnostics'][0]['status'] == 'BLOCKED_ADAPTER' for r in results)


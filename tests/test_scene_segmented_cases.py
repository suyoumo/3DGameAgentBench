"""Segmented cases (evaluation policy segmented_cases): a frozen case whose contract enumerates
independent instances or trials is split into segments, each owned by its own scenario, and the host
AND-fuses the segments' verdicts. Off by default: without the policy nothing changes.
"""
import asyncio
import copy
import json
from pathlib import Path
import runpy

import pytest

from app.services import evaluation_policy, model_call_retry
from app.services import scene_targeted_repair as targeted
from app.services.atomic_scene import aggregate_atomic, fuse_segment_statuses
from app.services.scene_advisory import safe_subplan, validate_scene_audit
from app.services.scene_harness import (
    POLICY_SEGMENTED_CASES_RULES, InvalidAttempt, Plan, execute_plan, plan_schema_for_request,
    validate_plan_segments,
)
from app.services.scene_repeat import fusion_repeat_judgments

repair = runpy.run_path(str(Path(__file__).with_name('test_scene_targeted_repair.py')))
fixtures = repair['fixtures']
review_of, runtime_for, run = repair['review_of'], repair['runtime_for'], repair['run']
verdict_for_plan = repair['verdict_for_plan']


@pytest.fixture
def game(tmp_path):
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('<html><body>original</body></html>')
    return source


@pytest.fixture(autouse=True)
def no_real_waits(monkeypatch):
    async def sleep(seconds):
        raise AssertionError(f'unexpected wait of {seconds}s')
    monkeypatch.setattr(model_call_retry, '_sleep', sleep)


def spec_of(cases=('each of three races', 'a single lap', 'a later lap')):
    spec = fixtures['specification'](cases=list(cases))
    review = spec.pop('semantic_review')
    spec.update(assurance_mode='advisory_audit', semantic_audit=review,
                joint_audit={'checked_original_ids': ['C1'], 'checked_parent_ids': ['C1'],
                             'issues': [], 'semantic_audit': review})
    return spec


def scene(sid, *checks, **changes):
    return {'id': sid, 'criterion_id': 'C1', 'goal': 'ready weapon', 'tests': 'shoot',
            'forbidden': ['assign projectile count'], 'source_evidence': ['index.html:1'],
            'actions': [{'kind': 'click'}], 'atomic_checks': list(checks), **changes}


def check(case, index=None, count=3, **changes):
    row = {'atom_id': 'C1.a1', 'case_id': case}
    if index is not None:
        row['segment'] = {'index': index, 'count': count, 'covers': f'race {index} of {count}'}
    return {**row, **changes}


def raw_plan():
    """case-1 (three races) has one segment per race scene; case-2 shares race-1; case-3 runs last."""
    return {'summary': 'segmented', 'scenarios': [
        scene('race-1', check('case-1', 1), check('case-2')), scene('race-2', check('case-1', 2)),
        scene('race-3', check('case-1', 3)), scene('later', check('case-3'))]}


def two_segment_plan():
    return Plan.model_validate({'summary': 'two runs', 'scenarios': [
        scene('first', check('case-1', 1, 2), check('case-2')), scene('second', check('case-1', 2, 2))]})


def segmented_policy(enabled=True):
    policy = evaluation_policy.bindable(evaluation_policy.resolve('T017'))
    assert policy['settings']['segmented_cases'] is True and policy['settings']['withhold_scope'] == 'atom'
    policy['settings']['segmented_cases'] = enabled
    return policy


# --- the flag off: schema, serialization and plans are exactly as before ----------------------

def test_without_the_policy_the_schema_and_serialized_plans_are_unchanged():
    request = {'progress_harness': 'codex+gpt-6.1-terra'}
    plain = plan_schema_for_request(request)
    assert 'segment' not in plain['$defs']['AtomicCheck']['properties'] and 'CaseSegment' not in plain['$defs']
    assert 'CaseSegment' not in json.dumps(Plan.model_json_schema())
    off = {**request, 'evaluation_policy': {'settings': {'segmented_cases': False, 'withhold_scope': 'atom'}}}
    assert plan_schema_for_request(off) == plain
    on = plan_schema_for_request({**request, 'evaluation_policy': {'settings': {'segmented_cases': True}}})
    properties = on['$defs']['AtomicCheck']['properties']
    assert list(properties)[list(properties).index('criterion_id') + 1] == 'segment'
    assert on['$defs']['CaseSegment']['properties']['count'] == {
        'maximum': 8, 'minimum': 2, 'title': 'Count', 'type': 'integer'}
    del properties['segment'], on['$defs']['CaseSegment']
    assert on == plain
    # An unsegmented check serializes without the key; a segmented plan round-trips.
    unsegmented = Plan.model_validate({'summary': 's', 'scenarios': [
        scene('race-1', check('case-1'), check('case-2', segment=None))]})
    for dump in (unsegmented.model_dump(), unsegmented.model_dump(mode='json')):
        assert all('segment' not in c for c in dump['scenarios'][0]['atomic_checks'])
    dump = Plan.model_validate(raw_plan()).model_dump()
    assert dump['scenarios'][1]['atomic_checks'][0]['segment'] == {'index': 2, 'count': 3, 'covers': 'race 2 of 3'}
    assert Plan.model_validate(dump).model_dump() == dump


@pytest.mark.parametrize('segment, message', [
    ({'index': 0, 'count': 2, 'covers': 'x'}, 'greater than or equal to 1'),
    ({'index': 1, 'count': 1, 'covers': 'x'}, 'greater than or equal to 2'),
    ({'index': 1, 'count': 9, 'covers': 'x'}, 'less than or equal to 8'),
    ({'index': 3, 'count': 2, 'covers': 'x'}, 'segment index 3 exceeds its count 2'),
    ({'index': 1, 'count': 2, 'covers': ''}, 'at least 1 character'),
    ({'index': 1, 'count': 2, 'covers': '  '}, 'must name the instances or trials'),
    ({'index': 1, 'count': 2, 'covers': 'x' * 601}, 'at most 600 characters'),
    ({'index': '1', 'count': 2, 'covers': 'x'}, 'valid integer'),
    ({'index': True, 'count': 2, 'covers': 'x'}, 'valid integer'),
    ({'index': 1.0, 'count': 2, 'covers': 'x'}, 'valid integer'),
    ({'index': 1, 'count': 2}, 'Field required'),
    ({'index': 1, 'count': 2, 'covers': 'x', 'scenario': 'race-2'}, 'Extra inputs are not permitted'),
])
def test_a_malformed_segment_is_refused_when_the_plan_is_read(segment, message):
    with pytest.raises(ValueError, match=message):
        Plan.model_validate({'summary': 's', 'scenarios': [scene('race-1', check('case-1', segment=segment))]})


def test_segments_need_the_policy_and_the_atom_withhold_scope(tmp_path):
    plan = Plan.model_validate(raw_plan())
    validate_plan_segments(plan, True, 'atom')
    for enabled in (False, None):
        with pytest.raises(InvalidAttempt, match=r'race-1/C1\.a1/case-1, race-2/C1\.a1/case-1, '
                                                 r'race-3/C1\.a1/case-1: atomic_checks\[\]\.segment is unavailable'):
            validate_plan_segments(plan, enabled, 'atom')
    with pytest.raises(InvalidAttempt, match='segmented cases require the atom withhold scope'):
        validate_plan_segments(plan, True, 'scenario')
    validate_plan_segments(Plan.model_validate({'summary': 's', 'scenarios': [scene('a', check('case-1'))]}),
                           False, 'scenario')
    # The executor refuses it as well, before any browser starts.
    (tmp_path / 'game').mkdir()
    with pytest.raises(InvalidAttempt, match='does not enable segmented_cases'):
        asyncio.run(execute_plan(tmp_path / 'game', 'index.html', plan, tmp_path, record_video=False))
    assert not (tmp_path / 'screenshots').exists()
    # Withholding under the scenario scope could not withhold a case without its sibling scenes.
    audit = validate_scene_audit(review_of([s.id for s in plan.scenarios]), plan)
    with pytest.raises(ValueError, match='segmented cases require the atom withhold scope'):
        safe_subplan(plan, audit)


# --- coverage ---------------------------------------------------------------------------------

def test_a_complete_segment_partition_is_accepted():
    spec = spec_of()
    Plan.model_validate(raw_plan()).check_coverage(fixtures['criteria'](spec), spec)


def _two_in_one_scene(raw):
    third = raw['scenarios'].pop(2)
    raw['scenarios'][1]['atomic_checks'] += third['atomic_checks']


def _differing_prerequisites(raw):
    for scenario in raw['scenarios'][1:3]:
        scenario['atomic_checks'][0]['prerequisites'] = [{'atom_id': 'C1.a1', 'case_id': 'case-2'}]


@pytest.mark.parametrize('mutate, message', [
    (lambda raw: raw['scenarios'].pop(2), r'segment indexes must be exactly 1\.\.3, each once, not \[1, 2\]'),
    (lambda raw: raw['scenarios'][2]['atomic_checks'][0]['segment'].update(index=2), r'not \[1, 2, 2\]'),
    (lambda raw: raw['scenarios'][2]['atomic_checks'][0]['segment'].update(count=4), r'disagree on count: \[3, 4\]'),
    (_two_in_one_scene, 'two segments of one case in one scenario'),
    (lambda raw: raw['scenarios'][2]['atomic_checks'][0].pop('segment'),
     'needs a segment on every occurrence; an unsegmented occurrence beside segments is duplicate atom/case coverage'),
    (lambda raw: raw['scenarios'][3]['atomic_checks'][0].update(prerequisites=[{'atom_id': 'C1.a1', 'case_id': 'case-1'}]),
     r"later/\('C1.a1', 'case-3'\): prerequisites cannot reference the segmented case"),
    (_differing_prerequisites, 'every segment of a case needs identical prerequisites'),
    (lambda raw: raw['scenarios'][3].update(depends_on=['race-2']), r"later: depends_on cannot name \['race-2'\]"),
    # An unsegmented duplicate is still a duplicate.
    (lambda raw: raw['scenarios'][1]['atomic_checks'].append(check('case-2')), 'duplicate atom/case coverage'),
    (lambda raw: raw.update(unplannable=[{'atom_id': 'C1.a1', 'case_id': 'case-1', 'reason': 'no route'}]),
     'both planned and declared unplannable'),
])
def test_an_invalid_segmentation_is_refused_by_coverage(mutate, message):
    spec = spec_of()
    raw = raw_plan()
    mutate(raw)
    with pytest.raises(InvalidAttempt, match=message):
        Plan.model_validate(raw).check_coverage(fixtures['criteria'](spec), spec)


def test_a_host_blocked_segmented_case_cannot_also_run():
    spec = spec_of()
    ledger = [{'scenario_id': 'race-1', 'criterion_id': 'C1', 'atom_id': 'C1.a1', 'case_id': 'case-1',
               'cause': 'evaluator_error', 'reason': 'withheld'}]
    with pytest.raises(InvalidAttempt, match='host-blocked case cannot also be executed'):
        Plan.model_validate(raw_plan()).check_coverage(fixtures['criteria'](spec), spec, blocked_cases=ledger)


# --- audit validation and withholding -----------------------------------------------------------

def finding(plan, scene_id, affected=None):
    issue = {'kind': 'adapter', 'scenario_ids': [scene_id], 'reason': f'{scene_id} defect'}
    if affected is not None:
        issue['affected_checks'] = [{'atom_id': 'C1.a1', 'case_id': case} for case in affected]
    return {'checked_scenario_ids': [s.id for s in plan.scenarios], 'bridge_safety': 'inert',
            'bridge_reason': 'source inspected', 'issues': [issue]}


def test_a_check_finding_may_name_any_scene_that_owns_a_segment_of_the_case():
    plan = Plan.model_validate(raw_plan())
    validate_scene_audit(finding(plan, 'race-3', ['case-1']), plan, scope='atom')
    with pytest.raises(ValueError, match='affected_checks must name distinct checks'):
        validate_scene_audit(finding(plan, 'race-3', ['case-2']), plan, scope='atom')


def layout(safe):
    return [(s.id, [c.case_id for c in s.atomic_checks]) for s in safe.scenarios]


def test_one_withheld_segment_withholds_its_siblings_with_one_ledger_row():
    spec = spec_of()
    plan = Plan.model_validate(raw_plan())
    safe, ledger = safe_subplan(plan, validate_scene_audit(finding(plan, 'race-2'), plan, scope='atom'),
                                scope='atom')
    # race-2 is withheld whole; the sibling segments leave race-1 and race-3, which then has no check.
    assert layout(safe) == [('race-1', ['case-2']), ('later', ['case-3'])]
    assert ledger == [{'scenario_id': 'race-2', 'criterion_id': 'C1', 'atom_id': 'C1.a1', 'case_id': 'case-1',
                       'cause': 'evaluator_error', 'reason': 'race-2 defect',
                       'segment_scenario_ids': ['race-1', 'race-2', 'race-3']}]
    safe.check_coverage(fixtures['criteria'](spec), spec, blocked_cases=ledger)
    # A check-level finding on one segment does the same; its scene keeps its other checks.
    safe, ledger = safe_subplan(plan, validate_scene_audit(finding(plan, 'race-3', ['case-1']), plan, scope='atom'),
                                scope='atom')
    assert layout(safe) == [('race-1', ['case-2']), ('later', ['case-3'])]
    assert [(row['scenario_id'], row['reason'], row['segment_scenario_ids']) for row in ledger] == [
        ('race-3', 'race-3 defect', ['race-1', 'race-2', 'race-3'])]
    safe.check_coverage(fixtures['criteria'](spec), spec, blocked_cases=ledger)
    # The case is published as withheld, the other cases with their own verdicts.
    runtime = runtime_for(['race-1', 'later'])
    verdict = {'valid': True, 'issues': [], 'scenarios': [
        {'id': sid, 'checks': [copy.deepcopy(c) for c in fixtures['verdict'](spec)['scenarios'][0]['checks']
                               if c['case_id'] in cases]} for sid, cases in layout(safe)]}
    result = aggregate_atomic(safe, verdict, fixtures['criteria'](spec), spec, runtime, blocked_cases=ledger)[0]
    cases = {d['case_id']: d for d in result['diagnostics']}
    assert {case: d['status'] for case, d in cases.items()} == {
        'case-1': 'BLOCKED_ADAPTER', 'case-2': 'PASS', 'case-3': 'PASS'}
    assert cases['case-1']['segment_scenario_ids'] == ['race-1', 'race-2', 'race-3']
    assert result['scene_status'] == 'EVALUATION_BLOCKED' and result['required_case_count'] == 3


def test_withholding_one_segmented_case_keeps_the_other_segmented_case_of_its_scenes():
    spec = spec_of(('each of two races', 'each of two laps'))
    raw = {'summary': 's', 'scenarios': [
        scene('a', check('case-1', 1, 2), check('case-2', 1, 2)), scene('b', check('case-1', 2, 2)),
        scene('c', check('case-2', 2, 2))]}
    plan = Plan.model_validate(raw)
    plan.check_coverage(fixtures['criteria'](spec), spec)
    safe, ledger = safe_subplan(plan, validate_scene_audit(finding(plan, 'b'), plan, scope='atom'), scope='atom')
    # Only case-1 is withheld: scene a still serves its primary criterion through case-2.
    assert layout(safe) == [('a', ['case-2']), ('c', ['case-2'])]
    assert [(row['case_id'], row['scenario_id']) for row in ledger] == [('case-1', 'b')]


# --- targeted repair -----------------------------------------------------------------------------

def test_flagging_one_segment_scene_flags_its_siblings_and_the_merge_restores_carried_scenes():
    spec = spec_of()
    dump = Plan.model_validate(raw_plan()).model_dump()
    ids = [s['id'] for s in dump['scenarios']]
    state = targeted.start_state(dump, review_of(ids, ['race-2']))
    assert [s['id'] for s in state['flagged']] == ['race-1', 'race-2', 'race-3']
    assert [s['id'] for s in state['carried']] == ['later']
    request = targeted.targeted_request(state)
    assert [c['case_id'] for c in request['flagged_cases']] == ['case-1', 'case-2']   # each case once
    # The repair re-plans case-1 as two segments; its copy of the carried scene is discarded.
    later = copy.deepcopy(dump['scenarios'][3])
    later['goal'] = 'rewritten by the repair'
    patch = {'summary': 'repair', 'insertions': [], 'scenarios': [
        scene('lap-a', check('case-1', 1, 2), check('case-2')), scene('lap-b', check('case-1', 2, 2)), later]}
    merged, scope, record = targeted.merge_patch(state, Plan.model_validate(patch).model_dump())
    assert scope == ['lap-a', 'lap-b'] and record['carried_scenario_ids'] == ['later']
    assert {s['id']: s for s in merged['scenarios']}['later'] == dump['scenarios'][3]
    Plan.model_validate(merged).check_coverage(fixtures['criteria'](spec), spec)
    after = targeted.advance_state(state, merged, review_of(scope, ['lap-b']), set(scope))
    assert [s['id'] for s in after['flagged']] == ['lap-a', 'lap-b'] and [s['id'] for s in after['carried']] == ['later']
    # A capture failure in one segment's scene repairs the whole case and carries the rest.
    failed = targeted.capture_failure_state(dump, review_of(ids), 'race-3')
    assert [s['id'] for s in failed['flagged']] == ['race-1', 'race-2', 'race-3']
    assert [s['id'] for s in failed['carried']] == ['later']


def test_a_rescoped_segment_scene_rescopes_its_siblings_so_a_reaudit_flags_the_case_whole():
    dump = Plan.model_validate(raw_plan()).model_dump()
    dump['insertions'] = [{'path': 'index.html', 'before': '</body>', 'code': '<script>window.A=1</script>',
                           'rationale': 'read bridge'}]
    dump['scenarios'][1]['prepare_js'] = 'window.A.ready()'
    ids = [s['id'] for s in dump['scenarios']]
    state = targeted.start_state(dump, review_of(ids, ['later']))
    patch = {'summary': 'p', 'unplannable': [], 'scenarios': [copy.deepcopy(dump['scenarios'][3])],
             'insertions': [{'path': 'index.html', 'before': '</body>',
                             'code': '<script>window.A.fix=function(){}</script>', 'rationale': 'repair'}]}
    merged, scope, record = targeted.merge_patch(state, patch)
    # Only race-2 uses the changed bridge; its sibling segments are audited again with it.
    assert record['rescoped_accepted_scenario_ids'] == ['race-1', 'race-2', 'race-3']
    assert scope == ['later', 'race-1', 'race-2', 'race-3']
    after = targeted.advance_state(state, merged, review_of(scope, ['race-2']), set(scope))
    assert [s['id'] for s in after['flagged']] == ['race-1', 'race-2', 'race-3']
    assert [s['id'] for s in after['carried']] == ['later']


# --- judgment: segments AND-fused into one case result ----------------------------------------------

def judged(spec, first, second, case2='PASS'):
    def row(case, status):
        out = {'atom_id': 'C1.a1', 'case_id': case, 'status': status, 'reasoning': f'{case} observed {status}',
               'unknown_reason': 'insufficient_evidence' if status == 'UNKNOWN' else None,
               'evidence_refs': [{'kind': 'state', 'event_index': 1}]}
        if status == 'FAIL':
            out['failure_evidence'] = fixtures['failure_evidence'](spec)
        return out
    return {'valid': True, 'issues': [], 'scenarios': [
        {'id': 'first', 'checks': [row('case-1', first), row('case-2', case2)]},
        {'id': 'second', 'checks': [row('case-1', second)]}]}


@pytest.mark.parametrize('statuses, fused', [
    (['PASS', 'PASS'], 'PASS'), (['PASS', 'FAIL'], 'FAIL'), (['PASS', 'UNKNOWN'], 'UNKNOWN'),
    (['PASS', 'BLOCKED_ADAPTER'], 'BLOCKED_ADAPTER'), (['FAIL', 'BLOCKED_ADAPTER'], 'FAIL'),
    (['UNKNOWN', 'BLOCKED_ADAPTER'], 'BLOCKED_ADAPTER'), (['UNKNOWN', 'FAIL'], 'FAIL'), ([], 'UNKNOWN'),
])
def test_segment_verdicts_fuse_by_and(statuses, fused):
    assert fuse_segment_statuses(statuses) == fused


@pytest.mark.parametrize('first, second, fused', [
    ('PASS', 'PASS', 'PASS'), ('PASS', 'FAIL', 'FAIL'), ('FAIL', 'PASS', 'FAIL'),
    ('PASS', 'UNKNOWN', 'UNKNOWN'), ('UNKNOWN', 'FAIL', 'FAIL'),
])
def test_aggregation_publishes_one_fused_result_per_segmented_case(first, second, fused):
    spec = spec_of(('each of two runs', 'a single lap'))
    plan = two_segment_plan()
    result = aggregate_atomic(plan, judged(spec, first, second), fixtures['criteria'](spec), spec,
                              runtime_for(['first', 'second']))[0]
    cases = {d['case_id']: d for d in result['diagnostics']}
    assert [d['case_id'] for d in result['diagnostics']] == ['case-1', 'case-2']
    case = cases['case-1']
    assert case['status'] == fused and case['scenario_id'] == 'first' and case['judgment_completed'] is True
    assert [(s['index'], s['count'], s['scenario_id'], s['verdict'], s['reasoning']) for s in case['segments']] == [
        (1, 2, 'first', first, f'case-1 observed {first}'), (2, 2, 'second', second, f'case-1 observed {second}')]
    assert case['segments'][0]['covers'] == 'race 1 of 2'
    assert [ref['scenario_id'] for ref in case['evidence_refs']] == ['first', 'second']
    assert case['unknown_reason'] == ('insufficient_evidence' if fused == 'UNKNOWN' else None)
    assert ('failure_evidence' in case) is (fused == 'FAIL')
    assert result['scene_status'] == ('FAIL' if fused == 'FAIL' else 'UNKNOWN' if fused == 'UNKNOWN' else 'PASS')
    # Per-case counts stay per case.
    assert result['required_case_count'] == 2 and len(result['atoms'][0]['cases']) == 2
    assert result['unknown_case_ids'] == (['C1.a1/case-1'] if fused == 'UNKNOWN' else [])


def test_each_segment_is_judged_with_its_own_scenario_material_and_evidence():
    from app.services.scene_harness import judgment_batches, merge_judgments
    from app.services.scene_payload import scope_check_judgment_material, scope_judgment_material
    spec = spec_of(('each of two runs', 'a single lap'))
    plan, runtime = two_segment_plan(), runtime_for(['first', 'second'])
    material = {'plan.json': plan.model_dump(), 'runtime.json': runtime,
                'request.json': {'rubric_specification': spec}}
    scoped = scope_judgment_material(material, ['second'])
    assert [row['id'] for row in scoped['runtime.json']] == ['second']
    assert scoped['plan.json']['scenarios'][0]['atomic_checks'][0]['segment']['index'] == 2   # unchanged
    both = scope_check_judgment_material(material, [('first', 'C1.a1', 'case-1'), ('second', 'C1.a1', 'case-1')])
    assert [(c['scenario_id'], c['case_id']) for c in both['judgment_check_scope']['checks']] == [
        ('first', 'case-1'), ('second', 'case-1')]
    # Batches keep each scene whole; merged batches restore every segment's scene once.
    batches = judgment_batches(runtime, limit=2)
    assert batches == [['first'], ['second']]
    verdict = judged(spec, 'PASS', 'PASS')
    merged = merge_judgments(batches, [{**verdict, 'scenarios': [row]} for row in verdict['scenarios']])
    assert merged['scenarios'] == verdict['scenarios']
    # A segment's reference is resolved in its own scenario only.
    verdict['scenarios'][1]['checks'][0]['evidence_refs'] = [{'kind': 'state', 'event_index': 2}]
    with pytest.raises(InvalidAttempt, match='second/C1.a1/case-1'):
        aggregate_atomic(plan, verdict, fixtures['criteria'](spec), spec, runtime)


@pytest.mark.parametrize('policy', [None, False])
def test_the_judge_refuses_a_segmented_plan_without_the_policy(tmp_path, policy):
    from app.services.scene_harness import _judge_scene_attempt, write_json
    spec, plan = spec_of(('each of two runs', 'a single lap')), two_segment_plan()
    write_json(tmp_path / 'review.json', review_of(['first', 'second']))
    write_json(tmp_path / 'plan.json', plan.model_dump())
    write_json(tmp_path / 'runtime.json', runtime_for(['first', 'second']))

    async def model(*args):
        raise AssertionError('no judgment may start')

    async def emit(*args):
        pass

    with pytest.raises(InvalidAttempt, match='only under an evaluation policy that enables segmented_cases'):
        asyncio.run(_judge_scene_attempt(
            work=tmp_path, source=tmp_path, plan=plan, criteria=fixtures['criteria'](spec),
            rubric_specification=spec, source_hashes={}, game_hashes={}, harness_id='mock',
            progress_harness='mock', timeout=30, model_call=model, number=1, emit=emit,
            evaluation_policy=None if policy is None else segmented_policy(policy)))


def test_repeats_are_compared_on_the_fused_case_verdict():
    spec = spec_of(('each of two runs', 'a single lap'))
    plan, criteria, runtime = two_segment_plan(), fixtures['criteria'](spec), runtime_for(['first', 'second'])

    def fuse(*slots):
        results, merged, summary = fusion_repeat_judgments(plan, list(slots), criteria, spec, runtime)
        return {d['case_id']: d for d in results[0]['diagnostics']}, merged, summary

    # Each slot fails a different segment: both fuse to FAIL, so the repeats agree.
    cases, _, summary = fuse(judged(spec, 'PASS', 'FAIL'), judged(spec, 'FAIL', 'PASS'))
    assert cases['case-1']['status'] == 'FAIL' and cases['case-1']['repeat_summary']['verdicts'] == ['FAIL', 'FAIL']
    assert [row['raw_judgment']['status'] for row in cases['case-1']['repeat_judgments']] == ['FAIL', 'FAIL']
    assert [(c['scenario_id'], c['case_id']) for c in summary['cases']] == [('first', 'case-1'), ('first', 'case-2')]
    # A disagreement on the fused verdict makes every segment UNKNOWN.
    cases, merged, _ = fuse(judged(spec, 'PASS', 'PASS'), judged(spec, 'PASS', 'UNKNOWN'))
    assert cases['case-1']['status'] == 'UNKNOWN' and cases['case-1']['unknown_reason'] == 'repeat_disagreement'
    assert cases['case-1']['repeat_summary']['verdicts'] == ['PASS', 'UNKNOWN'] and cases['case-2']['status'] == 'PASS'
    assert [c['status'] for s in merged['scenarios'] for c in s['checks'] if c['case_id'] == 'case-1'] == [
        'UNKNOWN', 'UNKNOWN']
    # A missing slot leaves the case incomplete.
    cases, _, _ = fuse(judged(spec, 'PASS', 'PASS'), None)
    assert cases['case-1']['unknown_reason'] == 'missing_judgment' and cases['case-1']['judgment_completed'] is False


# --- prompts and the targeted advisory loop ------------------------------------------------------------

def _model(spec, plans, prompts, builds):
    async def model(work, prompt, name, *args):
        prompts.setdefault('judge' if name.startswith('judgment') else name, prompt)
        if name == 'build':
            builds.append(json.loads((work / 'request.json').read_text()))
            return plans[min(len(builds), len(plans)) - 1]
        if name == 'review':
            return review_of([s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']], [])
        return verdict_for_plan(work, spec)
    return model


def _execute(monkeypatch, options):
    async def execute(source, entry, safe, work, record_video, *, judge_harness, **kwargs):
        options.append(kwargs)
        return runtime_for([s.id for s in safe.scenarios])
    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)


def unsegmented_plan():
    return Plan.model_validate({'summary': 'one scene per case', 'scenarios': [
        scene('first', check('case-1'), check('case-2'))]}).model_dump()


def test_a_segmented_case_runs_in_two_scenes_and_is_fused(game, tmp_path, monkeypatch):
    spec = spec_of(('each of two runs', 'a single lap'))
    prompts, builds, options = {}, [], []
    _execute(monkeypatch, options)
    results, proof = run(game, tmp_path, spec, _model(spec, [two_segment_plan().model_dump()], prompts, builds),
                         policy=segmented_policy())
    assert len(builds) == 1 and options == [{'freeze_clock': True, 'pause_for_decisions': True, 'segmented_cases': True}]
    for name in ('build', 'review'):
        assert POLICY_SEGMENTED_CASES_RULES in prompts[name] and 'not a requirement' in prompts[name]
    assert 'SEGMENTED CASES: a check with a segment' in prompts['judge']
    schema = json.loads((tmp_path / 'attempts' / proof['directory'] / 'schema.json').read_text())
    assert 'segment' in schema['$defs']['AtomicCheck']['properties']
    case = {d['case_id']: d for d in results[0]['diagnostics']}['case-1']
    assert case['status'] == 'PASS' and [s['scenario_id'] for s in case['segments']] == ['first', 'second']
    assert case['repeat_summary']['verdicts'] == ['PASS', 'PASS'] and case['judgment_completed'] is True
    assert results[0]['scene_status'] == 'PASS' and results[0]['required_case_count'] == 2
    work = tmp_path / 'attempts' / proof['directory']
    saved = json.loads((work / 'plan.json').read_text())
    assert [s['atomic_checks'][0]['segment']['index'] for s in saved['scenarios']] == [1, 2]


def test_with_the_flag_off_the_prompts_are_byte_identical_and_a_segment_is_repaired(game, tmp_path, monkeypatch):
    spec = spec_of(('each of two runs', 'a single lap'))
    runs = {}
    for label, policy in (('on', segmented_policy()), ('off', segmented_policy(False))):
        prompts, builds, options = {}, [], []
        _execute(monkeypatch, options)
        (tmp_path / label).mkdir()
        results, _ = run(game, tmp_path / label, spec, _model(spec, [unsegmented_plan()], prompts, builds),
                         policy=policy)
        assert results[0]['scene_status'] == 'PASS' and options == [{'freeze_clock': True, 'pause_for_decisions': True}]
        runs[label] = prompts
    # The rules are the only difference, and the judge reads the same text without a segmented plan.
    for name in ('build', 'review'):
        assert runs['on'][name].count(POLICY_SEGMENTED_CASES_RULES) == 1
        assert runs['on'][name].replace(POLICY_SEGMENTED_CASES_RULES, '') == runs['off'][name]
        assert 'segmented_cases = true' not in runs['off'][name]
    assert runs['on']['judge'] == runs['off']['judge'] and 'SEGMENTED CASES' not in runs['off']['judge']
    # Without the flag a segmented plan is refused before review and the builder repairs it.
    prompts, builds, options = {}, [], []
    _execute(monkeypatch, options)
    (tmp_path / 'refused').mkdir()
    results, _ = run(game, tmp_path / 'refused', spec,
                     _model(spec, [two_segment_plan().model_dump(), unsegmented_plan()], prompts, builds),
                     policy=segmented_policy(False))
    assert len(builds) == 2 and options == [{'freeze_clock': True, 'pause_for_decisions': True}]
    assert 'segment is unavailable in this run' in builds[1]['repair_feedback'][0]['error']
    assert builds[1]['previous_candidate']['scenarios'][1]['atomic_checks'][0]['segment']['index'] == 2
    assert results[0]['scene_status'] == 'PASS'

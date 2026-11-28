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
    criteria = fixtures['criteria'](spec) + [{'id': 'unpublished'}]
    results = aggregate_atomic(safe, raw, criteria, spec, runtime, blocked_cases=blocked)
    assert results[0]['scene_status'] == 'EVALUATION_BLOCKED'
    assert results[0]['evidence_type'] == 'adapter_withheld'
    assert results[0]['failure_category'] == 'evaluator_error'
    assert (results[0]['completed_case_count'], results[0]['required_case_count']) == (1, 2)
    assert results[1]['evidence_type'] == 'spec_unavailable'
    assert results[1]['scene_status'] == 'SPEC_UNAVAILABLE'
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
    # One complete build, then one targeted repair of 'first' only (the official advisory budget);
    # 'second' was accepted once and is not re-audited. 'first' is then withheld and 'second' runs.
    assert calls == ['build', 'review', 'build', 'review', 'judgment', 'judgment']
    assert reviewed == [['first', 'second'], ['first']]
    assert proof['attempt'] == 2 and results[0]['scene_status'] == 'EVALUATION_BLOCKED'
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


# --- atom withhold scope (evaluation policy withhold_scope=atom) -----------------------------

def stacked_spec(cases=('first input', 'second input', 'third input')):
    """One atom with cases: scene first holds the first two, scene second the third, which needs the first."""
    spec = fixtures['specification'](cases=list(cases))
    review = spec.pop('semantic_review')
    spec.update(assurance_mode='advisory_audit', semantic_audit=review,
                joint_audit={'checked_original_ids': ['C1'], 'checked_parent_ids': ['C1'],
                             'issues': [], 'semantic_audit': review})
    raw = fixtures['candidate'](spec)
    checks = raw['scenarios'][0]['atomic_checks']
    first, second = copy.deepcopy(raw['scenarios'][0]), copy.deepcopy(raw['scenarios'][0])
    first.update(id='first', atomic_checks=checks[:2])
    second.update(id='second', atomic_checks=[{**checks[2], 'prerequisites': [checks[0]]}])
    raw['scenarios'] = [first, second]
    return spec, Plan.model_validate(raw)


def two_parent_spec():
    """One scene whose four checks belong to two parents: its own C1 and C2."""
    spec = fixtures['specification'](cases=['a', 'b'])
    review = spec.pop('semantic_review')
    spec.update(assurance_mode='advisory_audit', semantic_audit=review,
                joint_audit={'checked_original_ids': ['C1'], 'checked_parent_ids': ['C1'],
                             'issues': [], 'semantic_audit': review})
    parent = spec['detailed_rubrics']['rubrics'][0]
    other = copy.deepcopy(parent)
    other.update(criterion_id='C2', unresolved=[])
    for key in ('requirements', 'atoms'):
        for row in other[key]:
            row['id'] = row['id'].replace('C1.', 'C2.', 1)
            if 'requirement_id' in row:
                row['requirement_id'] = row['requirement_id'].replace('C1.', 'C2.', 1)
            for ref in row.get('source_refs', []):
                ref['criterion_id'] = 'C2'
    spec['detailed_rubrics']['rubrics'].append(other)
    spec['input']['rubrics'].append({'id': 'C2', 'text': parent['original_text'], 'weight': 1})
    spec['semantic_audit']['rubrics'].append({'criterion_id': 'C2', 'issues': []})
    for key in ('checked_original_ids', 'checked_parent_ids'):
        spec['joint_audit'][key].append('C2')
    raw = fixtures['candidate'](spec)
    for check in raw['scenarios'][0]['atomic_checks'][2:]:
        check['criterion_id'] = 'C2'
    return spec, Plan.model_validate(raw)


def finding(plan, scene, affected=None, *, kind='adapter', reason='defect'):
    issue = {'kind': kind, 'scenario_ids': [scene], 'reason': reason}
    if affected is not None:
        issue['affected_checks'] = [{'atom_id': c.atom_id, 'case_id': c.case_id} for c in affected]
    return {'checked_scenario_ids': [s.id for s in plan.scenarios], 'bridge_safety': 'inert',
            'bridge_reason': 'source inspected', 'issues': [issue]}


def withheld(safe):
    return [(s.id, [c.case_id for c in s.atomic_checks]) for s in safe.scenarios]


def test_atom_scope_withholds_only_the_named_checks_and_the_rest_of_the_scene_is_judged():
    spec, plan = stacked_spec()
    first = plan.scenarios[0]
    audit = validate_scene_audit(finding(plan, 'first', [first.atomic_checks[1]]), plan, scope='atom')
    safe, blocked = safe_subplan(plan, audit, scope='atom')
    assert withheld(safe) == [('first', ['case-1']), ('second', ['case-3'])]
    assert [(b['scenario_id'], b['case_id'], b['reason'], b['cause']) for b in blocked] == [
        ('first', 'case-2', 'defect', 'evaluator_error')]
    safe.check_coverage(fixtures['criteria'](spec), spec, blocked_cases=blocked)
    runtime = fixtures['records']()
    second = copy.deepcopy(runtime[0])
    runtime[0]['id'], second['id'] = 'first', 'second'
    runtime.append(second)
    checks = fixtures['verdict'](spec)['scenarios'][0]['checks']
    verdict = {'valid': True, 'issues': [], 'scenarios': [
        {'id': 'first', 'checks': checks[0:1]}, {'id': 'second', 'checks': checks[2:3]}]}
    results = aggregate_atomic(safe, verdict, fixtures['criteria'](spec), spec, runtime, blocked_cases=blocked)
    # The withheld check is an evaluator error; its siblings keep their own verdicts and the full denominator.
    # The host appends withheld cases after the executed ones.
    assert [d['status'] for d in results[0]['diagnostics']] == ['PASS', 'PASS', 'BLOCKED_ADAPTER']
    assert results[0]['scene_status'] == 'EVALUATION_BLOCKED'
    assert len(results[0]['atoms'][0]['cases']) == results[0]['required_case_count'] == 3


def test_atom_scope_withholds_only_the_check_whose_prerequisite_was_withheld():
    spec, plan = stacked_spec()
    first = plan.scenarios[0]
    audit = validate_scene_audit(finding(plan, 'first', [first.atomic_checks[0]]), plan, scope='atom')
    safe, blocked = safe_subplan(plan, audit, scope='atom')
    # case-2 shares the defective scene but needs nothing from case-1; case-3 needs case-1.
    assert withheld(safe) == [('first', ['case-2'])]
    assert [(b['scenario_id'], b['case_id']) for b in blocked] == [('first', 'case-1'), ('second', 'case-3')]
    assert blocked[1]['reason'].startswith('Necessary adapter prerequisite was withheld')
    safe.check_coverage(fixtures['criteria'](spec), spec, blocked_cases=blocked)


def test_a_finding_that_names_no_checks_withholds_the_whole_scene_under_both_scopes():
    spec, plan = stacked_spec()
    legacy = validate_scene_audit(finding(plan, 'first'), plan)
    whole, blocked = safe_subplan(plan, legacy)
    assert not whole.scenarios
    assert sorted((b['scenario_id'], b['case_id']) for b in blocked) == [
        ('first', 'case-1'), ('first', 'case-2'), ('second', 'case-3')]
    scoped = validate_scene_audit(finding(plan, 'first'), plan, scope='atom')
    assert safe_subplan(plan, scoped, scope='atom') == (whole, blocked)
    # The legacy scope reads an explicitly empty list the same way.
    empty = validate_scene_audit(finding(plan, 'first', []), plan, scope='atom')
    assert safe_subplan(plan, empty, scope='atom') == (whole, blocked)


def test_atom_scope_returns_a_scene_to_whole_when_its_primary_criterion_keeps_no_check():
    spec, plan = two_parent_spec()
    scene = plan.scenarios[0]
    audit = validate_scene_audit(finding(plan, scene.id, scene.atomic_checks[:2]), plan, scope='atom')
    safe, blocked = safe_subplan(plan, audit, scope='atom')
    assert not safe.scenarios and len(blocked) == 4
    scene_reason = blocked[2]['reason']
    assert 'primary criterion' in scene_reason and blocked[3]['reason'] == scene_reason
    # The two checks the finding named keep their own reason in front of the scene's.
    assert [b['reason'] for b in blocked[:2]] == [f'defect; {scene_reason}'] * 2


def test_atom_scope_keeps_a_scene_that_still_serves_its_primary_criterion():
    spec, plan = two_parent_spec()
    scene = plan.scenarios[0]
    audit = validate_scene_audit(finding(plan, scene.id, scene.atomic_checks[:1]), plan, scope='atom')
    safe, blocked = safe_subplan(plan, audit, scope='atom')
    assert [(c.atom_id, c.case_id) for c in safe.scenarios[0].atomic_checks] == [
        ('C1.a1', 'case-2'), ('C2.a1', 'case-1'), ('C2.a1', 'case-2')]
    assert [(b['criterion_id'], b['case_id']) for b in blocked] == [('C1', 'case-1')]
    safe.check_coverage(fixtures['criteria'](spec), spec, blocked_cases=blocked)


def test_the_legacy_scope_refuses_check_level_findings():
    spec, plan = stacked_spec()
    with pytest.raises(ValueError, match='Extra inputs are not permitted'):
        validate_scene_audit(finding(plan, 'first', plan.scenarios[0].atomic_checks[:1]), plan)
    with pytest.raises(ValueError, match='require the atom withhold scope'):
        safe_subplan(plan, validate_scene_audit(finding(plan, 'first', plan.scenarios[0].atomic_checks[:1]),
                                                plan, scope='atom'))


def test_affected_checks_must_be_distinct_checks_of_the_finding_s_adapter_scenes():
    spec, plan = stacked_spec()
    own, foreign = plan.scenarios[0].atomic_checks[0], plan.scenarios[1].atomic_checks[0]
    for raw in (finding(plan, 'first', [foreign]), finding(plan, 'first', [own, own]),
                finding(plan, 'first', [own], kind='measurement'), finding(plan, 'first', [own], kind='specification')):
        with pytest.raises(ValueError, match='affected_checks must name distinct checks'):
            validate_scene_audit(raw, plan, scope='atom')
    global_finding = finding(plan, 'first', [own])
    global_finding['issues'][0]['scenario_ids'] = []
    with pytest.raises(ValueError, match='affected_checks must name distinct checks'):
        validate_scene_audit(global_finding, plan, scope='atom')


def test_an_unknown_withhold_scope_is_refused():
    spec, plan = stacked_spec()
    audit = validate_scene_audit(finding(plan, 'first'), plan)
    for call in (lambda: validate_scene_audit(finding(plan, 'first'), plan, scope='case'),
                 lambda: safe_subplan(plan, audit, scope='case')):
        with pytest.raises(ValueError, match='withhold scope'):
            call()


def test_only_the_atom_scope_shows_affected_checks_to_the_auditor():
    from app.services.scene_advisory import SceneAdvisoryAudit, ScopedSceneAdvisoryAudit, audit_model
    legacy = json.dumps(SceneAdvisoryAudit.model_json_schema())
    assert 'affected_checks' not in legacy
    assert 'affected_checks' in json.dumps(ScopedSceneAdvisoryAudit.model_json_schema())
    assert audit_model('scenario') is SceneAdvisoryAudit and audit_model('atom') is ScopedSceneAdvisoryAudit


@pytest.mark.parametrize('scope', ['scenario', 'atom'])
def test_pure_coverage_omission_on_clean_native_scene_is_not_withheld_whole(scope):
    _, plan = two_parent_spec()
    scene = plan.scenarios[0]
    omission_reason = (
        "The grade_mapping trials omit the feasible ordinary-only score case needed to test "
        "the C4 B-grade semantics; do not forget native key dispatch when adding a bounded trial."
    )
    audit = validate_scene_audit(finding(plan, scene.id, reason=omission_reason), plan, scope=scope)
    safe, blocked = safe_subplan(plan, audit, scope=scope)
    assert len(safe.scenarios) == 1 and not blocked

    for unsafe_reason in (
        "Missing a feasible scoring case. Also prepare_js mutates the tested score field.",
        "Missing a feasible scoring case. mock window.score = 100 before observation.",
        "Missing a feasible scoring case. inject a completion flag after input.",
        "Missing a feasible scoring case. spoofed native input event.",
        "Missing a feasible scoring case. forged completion state in observation.",
        "Missing a feasible scoring case. forgery of grade outcome.",
        "Missing a feasible scoring case. stubbed timer callback during trial.",
        "Missing a feasible scoring case. bypass collision check to reach target.",
        "Missing a feasible scoring case. teleport player directly onto the goal trigger.",
        "Missing a feasible scoring case. setting win/grade or completion flags directly.",
        "Missing a feasible scoring case. calling the tested updater to manufacture the outcome.",
        "Missing a feasible scoring case. writes window.score = 100.",
        "Missing a feasible scoring case. writing the tested result directly.",
        "Missing a feasible scoring case. hardcodes 100 into window.score.",
        "Missing a feasible scoring case. fakes the completion event.",
        "Missing a feasible scoring case. patches window.update to return PASS.",
        "Missing a feasible case; preparation teleports the player to a valid starting deck.",
        "Missing a feasible case; the earlier scenario bypasses the tutorial by design.",
        "漏测可行计分分支，且直接改写胜负/分数。",
        "漏测可行计分分支，并在观测前直接设置完成标志。",
        "漏测可行计分分支，准备阶段mock分数并inject完成标志。",
    ):
        unsafe_audit = validate_scene_audit(finding(plan, scene.id, reason=unsafe_reason), plan, scope=scope)
        safe_unsafe, blocked_unsafe = safe_subplan(plan, unsafe_audit, scope=scope)
        assert not safe_unsafe.scenarios and len(blocked_unsafe) == 4, unsafe_reason


def test_uncertain_bridge_can_be_downgraded_without_losing_the_unsafe_block():
    """uncertain + downgrade -> execute and label; unsafe -> still withheld; strict -> withheld."""
    from app.services.scene_advisory import bridge_downgrade
    spec, plan = two_scene_spec()

    def bridge(safety):
        return validate_scene_audit({'checked_scenario_ids': [s.id for s in plan.scenarios],
                                     'bridge_safety': safety, 'bridge_reason': 'shared bridge inspected',
                                     'issues': []}, plan)

    uncertain, unsafe = bridge('uncertain'), bridge('unsafe')

    strict_plan, strict_blocked = safe_subplan(plan, uncertain)
    assert not strict_plan.scenarios and strict_blocked

    lenient_plan, lenient_blocked = safe_subplan(plan, uncertain, allow_uncertain_bridge=True)
    assert [s.id for s in lenient_plan.scenarios] == [s.id for s in plan.scenarios]
    assert not lenient_blocked
    assert bridge_downgrade(uncertain, allow_uncertain_bridge=True)['executed_with_uncertain_bridge'] is True
    assert bridge_downgrade(uncertain, allow_uncertain_bridge=False) is None
    assert bridge_downgrade(unsafe, allow_uncertain_bridge=True) is None

    blocked_plan, blocked = safe_subplan(plan, unsafe, allow_uncertain_bridge=True)
    assert not blocked_plan.scenarios and blocked

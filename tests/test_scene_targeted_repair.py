"""Targeted advisory adapter repair, host recovery and transient model-call waits.

Regression source (T025, 2-parent groups): after an audit flagged one scene, the repair build
rewrote the other, already accepted scene; the last audit then withheld it as BLOCKED_ADAPTER.
"""
import asyncio
import copy
import json
from datetime import datetime
from pathlib import Path
import runpy

import pytest

from app.services import evaluation_policy, model_call_retry
from app.services import scene_targeted_repair as targeted
from app.services.scene_harness import DeterministicCaptureFailure, Plan, TaskCaptureFailure, evaluate_scenes
from app.services.scoring import JudgeUnmeasurable, detect_infra_failure

advisory = runpy.run_path(str(Path(__file__).with_name('test_scene_advisory.py')))
fixtures = advisory['fixtures']
two_scene_spec = advisory['two_scene_spec']


def review_of(ids, flagged=(), *, kind='adapter', bridge='inert'):
    return {'checked_scenario_ids': list(ids), 'bridge_safety': bridge, 'bridge_reason': 'source inspected',
            'issues': [{'kind': kind, 'scenario_ids': [sid], 'reason': f'{sid} defect'} for sid in flagged]}


def two_scene_verdict(spec, ids=('first', 'second')):
    raw = fixtures['verdict'](spec)
    checks = raw['scenarios'][0]['checks']
    index = {'first': 0, 'second': 1}
    raw['scenarios'] = [{'id': sid, 'checks': [copy.deepcopy(checks[index[sid]])]} for sid in ids]
    return raw


def runtime_for(ids):
    rows = []
    for sid in ids:
        row = copy.deepcopy(fixtures['records']()[0])
        row['id'] = sid
        for event in row['events']:
            event['screenshot'] = event['screenshot'].replace('.png', f'-{sid}.png')
        rows.append(row)
    return rows


@pytest.fixture
def game(tmp_path):
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('<html><body>original</body></html>')
    return source


@pytest.fixture(autouse=True)
def no_real_waits(monkeypatch):
    waits = []

    async def sleep(seconds):
        waits.append(seconds)
    monkeypatch.setattr(model_call_retry, '_sleep', sleep)
    return waits


def run(game, tmp_path, spec, model, max_attempts=8, policy=None):
    return asyncio.run(evaluate_scenes(
        source=game, entry='index.html', criteria=fixtures['criteria'](spec),
        prompt=spec['input']['task_prompt'], destination=tmp_path / 'attempts',
        rubric_specification=spec, model_call=model, harness_id='mock', max_attempts=max_attempts,
        **({'evaluation_policy': policy} if policy is not None else {})))


# --- pure helpers -------------------------------------------------------------------------

def _plan_dump():
    spec, plan = two_scene_spec()
    dump = plan.model_dump()
    dump['insertions'] = [{'path': 'index.html', 'before': '</body>', 'code': '<script>window.A=1</script>',
                           'rationale': 'read bridge'}]
    return spec, dump


def test_merge_restores_accepted_scene_and_keeps_frozen_insertions_for_additive_repairs():
    _, dump = _plan_dump()
    dump['scenarios'][1]['prepare_js'] = 'window.A.ready()'
    state = targeted.start_state(dump, review_of(['first', 'second'], ['first']))
    assert [s['id'] for s in state['carried']] == ['second']
    assert state['frozen_insertions'] == dump['insertions']
    patch = copy.deepcopy(dump)
    patch['scenarios'][1]['goal'] = 'rewritten by the repair'          # accepted scene changed
    patch['scenarios'][0]['goal'] = 'repaired'
    patch['insertions'].append({'path': 'index.html', 'before': '</body>',
                                'code': '<script>window.B={fix(){}}</script>', 'rationale': 'repair'})
    merged, scope, record = targeted.merge_patch(state, patch)
    by_id = {s['id']: s for s in merged['scenarios']}
    assert by_id['second'] == dump['scenarios'][1]                       # restored verbatim
    assert by_id['first']['goal'] == 'repaired' and scope == ['first']
    assert merged['insertions'][0] == dump['insertions'][0]              # frozen first, unchanged
    assert merged['insertions'][1]['code'] == '<script>window.B={fix(){}}</script>'
    assert record['builder_copies_of_carried_scenarios'] == [{'scenario_id': 'second', 'identical': False}]
    assert record['rescoped_accepted_scenario_ids'] == []


@pytest.mark.parametrize('code', ['<script>window.A={ready(){},fix(){}}</script>',   # rewritten bridge
                                  '<script>window.A.fix=function(){}</script>',      # mutated bridge
                                  '<script>Object.assign(window.A,{fix(){}})</script>',
                                  "<script>window['A']={}</script>",
                                  '<script>window.A ||= {}</script>',
                                  '<script>window.A.count += 1</script>',
                                  '<script>delete window.A.ready</script>',
                                  '<script>var A = {}</script>',
                                  "<script>Object.defineProperty(window, 'A', {value: 1})</script>"])
def test_a_repair_that_changes_a_frozen_definition_reaudits_the_scenes_using_it(code):
    """Observed in T025: the repair re-emitted the whole window.__evalHarness bridge."""
    _, dump = _plan_dump()
    dump['scenarios'][1]['prepare_js'] = 'window.A.ready()'
    state = targeted.start_state(dump, review_of(['first', 'second'], ['first']))
    patch = {'summary': 'p', 'scenarios': [copy.deepcopy(dump['scenarios'][0])], 'unplannable': [],
             'insertions': [{'path': 'index.html', 'before': '</body>', 'code': code, 'rationale': 'repair'}]}
    merged, scope, record = targeted.merge_patch(state, patch)
    assert scope == ['first', 'second'] and record['rescoped_accepted_scenario_ids'] == ['second']
    assert record['changed_global_definitions'] == ['A']
    # The frozen insertion always stays first and verbatim; the new code runs after it.
    assert merged['insertions'][0] == dump['insertions'][0] and len(merged['insertions']) == 2
    # The rescoped scene keeps its accepted JSON; only its acceptance is re-examined.
    assert {s['id']: s for s in merged['scenarios']}['second'] == dump['scenarios'][1]


def test_a_rescoped_scene_that_fails_its_reaudit_becomes_flagged():
    _, dump = _plan_dump()
    dump['scenarios'][1]['prepare_js'] = 'window.A.ready()'
    state = targeted.start_state(dump, review_of(['first', 'second'], ['first']))
    patch = {'summary': 'p', 'scenarios': [copy.deepcopy(dump['scenarios'][0])], 'unplannable': [],
             'insertions': [{'path': 'index.html', 'before': '</body>', 'code': '<script>window.A={}</script>',
                             'rationale': 'repair'}]}
    merged, scope, _ = targeted.merge_patch(state, patch)
    after = targeted.advance_state(state, merged, review_of(scope, ['second']), set(scope))
    assert [s['id'] for s in after['carried']] == ['first']
    assert [s['id'] for s in after['flagged']] == ['second']


def test_a_scene_that_only_reads_a_frozen_definition_stays_accepted():
    _, dump = _plan_dump()
    dump['scenarios'][1]['prepare_js'] = 'window.A.ready()'
    state = targeted.start_state(dump, review_of(['first', 'second'], ['first']))
    patch = {'summary': 'p', 'scenarios': [copy.deepcopy(dump['scenarios'][0])], 'unplannable': [],
             'insertions': [{'path': 'index.html', 'before': '</body>',
                             'code': '<script>window.B={run(){return window.A.ready()}}</script>',
                             'rationale': 'repair'}]}
    merged, scope, record = targeted.merge_patch(state, patch)
    assert scope == ['first'] and record['rescoped_accepted_scenario_ids'] == []


def test_merge_accepts_only_flagged_unplannable_and_keeps_audited_ones():
    _, dump = _plan_dump()
    state = targeted.start_state(dump, review_of(['first', 'second'], ['first']))
    first_key, second_key = (targeted.case_key(c) for s in dump['scenarios'] for c in targeted.scenario_cases(s))
    patch = {'summary': 'p', 'insertions': [], 'scenarios': [],
             'unplannable': [{'atom_id': first_key[0], 'case_id': first_key[1], 'reason': 'no route'},
                             {'atom_id': second_key[0], 'case_id': second_key[1], 'reason': 'not flagged'}]}
    merged, scope, record = targeted.merge_patch(state, patch)
    assert [targeted.case_key(u) for u in merged['unplannable']] == [first_key]
    assert [s['id'] for s in merged['scenarios']] == ['second'] and scope == []
    assert len(record['ignored_unplannable_outside_flagged_cases']) == 1


def test_no_accepted_scene_means_no_frozen_insertions():
    _, dump = _plan_dump()
    state = targeted.start_state(dump, review_of(['first', 'second'], ['first', 'second']))
    assert state['carried'] == [] and state['frozen_insertions'] == []


def test_global_finding_cannot_start_a_targeted_repair():
    _, dump = _plan_dump()
    with pytest.raises(ValueError):
        targeted.start_state(dump, review_of(['first', 'second'], bridge='unsafe'))


def test_dependency_order_places_prerequisite_scenes_first():
    scenes = [{'id': 'b', 'depends_on': ['a']}, {'id': 'c', 'depends_on': []}, {'id': 'a', 'depends_on': []}]
    assert [s['id'] for s in targeted._dependency_order(scenes)] == ['c', 'a', 'b']


def test_scoped_audit_drops_carried_scenes_but_keeps_unknown_ids_for_validation():
    raw = {'checked_scenario_ids': ['first', 'second'], 'bridge_safety': 'inert', 'bridge_reason': 'x',
           'issues': [{'kind': 'adapter', 'scenario_ids': ['second'], 'reason': 'late'},
                      {'kind': 'measurement', 'scenario_ids': ['first', 'second'], 'reason': 'gap'},
                      {'kind': 'adapter', 'scenario_ids': ['ghost'], 'reason': 'unknown'}]}
    scoped, dropped = targeted.scope_audit(raw, {'second'})
    assert scoped['checked_scenario_ids'] == ['first']
    # An adapter finding on an accepted out-of-scope scene rejects the patch globally.
    assert [(i['kind'], i['scenario_ids']) for i in scoped['issues']] == [
        ('adapter', []), ('measurement', ['first']), ('adapter', ['ghost'])]
    assert "['second']" in scoped['issues'][0]['reason']
    assert [i['reason'] for i in dropped] == ['late', 'gap']


def test_capture_failure_scene_is_parsed_from_the_host_message():
    error = TaskCaptureFailure('second: action 2 (hold) acquisition timed out; no game result may be inferred')
    assert targeted.capture_failure_scenario(error, ['first', 'second']) == 'second'
    assert targeted.capture_failure_scenario(TaskCaptureFailure('game entry did not load: x'), ['first']) is None


# --- evaluate_scenes: targeted repair -------------------------------------------------------

def test_repair_never_rewrites_an_accepted_scene(game, tmp_path, monkeypatch):
    """The T025 regression: the repair build rewrites the accepted scene; the host keeps the original."""
    spec, plan = two_scene_spec()
    original = plan.model_dump()
    rewritten = copy.deepcopy(original)
    rewritten['scenarios'][0]['goal'] = 'repaired first'
    rewritten['scenarios'][1]['goal'] = 'REWRITTEN accepted scene'
    builds, reviews, executed = [], [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(json.loads((work / 'request.json').read_text()))
            return original if len(builds) == 1 else rewritten
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            reviews.append(ids)
            # A reviewer that saw the rewritten scene would withhold it, as in T025.
            return review_of(ids, ['first'] if len(reviews) == 1 else (['second'] if 'second' in ids else []))
        return two_scene_verdict(spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        executed.append(safe.model_dump())
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model)
    assert reviews == [['first', 'second'], ['first']]
    assert len(executed) == 1
    scenes = {s['id']: s for s in executed[0]['scenarios']}
    assert scenes['second'] == original['scenarios'][1]
    assert scenes['first']['goal'] == 'repaired first'
    assert builds[1]['targeted_repair']['flagged_scenario_ids'] == ['first']
    assert builds[1]['targeted_repair']['carried_forward_scenario_ids'] == ['second']
    work = tmp_path / 'attempts' / proof['directory']
    assert json.loads((work / 'blocked-adapter.json').read_text())['cases'] == []
    merge = json.loads(next((tmp_path / 'attempts').glob('attempt-2-*/targeted-merge.json')).read_text())
    assert merge['builder_copies_of_carried_scenarios'] == [{'scenario_id': 'second', 'identical': False}]


def test_unusable_last_repair_runs_the_last_accepted_plan(game, tmp_path, monkeypatch):
    """A broken final patch must not erase the accepted scene: it runs, the flagged one is withheld."""
    spec, plan = two_scene_spec()
    original = plan.model_dump()
    builds, executed = [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(name)
            if len(builds) == 1:
                return original
            return {'summary': 'gave up', 'insertions': [], 'scenarios': []}   # omits flagged cases
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids, ['first'])
        return two_scene_verdict(spec, ids=('second',))

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        executed.append([s.id for s in safe.scenarios])
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model)
    assert executed == [['second']]
    work = tmp_path / 'attempts' / proof['directory']
    assert json.loads((work / 'host-reexecution.json').read_text())['reason'].startswith('repair attempts are exhausted')
    blocked = json.loads((work / 'blocked-adapter.json').read_text())['cases']
    assert {row['scenario_id'] for row in blocked} == {'first'}
    assert results[0]['scene_status'] == 'EVALUATION_BLOCKED'


def test_a_failed_scene_capture_is_repaired_alone(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    original = plan.model_dump()
    builds, executed = [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(json.loads((work / 'request.json').read_text()))
            return original
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        return two_scene_verdict(spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        executed.append([s.id for s in safe.scenarios])
        if len(executed) <= 2:   # fails on the first run and on the unchanged re-run
            raise TaskCaptureFailure('first: action 0 (click) acquisition timed out; no game result may be inferred')
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model)
    # A first failure re-runs the same plan; only a repeat sends the scene to a targeted repair.
    assert executed == [['first', 'second']] * 3 and len(builds) == 2
    assert builds[1]['targeted_repair']['flagged_scenario_ids'] == ['first']
    assert builds[1]['targeted_repair']['carried_forward_scenario_ids'] == ['second']


def test_a_deterministic_scene_failure_is_repaired_without_an_identical_rerun(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    original = plan.model_dump()
    builds, executed = [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(json.loads((work / 'request.json').read_text()))
            return original
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        return two_scene_verdict(spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        executed.append([s.id for s in safe.scenarios])
        if len(executed) == 1:   # e.g. frame_state_paths under a non-configurable accessor
            raise DeterministicCaptureFailure('first: fixed frame sampling cannot read non-configurable accessor')
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model)
    # The unchanged plan would fail again, so the first failure goes straight to a targeted repair.
    assert executed == [['first', 'second']] * 2 and len(builds) == 2
    assert builds[1]['targeted_repair']['flagged_scenario_ids'] == ['first']


def test_a_deterministic_scene_failure_without_repairs_left_is_withheld_at_once(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    executed = []

    async def model(work, prompt, name, *args):
        if name == 'build':
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        return two_scene_verdict(spec, ids=('second',))

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        executed.append([s.id for s in safe.scenarios])
        if 'first' in executed[-1]:
            raise DeterministicCaptureFailure('first: fixed frame sampling cannot read non-configurable accessor')
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model, max_attempts=1)
    assert executed == [['first', 'second'], ['second']]
    work = tmp_path / 'attempts' / proof['directory']
    assert json.loads((work / 'host-reexecution.json').read_text())['reason'].startswith(
        'acquisition failed deterministically in first')


def test_a_failed_scene_capture_without_repairs_left_is_withheld(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    executed = []

    async def model(work, prompt, name, *args):
        if name == 'build':
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        return two_scene_verdict(spec, ids=('second',))

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        executed.append([s.id for s in safe.scenarios])
        if 'first' in executed[-1]:
            raise TaskCaptureFailure('first: game boot readiness timed out')
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model, max_attempts=1)
    assert executed == [['first', 'second'], ['first', 'second'], ['second']]
    work = tmp_path / 'attempts' / proof['directory']
    blocked = json.loads((work / 'blocked-adapter.json').read_text())['cases']
    assert {row['scenario_id'] for row in blocked} == {'first'}
    assert 'Host acquisition failure' in blocked[0]['reason']


def test_infrastructure_failure_without_a_scene_is_bounded(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()

    async def model(work, prompt, name, *args):
        if name == 'build':
            return plan.model_dump()
        ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
        return review_of(ids)

    async def execute(*args, **kwargs):
        raise TaskCaptureFailure('game entry did not load: http://127.0.0.1/index.html')

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    from app.services.scene_harness import InvalidAttempt
    with pytest.raises(InvalidAttempt, match='invalid attempts; no result updated'):
        run(game, tmp_path, spec, model, max_attempts=1)
    # One unchanged re-run; the same unattributed failure again, with no build left, stops.
    assert len(list((tmp_path / 'attempts').glob('attempt-*'))) == 2


# --- transient model-call failures ------------------------------------------------------------

def test_transient_build_failure_is_waited_out_without_spending_an_attempt(game, tmp_path, monkeypatch, no_real_waits):
    spec, plan = two_scene_spec()
    calls = []

    async def model(work, prompt, name, *args):
        calls.append(name)
        if name == 'build':
            if calls.count('build') == 1:
                raise JudgeUnmeasurable('rate_limit', 'Too many requests')
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        return two_scene_verdict(spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model)
    assert proof['attempt'] == 1 and no_real_waits == [model_call_retry.BACKOFF_SECONDS[0]]
    work = tmp_path / 'attempts' / proof['directory']
    assert json.loads((work / 'transient-waits.json').read_text())[0]['call'] == 'build'


def test_non_retryable_quota_stops_the_evaluation(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()

    async def model(work, prompt, name, *args):
        raise JudgeUnmeasurable('quota', 'insufficient balance')

    with pytest.raises(JudgeUnmeasurable, match='quota'):
        run(game, tmp_path, spec, model)
    assert len(list((tmp_path / 'attempts').glob('attempt-*'))) == 1


@pytest.mark.parametrize('message,seconds', [
    ("You've hit your usage limit. Upgrade to Pro or try again in 1 hour 5 minutes.", 3600 + 300),
    ("You've hit your usage limit. Try again in 45 minutes.", 45 * 60),
])
def test_usage_limit_waits_until_the_stated_reset(message, seconds):
    kind, line = detect_infra_failure(message)
    error = JudgeUnmeasurable(kind, line)
    # Non-retryable for every caller that does not wait for the reset explicitly.
    assert kind == 'usage_limit' and not error.retryable
    assert model_call_retry.retry_delay(error, 0) == seconds + model_call_retry.USAGE_LIMIT_MARGIN_SECONDS


def test_usage_limit_clock_time_resets_today_or_tomorrow():
    now = datetime(2026, 11, 20, 15, 0)
    assert model_call_retry.usage_limit_reset_seconds('try again at 5:14 PM.', now=now) == 2 * 3600 + 14 * 60
    assert model_call_retry.usage_limit_reset_seconds('try again at 2:00 PM.', now=now) == 23 * 3600


def test_a_long_usage_limit_becomes_a_quota_stop():
    error = JudgeUnmeasurable('usage_limit', "You've hit your usage limit. Try again in 3 days 2 hours.")
    with pytest.raises(JudgeUnmeasurable) as caught:
        model_call_retry.retry_delay(error, 0)
    assert caught.value.kind == 'quota' and not caught.value.retryable


def test_api_credit_exhaustion_is_still_a_quota_failure():
    assert detect_infra_failure('You exceeded your current quota; check billing details')[0] == 'quota'
    assert detect_infra_failure('credit usage limit reached for this key')[0] == 'quota'


def test_process_exit_retry_is_bounded_and_content_errors_are_not_retried():
    from app.services.scene_harness import InvalidAttempt
    crash = InvalidAttempt('build exited 1: Error: stream disconnected')
    assert model_call_retry.retry_delay(crash, 0, call_name='build') == model_call_retry.PROCESS_EXIT_WAIT_SECONDS
    assert model_call_retry.retry_delay(crash, model_call_retry.PROCESS_EXIT_RETRIES, call_name='build') is None
    assert model_call_retry.retry_delay(InvalidAttempt('build: non-JSON response'), 0, call_name='build') is None


def test_a_rewritten_shared_bridge_is_reaudited_with_every_scene_that_uses_it(game, tmp_path, monkeypatch):
    """End to end, the T025 pattern: one shared bridge, the repair re-emits all of it."""
    spec, plan = two_scene_spec()
    original = plan.model_dump()
    bridge = {'path': 'index.html', 'before': '</body>', 'rationale': 'fixtures',
              'code': '<script>window.__evalHarness={setup(){return 1}}</script>'}
    original['insertions'] = [bridge]
    for scene in original['scenarios']:
        scene['prepare_js'] = 'window.__evalHarness.setup()'
    rewritten = copy.deepcopy(original)
    rewritten['insertions'] = [{**bridge, 'code': '<script>window.__evalHarness={setup(){return 2}}</script>'}]
    rewritten['scenarios'][0]['goal'] = 'repaired first'
    rewritten['scenarios'][1]['goal'] = 'REWRITTEN accepted scene'
    builds, reviews, executed = [], [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(name)
            return original if len(builds) == 1 else rewritten
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            reviews.append(ids)
            return review_of(ids, ['first'] if len(reviews) == 1 else [])
        return two_scene_verdict(spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        executed.append(safe.model_dump())
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model)
    assert reviews == [['first', 'second'], ['first', 'second']]   # 'second' re-audited with the new bridge
    scenes = {s['id']: s for s in executed[0]['scenarios']}
    assert scenes['second'] == original['scenarios'][1]            # its accepted JSON, not the rewrite
    # Frozen bridge first, the re-audited rewrite after it (it overrides at runtime).
    assert executed[0]['insertions'] == original['insertions'] + rewritten['insertions']
    merge = json.loads(next((tmp_path / 'attempts').glob('attempt-2-*/targeted-merge.json')).read_text())
    assert merge['rescoped_accepted_scenario_ids'] == ['second']


def test_a_malformed_audit_is_asked_for_again_without_a_rebuild(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    calls = []

    async def model(work, prompt, name, *args):
        calls.append(name)
        if name == 'build':
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            if calls.count('review') == 1:
                assert 'failed host validation' not in prompt
                return review_of(ids[:1])            # omits a scenario: invalid shape
            assert 'failed host validation' in prompt
            return review_of(ids)
        return two_scene_verdict(spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model)
    assert calls == ['build', 'review', 'review', 'judgment', 'judgment'] and proof['attempt'] == 1
    work = tmp_path / 'attempts' / proof['directory']
    assert 'exactly once' in json.loads((work / 'review-retry-1.json').read_text())['error']


def test_a_judge_rejected_adapter_is_rebuilt_not_re_executed(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    calls, judged = [], []

    async def model(work, prompt, name, *args):
        calls.append(name)
        if name == 'build':
            request = json.loads((work / 'request.json').read_text())
            if calls.count('build') == 2:
                assert request['repair_feedback'][-1]['judgment_failure']['judge_rejected'] is True
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        judged.append(work)
        if calls.count('build') == 1:
            return {'valid': False, 'issues': ['observe_js reads a stale copy'], 'scenarios': []}
        return two_scene_verdict(spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model)
    assert calls.count('build') == 2 and proof['attempt'] == 2



# --- review fixes ---------------------------------------------------------------------------

def test_a_patch_the_reaudit_says_breaks_an_accepted_scene_falls_back(game, tmp_path, monkeypatch):
    """An adapter finding on an out-of-scope accepted scene is global: the patch never runs."""
    spec, plan = two_scene_spec()
    original = plan.model_dump()
    reviews, executed = [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            return original
        if name == 'review':
            reviews.append(prompt)
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            if len(reviews) == 1:
                return review_of(ids, ['first'])
            return {**review_of(ids), 'issues': [{'kind': 'adapter', 'scenario_ids': ['second'],
                                                  'reason': 'the new insertion breaks second'}]}
        return two_scene_verdict(spec, ids=('second',))

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        executed.append([s.id for s in safe.scenarios])
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model)
    assert 'HOST SCOPE FOR THIS RE-AUDIT' in reviews[1]
    assert executed == [['second']]                                   # the round-1 accepted plan
    fallback = json.loads(next((tmp_path / 'attempts').glob('attempt-2-*/targeted-fallback.json')).read_text())
    assert 'global adapter issue' in fallback['reason']


def test_flagged_scene_a_carried_scene_depends_on_must_keep_its_id():
    _, dump = _plan_dump()
    dump['scenarios'][1]['depends_on'] = ['first']
    state = targeted.start_state(dump, review_of(['first', 'second'], ['first']))
    assert targeted.targeted_request(state)['keep_flagged_ids'] == ['first']


def test_last_round_keeps_the_plan_that_withholds_fewer_accepted_cases(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    original = plan.model_dump()
    original['insertions'] = [{'path': 'index.html', 'before': '</body>', 'rationale': 'fixtures',
                               'code': '<script>window.__evalHarness={setup(){return 1}}</script>'}]
    original['scenarios'][1]['prepare_js'] = 'window.__evalHarness.setup()'
    patch = copy.deepcopy(original)
    patch['insertions'] = [{**original['insertions'][0], 'code': '<script>window.__evalHarness={}</script>'}]
    reviews, executed = [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            return original if not reviews else patch
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            reviews.append(ids)
            return review_of(ids, ['first'] if len(reviews) == 1 else ['second'])   # repair broke 'second'
        return two_scene_verdict(spec, ids=('second',))

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        executed.append(safe.model_dump())
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model)
    assert reviews == [['first', 'second'], ['first', 'second']]
    assert [s['id'] for s in executed[0]['scenarios']] == ['second']
    assert executed[0]['insertions'] == original['insertions']        # without the breaking patch
    fallback = json.loads(next((tmp_path / 'attempts').glob('attempt-2-*/targeted-fallback.json')).read_text())
    assert fallback['chosen'] == 'accepted_plan' and fallback['regressed_scenario_ids'] == ['second']


def test_a_crashed_audit_call_is_not_re_asked_as_malformed(game, tmp_path, monkeypatch, no_real_waits):
    from app.services.scene_harness import InvalidAttempt
    spec, plan = two_scene_spec()
    calls = []

    async def model(work, prompt, name, *args):
        calls.append(name)
        if name == 'build':
            return plan.model_dump()
        raise InvalidAttempt('review exited 1: Error: stream disconnected')

    with pytest.raises(InvalidAttempt, match='invalid attempts'):
        run(game, tmp_path, spec, model)
    per_round = 1 + model_call_retry.PROCESS_EXIT_RETRIES
    assert calls == (['build'] + ['review'] * per_round) * 2
    assert not list((tmp_path / 'attempts').glob('*/review-retry-*.json'))


@pytest.mark.parametrize('name', ['judgment', 'review'])
def test_only_the_judge_material_omits_the_targeted_repair_scope(tmp_path, monkeypatch, name):
    """Like the official build-history exclusion: the judge prompt never carries repair scope,
    while the archived request.json (and the judge's working copy) stays byte-identical."""
    from unittest.mock import AsyncMock
    from app.services.scene_harness import invoke_json
    (tmp_path / 'source').mkdir()
    (tmp_path / 'source/index.html').write_text('<html>game</html>')
    request = {'entry': 'index.html', 'rubric_specification': {'frozen': 'contract'}, 'repair_feedback': [],
               'targeted_repair': {'flagged_scenario_ids': ['s'], 'carried_forward_scenarios': []}}
    (tmp_path / 'request.json').write_text(json.dumps(request))
    (tmp_path / 'plan.json').write_text(json.dumps({'scenarios': [{'id': 's', 'depends_on': []}]}))
    (tmp_path / 'runtime.json').write_text(json.dumps([{'id': 's', 'events': [], 'samples': []}]))

    async def launch(*args, **kwargs):
        output = Path(args[args.index('--output-last-message') + 1])

        class Process:
            pid, returncode = 1234, 0

            async def communicate(self, payload):
                prompt = payload.decode()
                actual = json.loads(prompt[prompt.index('{"request.json":'):])['request.json']
                assert ('targeted_repair' in actual) == (name == 'review')
                output.write_text(json.dumps({'valid': True}))
                return b'', b''
        return Process()
    monkeypatch.setattr('app.services.scene_harness.asyncio.create_subprocess_exec', launch)
    monkeypatch.setattr('app.services.scene_harness.reap_model_process',
                        AsyncMock(return_value={'status': 'termination_sent_and_leader_reaped'}))
    monkeypatch.setattr('app.services.scene_harness.shutil.which', lambda _: 'codex')
    asyncio.run(invoke_json(tmp_path, 'Judge', name, 'codex+gpt-6-astra', 60))
    assert json.loads((tmp_path / 'request.json').read_text()) == request


def test_a_usage_limit_through_every_judgment_attempt_stops_as_quota(game, tmp_path, monkeypatch, no_real_waits):
    spec, plan = two_scene_spec()

    async def model(work, prompt, name, *args):
        if name == 'build':
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        raise JudgeUnmeasurable('usage_limit', "You've hit your usage limit. Try again in 10 minutes.")

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    with pytest.raises(JudgeUnmeasurable) as caught:
        run(game, tmp_path, spec, model)
    assert caught.value.kind == 'quota'
    # Waited in place up to the per-call budget, then stopped as quota (never a partial result).
    assert no_real_waits == [600 + model_call_retry.USAGE_LIMIT_MARGIN_SECONDS] * model_call_retry.USAGE_LIMIT_MAX_WAITS


def test_a_judge_rejection_without_repairs_left_is_re_executed_once(game, tmp_path, monkeypatch):
    from app.services.scene_harness import InvalidAttempt
    spec, plan = two_scene_spec()
    executions = []

    async def model(work, prompt, name, *args):
        if name == 'build':
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        return {'valid': False, 'issues': ['stale observation'], 'scenarios': []}

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        executions.append(work.name)
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    with pytest.raises(InvalidAttempt, match='invalid attempts'):
        run(game, tmp_path, spec, model, max_attempts=1)
    assert len(executions) == 2


@pytest.mark.parametrize('message,expected', [
    ("You've hit your usage limit. Try again at Nov 24th, 2026 5:12 PM.", (datetime(2026, 11, 24, 17, 12) - datetime(2026, 11, 20, 15, 0)).total_seconds()),
    ("you've hit your usage limit. try again at 12:30 am", 9.5 * 3600),
    ("You've hit your usage limit. Please try again later.", float('inf')),
    ("You've hit your usage limit.", None),
])
def test_usage_limit_reset_formats(message, expected):
    assert model_call_retry.usage_limit_reset_seconds(message, now=datetime(2026, 11, 20, 15, 0)) == expected


def test_an_unparseable_or_distant_usage_limit_stops_instead_of_waiting():
    for message in ("You've hit your usage limit. Please try again later.",
                    "You've hit your usage limit. Try again at Nov 24th, 2030 5:12 PM."):
        with pytest.raises(JudgeUnmeasurable) as caught:
            model_call_retry.retry_delay(JudgeUnmeasurable('usage_limit', message), 0)
        assert caught.value.kind == 'quota'


def test_legacy_stop_lists_know_the_usage_limit():
    from scripts import artifact_stage_retry, run_acceptance
    assert 'usage_limit' in artifact_stage_retry.INFRASTRUCTURE_KINDS
    assert 'usage_limit' in run_acceptance.STOP_KINDS
    assert not JudgeUnmeasurable('usage_limit', 'x').retryable


def test_definitions_inside_a_bridge_iife_are_not_globals():
    code = ("<script>window.__evalHarness=(()=>{function checkpoint(){} const position=2;"
            "return {a(){}}})();var Top=1;function g(){var inner=1}</script>")
    assert targeted.global_definitions(code) == {'__evalHarness', 'Top', 'g'}


def test_scene_use_reads_only_the_scene_javascript():
    uses = targeted.scene_uses
    assert uses({'prepare_js': 'window.A.ready()', 'goal': 'B appears'}, {'A', 'B'}) == {'A'}
    assert uses({'observe_js': 'state.position.x', 'tests': 'checkpoint position'}, {'position', 'checkpoint'}) == set()
    assert uses({'actions': [{'until_js': '__evalHarness.done()'}]}, {'__evalHarness'}) == {'__evalHarness'}
    assert uses({'prepare_js': "window['A'].x"}, {'A'}) == {'A'}



# --- second review round -------------------------------------------------------------------

def _runtime_with_unfinished(ids, unfinished, interruption=None):
    rows = runtime_for(ids)
    for row in rows:
        row['error_collection'] = {'completed': row['id'] != unfinished}
        if row['id'] == unfinished and interruption:
            row['integrity_error'] = interruption
    return rows


def test_an_unnamed_scene_error_is_traced_through_runtime_and_repaired(game, tmp_path, monkeypatch):
    """'acquisition condition must return a boolean' names no scene; runtime.json does."""
    from app.services.scene_harness import InvalidAttempt
    spec, plan = two_scene_spec()
    builds, executed = [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(json.loads((work / 'request.json').read_text()))
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        return two_scene_verdict(spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        executed.append(work.name)
        ids = [s.id for s in safe.scenarios]
        if len(executed) <= 2:
            (work / 'runtime.json').write_text(json.dumps(_runtime_with_unfinished(ids, 'second')))
            raise InvalidAttempt('acquisition condition must return a boolean')
        return runtime_for(ids)

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model)
    assert len(executed) == 3 and builds[1]['targeted_repair']['flagged_scenario_ids'] == ['second']


def test_a_host_stall_is_re_run_before_the_scene_is_blamed(game, tmp_path, monkeypatch):
    from app.services.scene_harness import InvalidAttempt
    spec, plan = two_scene_spec()
    builds, executed = [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(name)
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        return two_scene_verdict(spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        executed.append(work.name)
        ids = [s.id for s in safe.scenarios]
        if len(executed) <= 2:
            (work / 'runtime.json').write_text(json.dumps(_runtime_with_unfinished(
                ids, 'first', {'kind': 'driver_interruption_or_clock_discontinuity'})))
            raise InvalidAttempt('first: driver interruption or clock discontinuity of 45 s')
        return runtime_for(ids)

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model)
    assert len(executed) == 3 and builds == ['build']      # two stalls re-run, never repaired


def test_a_transient_model_failure_during_acquisition_waits_without_spending_host_rounds(
        game, tmp_path, monkeypatch, no_real_waits):
    spec, plan = two_scene_spec()
    executed = []

    async def model(work, prompt, name, *args):
        if name == 'build':
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        return two_scene_verdict(spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        executed.append(work.name)
        if len(executed) <= 4:   # more failures than host rounds: waits are budgeted separately
            raise JudgeUnmeasurable('rate_limit', 'Too many requests from the adaptive actor')
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    from app.services import scene_harness
    monkeypatch.setattr(scene_harness, 'ADVISORY_HOST_ROUNDS', 1)
    results, proof = run(game, tmp_path, spec, model)
    assert len(executed) == 5 and no_real_waits == list(model_call_retry.BACKOFF_SECONDS)


def test_a_long_usage_limit_during_acquisition_stops_as_quota(game, tmp_path, monkeypatch, no_real_waits):
    spec, plan = two_scene_spec()

    async def model(work, prompt, name, *args):
        if name == 'build':
            return plan.model_dump()
        ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
        return review_of(ids)

    async def execute(*args, **kwargs):
        raise JudgeUnmeasurable('usage_limit', "You've hit your usage limit. Try again in 3 days 1 hour.")

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    with pytest.raises(JudgeUnmeasurable) as caught:
        run(game, tmp_path, spec, model)
    assert caught.value.kind == 'quota' and no_real_waits == []


def test_a_persistent_snapshot_failure_ends_instead_of_looping(game, tmp_path, monkeypatch):
    from app.services import scene_harness
    from app.services.scene_harness import InvalidAttempt
    spec, plan = two_scene_spec()
    calls = []

    def broken_snapshot(*args, **kwargs):
        calls.append(1)
        raise OSError('source volume is gone')

    async def model(*args, **kwargs):
        raise AssertionError('no model call is reached')

    monkeypatch.setattr(scene_harness, 'snapshot', broken_snapshot)
    with pytest.raises(InvalidAttempt, match='invalid attempts'):
        run(game, tmp_path, spec, model)
    assert len(calls) == scene_harness.ADVISORY_MODEL_ROUNDS


def test_a_judgment_failure_with_a_repair_left_rebuilds(game, tmp_path, monkeypatch):
    from app.services.scene_harness import InvalidAttempt
    spec, plan = two_scene_spec()
    builds = []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(json.loads((work / 'request.json').read_text()))
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        if len(builds) == 1:
            raise InvalidAttempt('judgment input exceeds the character budget')
        return two_scene_verdict(spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model)
    assert len(builds) == 2 and builds[1]['repair_feedback'][-1]['judgment_failure']['occurrence'] == 1


def test_dependency_order_honours_check_prerequisites():
    scenes = [{'id': 'A', 'depends_on': [], 'atomic_checks': [{'atom_id': 'a', 'case_id': 'x', 'prerequisites': [
                  {'atom_id': 'c', 'case_id': 'x'}]}]},
              {'id': 'B', 'depends_on': [], 'atomic_checks': [{'atom_id': 'b', 'case_id': 'x', 'prerequisites': [
                  {'atom_id': 'a', 'case_id': 'x'}]}]},
              {'id': 'C', 'depends_on': [], 'atomic_checks': [{'atom_id': 'c', 'case_id': 'x'}]}]
    assert [s['id'] for s in targeted._dependency_order(scenes)] == ['C', 'A', 'B']


def test_a_scene_using_a_frozen_wrapper_of_a_changed_definition_is_reaudited():
    _, dump = _plan_dump()
    dump['insertions'].append({'path': 'index.html', 'before': '</body>', 'rationale': 'wrapper',
                               'code': '<script>window.W={go(){return window.A.ready()}}</script>'})
    dump['scenarios'][1]['prepare_js'] = 'window.W.go()'
    state = targeted.start_state(dump, review_of(['first', 'second'], ['first']))
    patch = {'summary': 'p', 'scenarios': [copy.deepcopy(dump['scenarios'][0])], 'unplannable': [],
             'insertions': [{'path': 'index.html', 'before': '</body>', 'code': '<script>window.A={}</script>',
                             'rationale': 'repair'}]}
    merged, scope, record = targeted.merge_patch(state, patch)
    assert record['rescoped_accepted_scenario_ids'] == ['second']
    assert record['changed_global_definitions'] == ['A', 'W']


def test_a_patch_may_cover_a_disputed_unplannable_case():
    _, dump = _plan_dump()
    first, second = dump['scenarios']
    second_key = targeted.scenario_cases(second)[0]
    dump['scenarios'] = [first]
    dump['unplannable'] = [{'atom_id': second_key['atom_id'], 'case_id': second_key['case_id'], 'reason': 'no route'}]
    state = targeted.start_state(dump, review_of(['first'], ['first']))
    assert targeted.targeted_request(state)['open_unplannable_cases'] == [
        {'atom_id': second_key['atom_id'], 'case_id': second_key['case_id']}]
    patch = {'summary': 'p', 'insertions': [], 'unplannable': [], 'scenarios': [copy.deepcopy(first), copy.deepcopy(second)]}
    merged, scope, record = targeted.merge_patch(state, patch)
    assert merged['unplannable'] == [] and sorted(scope) == ['first', 'second']
    assert record['covered_formerly_unplannable_cases'] == [[second_key['atom_id'], second_key['case_id']]]


def test_a_patch_with_duplicate_scenario_ids_is_rejected():
    _, dump = _plan_dump()
    state = targeted.start_state(dump, review_of(['first', 'second'], ['first']))
    with pytest.raises(ValueError, match='duplicate'):
        targeted.merge_patch(state, {'summary': 'p', 'insertions': [], 'unplannable': [],
                                     'scenarios': [copy.deepcopy(dump['scenarios'][0])] * 2})


def test_a_reworded_rationale_is_not_new_code():
    _, dump = _plan_dump()
    dump['scenarios'][1]['prepare_js'] = 'window.A.ready()'
    state = targeted.start_state(dump, review_of(['first', 'second'], ['first']))
    patch = copy.deepcopy(dump)
    patch['insertions'][0]['rationale'] = 'the same bridge, described differently'
    merged, scope, record = targeted.merge_patch(state, patch)
    assert record['new_insertion_count'] == 0 and record['rescoped_accepted_scenario_ids'] == []


def test_a_malformed_scoped_audit_stays_malformed():
    scoped, dropped = targeted.scope_audit({'checked_scenario_ids': ['first'], 'bridge_safety': 'inert',
                                            'bridge_reason': 'x', 'issues': None}, {'second'})
    assert scoped['issues'] is None and dropped == []


def test_a_reset_time_that_just_passed_means_now_and_capacity_is_transient():
    now = datetime(2026, 11, 20, 15, 10)
    assert model_call_retry.usage_limit_reset_seconds("You’ve hit your usage limit. Try again at 3:05 PM.", now=now) == 0.0
    assert detect_infra_failure('Selected model is at capacity. Please try a different model.')[0] == 'service'


def test_the_new_modules_are_part_of_the_evaluator_fingerprint():
    from app.services.evidence_contract import EVALUATOR_FILES
    assert {'app/services/scene_targeted_repair.py', 'app/services/model_call_retry.py'} <= set(EVALUATOR_FILES)



# --- third review round --------------------------------------------------------------------

def _clean_model(spec, plan, judgment):
    async def model(work, prompt, name, *args):
        if name == 'build':
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        return await judgment(work, prompt)
    return model


def _executes(monkeypatch, record=None):
    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        if record is not None:
            record.append(work.name)
        return runtime_for([s.id for s in safe.scenarios])
    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)


def test_a_transient_burst_in_one_judgment_is_waited_out_in_place(game, tmp_path, monkeypatch, no_real_waits):
    spec, plan = two_scene_spec()
    calls = []

    async def judgment(work, prompt):
        calls.append(1)
        if len(calls) <= 3:
            raise JudgeUnmeasurable('service', 'Selected model is at capacity. Please try a different model.')
        return two_scene_verdict(spec)

    _executes(monkeypatch)
    results, proof = run(game, tmp_path, spec, _clean_model(spec, plan, judgment))
    assert proof['independent_judgments'] == 2 and no_real_waits == list(model_call_retry.BACKOFF_SECONDS[:3])


def test_a_usage_limit_waited_out_in_the_first_judgment_still_runs_the_second(game, tmp_path, monkeypatch, no_real_waits):
    spec, plan = two_scene_spec()
    calls = []

    async def judgment(work, prompt):
        calls.append(1)
        if len(calls) == 1:
            raise JudgeUnmeasurable('usage_limit', "You\u2019ve hit your usage limit. Try again in 10 minutes.")
        return two_scene_verdict(spec)

    _executes(monkeypatch)
    results, proof = run(game, tmp_path, spec, _clean_model(spec, plan, judgment))
    assert proof['independent_judgments'] == 2 and len(calls) == 3


def test_a_short_usage_limit_on_the_last_judgment_attempt_is_waited_for(game, tmp_path, monkeypatch, no_real_waits):
    spec, plan = two_scene_spec()
    calls = []

    async def judgment(work, prompt):
        calls.append(1)
        if len(calls) <= 2:
            return {'valid': True, 'issues': [], 'scenarios': []}          # fails host validation
        if len(calls) == 3:
            raise JudgeUnmeasurable('usage_limit', "You\u2019ve hit your usage limit. Try again in 5 minutes.")
        return two_scene_verdict(spec)

    _executes(monkeypatch)
    results, proof = run(game, tmp_path, spec, _clean_model(spec, plan, judgment))
    assert proof['independent_judgments'] == 2 and no_real_waits == [300 + model_call_retry.USAGE_LIMIT_MARGIN_SECONDS]


def test_a_crashing_judge_is_re_run_on_the_accepted_plan_never_rebuilt(game, tmp_path, monkeypatch, no_real_waits):
    from app.services.scene_harness import InvalidAttempt
    spec, plan = two_scene_spec()
    builds, executions = [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(1)
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        raise InvalidAttempt('judgment-002 exited 1: Error: stream disconnected before completion')

    _executes(monkeypatch, executions)
    with pytest.raises(InvalidAttempt, match='model calls kept failing'):
        run(game, tmp_path, spec, model)
    assert builds == [1] and len(executions) == 1 + model_call_retry.PROCESS_EXIT_RETRIES


def test_a_judge_timeout_is_retried_without_a_rebuild(game, tmp_path, monkeypatch, no_real_waits):
    spec, plan = two_scene_spec()
    builds, calls = [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(1)
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError('judgment model call timed out after 900s')
        return two_scene_verdict(spec)

    _executes(monkeypatch)
    results, proof = run(game, tmp_path, spec, model)
    assert builds == [1] and proof['independent_judgments'] == 2


def test_failure_counts_start_again_for_a_rebuilt_plan(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    builds, executions, judged = [], [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(1)
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        judged.append(1)
        if len(builds) == 1:
            return {'valid': False, 'issues': ['stale observation'], 'scenarios': []}
        return two_scene_verdict(spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        executions.append(len(builds))
        if executions.count(len(builds)) == 1:     # every plan's first execution fails once
            raise TaskCaptureFailure('first: game boot readiness timed out')
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model)
    # Plan 2's first failure is re-run like plan 1's, not counted as a repeat and withheld.
    assert executions == [1, 1, 2, 2] and json.loads(
        (tmp_path / 'attempts' / proof['directory'] / 'blocked-adapter.json').read_text())['cases'] == []


def test_a_teardown_failure_after_completed_scenes_is_not_blamed_on_one(tmp_path):
    from app.services.scene_harness import _unfinished_runtime_scene
    rows = [{'id': 'source_scene', 'capture_status': 'source'},
            {'id': 'second', 'error_collection': {'completed': True}}]
    (tmp_path / 'runtime.json').write_text(json.dumps(rows))
    assert _unfinished_runtime_scene(tmp_path, ['source_scene', 'second']) is None
    rows.append({'id': 'third', 'error_collection': {'completed': False}})
    (tmp_path / 'runtime.json').write_text(json.dumps(rows))
    assert _unfinished_runtime_scene(tmp_path, ['source_scene', 'second', 'third']) == 'third'


def test_a_prerequisite_case_of_an_accepted_scene_must_stay_planned():
    _, dump = _plan_dump()
    first_key = targeted.scenario_cases(dump['scenarios'][0])[0]
    dump['scenarios'][1]['atomic_checks'][0]['prerequisites'] = [
        {'atom_id': first_key['atom_id'], 'case_id': first_key['case_id']}]
    state = targeted.start_state(dump, review_of(['first', 'second'], ['first']))
    assert targeted.targeted_request(state)['keep_flagged_cases'] == [
        {'atom_id': first_key['atom_id'], 'case_id': first_key['case_id']}]
    with pytest.raises(ValueError, match='prerequisite cases'):
        targeted.merge_patch(state, {'summary': 'p', 'insertions': [], 'scenarios': [], 'unplannable': [
            {'atom_id': first_key['atom_id'], 'case_id': first_key['case_id'], 'reason': 'no route'}]})


def test_batched_judge_exits_and_official_quota_wording_are_classified():
    from app.services.scene_harness import InvalidAttempt
    crash = InvalidAttempt('judgment-002 exited 1: Error: stream disconnected')
    assert model_call_retry.retry_delay(crash, 0, call_name='judgment') == model_call_retry.PROCESS_EXIT_WAIT_SECONDS
    assert model_call_retry.transient_kind(crash) == 'process_exit'
    assert detect_infra_failure('You have reached your usage limit for this key')[0] == 'quota'
    assert detect_infra_failure('You\u2019ve hit your usage limit. Try again at 3:42 PM.')[0] == 'usage_limit'


def test_the_targeted_loop_never_publishes_a_judgment_missing_a_slot(game, tmp_path, monkeypatch, no_real_waits):
    """The official default publishes the fused partial result; the targeted loop waits and re-runs."""
    from app.services.scene_harness import InvalidAttempt
    spec, plan = two_scene_spec()
    executions, judged_in = [], []

    async def judgment(work, prompt):
        judged_in.append(len(executions))
        if judged_in.count(len(executions)) == 1:   # each run's first judgment call succeeds
            return two_scene_verdict(spec)
        raise JudgeUnmeasurable('rate_limit', 'Too many requests')    # the other slot never does

    async def model(work, prompt, name, *args):
        if name == 'build':
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        return await judgment(work, prompt)

    _executes(monkeypatch, executions)
    with pytest.raises(InvalidAttempt, match='model calls kept failing'):
        run(game, tmp_path, spec, model)
    assert len(executions) == 1 + len(model_call_retry.BACKOFF_SECONDS)
    assert not list((tmp_path / 'attempts').glob('*/result.json'))


# --- fourth review round -------------------------------------------------------------------

def test_a_slot_lost_mostly_to_validation_still_publishes_the_accepted_one(game, tmp_path, monkeypatch, no_real_waits):
    spec, plan = two_scene_spec()
    calls, executions = [], []

    async def judgment(work, prompt):
        calls.append(1)
        if len(calls) == 1:
            return two_scene_verdict(spec)
        if len(calls) in (2, 3):
            return {'valid': True, 'issues': [], 'scenarios': []}           # fails host validation
        raise TimeoutError('judgment model call timed out after 900s')

    _executes(monkeypatch, executions)
    results, proof = run(game, tmp_path, spec, _clean_model(spec, plan, judgment))
    assert len(executions) == 1 and proof['independent_judgments'] == 1


def test_validation_failures_rebuild_even_when_the_last_slot_timed_out(game, tmp_path, monkeypatch, no_real_waits):
    spec, plan = two_scene_spec()
    builds, calls = [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(1)
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        calls.append(1)
        if len(builds) == 2:
            return two_scene_verdict(spec)
        if len(calls) <= 3:
            return {'valid': True, 'issues': [], 'scenarios': []}           # slot 1: validation x3
        raise TimeoutError('judgment model call timed out after 900s')     # slot 2: timeouts

    _executes(monkeypatch)
    results, proof = run(game, tmp_path, spec, model)
    assert builds == [1, 1]


def test_a_crashed_adaptive_actor_is_waited_out_not_blamed_on_its_scene(game, tmp_path, monkeypatch, no_real_waits):
    from app.services.scene_harness import InvalidAttempt
    spec, plan = two_scene_spec()
    builds, executions = [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(1)
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        return two_scene_verdict(spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        executions.append(work.name)
        if len(executions) <= 2:
            (work / 'runtime.json').write_text(json.dumps(_runtime_with_unfinished(['first', 'second'], 'first')))
            raise InvalidAttempt('acquire-0002 exited 1: Error: stream disconnected before completion')
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model)
    assert builds == [1] and len(executions) == 3
    assert no_real_waits == [model_call_retry.PROCESS_EXIT_WAIT_SECONDS] * 2
    assert json.loads((tmp_path / 'attempts' / proof['directory'] / 'blocked-adapter.json').read_text())['cases'] == []


# --- the evaluation-method policy in the targeted advisory loop -----------------------------

def verdict_for_plan(work, spec):
    """The judgment a judge returns for whatever safe plan actually runs."""
    plan = json.loads((work / 'plan.json').read_text())
    full = fixtures['verdict'](spec)['scenarios'][0]['checks']
    by_key = {(check['atom_id'], check['case_id']): check for check in full}
    return {'valid': True, 'issues': [], 'scenarios': [
        {'id': scene['id'], 'checks': [copy.deepcopy(by_key[(c['atom_id'], c['case_id'])])
                                       for c in scene['atomic_checks']]}
        for scene in plan['scenarios']]}


def default_policy():
    return evaluation_policy.bindable(evaluation_policy.resolve('T063'))   # no task rule: two rounds


def three_round_policy():
    return evaluation_policy.bindable(evaluation_policy.resolve('T063', rounds=3))


def stub_execution(monkeypatch, executed, freezes):
    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        freezes.append(options.get('freeze_clock'))
        executed.append([s.id for s in safe.scenarios])
        return runtime_for([s.id for s in safe.scenarios])
    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)


def test_the_policy_budget_pays_for_a_second_targeted_repair(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    original = plan.model_dump()
    builds, reviews, executed, freezes = [], [], [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(prompt)
            if len(builds) == 1:
                return original
            return {'summary': 'repair', 'insertions': [],
                    'scenarios': [copy.deepcopy(original['scenarios'][0])]}
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            reviews.append(prompt)
            return review_of(ids, ['first'] if len(reviews) < 3 else [])
        return verdict_for_plan(work, spec)

    stub_execution(monkeypatch, executed, freezes)
    results, _ = run(game, tmp_path, spec, model, policy=three_round_policy())
    # One build plus two targeted repairs, then the repaired scene runs beside the accepted one.
    assert len(builds) == 3 and executed == [['first', 'second']]
    assert freezes == [True]                      # the default policy freezes the prepared clock
    assert all(not d.get('cause') for d in results[0]['diagnostics'])
    assert results[0]['scene_status'] == 'PASS'


def test_the_decision_clock_policy_reaches_the_executor_and_a_plain_policy_does_not(
        game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    original = plan.model_dump()
    pauses = []

    async def model(work, prompt, name, *args):
        if name == 'build':
            return original
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids, [])
        return verdict_for_plan(work, spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        pauses.append(options.get('pause_for_decisions'))
        return runtime_for([s.id for s in safe.scenarios])
    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)

    timed = evaluation_policy.bindable(evaluation_policy.resolve('T149', requested='per-parent-anchored-timed'))
    run(game, tmp_path, spec, model, policy=timed)
    # Only the policy that names it stops page time while the actor decides.
    assert pauses == [True]
    plain = evaluation_policy.bindable(evaluation_policy.resolve('T149', requested='per-parent-anchored'))
    pauses.clear()
    second = tmp_path / 'plain'
    second.mkdir()
    run(game, second, spec, model, policy=plain)
    assert pauses == [None]


def test_without_a_policy_the_budget_still_stops_after_one_repair(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    original = plan.model_dump()
    builds, executed, freezes = [], [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(prompt)
            if len(builds) == 1:
                return original
            return {'summary': 'repair', 'insertions': [],
                    'scenarios': [copy.deepcopy(original['scenarios'][0])]}
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids, ['first'])          # never accepted
        return verdict_for_plan(work, spec)

    stub_execution(monkeypatch, executed, freezes)
    results, _ = run(game, tmp_path, spec, model)
    assert len(builds) == 2 and executed == [['second']] and freezes == [None]
    assert results[0]['scene_status'] == 'EVALUATION_BLOCKED'
    # The same run under the policy spends one more round before withholding.
    second = tmp_path / 'policy'
    second.mkdir()
    builds.clear()
    executed.clear()
    run(game, second, spec, model, policy=three_round_policy())
    assert len(builds) == 3
    # The default policy spends the pre-review budget: one build and one repair.
    third = tmp_path / 'default'
    third.mkdir()
    builds.clear()
    executed.clear()
    run(game, third, spec, model, policy=default_policy())
    assert len(builds) == 2


def test_a_global_defect_that_cannot_be_rebuilt_still_publishes_a_judgment(game, tmp_path, monkeypatch):
    """A1: a complete plan with a global adapter defect was rebuilt into unusable plans."""
    spec, plan = two_scene_spec()
    original = plan.model_dump()
    builds, executed, freezes = [], [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(prompt)
            if len(builds) == 1:
                return original
            broken = copy.deepcopy(original)
            broken['scenarios'][0]['atomic_checks'].pop()     # omits a frozen case
            return broken
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids, (), bridge='unsafe')        # global adapter defect every time
        return verdict_for_plan(work, spec)

    stub_execution(monkeypatch, executed, freezes)
    results, proof = run(game, tmp_path, spec, model, policy=three_round_policy())
    # Every rebuild was unusable, yet the last complete plan still yields an evaluator-error judgment.
    # Every scene is withheld, so the executor is never started.
    assert len(builds) == 3 and executed == []
    assert results[0]['scene_status'] == 'EVALUATION_BLOCKED'
    assert results[0]['required_case_count'] == 2 and len(results[0]['diagnostics']) == 2
    work = tmp_path / 'attempts' / proof['directory']
    assert json.loads((work / 'host-reexecution.json').read_text())['reason'].startswith(
        'the complete rebuild of a plan with a global adapter defect failed')


def test_the_policy_rules_reach_the_builder_the_reviewer_and_the_judge(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    original = plan.model_dump()
    prompts, executed, freezes = {}, [], []

    async def model(work, prompt, name, *args):
        prompts.setdefault('judge' if name.startswith('judgment') else name, prompt)
        if name == 'build':
            return original
        if name == 'review':
            return review_of([s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']], [])
        return verdict_for_plan(work, spec)

    stub_execution(monkeypatch, executed, freezes)
    policy = evaluation_policy.bindable(evaluation_policy.resolve('T009'))
    _, proof = run(game, tmp_path, spec, model, policy=policy)
    for name in ('build', 'review'):
        assert 'advisory_model_rounds = 3' in prompts[name] and 'WITHHOLD SCOPE = ATOM' in prompts[name]
        assert 'freeze_clock = preparation' in prompts[name]
    assert 'SHARED TRIGGER SCOPE' in prompts['build'] and 'SHARED TRIGGER SCOPE' in prompts['review']
    assert 'SHARED TRIGGER SCOPE' in prompts['judge']
    assert freezes == [True]
    # The builder reads the policy from its frozen request, not from the prompt alone.
    request = json.loads((tmp_path / 'attempts' / proof['directory'] / 'request.json').read_text())
    assert request['evaluation_policy'] == policy and 'shared_trigger_scope' in json.dumps(policy)


def test_a_legacy_policy_keeps_the_prompts_of_a_run_without_a_policy(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    original = plan.model_dump()
    prompts, executed, freezes = [], [], []

    async def model(work, prompt, name, *args):
        if name in ('build', 'review'):
            prompts.append(prompt)
        if name == 'build':
            return original
        if name == 'review':
            return review_of([s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']], [])
        return verdict_for_plan(work, spec)

    stub_execution(monkeypatch, executed, freezes)
    run(game, tmp_path, spec, model)
    plain = list(prompts)
    prompts.clear()
    legacy = evaluation_policy.bindable(evaluation_policy.resolve('T009', requested='legacy-v5'))
    legacy_dir = tmp_path / 'legacy'
    legacy_dir.mkdir()
    run(game, legacy_dir, spec, model, policy=legacy)
    # The legacy policy is the pre-policy behaviour, so not one prompt byte changes.
    assert prompts == plain and all('EVALUATION POLICY' not in text for text in plain)
    assert freezes == [None, None]


def prefixed_candidate(original):
    """The first scene starts natively (Enter) before its preparation: a native prefix of one action."""
    candidate = copy.deepcopy(original)
    scene = candidate['scenarios'][0]
    scene.update(prepare_js='window.__prepare()', prepare_after_actions=1,
                 actions=[{'kind': 'press', 'key': 'Enter'}, *scene['actions']])
    return candidate


def test_the_native_prefix_policy_admits_a_prefix_and_tells_builder_reviewer_and_judge(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    candidate = prefixed_candidate(plan.model_dump())
    prompts, schemas, options = {}, [], []

    async def model(work, prompt, name, *args):
        prompts.setdefault('judge' if name.startswith('judgment') else name, prompt)
        if name == 'build':
            schemas.append(json.loads((work / 'schema.json').read_text()))
            return candidate
        if name == 'review':
            return review_of([s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']], [])
        return verdict_for_plan(work, spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **kwargs):
        options.append(kwargs)
        rows = runtime_for([s.id for s in safe.scenarios])
        rows[0]['preparation'] = {'after_action_index': safe.scenarios[0].prepare_after_actions}
        return rows
    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    policy = evaluation_policy.bindable(evaluation_policy.resolve('T016'))
    assert policy['settings']['native_prefix'] is True
    _, proof = run(game, tmp_path, spec, model, policy=policy)
    assert options == [{'freeze_clock': True, 'pause_for_decisions': True, 'native_prefix': True}]
    for name in ('build', 'review'):
        assert 'settings.native_prefix = true' in prompts[name] and 'not a requirement' in prompts[name]
    assert 'prepare_after_actions' in schemas[0]['$defs']['Scenario']['properties']
    assert 'NATIVE PREFIX: in each scenario whose preparation.after_action_index is n > 0' in prompts['judge']
    saved = json.loads((tmp_path / 'attempts' / proof['directory'] / 'plan.json').read_text())
    assert saved['scenarios'][0]['prepare_after_actions'] == 1


def test_without_the_native_prefix_policy_a_prefixed_plan_is_repaired_by_the_builder(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    original = plan.model_dump()
    builds, prompts, options = [], {}, []

    async def model(work, prompt, name, *args):
        prompts.setdefault('judge' if name.startswith('judgment') else name, prompt)
        if name == 'build':
            assert 'prepare_after_actions' not in (work / 'schema.json').read_text()
            builds.append(json.loads((work / 'request.json').read_text()))
            return prefixed_candidate(original) if len(builds) == 1 else original
        if name == 'review':
            return review_of([s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']], [])
        return verdict_for_plan(work, spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **kwargs):
        options.append(kwargs)
        return runtime_for([s.id for s in safe.scenarios])
    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, _ = run(game, tmp_path, spec, model, policy=default_policy())
    # Refused as an invalid candidate before review; the builder repairs it and nothing is dropped silently.
    assert len(builds) == 2 and options == [{'freeze_clock': True}]
    assert 'prepare_after_actions is unavailable' in builds[1]['repair_feedback'][0]['error']
    assert builds[1]['previous_candidate']['scenarios'][0]['prepare_after_actions'] == 1
    assert all('native_prefix = true' not in prompts[name] for name in ('build', 'review'))
    assert 'NATIVE PREFIX' not in prompts['judge']
    assert results[0]['scene_status'] == 'PASS'


def test_a_policy_needs_the_advisory_loop_it_belongs_to(game, tmp_path):
    from app.services.scene_harness import InvalidAttempt
    strict = fixtures['specification'](cases=['first input', 'second input'])   # independent review, not advisory

    async def model(*args, **kwargs):
        raise AssertionError('no model call may reach a refused run')

    with pytest.raises(InvalidAttempt, match='advisory scene loop'):
        asyncio.run(evaluate_scenes(
            source=game, entry='index.html', criteria=fixtures['criteria'](strict),
            prompt=strict['input']['task_prompt'], destination=tmp_path / 'strict',
            rubric_specification=strict, model_call=model, harness_id='mock', max_attempts=1,
            evaluation_policy=default_policy()))
    with pytest.raises(InvalidAttempt, match='frozen rubric specification'):
        asyncio.run(evaluate_scenes(
            source=game, entry='index.html', criteria=[{'id': 'C1'}], prompt='move',
            destination=tmp_path / 'plain', harness_id='mock', model_call=model, max_attempts=1,
            evaluation_policy=default_policy()))


def test_an_oversized_scene_is_withheld_after_the_repairs_not_run_again_identically(game, tmp_path, monkeypatch):
    """P16: evidence that exceeds the judge's input budget exceeds it again on an identical run."""
    from app.services.scene_harness import JudgmentInputOverflow
    spec, plan = two_scene_spec()
    builds, executed, freezes, judged = [], [], [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(prompt)
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        ids = [row['id'] for row in json.loads((work / 'runtime.json').read_text())]
        judged.append(ids)
        if 'first' in ids:
            raise JudgmentInputOverflow("source/evidence bundle exceeds the model input character budget "
                                        "before judgment: {'scenarios': ['first']}", ['first'])
        return verdict_for_plan(work, spec)

    stub_execution(monkeypatch, executed, freezes)
    results, proof = run(game, tmp_path, spec, model, policy=default_policy())
    # Round 1 overflows and is rebuilt; round 2 overflows again, so 'first' is withheld and 'second' judged.
    assert len(builds) == 2
    assert executed == [['first', 'second'], ['first', 'second'], ['second']]
    assert judged[-1] == ['second']
    work = tmp_path / 'attempts' / proof['directory']
    reason = json.loads((work / 'host-reexecution.json').read_text())['reason']
    assert reason.startswith("judgment evidence of first exceeds the judge's input budget")
    assert [r['scene_status'] for r in results] != [] and len(executed) == 3


def test_an_empty_scope_finding_is_described_as_shared_by_every_scene():
    """P17: global scope is for a defect every scenario shares; particular checks name their owners."""
    from app.services.scene_advisory import AUDIT_PROMPT
    assert "Use global scope only for a defect every scenario shares" in AUDIT_PROMPT
    assert "names the scenarios that own them" in AUDIT_PROMPT


def _omitting_model(spec, plan, keep, builds, judged):
    async def model(work, prompt, name, *args):
        if name == 'build':
            builds.append(prompt)
            dump = plan.model_dump()
            dump['scenarios'] = [s for s in dump['scenarios'] if s['id'] in keep]
            return dump
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        judged.append([s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']])
        return verdict_for_plan(work, spec)
    return model


def test_a_last_build_that_omits_a_case_runs_the_rest_with_that_case_withheld(game, tmp_path, monkeypatch):
    """P14: the last complete build covers only some cases and nothing earlier was accepted."""
    spec, plan = two_scene_spec()
    builds, judged, executed, freezes = [], [], [], []
    stub_execution(monkeypatch, executed, freezes)
    results, proof = run(game, tmp_path, spec, _omitting_model(spec, plan, {'second'}, builds, judged),
                         policy=default_policy())
    # Round 1's omission is rebuilt; round 2 omits again, so only 'second' runs (judged by both repeats).
    assert len(builds) == 2 and executed == [['second']] and judged and set(map(tuple, judged)) == {('second',)}
    work = tmp_path / 'attempts' / proof['directory']
    ledger = json.loads((work / 'blocked-adapter.json').read_text())['cases']
    assert [(row['atom_id'], row['case_id'], row['scenario_id']) for row in ledger] == [('C1.a1', 'case-1', None)]
    assert json.loads((work / 'unplanned-cases.json').read_text())['cases'] == ledger
    diagnostics = {d['case_id']: d for d in results[0]['diagnostics']}
    assert results[0]['required_case_count'] == 2 and set(diagnostics) == {'case-1', 'case-2'}
    assert diagnostics['case-1']['scenario_id'] is None and 'withheld by the host' in diagnostics['case-1']['reasoning']
    assert 'withheld by the host' not in diagnostics['case-2'].get('reasoning', '')


def test_a_last_build_with_no_scenarios_publishes_every_case_withheld_without_a_review(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    builds, judged, executed, freezes, reviews = [], [], [], [], []
    model = _omitting_model(spec, plan, set(), builds, judged)

    async def counting(work, prompt, name, *args):
        if name == 'review':
            reviews.append(work.name)
        return await model(work, prompt, name, *args)

    stub_execution(monkeypatch, executed, freezes)
    results, proof = run(game, tmp_path, spec, counting, policy=default_policy())
    # Round 1's empty plan is rebuilt; the last one runs nothing and withholds every case.
    assert len(builds) == 2 and executed == [] and reviews == []
    assert results[0]['scene_status'] == 'EVALUATION_BLOCKED'
    assert results[0]['required_case_count'] == 2 and len(results[0]['diagnostics']) == 2


def test_without_a_policy_an_omitting_last_build_still_ends_without_a_judgment(game, tmp_path, monkeypatch):
    from app.services.scene_harness import InvalidAttempt
    spec, plan = two_scene_spec()
    builds, judged, executed, freezes = [], [], [], []
    stub_execution(monkeypatch, executed, freezes)
    with pytest.raises(InvalidAttempt, match='plan omitted atom/cases'):
        run(game, tmp_path, spec, _omitting_model(spec, plan, {'second'}, builds, judged))
    assert executed == []

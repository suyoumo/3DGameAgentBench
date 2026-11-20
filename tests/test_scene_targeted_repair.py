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

from app.services import model_call_retry
from app.services import scene_targeted_repair as targeted
from app.services.scene_harness import Plan, TaskCaptureFailure, evaluate_scenes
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


def run(game, tmp_path, spec, model, max_attempts=8):
    return asyncio.run(evaluate_scenes(
        source=game, entry='index.html', criteria=fixtures['criteria'](spec),
        prompt=spec['input']['task_prompt'], destination=tmp_path / 'attempts',
        rubric_specification=spec, model_call=model, harness_id='mock', max_attempts=max_attempts))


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

    async def execute(source, entry, safe, work, record_video, *, judge_harness):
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

    async def execute(source, entry, safe, work, record_video, *, judge_harness):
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

    async def execute(source, entry, safe, work, record_video, *, judge_harness):
        executed.append([s.id for s in safe.scenarios])
        if len(executed) == 1:
            raise TaskCaptureFailure('first: action 0 (click) acquisition timed out; no game result may be inferred')
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model)
    assert executed == [['first', 'second'], ['first', 'second']]
    assert builds[1]['targeted_repair']['flagged_scenario_ids'] == ['first']
    assert builds[1]['targeted_repair']['carried_forward_scenario_ids'] == ['second']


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

    async def execute(source, entry, safe, work, record_video, *, judge_harness):
        executed.append([s.id for s in safe.scenarios])
        if 'first' in executed[-1]:
            raise TaskCaptureFailure('first: game boot readiness timed out')
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    results, proof = run(game, tmp_path, spec, model, max_attempts=1)
    assert executed == [['first', 'second'], ['second']]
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
    from app.services.scene_harness import ADVISORY_HOST_ROUNDS, InvalidAttempt
    with pytest.raises(InvalidAttempt, match='invalid attempts; no result updated'):
        run(game, tmp_path, spec, model, max_attempts=1)
    assert len(list((tmp_path / 'attempts').glob('attempt-*'))) == 1 + ADVISORY_HOST_ROUNDS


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

    async def execute(source, entry, safe, work, record_video, *, judge_harness):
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
    ("You've hit your usage limit. Upgrade to Pro or try again in 2 hours 5 minutes.", 2 * 3600 + 300),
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

    async def execute(source, entry, safe, work, record_video, *, judge_harness):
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

    async def execute(source, entry, safe, work, record_video, *, judge_harness):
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
                assert request['repair_feedback'][-1]['judge_rejected'] is True
            return plan.model_dump()
        if name == 'review':
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids)
        judged.append(work)
        if calls.count('build') == 1:
            return {'valid': False, 'issues': ['observe_js reads a stale copy'], 'scenarios': []}
        return two_scene_verdict(spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness):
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

    async def execute(source, entry, safe, work, record_video, *, judge_harness):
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

    async def execute(source, entry, safe, work, record_video, *, judge_harness):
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

    async def execute(source, entry, safe, work, record_video, *, judge_harness):
        return runtime_for([s.id for s in safe.scenarios])

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    with pytest.raises(JudgeUnmeasurable) as caught:
        run(game, tmp_path, spec, model)
    assert caught.value.kind == 'quota'
    assert no_real_waits == [600 + model_call_retry.USAGE_LIMIT_MARGIN_SECONDS] * 2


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

    async def execute(source, entry, safe, work, record_video, *, judge_harness):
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
                    "You've hit your usage limit. Try again at Nov 24th, 2026 5:12 PM."):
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

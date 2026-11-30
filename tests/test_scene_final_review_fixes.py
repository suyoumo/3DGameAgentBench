"""Fixes from the multi-agent review of the group-1 final patch set (2026-11-27).

Each test pins one confirmed finding: segmented-case guards (P15), the last-round partial plan (P14),
oversized judgments (P16), the long adaptive wait (P7f) and the texts the builder, reviewer, judge
and actor read.
"""
import asyncio
import json
from pathlib import Path
import runpy

import pytest

from app.services import evaluation_policy, model_call_retry
from app.services import scene_targeted_repair as targeted
from app.services.scene_harness import (
    POLICY_DECISION_CLOCK_RULES, POLICY_LONG_WAIT_RULES, POLICY_NATIVE_PREFIX_RULES,
    POLICY_SEGMENTED_CASES_RULES, InvalidAttempt, JudgmentInputOverflow, Plan, drop_unplanned_findings,
    judgment_input_overflow,
)

HERE = Path(__file__).parent
repair = runpy.run_path(str(HERE / 'test_scene_targeted_repair.py'))
segments = runpy.run_path(str(HERE / 'test_scene_segmented_cases.py'))
fixtures, review_of, runtime_for, run = repair['fixtures'], repair['review_of'], repair['runtime_for'], repair['run']
verdict_for_plan, two_scene_spec, default_policy = repair['verdict_for_plan'], repair['two_scene_spec'], repair['default_policy']
stub_execution = repair['stub_execution']
spec_of, scene, check, raw_plan = segments['spec_of'], segments['scene'], segments['check'], segments['raw_plan']
segmented_policy = segments['segmented_policy']


@pytest.fixture
def game(tmp_path):
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('<html><body>original</body></html>')
    return source


@pytest.fixture(autouse=True)
def no_real_waits(monkeypatch):
    async def sleep(seconds):
        return None
    monkeypatch.setattr(model_call_retry, '_sleep', sleep)


def cases_of(results):
    return {d['case_id']: d for d in results[0]['diagnostics']}


# --- P15: host guards on a segmentation --------------------------------------------------------------

def test_two_segments_with_the_same_covers_are_refused():
    spec = spec_of()
    raw = raw_plan()
    raw['scenarios'][1]['atomic_checks'][0]['segment']['covers'] = '  Race 1 of 3 '   # same as segment 1
    with pytest.raises(InvalidAttempt, match='two of its segments have the same covers'):
        Plan.model_validate(raw).check_coverage(fixtures['criteria'](spec), spec)


def test_segment_prerequisites_may_list_the_same_cases_in_any_order():
    spec = spec_of()
    pre = [{'atom_id': 'C1.a1', 'case_id': 'case-2'}, {'atom_id': 'C1.a1', 'case_id': 'case-3'}]
    raw = {'summary': 'prerequisites in any order', 'scenarios': [
        scene('base', check('case-2'), check('case-3')),
        scene('race-1', check('case-1', 1, prerequisites=pre)),
        scene('race-2', check('case-1', 2, prerequisites=pre[::-1])),
        scene('race-3', check('case-1', 3, prerequisites=pre))]}
    Plan.model_validate(raw).check_coverage(fixtures['criteria'](spec), spec)


def test_a_segment_sibling_flagged_in_the_last_audit_is_protected_like_a_carried_scene(game, tmp_path, monkeypatch):
    """The sibling passed its own audit; flagging it in the last re-audit is a regression, so the
    host runs whichever plan withholds fewer cases instead of losing the sibling's other checks."""
    spec = spec_of(('each of two runs', 'a single lap', 'a later lap'))
    plan = Plan.model_validate({'summary': 'two runs', 'scenarios': [
        scene('A', check('case-1', 1, 2)), scene('B', check('case-1', 2, 2), check('case-3')),
        scene('C', check('case-2'))]}).model_dump()
    reviews, executed, freezes = [], [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            return plan
        if name == 'review':
            reviews.append(work.name)
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids, ['A'] if len(reviews) == 1 else ['B'])
        return verdict_for_plan(work, spec)

    stub_execution(monkeypatch, executed, freezes)
    results, proof = run(game, tmp_path, spec, model, policy=segmented_policy())
    work = tmp_path / 'attempts' / proof['directory']
    fallback = json.loads((work / 'targeted-fallback.json').read_text())
    assert fallback['regressed_scenario_ids'] == ['B'] and fallback['chosen'] == 'accepted_plan'
    assert (fallback['accepted_plan_withheld_cases'], fallback['merged_withheld_cases']) == (1, 2)
    cases = cases_of(results)
    assert cases['case-3']['status'] == 'PASS' and cases['case-2']['status'] == 'PASS'
    assert cases['case-1']['status'] == 'BLOCKED_ADAPTER'


def test_a_sibling_the_last_audit_does_not_name_is_not_a_regression(game, tmp_path, monkeypatch):
    spec = spec_of(('each of two runs', 'a single lap', 'a later lap'))
    plan = Plan.model_validate({'summary': 'two runs', 'scenarios': [
        scene('A', check('case-1', 1, 2)), scene('B', check('case-1', 2, 2), check('case-3')),
        scene('C', check('case-2'))]}).model_dump()
    reviews, executed, freezes = [], [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            return plan
        if name == 'review':
            reviews.append(work.name)
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            return review_of(ids, ['A'])            # the repaired A is flagged again; B never is
        return verdict_for_plan(work, spec)

    stub_execution(monkeypatch, executed, freezes)
    results, proof = run(game, tmp_path, spec, model, policy=segmented_policy())
    assert not (tmp_path / 'attempts' / proof['directory'] / 'targeted-fallback.json').exists()
    cases = cases_of(results)
    assert cases['case-1']['status'] == 'BLOCKED_ADAPTER'
    assert cases['case-2']['status'] == 'PASS' and cases['case-3']['status'] == 'PASS'


def test_a_segment_scene_named_only_for_some_checks_stays_protected():
    plan = Plan.model_validate({'summary': 's', 'scenarios': [
        scene('A', check('case-1', 1, 2)), scene('B', check('case-1', 2, 2), check('case-3')),
        scene('C', check('case-2'))]}).model_dump()
    audit = review_of(['A', 'B', 'C'])
    audit['issues'].append({'kind': 'adapter', 'scenario_ids': ['A', 'B'], 'reason': 'covers overlap',
                            'affected_checks': [{'atom_id': 'C1.a1', 'case_id': 'case-1'}]})
    state = targeted.start_state(plan, audit)
    assert state['segment_siblings'] == ['A', 'B']


def test_the_state_records_scenes_flagged_only_by_segment_expansion():
    plan = Plan.model_validate({'summary': 's', 'scenarios': [
        scene('A', check('case-1', 1, 2)), scene('B', check('case-1', 2, 2), check('case-3')),
        scene('C', check('case-2'))]}).model_dump()
    state = targeted.start_state(plan, review_of(['A', 'B', 'C'], ['A']))
    assert [s['id'] for s in state['flagged']] == ['A', 'B'] and state['segment_siblings'] == ['B']
    unsegmented = Plan.model_validate({'summary': 's', 'scenarios': [scene('A', check('case-1')),
                                                                       scene('B', check('case-2'))]}).model_dump()
    assert 'segment_siblings' not in targeted.start_state(unsegmented, review_of(['A', 'B'], ['A']))


# --- P14: the reviewer of a last-round partial plan -----------------------------------------------------

def _last_round_model(spec, plan_of, reviews, review_issue=None):
    async def model(work, prompt, name, *args):
        if name == 'build':
            return plan_of()
        if name == 'review':
            reviews.append(prompt)
            ids = [s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']]
            audit = review_of(ids)
            if review_issue:
                audit['issues'].append(review_issue)
            return audit
        return verdict_for_plan(work, spec)
    return model


def test_the_last_round_reviewer_is_told_of_withheld_cases_and_cannot_block_the_run_with_them(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    reviews, executed, freezes = [], [], []

    def omitting():
        dump = plan.model_dump()
        dump['scenarios'] = [s for s in dump['scenarios'] if s['id'] == 'second']
        return dump

    issue = {'kind': 'adapter', 'scenario_ids': ['second'], 'reason': 'required case-1 is omitted',
             'affected_checks': [{'atom_id': 'C1.a1', 'case_id': 'case-1'}]}
    stub_execution(monkeypatch, executed, freezes)
    results, proof = run(game, tmp_path, spec, _last_round_model(spec, omitting, reviews, issue),
                         policy=default_policy())
    # Round 1's omission is rebuilt before any review; the last round's single review is not retried.
    assert len(reviews) == 1 and 'HOST FACT FOR THIS AUDIT' in reviews[0] and 'C1.a1/case-1' in reviews[0]
    assert executed == [['second']]
    work = tmp_path / 'attempts' / proof['directory']
    record = json.loads((work / 'review-unplanned-dropped.json').read_text())
    assert record['review_attempt'] == 1 and record['dropped'][0]['removed_checks'] == issue['affected_checks']
    cases = cases_of(results)
    assert cases['case-1']['status'] == 'BLOCKED_ADAPTER' and cases['case-2']['status'] == 'PASS'


def test_an_empty_last_round_plan_publishes_its_declarations_without_a_review_that_could_only_fail(game, tmp_path, monkeypatch):
    spec, _ = two_scene_spec()
    reviews, executed, freezes = [], [], []
    declared = {'summary': 'nothing routable', 'scenarios': [],
                'unplannable': [{'atom_id': 'C1.a1', 'case_id': 'case-1', 'reason': 'the route exceeds every budget'}]}
    stub_execution(monkeypatch, executed, freezes)
    results, _ = run(game, tmp_path, spec, _last_round_model(spec, lambda: declared, reviews), policy=default_policy())

    # No scene could change: the declared case stays UNKNOWN whatever an audit says, so none is asked for.
    assert reviews == [] and executed == []
    cases = cases_of(results)
    assert cases['case-2']['status'] == 'BLOCKED_ADAPTER' and cases['case-1']['status'] == 'UNKNOWN'
    review = json.loads((tmp_path / 'attempts' / _['directory'] / 'review.json').read_text())
    assert 'declarations were not audited' in review['bridge_reason']


def test_dropping_unplanned_findings_keeps_every_other_entry():
    keys = {('C1.a1', 'case-1')}
    audit = {'checked_scenario_ids': ['s'], 'bridge_safety': 'inert', 'bridge_reason': 'ok', 'issues': [
        {'kind': 'adapter', 'scenario_ids': ['s'], 'reason': 'only the omitted case',
         'affected_checks': [{'atom_id': 'C1.a1', 'case_id': 'case-1'}]},
        {'kind': 'adapter', 'scenario_ids': ['s'], 'reason': 'mixed',
         'affected_checks': [{'atom_id': 'C1.a1', 'case_id': 'case-1'}, {'atom_id': 'C1.a1', 'case_id': 'case-2'}]},
        {'kind': 'measurement', 'scenario_ids': [], 'reason': 'global note'}]}
    kept, dropped = drop_unplanned_findings(audit, keys)
    assert [i['reason'] for i in kept['issues']] == ['mixed', 'global note']
    assert kept['issues'][0]['affected_checks'] == [{'atom_id': 'C1.a1', 'case_id': 'case-2'}]
    assert len(dropped) == 2 and drop_unplanned_findings('not an audit', keys) == ('not an audit', [])
    # A malformed entry is left for host validation (which asks again) instead of raising here.
    odd = {'issues': [{'kind': 'adapter', 'scenario_ids': ['s'], 'reason': 'odd',
                       'affected_checks': [{'atom_id': ['C1.a1'], 'case_id': {'x': 1}}]}]}
    assert drop_unplanned_findings(odd, keys) == (odd, [])


# --- P16: oversized judgments ------------------------------------------------------------------------

def test_every_oversized_batch_is_named_at_once():
    capacity = [{'scenarios': ['a'], 'prompt_chars': 1_200_000}, {'scenarios': ['b', 'c'], 'prompt_chars': 400_000},
                {'scenarios': ['d'], 'prompt_chars': 960_000}]
    error = judgment_input_overflow(capacity)
    assert isinstance(error, JudgmentInputOverflow) and error.scenarios == ['a', 'd']
    assert str(error).startswith('invalid_scene_attempt: source/evidence bundle exceeds the model input '
                                 'character budget before judgment') and '1 more oversized batch(es): d' in str(error)
    assert judgment_input_overflow(capacity, token_capacity=True) is None
    assert judgment_input_overflow(capacity[1:2]) is None


def _overflowing_model(spec, judged, oversized):
    async def model(work, prompt, name, *args):
        if name == 'build':
            return two_scene_spec()[1].model_dump()
        if name == 'review':
            return review_of([s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']])
        ids = [row['id'] for row in json.loads((work / 'runtime.json').read_text())]
        judged.append(ids)
        if set(ids) & set(oversized):
            raise JudgmentInputOverflow('source/evidence bundle exceeds the model input character budget before '
                                        'judgment', [sid for sid in oversized if sid in ids])
        return verdict_for_plan(work, spec)
    return model


def test_two_oversized_scenes_are_withheld_by_one_re_execution(game, tmp_path, monkeypatch):
    spec, _ = two_scene_spec()
    judged, executed, freezes = [], [], []
    stub_execution(monkeypatch, executed, freezes)
    results, proof = run(game, tmp_path, spec, _overflowing_model(spec, judged, ['first', 'second']),
                         policy=default_policy())
    assert executed == [['first', 'second'], ['first', 'second']]      # the third run executes nothing
    reason = json.loads((tmp_path / 'attempts' / proof['directory'] / 'host-reexecution.json').read_text())['reason']
    assert reason.startswith("judgment evidence of first, second exceeds the judge's input budget")
    assert {d['status'] for d in results[0]['diagnostics']} == {'BLOCKED_ADAPTER'}


def test_after_withholding_an_oversized_scene_a_judge_rejection_still_gets_its_re_run(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    executed, freezes, rejections = [], [], []

    async def model(work, prompt, name, *args):
        if name == 'build':
            return plan.model_dump()
        if name == 'review':
            return review_of([s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']])
        ids = [row['id'] for row in json.loads((work / 'runtime.json').read_text())]
        if 'first' in ids:
            raise JudgmentInputOverflow('source/evidence bundle exceeds the model input character budget '
                                        'before judgment', ['first'])
        if len(executed) == 3:            # the first judgment of the withheld plan rejects the capture
            rejections.append(len(executed))
            return {'valid': False, 'issues': ['stale observation'], 'scenarios': []}
        return verdict_for_plan(work, spec)

    stub_execution(monkeypatch, executed, freezes)
    results, _ = run(game, tmp_path, spec, model, policy=default_policy())
    assert executed == [['first', 'second'], ['first', 'second'], ['second'], ['second']]
    cases = cases_of(results)
    assert cases['case-1']['status'] == 'BLOCKED_ADAPTER' and cases['case-2']['status'] == 'PASS'


def test_without_a_policy_an_oversized_scene_keeps_main_s_behaviour(game, tmp_path, monkeypatch):
    spec, _ = two_scene_spec()
    judged, executed, freezes = [], [], []
    stub_execution(monkeypatch, executed, freezes)
    with pytest.raises(InvalidAttempt, match='invalid attempts'):
        run(game, tmp_path, spec, _overflowing_model(spec, judged, ['first']))
    assert ['second'] not in executed


# --- P7f: the judge reads the long-wait policy ---------------------------------------------------------

def test_the_judge_is_told_that_a_long_adaptive_wait_is_permitted(game, tmp_path, monkeypatch):
    spec, plan = two_scene_spec()
    prompts = {}

    async def model(work, prompt, name, *args):
        if name == 'build':
            return plan.model_dump()
        if name == 'review':
            return review_of([s['id'] for s in json.loads((work / 'plan.json').read_text())['scenarios']])
        prompts.setdefault('judge', prompt)
        return verdict_for_plan(work, spec)

    async def execute(source, entry, safe, work, record_video, *, judge_harness, **options):
        assert options.get('adaptive_long_wait') is True
        rows = runtime_for([s.id for s in safe.scenarios])
        for row in rows:
            row['clock_control'] = {'source': 'playwright.page.clock', 'mode': 'decisions',
                                    'status': 'resumed_at_close', 'decision_stops': [], 'adaptive_wait_ms': 10000}
        return rows

    monkeypatch.setattr('app.services.scene_harness.execute_plan', execute)
    policy = evaluation_policy.bindable(evaluation_policy.resolve('T062'))
    assert policy['settings']['adaptive_long_wait'] is True
    run(game, tmp_path, spec, model, policy=policy)
    assert 'clock_control.adaptive_wait_ms is set' in prompts['judge']
    assert "supersedes driver_contract's adaptive 2000 ms per wait" in prompts['judge']


# --- texts --------------------------------------------------------------------------------------------

def test_the_segmentation_rules_keep_spanning_properties_whole_and_name_check_level_defects():
    rules = POLICY_SEGMENTED_CASES_RULES
    assert 'two comparable full runs' not in rules and 'plus a control' not in rules
    assert 'a comparison\nwith a control, or agreement or consistency between runs' in rules
    assert 'natively or by its own preparation' in rules and 'reinterpret' not in rules
    assert 'no two segments of a case name the same ones' in rules and "the case's single coverage" in rules
    assert 'flags every scene holding a segment of the same case' in rules
    assert 'affected_checks for that case' in rules and 'not a requirement' in rules


def test_the_clock_texts_state_chained_waits_and_both_game_time_bounds():
    clock = " ".join(POLICY_DECISION_CLOCK_RULES.split())
    assert 'for one far state, chain plain waits and put the until_js on the last one' in clock
    assert 'invalidates the attempt' in clock
    assert 'max_decisions x 5 s' in POLICY_DECISION_CLOCK_RULES and 'fits a fixed scene' in POLICY_DECISION_CLOCK_RULES
    assert 'adaptive bounds of 2000 ms per wait and 5000 ms per' in POLICY_LONG_WAIT_RULES
    assert 'max_decisions x 10 s' in POLICY_LONG_WAIT_RULES and 'for waits only' not in POLICY_LONG_WAIT_RULES
    prefix = " ".join(POLICY_NATIVE_PREFIX_RULES.split())
    assert 'must finish without awaiting page timers' in prefix and '30 s driver timeout' in prefix


def test_stopped_time_does_not_make_a_long_native_route_preferable():
    # Group-1 diagnostic: the decisions-clock text once told builders to prefer a native route to "a later
    # section of a course" over a prepared fixture; on two route games no final scene prepared the route.
    clock = " ".join(POLICY_DECISION_CLOCK_RULES.split())
    assert 'prefer that native route' not in clock and 'a later section of a course' in clock
    assert 'prepare a lossless precondition right before that step' in clock
    assert 'only when reaching that point is itself under test' in clock


def test_a_reload_then_repeat_procedure_is_never_split_into_segments():
    rules = " ".join(POLICY_SEGMENTED_CASES_RULES.split())
    assert 'performs a real reload of the same page and repeats the trial' in rules
    assert "a segment's fresh page is a new browser context, not that reload" in rules
    assert 'such a procedure is never split' in rules


def test_the_held_keys_policy_text_reaches_builder_and_audit_only_when_enabled():
    from app.services.scene_harness import POLICY_HELD_KEYS_RULES
    text = " ".join(POLICY_HELD_KEYS_RULES.split())
    assert 'adaptive_held_keys = true' in text and 'released in the same fragment' in text
    assert 'do not mark it infeasible for want of a held key' in text
    source = (HERE.parent / 'app/services/scene_harness.py').read_text()
    assert ('if settings["adaptive_held_keys"]:\n            audit_prompt += POLICY_HELD_KEYS_RULES\n'
            '            build_prompt += POLICY_HELD_KEYS_RULES') in source


def test_the_judge_prefix_note_replaces_the_page_clock_statements_for_prefix_scenes():
    source = (HERE.parent / 'app/services/scene_harness.py').read_text()
    assert 'this replaces the PAGE "\n                              "CLOCK statements' in source


def test_the_bridge_rule_lists_every_matrix_updating_three_js_call():
    from app.services.scene_harness import BUILD_PROMPT
    text = " ".join(BUILD_PROMPT.split())
    for call in ('getWorldPosition', 'getWorldQuaternion', 'getWorldScale', 'getWorldDirection', 'localToWorld',
                 'worldToLocal', 'lookAt', 'updateMatrixWorld', 'updateWorldMatrix', 'Box3.setFromObject',
                 'expandByObject'):
        assert call in text, call
    # The sentence about running only when called keeps its subject.
    assert 'Bridge methods must not run during normal play until explicitly called' in text


def test_the_history_buffer_sentence_is_a_size_fact_not_a_rule_to_enforce():
    source = (HERE.parent / 'app/services/scene_harness.py').read_text()
    assert 'return from each observation only the entries it needs' in source
    assert 'Read a retained history buffer' not in source


def test_the_actor_learns_what_a_segment_is_and_uses_on_screen_bindings(tmp_path, monkeypatch):
    from io import BytesIO
    from app.services import scene_adaptive as adaptive
    # The offline actor transport of tests/test_scene_adaptive.py (its autouse fixture is not loaded here).
    for key, value in {"JUDGE_API_KEY": "offline-fixture", "JUDGE_USE_CURL": "0",
                       "JUDGE_BASE_URL": "https://offline.invalid/v1"}.items():
        monkeypatch.setenv(key, value)
    assert adaptive.BINDINGS.startswith('Prefer keys') and 'game shows on screen' in adaptive.BINDINGS
    adaptive_tests = runpy.run_path(str(HERE / 'test_scene_adaptive.py'))
    game, work = adaptive_tests['fixture'](tmp_path)
    candidate = adaptive_tests['plan'](atomic_checks=[{'atom_id': 'C1.a1', 'case_id': 'c', 'segment': {
        'index': 1, 'count': 2, 'covers': 'the first run'}}])
    seen = []

    async def actor(directory, *args, **kwargs):
        seen.append(json.loads((directory / 'request.json').read_text()))
        return {'decision': 'stop'}

    from app.services.scene_adaptive import validate_adaptive_capture
    from app.services.scene_harness import execute_plan, invoke_json
    wire = adaptive_tests['WIRE_REPLIES']
    wire.clear()

    def reply(request, **kwargs):
        assert request.full_url.startswith("https://offline.invalid/")
        payload = json.loads(request.data)
        return BytesIO(json.dumps({"id": "offline", "model": payload["model"], "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(wire.popleft())}}]}).encode())

    monkeypatch.setattr("urllib.request.urlopen", reply)

    async def recorded(*args, **kwargs):
        wire.append(await actor(*args, **kwargs))
        return await invoke_json(*args, **kwargs)

    runtime = asyncio.run(execute_plan(game, 'index.html', candidate, work, record_video=False,
                                       acquisition_model_call=recorded, segmented_cases=True))
    assert seen[0]['native_action_protocol']['segments'] == adaptive.SEGMENTS
    validate_adaptive_capture(candidate, runtime, work)
    plain = adaptive_tests['plan']()
    request = adaptive._request(work, plain.scenarios[0], runtime[0], 0, 1)
    assert 'segments' not in request['native_action_protocol']

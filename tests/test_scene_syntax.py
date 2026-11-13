import asyncio
import shutil

import pytest

from app.services.scene_harness import InvalidAttempt, Plan, evaluate_scenes
from app.services.scene_syntax import check_inserted_javascript, check_plan_javascript


@pytest.fixture
def roots(tmp_path):
    if not shutil.which('node'):
        pytest.skip('Node parser unavailable')
    before, after = tmp_path / 'source', tmp_path / 'game'
    before.mkdir(); after.mkdir()
    return before, after


def candidate(field, value):
    scenario = {
        'id': 'look', 'criterion_id': 'C1', 'goal': 'Observe native state',
        'tests': 'Read state after a native wait', 'forbidden': ['write game state'],
        'source_evidence': ['index.html'], 'actions': [{'kind': 'wait', 'ms': 100}],
    }
    if field == 'until_js':
        scenario['actions'][0]['until_js'] = value
    else:
        scenario[field] = value
    return {'summary': 'fixture', 'scenarios': [scenario]}


@pytest.mark.parametrize('field', [
    'boot_js', 'prepare_js', 'ready_js', 'observe_js', 'sample_observe_js', 'until_js',
])
def test_top_level_return_is_rejected_in_evaluated_plan_fields(roots, field):
    plan = Plan.model_validate(candidate(field, 'return true'))
    with pytest.raises(ValueError, match=field) as error:
        check_plan_javascript(plan)
    assert 'Illegal return statement' in str(error.value)


def test_legal_expressions_iifes_and_function_expressions_pass(roots):
    raw = candidate('ready_js', 'window.__arena_state.ready === true')
    raw['scenarios'][0].update(
        boot_js='document.readyState === "complete"',
        prepare_js='(() => { const state = window.__arena_state; return state; })()',
        observe_js='({...window.__arena_state})',
        sample_observe_js='() => ({ready: window.__arena_state.ready})',
    )
    raw['scenarios'][0]['actions'][0]['until_js'] = '(() => window.__arena_state.ready)'
    check_plan_javascript(Plan.model_validate(raw))


def test_t035_until_syntax_is_rejected_before_expensive_review(tmp_path):
    if not shutil.which('node'):
        pytest.skip('Node parser unavailable')
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'index.html').write_text('<html>original game</html>')
    calls = []

    async def model(work, prompt, name, harness, timeout):
        calls.append(name)
        if name == 'build':
            return candidate('until_js', 'return window.native.ready')
        raise AssertionError('invalid expression must not reach review')

    with pytest.raises(InvalidAttempt, match='until_js') as error:
        asyncio.run(evaluate_scenes(
            source=source, entry='index.html', criteria=[{'id': 'C1'}], prompt='Observe native state',
            destination=tmp_path / 'evaluation', harness_id='offline-judge',
            progress_harness='offline-builder', model_call=model, max_attempts=1))
    assert 'Illegal return statement' in str(error.value)
    assert calls == ['build']


@pytest.mark.parametrize('kind', ['', ' type="module"'])
def test_missing_bridge_brace_is_caught_before_browser_boot(roots, kind):
    before, after = roots
    original = f'<script{kind}>const game=1;</script>'
    (before / 'index.html').write_text(original)
    # The same structural error as the T001 adapter: read body/return object
    # close, but the enclosing bridge object is missing its closing brace.
    (after / 'index.html').write_text(original.replace('const game',
        'window.bridge={read:()=>{return {value:1}}; const game'))
    with pytest.raises(ValueError, match='generated adapter JavaScript syntax error'):
        check_inserted_javascript(before, after, ['index.html'])


def test_parser_never_executes_game_or_resolves_imports_and_skips_data_scripts(roots):
    before, after = roots
    original = '<script type="importmap">{"imports":{}}</script><script type="module">'
    original += 'import "./missing.js"; throw new Error("must not execute");</script>'
    (before / 'index.html').write_text(original)
    (after / 'index.html').write_text(original.replace('throw new', 'window.bridge={read:()=>1}; throw new'))
    result = check_inserted_javascript(before, after, ['index.html'])
    assert result['files'][0] == {'path': 'index.html', 'status': 'parsed', 'script_count': 1}


def test_preexisting_game_syntax_error_is_not_attributed_to_adapter(roots):
    before, after = roots
    for root in roots:
        (root / 'index.html').write_text('<script>const bad = ;</script>')
    assert check_inserted_javascript(before, after, ['index.html'])['files'][0]['status'] == 'original_not_parseable'


def test_missing_node_is_recorded_without_claiming_a_parse(monkeypatch, tmp_path):
    monkeypatch.setattr('app.services.scene_syntax.shutil.which', lambda name: None)
    assert check_inserted_javascript(tmp_path, tmp_path, [])['status'] == 'not_checked'

import shutil

import pytest

from app.services.scene_syntax import check_inserted_javascript


@pytest.fixture
def roots(tmp_path):
    if not shutil.which('node'):
        pytest.skip('Node parser unavailable')
    before, after = tmp_path / 'source', tmp_path / 'game'
    before.mkdir(); after.mkdir()
    return before, after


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

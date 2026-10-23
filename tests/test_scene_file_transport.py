import asyncio
import copy

import pytest

from app.services.scene_harness import InvalidAttempt, Plan, execute_plan, validate_captured_runtime


def test_native_file_navigation_and_reload_keep_local_dependency_and_input(tmp_path):
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'local.js').write_text('window.__arena_state={x:0};addEventListener("keydown",()=>window.__arena_state.x++);')
    (source / 'index.html').write_text('<html><script src="local.js"></script><canvas></canvas></html>')
    plan = Plan.model_validate({'summary': 'Actual file opening, no HTTP substitute', 'scenarios': [{
        'id': 'file_entry', 'criterion_id': 'delivery', 'goal': 'open local game', 'tests': 'native local entry',
        'forbidden': ['relax browser security'], 'source_evidence': ['index.html and local.js'],
        'transport': 'file', 'boot_js': '!!window.__arena_state',
        'actions': [{'kind': 'press', 'key': 'w'}, {'kind': 'reload'}, {'kind': 'press', 'key': 'w'}]}]})
    work = tmp_path / 'evidence'
    work.mkdir()
    runtime = asyncio.run(execute_plan(source, 'index.html', plan, work, record_video=False))
    row = runtime[0]
    assert row['transport'] == 'file' and row['navigation']['url'].startswith('file://')
    assert row['events'][0]['state']['x'] == 0
    assert [e['state']['x'] for e in row['events'] if e.get('action_index') is not None] == [1, 0, 1]
    assert not row['errors'] and not row['console_errors']
    validate_captured_runtime(plan, runtime, work)
    changed = copy.deepcopy(runtime)
    changed[0]['transport'] = 'http'
    with pytest.raises(InvalidAttempt, match='transport changed'):
        validate_captured_runtime(plan, changed, work)

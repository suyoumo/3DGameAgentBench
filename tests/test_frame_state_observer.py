import asyncio
from copy import deepcopy
import json

import pytest

from app.services.frame_state_observer import (
    FRAME_STATE_JS, FRAME_STATE_PREFLIGHT_JS, FRAME_STATE_PREFLIGHT_SHA256,
    SOURCE_SHA256, permanently_unavailable_root,
)
from app.services.atomic_scene import _evidence_gap
from app.services.scene_harness import (
    InvalidAttempt, Plan, Scenario, execute_plan, validate_captured_runtime,
)


def scenario(name, **options):
    return dict(id=name, criterion_id='C1#1', goal='Observe a real short native violation',
                tests='Read state without modifying the game', forbidden=['No game-state writes'],
                source_evidence=['index.html'], observe_js='window.__arena_state',
                actions=[{'kind': 'hold', 'key': 'Space', 'ms': 180}], **options)


def test_frame_capture_detects_one_frame_violation_between_sparse_samples(tmp_path):
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('''<html><body>native fixture<script>
      window.__arena_state={flag:0,phase:'ready'};
      let pulse=0;
      addEventListener('keydown',e=>{if(e.code==='Space'&&!e.repeat)pulse=2});
      function gameFrame(){
        window.__arena_state.flag=pulse===2?1:0;
        if(pulse>0)pulse--;
        requestAnimationFrame(gameFrame);
      }
      requestAnimationFrame(gameFrame);
    </script></body></html>''')
    plan = Plan.model_validate(dict(summary='Compare actual observation coverage', scenarios=[
        scenario('sparse', sample_interval_ms=50),
        scenario('frames', frame_state_paths=['flag', 'phase']),
    ]))
    work = tmp_path / 'evidence'
    work.mkdir()
    runtime = asyncio.run(execute_plan(source, 'index.html', plan, work, record_video=False))
    sparse, frames = runtime
    assert len(sparse['samples']) >= 2
    assert all(sample['state']['flag'] == 0 for sample in sparse['samples'])
    assert any(sample['state']['flag'] == 1 for sample in frames['samples'])
    assert frames['events'][-1]['state']['flag'] == 0
    assert all(sample['coverage_scope'] == 'render_frame' for sample in frames['samples'])
    assert all('screenshot' not in sample for sample in frames['samples'])
    collection = frames['frame_collections'][0]
    assert collection['source_sha256'] == SOURCE_SHA256
    assert collection['paths'] == ['flag', 'phase'] and collection['truncated'] is False
    assert collection['max_raf_gap_ms'] > 0
    assert collection['start_to_first_observation_ms'] >= 0
    assert collection['last_observation_to_stop_ms'] >= 0
    assert all(sample['page_clock']['time_origin_ms'] == collection['time_origin_ms']
               for sample in frames['samples'])
    # The old mode has no invented frame metadata; both captures remain valid.
    assert 'frame_collections' not in sparse and 'frame_state_paths' not in sparse
    validate_captured_runtime(plan, runtime, work, record_video=False)
    # The evidence gate must use the archived page clocks, not collapse every
    # real frame to the shared host retrieval time. This checks the unchanged
    # ready phase, not the deliberately violated flag.
    atom = {'dimension': 'LOGIC', 'template': {'throughout': True, 'temporal_mode': None},
            'contract': {'evidence': [{'kind': 'state', 'requirement': 'ready phase at observed render frames'}]}}
    refs = [({'kind': 'state', 'sample_index': index}, sample)
            for index, sample in enumerate(frames['samples'])]
    assert all(sample['state']['phase'] == 'ready' for _, sample in refs)
    assert _evidence_gap(atom, refs, 'PASS', {'basis': 'sampled_state',
        'reasoning': 'Use the actual page-clock frame observations within this collection, with recorded boundary gaps.'}) is None
    tampered = deepcopy(runtime)
    tampered[1]['samples'][0]['state']['flag'] = 999
    with pytest.raises(InvalidAttempt, match='hash changed'):
        validate_captured_runtime(plan, tampered, work, record_video=False)
    # Capture is JSON-persistable; no JSHandles or live game references escape.
    assert json.loads((work / 'runtime.json').read_text()) == runtime
    observer_source = work / 'frame-state-observer.js'
    original_source = observer_source.read_text()
    observer_source.write_text(original_source + '\n// changed acquisition code')
    with pytest.raises(InvalidAttempt, match='fixed frame observer source is missing or changed'):
        validate_captured_runtime(plan, runtime, work, record_video=False)
    observer_source.write_text(original_source)


def test_frame_capture_does_not_invoke_game_getters(tmp_path):
    source = tmp_path / 'game'
    source.mkdir()
    (source / 'index.html').write_text('''<html><script>
      window.getterReads=0;window.__arena_state={};
      Object.defineProperty(window.__arena_state,'danger',{
        enumerable:true,get(){window.getterReads++;return 42}});
    </script></html>''')
    raw = scenario('getters', frame_state_paths=['danger'])
    raw.update(observe_js='({getterReads:window.getterReads})',
               actions=[{'kind': 'wait', 'ms': 100}])
    plan = Plan.model_validate(dict(summary='Reject accessor observations without executing them', scenarios=[raw]))
    work = tmp_path / 'evidence'
    work.mkdir()
    runtime = asyncio.run(execute_plan(source, 'index.html', plan, work, record_video=False))
    row = runtime[0]
    assert row['samples']
    assert all(sample['state'] == {} and sample['read_errors'] == {'danger': 'accessor_not_read'}
               for sample in row['samples'])
    assert all(event['state']['getterReads'] == 0 for event in row['events'])
    validate_captured_runtime(plan, runtime, work, record_video=False)


@pytest.mark.parametrize('paths', [['x;window.written=true'], ['__proto__.x'], ['constructor'], ['x', 'x']])
def test_frame_paths_cannot_supply_executable_expressions(paths):
    with pytest.raises(ValueError):
        Scenario.model_validate(scenario('bad', frame_state_paths=paths))


def test_frame_and_sparse_modes_cannot_be_silently_combined():
    with pytest.raises(ValueError, match='alternative observation modes'):
        Scenario.model_validate(scenario('bad', frame_state_paths=['flag'], sample_interval_ms=50))


def test_descriptor_preflight_root_getter_and_transient_routes():
    from playwright.async_api import async_playwright
    from app.services.scene_harness import browser_launch_args
    import hashlib

    async def probe():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=browser_launch_args())
            try:
                page = await browser.new_page()
                await page.set_content('''<script>
                  window.getterReads=0;
                  Object.defineProperty(window,'__arena_state',{
                    configurable:false,get(){window.getterReads++;return {flag:1}}});
                </script>''')
                blocked = await page.evaluate(FRAME_STATE_PREFLIGHT_JS, ['flag', 'player.stamina'])
                observer = await page.evaluate_handle(FRAME_STATE_JS, ['flag'])
                await page.wait_for_timeout(60)
                frames = await observer.evaluate('o=>o.stop()')
                await observer.dispose()
                assert await page.evaluate('window.getterReads') == 0
                assert frames['frames'] and all(f['read_errors'] == {'flag': 'accessor_not_read'}
                                                for f in frames['frames'])
                await page.close()
                page = await browser.new_page()
                await page.set_content('''<script>
                  window.getterReads=0;window.__arena_state={flag:1};
                  Object.defineProperty(window.__arena_state,'nested',{
                    get(){window.getterReads++;return 3}});
                </script>''')
                available = await page.evaluate(FRAME_STATE_PREFLIGHT_JS, ['flag', 'later', 'nested'])
                observer = await page.evaluate_handle(FRAME_STATE_JS, ['flag'])
                await page.wait_for_timeout(60)
                frames = await observer.evaluate('o=>o.stop()')
                await observer.dispose()
                assert frames['frames'] and all(f['state'] == {'flag': 1} for f in frames['frames'])
                await page.evaluate('window.__arena_state.later=2')
                later = await page.evaluate(FRAME_STATE_PREFLIGHT_JS, ['later'])
                assert await page.evaluate('window.getterReads') == 0
                await page.evaluate("delete window.__arena_state")
                missing = await page.evaluate(FRAME_STATE_PREFLIGHT_JS, ['flag'])
                await page.evaluate("Object.defineProperty(window,'__arena_state',{configurable:true,get(){window.getterReads++;return {}}})")
                configurable = await page.evaluate(FRAME_STATE_PREFLIGHT_JS, ['flag'])
                assert await page.evaluate('window.getterReads') == 0
                return blocked, available, later, missing, configurable
            finally:
                await browser.close()

    blocked, available, later, missing, configurable = asyncio.run(probe())
    assert hashlib.sha256(FRAME_STATE_PREFLIGHT_JS.encode()).hexdigest() == FRAME_STATE_PREFLIGHT_SHA256
    assert permanently_unavailable_root(blocked)
    assert blocked['paths'] == ['flag', 'player.stamina']
    assert all(r['failed_at'] == '__arena_state' and r['error'] == 'accessor_not_read'
               and r['descriptors'] == [{'key': '__arena_state', 'kind': 'accessor',
                                        'configurable': False, 'enumerable': False}]
               for r in blocked['records'])
    assert [r['error'] for r in available['records']] == [None, 'missing_data_property', 'accessor_not_read']
    assert later['records'][0]['error'] is None
    assert all(not permanently_unavailable_root(p) for p in [available, later, missing, configurable])

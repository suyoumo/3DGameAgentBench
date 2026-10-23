import asyncio
import json
from types import SimpleNamespace

import pytest

from app.services.scene_harness import Action, InvalidAttempt, Plan, execute_plan, perform_action, validate_captured_runtime


def image_budget_plan(counts, missing_reason=''):
    return Plan.model_validate({'summary': 'Complete scenario image budget', 'scenarios': [
        {'id': f'scene-{i}', 'criterion_id': 'C1', 'goal': 'Native observation',
         'tests': 'Complete evidence', 'forbidden': ['modify game'], 'source_evidence': ['index.html'],
         'missing_reason': missing_reason,
         'actions': [{'kind': 'wait', 'ms': 1}] * count}
        for i, count in enumerate(counts)]})


def test_plan_image_budget_boundary_and_missing_hint_semantics():
    from app.services.scene_harness import validate_plan_image_budget, judgment_batches
    validate_plan_image_budget(image_budget_plan([46, 46]))
    validate_plan_image_budget(image_budget_plan([0], missing_reason='Source hint'))
    for hint in ('', 'Source hint with actions still executes'):
        with pytest.raises(InvalidAttempt, match='scene-0: planned 49 screenshots.*maximum 46 actions'):
            validate_plan_image_budget(image_budget_plan([47], missing_reason=hint))
    # Total plan images may exceed 48 when each indivisible scenario fits.
    rows = [{'id': f'scene-{i}', 'events': [{'screenshot': f'{i}-{j}.png'} for j in range(48)]}
            for i in range(2)]
    assert judgment_batches(rows) == [['scene-0'], ['scene-1']]


def test_oversized_later_scenario_rejects_whole_plan_before_browser_or_actions(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('No browser, server or action may start before the whole plan passes')
    monkeypatch.setattr('playwright.async_api.async_playwright', forbidden)
    monkeypatch.setattr('app.services.scene_harness.ThreadingHTTPServer', forbidden)
    monkeypatch.setattr('app.services.scene_harness.perform_action', forbidden)
    with pytest.raises(InvalidAttempt, match='scene-1: planned 50 screenshots'):
        asyncio.run(execute_plan(tmp_path, 'index.html', image_budget_plan([1, 48]), tmp_path))
    assert list(tmp_path.iterdir()) == []


def test_fixed_frame_preflight_rejects_unreadable_root_before_long_actions(tmp_path):
    game, work = tmp_path / 'game', tmp_path / 'work'
    game.mkdir()
    work.mkdir()
    (game / 'index.html').write_text('''<script>
        window.getterReads = 0;
        Object.defineProperty(window, '__arena_state', {configurable:false,
            get(){window.getterReads++; return {phase:'running'};}});
    </script>''')
    plan = Plan.model_validate({'summary': 'Unavailable fixed observation route', 'scenarios': [{
        'id': 'fixed', 'criterion_id': 'C1', 'goal': 'Observe original state',
        'tests': 'Read fixed own data paths', 'forbidden': ['call getter or modify game'],
        'source_evidence': ['index.html'], 'observe_js': '({getterReads:window.getterReads})',
        'frame_state_paths': ['phase'], 'actions': [{'kind': 'wait', 'ms': 10000}],
    }]})
    with pytest.raises(InvalidAttempt, match='fixed frame sampling cannot read'):
        asyncio.run(execute_plan(game, 'index.html', plan, work, record_video=False))
    row, = json.loads((work / 'runtime.json').read_text())
    assert row['actions'] == [] and row['samples'] == []
    assert row['events'][0]['state']['getterReads'] == 0
    assert row['frame_state_preflight']['root_descriptor']['kind'] == 'accessor'
    assert row['frame_state_preflight']['source_sha256']


@pytest.mark.parametrize("root_override", [False, True])
def test_nested_checkpoint_resolves_bundled_absolute_assets_without_changing_root_routes(tmp_path, root_override):
    game, work = tmp_path / "game", tmp_path / "work"
    checkpoint = game / "builds/cp1/game"
    (checkpoint / "assets").mkdir(parents=True)
    work.mkdir()
    (checkpoint / "assets/engine.js").write_text("export const value = 42;")
    (checkpoint / "index.html").write_text('''<html><body><script type="module">
      import {value} from '/assets/engine.js';
      window.__arena_state = {value};
    </script></body></html>''')
    if root_override:
        (game / "assets").mkdir()
        (game / "assets/engine.js").write_text("export const value = 99;")
    plan = Plan.model_validate({"summary": "Load original nested checkpoint", "scenarios": [{
        "id": "load", "criterion_id": "C1", "goal": "observe module loaded state",
        "tests": "Read state after native document load", "forbidden": ["change module or source"],
        "source_evidence": ["index.html imports its bundled asset through an absolute URL"],
        "observe_js": "window.__arena_state || null", "actions": [],
    }]})
    runtime = asyncio.run(execute_plan(game, "builds/cp1/game/index.html", plan, work, record_video=False))
    assert runtime[0]["events"][0]["state"] == {"value": 99 if root_override else 42}
    assert not runtime[0]["errors"]


@pytest.mark.parametrize("kind,ms", [("press", 100), ("reload", 100), ("hold", 0), ("wait", 0)])
def test_acquisition_is_bounded_and_only_available_on_holds_and_waits(kind, ms):
    with pytest.raises(ValueError, match="positive timeout"):
        Action(kind=kind, key="j", ms=ms, until_js="true")


def test_hold_releases_key_after_satisfaction_without_rendering_between():
    events, values = [], iter([False, True])

    async def down(key):
        events.append("down")

    async def up(key):
        events.append("up")

    async def read(expression):
        events.append("condition")
        return next(values)

    async def pause(ms):
        events.append("wait")

    page = SimpleNamespace(keyboard=SimpleNamespace(down=down, up=up), evaluate=read, wait_for_timeout=pause)
    record = {"input_edges": []}
    asyncio.run(perform_action(page, Action(kind="hold", key="j", ms=200, until_js="native.ready"), record=record))
    assert events == ["down", "condition", "wait", "condition", "up"]
    assert record["condition_wait"]["status"] == "satisfied"


def test_acquisition_timeout_is_an_evaluator_failure_and_still_releases_key():
    events = []

    async def key(name):
        events.append(name)

    async def read(expression):
        return False

    async def pause(ms):
        await asyncio.sleep(ms / 1000)

    page = SimpleNamespace(keyboard=SimpleNamespace(down=key, up=key), evaluate=read, wait_for_timeout=pause)
    record = {"input_edges": []}
    with pytest.raises(InvalidAttempt, match="no game result may be inferred"):
        asyncio.run(perform_action(page, Action(kind="hold", key="j", ms=1, until_js="false"), record=record))
    assert events == ["j", "j"]
    assert record["condition_wait"]["status"] == "timeout"


@pytest.mark.parametrize("separate_sample_read", [False, True])
def test_native_browser_acquisition_preserves_sampling_and_capture_provenance(tmp_path, separate_sample_read):
    game, work = tmp_path / "game", tmp_path / "work"
    game.mkdir()
    work.mkdir()
    (game / "index.html").write_text('''<html><body>Native input test<script>
      window.native = {ready:false, down:false, releases:0};
      addEventListener('keydown', () => {
        native.down = true;
        setTimeout(() => native.ready = true, 350);
      });
      addEventListener('keyup', () => { native.down = false; native.releases++; });
    </script></body></html>''')
    plan = Plan.model_validate({"summary": "Read-only acquisition", "scenarios": [{
        "id": "native", "criterion_id": "C1", "goal": "hold until original state is ready",
        "tests": "Native dispatch, predicate acquisition, immediate release", "forbidden": ["write native state"],
        "source_evidence": ["index.html native key listeners"], "observe_js": "window.native",
        "sample_interval_ms": 100,
        "sample_observe_js": "({ready:native.ready,down:native.down})" if separate_sample_read else None,
        "actions": [{"kind": "hold", "key": "j", "ms": 3000, "until_js": "window.native.ready"}],
    }]})
    runtime = asyncio.run(execute_plan(game, "index.html", plan, work, record_video=False))
    validate_captured_runtime(plan, runtime, work)
    row = runtime[0]
    assert row["events"][-1]["state"] == {"ready": True, "down": False, "releases": 1}
    assert row["samples"]  # Polling must not reset the sampling interval each time.
    assert all(set(sample["state"]) == ({"ready", "down"} if separate_sample_read else
                                        {"ready", "down", "releases"}) for sample in row["samples"])
    assert row["actions"][0]["condition_wait"]["checks"][-1]["satisfied"] is True
    assert json.loads((work / "runtime.json").read_text()) == runtime
    if separate_sample_read:
        row["sample_observe_js"] = "window.native"
        with pytest.raises(InvalidAttempt, match="sample observation expression changed"):
            validate_captured_runtime(plan, runtime, work)


def test_separate_sample_expression_requires_enabled_sampling():
    from app.services.scene_harness import Scenario
    with pytest.raises(ValueError, match="requires enabled state sampling"):
        Scenario(id="read", criterion_id="C1", goal="read state", tests="wait",
                 forbidden=["write state"], source_evidence=["native fields"],
                 sample_observe_js="window.native")


def test_console_errors_are_collected_from_navigation_through_native_input(tmp_path):
    game, work = tmp_path / "game", tmp_path / "work"
    game.mkdir()
    work.mkdir()
    (game / "index.html").write_text('''<html><script>
      window.native = {count:0};
      console.warn('diagnostic warning');
      console.error('native load error');
      addEventListener('keydown', () => { native.count++; console.error('native input error'); });
    </script></html>''')
    plan = Plan.model_validate({"summary": "Original console channel", "scenarios": [{
        "id": "errors", "criterion_id": "C1", "goal": "collect native console errors",
        "tests": "Load and dispatch a native input", "forbidden": ["add error hooks to game"],
        "source_evidence": ["Original console.error calls"], "observe_js": "window.native",
        "actions": [{"kind": "press", "key": "j"}],
    }]})
    runtime = asyncio.run(execute_plan(game, "index.html", plan, work, record_video=False))
    validate_captured_runtime(plan, runtime, work)
    row = runtime[0]
    assert row["console_error_collection"]["completed"] is True
    assert [e["text"] for e in row["console_errors"]] == ['native load error', 'native input error']
    assert all('index.html' in e["location"]["url"] for e in row["console_errors"])
    assert row["errors"] == []  # Console errors are not relabeled as uncaught exceptions.
    row["console_error_collection"]["completed"] = False
    with pytest.raises(InvalidAttempt, match="incomplete console-error collection"):
        validate_captured_runtime(plan, runtime, work)


def test_native_timeout_returns_action_and_actual_state_to_repair_feedback(tmp_path):
    game, work = tmp_path / "game", tmp_path / "work"
    game.mkdir()
    work.mkdir()
    (game / "index.html").write_text('''<html><script>
      window.native = {ready:false, position:17, down:false, releases:0};
      addEventListener('keydown', () => { native.down = true; });
      addEventListener('keyup', () => { native.down = false; native.releases++; });
    </script></html>''')
    plan = Plan.model_validate({"summary": "Missed acquisition diagnostics", "scenarios": [{
        "id": "route-finish", "criterion_id": "C1", "goal": "acquire original ready state",
        "tests": "Preserve timeout provenance", "forbidden": ["write native state"],
        "source_evidence": ["Original event listeners"], "observe_js": "window.native",
        "actions": [{"kind": "hold", "key": "j", "ms": 20, "until_js": "window.native.ready"}],
    }]})
    with pytest.raises(InvalidAttempt, match=r'route-finish: action 0.*window.native.ready.*position'):
        asyncio.run(execute_plan(game, "index.html", plan, work, record_video=False))
    row, = json.loads((work / "runtime.json").read_text())
    failure = row["acquisition_failure"]
    assert failure["state"] == {"ready": False, "position": 17, "down": False, "releases": 1}
    assert failure["action_index"] == 0 and failure["predicate"] == "window.native.ready"
    assert row["actions"][0]["condition_wait"]["status"] == "timeout"
    assert row["error_collection"]["completed"] is False

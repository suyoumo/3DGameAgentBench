"""Host page-clock control between a scene's preparation and its first native input.

The unit tests drive a fake page through the pause races measured on real Chromium: a pause
that lands after its target is refused, with the clock already stopped. The browser tests run
the real executor against a game that drifts every frame.
"""
import asyncio
import copy
from types import SimpleNamespace

import pytest

from app.services import scene_clock
from app.services.scene_clock import freezes_preparation, pause_page_clock, resume_page_clock
from app.services.scene_harness import InvalidAttempt, Plan, execute_plan, validate_captured_runtime

REAL_EPOCH_MS = 1_794_000_000_000
PAST = "Clock.pause_at: Error: Cannot fast-forward to the past\n    at ClockController._innerFastForwardTo"


class FakePage:
    """A page clock whose pause can be made to land after its target, as it does under load."""

    def __init__(self, *, lands_past_target=False, refused_pause_stops_clock=True):
        self.now, self.running = REAL_EPOCH_MS, True
        self.lands_past_target, self.refused_pause_stops_clock = lands_past_target, refused_pause_stops_clock
        self.calls = []
        self.clock = SimpleNamespace(pause_at=self.pause_at, resume=self.resume, run_for=self.run_for)

    async def evaluate(self, expression):
        assert expression == "Date.now()", "the clock control only reads page time"
        if self.running:
            self.now += 1          # page time follows the host while the clock runs
        return self.now

    async def pause_at(self, target):
        self.calls.append("pause_at")
        millis = int(target.timestamp() * 1000)          # sent as milliseconds, like the Python client
        if self.lands_past_target:
            self.now += 70                                # the call took 70 ms, past its 16 ms lead
            if self.refused_pause_stops_clock:
                self.running = False  # measured: pause_at stops the clock before it refuses to advance
            raise RuntimeError(PAST)
        self.now, self.running = millis, False

    async def resume(self):
        self.calls.append("resume")
        self.running = True

    async def run_for(self, ticks):
        self.calls.append("run_for")
        self.now += ticks


def test_a_pause_stops_page_time_one_frame_ahead():
    page = FakePage()
    stopped = asyncio.run(pause_page_clock(page))
    assert stopped["outcome"] == "stopped_one_frame_ahead"
    assert stopped["page_date_stopped_ms"] - stopped["page_date_before_ms"] == scene_clock.FRAME_MS
    assert page.calls == ["pause_at"] and not page.running


def test_a_pause_that_lands_after_its_target_is_kept_once_the_stop_is_verified():
    """Under load the call outlives its lead. The clock is stopped all the same; that is checked."""
    page = FakePage(lands_past_target=True)
    stopped = asyncio.run(pause_page_clock(page))
    assert stopped["outcome"] == "stopped_at_call_target_already_past"
    assert stopped["page_date_stopped_ms"] > stopped["page_date_before_ms"] and not page.running
    assert page.calls == ["pause_at"]          # kept as it is; no second pause, no resume


def test_a_refused_pause_that_did_not_stop_the_clock_is_retried_and_then_reported():
    page = FakePage(lands_past_target=True, refused_pause_stops_clock=False)
    with pytest.raises(RuntimeError, match="could not be stopped"):
        asyncio.run(pause_page_clock(page))
    assert page.calls == ["pause_at", "resume"] * 3 and page.running


def test_any_other_pause_failure_is_not_mistaken_for_the_target_race(monkeypatch):
    page = FakePage()

    async def broken(target):
        raise asyncio.TimeoutError()
    page.clock.pause_at = broken
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(pause_page_clock(page))
    assert page.running


def test_resume_runs_page_time_again_from_where_it_stopped():
    page = FakePage()
    stopped = asyncio.run(pause_page_clock(page))
    assert asyncio.run(resume_page_clock(page)) == {"page_date_stopped_ms": stopped["page_date_stopped_ms"]}
    assert page.calls == ["pause_at", "resume"] and page.running


def prepared_scene(**changes):
    scene = {"id": "prepare", "criterion_id": "C1", "goal": "prepared state", "tests": "act on it",
             "forbidden": ["assign tested state"], "source_evidence": ["index.html:1"],
             "prepare_js": "window.__prepare()", "ready_js": "window.__arena_state.published === 42",
             "observe_js": "window.__arena_state", "actions": [{"kind": "press", "key": "a"}]}
    scene.update(changes)
    return scene


@pytest.mark.parametrize("changes, eligible", [
    ({}, True),
    ({"prepare_js": "null"}, False),
    ({"prepare_js": " void 0 "}, False),
    ({"prepare_js": "undefined"}, False),
    ({"actions": [{"kind": "reload"}, {"kind": "press", "key": "a"}]}, False),   # a reload keeps a running clock
    ({"actions": []}, True),                                                     # no input: stopped until the scene closes
])
def test_only_a_scene_that_prepares_state_and_then_acts_is_eligible(changes, eligible):
    plan = Plan.model_validate({"summary": "clock", "scenarios": [prepared_scene(**changes)]})
    assert freezes_preparation(plan.scenarios[0]) is eligible


def test_an_adaptive_scene_that_prepares_state_is_eligible_and_a_source_scene_is_not():
    # Adaptive and source acquisition have their own schemas; eligibility reads the fields alone.
    def scenario(mode):
        return SimpleNamespace(prepare_js="window.__prepare()", acquisition_mode=mode, actions=[])
    assert freezes_preparation(scenario("adaptive")) is True
    assert freezes_preparation(scenario("source")) is False


GAME = """<html><body><script>
window.__arena_state = {frames: 0, drift: 0, published: 0, keys: 0, at_key: null};
let last = performance.now();
function tick(t) {
  window.__arena_state.frames++;
  window.__arena_state.drift += t - last; last = t;
  window.__arena_state.published = window.__prepared || 0;   // published one frame later
  requestAnimationFrame(tick);
}
requestAnimationFrame(tick);
addEventListener('keydown', () => {
  const s = window.__arena_state; s.keys++;
  s.at_key = {frames: s.frames, drift: s.drift};
});
window.__prepare = () => { window.__prepared = 42; };
</script></body></html>"""


def game_at(tmp_path, name):
    game, work = tmp_path / name, tmp_path / f"{name}-evidence"
    game.mkdir()
    work.mkdir()
    (game / "index.html").write_text(GAME)
    return game, work


def capture(game, work, scenario, **options):
    plan = Plan.model_validate({"summary": "clock", "scenarios": [scenario]})
    return plan, asyncio.run(execute_plan(game, "index.html", plan, work, **options))


def test_frozen_clock_holds_the_prepared_state_until_the_first_input(tmp_path):
    game, work = game_at(tmp_path, "frozen")
    plan, runtime = capture(game, work, prepared_scene(), record_video=False, freeze_clock=True)
    row, control = runtime[0], runtime[0]["clock_control"]
    assert (control["source"], control["mode"], control["status"]) == (
        "playwright_page_clock", "preparation", "resumed_before_first_input")
    assert control["resumed_before_action_index"] == 0 and control["stop"]["outcome"] in {
        "stopped_one_frame_ahead", "stopped_at_call_target_already_past"}
    # The frame consumed by the pause itself publishes the prepared state; any further frame is an
    # explicit step. While stopped, page time advanced by exactly those frames and nothing else.
    assert control["stop"]["page_date_stopped_ms"] - control["stop"]["page_date_before_ms"] >= scene_clock.FRAME_MS
    assert (control["resumed"]["page_date_stopped_ms"] - control["stop"]["page_date_stopped_ms"]
            == control["publication_steps"] * scene_clock.FRAME_MS)
    events = {event["stage"]: event for event in row["events"]}
    shot = events["prepared"]["capture"]["screenshot"]
    assert shot["page_clock_after"]["now_ms"] == shot["page_clock_before"]["now_ms"]
    assert events["prepared"]["state"]["published"] == 42
    # The prepared state is exactly what the first input acted on.
    assert events["action"]["state"]["keys"] == 1
    assert events["action"]["state"]["at_key"]["frames"] - events["prepared"]["state"]["frames"] <= 3
    assert not row["errors"] and not row.get("cleanup_errors")
    validate_captured_runtime(plan, runtime, work)


def test_without_the_policy_page_time_keeps_running_through_the_prepared_capture(tmp_path):
    game, work = game_at(tmp_path, "running")
    plan, runtime = capture(game, work, prepared_scene(), record_video=False)
    row = runtime[0]
    assert "clock_control" not in row
    shot = next(e for e in row["events"] if e["stage"] == "prepared")["capture"]["screenshot"]
    assert shot["page_clock_after"]["now_ms"] > shot["page_clock_before"]["now_ms"]
    validate_captured_runtime(plan, runtime, work)


def test_a_scene_without_preparation_is_not_clock_controlled_even_under_the_policy(tmp_path):
    game, work = game_at(tmp_path, "unprepared")
    plan, runtime = capture(game, work, prepared_scene(prepare_js="null", ready_js="true"),
                            record_video=False, freeze_clock=True)
    assert "clock_control" not in runtime[0]
    validate_captured_runtime(plan, runtime, work)


def test_a_prepared_scene_without_input_leaves_a_running_clock_and_a_finished_video(tmp_path):
    game, work = game_at(tmp_path, "no-input")
    plan, runtime = capture(game, work, prepared_scene(actions=[]), record_video=True, freeze_clock=True)
    row = runtime[0]
    assert row["clock_control"]["status"] == "resumed_at_close"
    assert row["video"] and (work / row["video"]).stat().st_size > 0
    assert not row.get("cleanup_errors")
    validate_captured_runtime(plan, runtime, work, record_video=True)


def test_the_decisions_policy_never_touches_a_fixed_scene(tmp_path):
    """A fixed scene's inputs are known before it starts, so there is no decision to pause for.

    #168 paused the clock for a fixed scene as well and recorded mode=preparation; main's
    `pauses_for_decisions()` returns True only for an adaptive scene, because nothing but the
    host's own screenshots separates a fixed scene's inputs and a pause would buy nothing. That
    is the narrower behaviour, so this test now pins it.
    """
    game, work = game_at(tmp_path, "fixed-decisions")
    plan, runtime = capture(game, work, prepared_scene(), record_video=False, pause_for_decisions=True)
    assert "clock_control" not in runtime[0]
    validate_captured_runtime(plan, runtime, work)
    game, work = game_at(tmp_path, "fixed-unprepared")
    plan, runtime = capture(game, work, prepared_scene(prepare_js="null", ready_js="true"),
                            record_video=False, pause_for_decisions=True)
    assert "clock_control" not in runtime[0]


def test_an_unknown_clock_mode_is_refused(tmp_path):
    game, work = game_at(tmp_path, "unknown-mode")
    with pytest.raises(ValueError, match="unknown freeze_clock mode"):
        capture(game, work, prepared_scene(), record_video=False, freeze_clock="always")


# --- the native prefix: native input before the one preparation (policy native_prefix) -------

START_GAME = """<html><body><script>
window.started = false; window.score = 7;
window.__arena_state = {frames: 0, keys: []};
function tick() { window.__arena_state.frames++; requestAnimationFrame(tick); }
requestAnimationFrame(tick);
addEventListener('keydown', e => {
  window.__arena_state.keys.push(e.key);
  if (e.key === 'Enter') { window.started = true; window.score = 0; }   // the native start resets the score
  else if (e.key === 'j' && window.started) window.score += 1;
});
window.__prepare = () => { window.score = 10; };
</script></body></html>"""


def start_scene(**changes):
    scene = {"id": "start", "criterion_id": "C1", "goal": "native start, then a prepared 10",
             "tests": "the started game scores from the prepared 10", "forbidden": ["assign the tested score"],
             "source_evidence": ["index.html:1"], "prepare_js": "window.__prepare()",
             "ready_js": "window.score === 10",
             "observe_js": "({started: window.started, score: window.score, keys: window.__arena_state.keys.slice()})",
             "prepare_after_actions": 1,
             "actions": [{"kind": "press", "key": "Enter"}, {"kind": "press", "key": "j"}]}
    scene.update(changes)
    return scene


def start_game_at(tmp_path, name):
    game, work = tmp_path / name, tmp_path / f"{name}-evidence"
    game.mkdir()
    work.mkdir()
    (game / "index.html").write_text(START_GAME)
    return game, work


def ms(stamp):
    return stamp["monotonic_ms"]


@pytest.mark.parametrize("freeze_clock", [False, "preparation"])
def test_a_native_prefix_starts_the_game_before_the_one_preparation(tmp_path, freeze_clock):
    game, work = start_game_at(tmp_path, f"prefix-{freeze_clock}")
    plan, runtime = capture(game, work, start_scene(), record_video=False, native_prefix=True,
                            **({"freeze_clock": freeze_clock} if freeze_clock else {}))
    row = runtime[0]
    events, actions, preparation = row["events"], row["actions"], row["preparation"]
    # original, the prefix action, prepared, the next action
    assert [(e["stage"], e.get("action_index")) for e in events] == [
        ("original", None), ("action", 0), ("prepared", None), ("action", 1)]
    assert [e["state"]["keys"] for e in events] == [[], ["Enter"], ["Enter"], ["Enter", "j"]]
    assert (events[0]["state"]["started"], events[0]["state"]["score"]) == (False, 7)
    assert (events[1]["state"]["started"], events[1]["state"]["score"]) == (True, 0)
    # The native start ran first, so it did not overwrite the prepared score.
    assert (events[2]["state"]["started"], events[2]["state"]["score"]) == (True, 10)
    assert events[3]["state"]["score"] == 11
    assert preparation["validated"] is True and preparation["after_action_index"] == 1
    assert ms(actions[0]["host_end"]) <= ms(preparation["host_start"])
    assert ms(preparation["host_end"]) <= ms(events[2]["capture"]["observation"]["host_start"])
    assert ms(events[2]["capture"]["screenshot"]["host_end"]) <= ms(actions[1]["host_start"])
    prefix_shot = events[1]["capture"]["screenshot"]
    if freeze_clock:
        # P11b: page time stops at the end of the prefix, before its observation and screenshot, so
        # preparation starts from exactly the captured state; it stays stopped through preparation.
        assert prefix_shot["page_clock_after"]["now_ms"] == prefix_shot["page_clock_before"]["now_ms"]
        stop = row["clock_control"]["prefix_stop"]
        assert stop["after_action_index"] == 0
        assert ms(actions[0]["host_end"]) <= ms(stop["stop"]["host_start"])
        assert ms(stop["stop"]["host_end"]) <= ms(events[1]["capture"]["observation"]["host_start"])
        assert ms(events[1]["capture"]["screenshot"]["host_end"]) <= ms(preparation["host_start"])
    else:
        # Without host clock control page time runs normally through the prefix.
        assert prefix_shot["page_clock_after"]["now_ms"] > prefix_shot["page_clock_before"]["now_ms"]
        assert "clock_control" not in row
    if freeze_clock:
        control = row["clock_control"]
        assert (control["mode"], control["status"]) == ("preparation", "resumed_before_first_input")
        # Stopped after preparation, run again immediately before action 1, the first after preparation.
        assert ms(control["stop"]["host_start"]) >= ms(preparation["host_end"])
        assert control["resumed_before_action_index"] == 1
        assert ms(events[2]["capture"]["screenshot"]["host_end"]) <= ms(control["resumed"]["host_start"])
        assert ms(control["resumed"]["host_end"]) <= ms(actions[1]["host_start"])
        shot = events[2]["capture"]["screenshot"]
        assert shot["page_clock_after"]["now_ms"] == shot["page_clock_before"]["now_ms"]
        assert (control["resumed"]["page_date_stopped_ms"] - control["stop"]["page_date_stopped_ms"]
                == control["publication_steps"] * scene_clock.FRAME_MS)
    else:
        assert "clock_control" not in row
    assert not row["errors"] and not row.get("cleanup_errors")
    validate_captured_runtime(plan, runtime, work)

    # A row whose recorded prefix or order disagrees with the plan is refused.
    def refused(change, message, against=plan):
        tampered = copy.deepcopy(runtime)
        change(tampered[0])
        with pytest.raises(InvalidAttempt, match=message):
            validate_captured_runtime(against, tampered, work)
    refused(lambda r: r["preparation"].update(after_action_index=2), "different native prefix")
    refused(lambda r: r["preparation"].update(after_action_index=True), "different native prefix")
    refused(lambda r: r["preparation"].pop("after_action_index"), "different native prefix")
    refused(lambda r: r["events"].insert(1, r["events"].pop(2)), "actions/events are incomplete")
    refused(lambda r: r["preparation"].update(host_start=r["actions"][0]["host_start"]), "out of order")
    refused(lambda r: None, "different native prefix", Plan.model_validate({"summary": "clock", "scenarios": [
        start_scene(prepare_after_actions=0)]}))


def test_without_a_prefix_the_runtime_row_is_unchanged_and_the_start_overwrites_the_preparation(tmp_path):
    game, work = start_game_at(tmp_path, "no-prefix")
    plan, runtime = capture(game, work, start_scene(prepare_after_actions=0), record_video=False)
    row = runtime[0]
    assert [e["stage"] for e in row["events"]] == ["original", "prepared", "action", "action"]
    assert set(row["preparation"]) == {"expression", "validated", "readiness", "host_start", "host_end"}
    assert row["events"][1]["state"]["score"] == 10
    assert row["events"][2]["state"]["score"] == 0         # why the prefix exists: the start resets it
    validate_captured_runtime(plan, runtime, work)
    tampered = copy.deepcopy(runtime)
    tampered[0]["preparation"]["after_action_index"] = 0
    with pytest.raises(InvalidAttempt, match="different native prefix"):
        validate_captured_runtime(plan, tampered, work)


def test_a_native_prefix_scene_is_committed_and_reassembled_by_scene_checkpoints(tmp_path):
    from test_scene_checkpoint import store
    from app.services import scene_harness as harness
    work = tmp_path / "capture"
    work.mkdir()
    for name in ("source", "game"):
        (work / name).mkdir()
        (work / name / "index.html").write_text(START_GAME)
    plan = Plan.model_validate({"summary": "prefix checkpoint", "scenarios": [start_scene()]})
    for name, data in {"plan": plan.model_dump(mode="json"), "request": {"fixture": "synthetic"},
                       "review": {"fixture_only": True}, "interventions": [],
                       "adapter-syntax": {"fixture_only": True},
                       "build-provenance": {"stage": "build"}, "review-provenance": {"stage": "review"}}.items():
        harness.write_json(work / f"{name}.json", data)
    runtime = asyncio.run(execute_plan(work / "game", "index.html", plan, work, record_video=False,
                                       scene_checkpoints=store(work), native_prefix=True))
    assert runtime[0]["preparation"]["after_action_index"] == 1
    # A new process would verify the committed row and assemble it again without a browser.
    again = asyncio.run(execute_plan(work / "game", "index.html", plan, work, record_video=False,
                                     scene_checkpoints=store(work), native_prefix=True))
    assert again == runtime

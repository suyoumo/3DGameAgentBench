"""A timed game must not spend its own clock on the acquisition actor's decision latency.

The unit tests pin which scenes qualify. The browser tests run the real executor against a game
whose countdown is driven by page time, with an actor that waits on host time before each
fragment: under the policy the game clock is where the previous fragment left it, without it the
game's own budget pays for thinking.
"""
import asyncio
from collections import deque
from io import BytesIO
import json
import urllib.request
from types import SimpleNamespace

import pytest

from app.services.scene_clock import pauses_for_decisions
from app.services.scene_harness import Plan, execute_plan, invoke_json, validate_captured_runtime

HARNESS = "deepseek-api+clock-decision-test"
WIRE_REPLIES = deque()

GAME = """<!doctype html><body style="font-size:60px"><div id="clock"></div><script>
window.__arena_state = {phase: "title", remaining: 10, frames: 0};
function tick(t) {
  const s = window.__arena_state;
  s.frames++;
  if (s.phase === "playing") s.remaining = Math.max(0, s.remaining - 0.016);
  document.querySelector('#clock').textContent = s.phase + ' ' + s.remaining.toFixed(2);
  requestAnimationFrame(tick);
}
requestAnimationFrame(tick);
addEventListener('keydown', (event) => {
  if (event.key === 'Enter') window.__arena_state.phase = 'playing';
});
</script></body>"""


@pytest.fixture(autouse=True)
def offline_model_transport(monkeypatch):
    WIRE_REPLIES.clear()
    for key, value in {"JUDGE_API_KEY": "offline-fixture", "JUDGE_USE_CURL": "0",
                       "JUDGE_BASE_URL": "https://offline.invalid/v1"}.items():
        monkeypatch.setenv(key, value)

    def reply(request, **kwargs):
        assert request.full_url.startswith("https://offline.invalid/")
        payload = json.loads(request.data)
        answer = WIRE_REPLIES.popleft()
        return BytesIO(json.dumps({"id": "offline", "model": payload["model"],
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]}).encode())

    monkeypatch.setattr("urllib.request.urlopen", reply)
    yield
    assert not WIRE_REPLIES


def timed_scene():
    return {"id": "timed", "criterion_id": "C1", "goal": "Play the timed game",
            "tests": "Press Enter and watch the countdown",
            "forbidden": ["change state or clocks"], "source_evidence": ["index.html"],
            "observe_js": "window.__arena_state", "boot_js": "!!window.__arena_state",
            "acquisition_mode": "adaptive", "adaptive_policy": {"harness_id": HARNESS}}


@pytest.mark.parametrize("mode, expected", [
    ("adaptive", True), ("fixed", False), ("source", False),
])
def test_only_an_adaptive_scene_asks_a_model_what_to_press(mode, expected):
    assert pauses_for_decisions(SimpleNamespace(acquisition_mode=mode)) is expected


def fixture(tmp_path, name):
    game, work = tmp_path / name, tmp_path / f"{name}-evidence"
    game.mkdir()
    work.mkdir()
    (game / "index.html").write_text(GAME)
    (work / "request.json").write_text(json.dumps({"entry": "index.html",
                                                  "criteria": [{"id": "C1", "description": "Timed"}]}))
    return game, work


DELAY = 0.6   # host seconds the actor spends thinking before each fragment


def capture(tmp_path, name, *, pause_for_decisions):
    game, work = fixture(tmp_path, name)
    plan = Plan.model_validate({"summary": "clock decisions", "scenarios": [
        {**timed_scene(), "adaptive_policy": {"harness_id": HARNESS, "max_decisions": 3}}]})
    replies = [{"decision": "act", "actions": [{"kind": "press", "key": "Enter"}]},
               {"decision": "act", "actions": [{"kind": "wait", "ms": 400}]},
               {"decision": "stop", "reason": "observed the countdown"}]

    async def slow_actor(*args, **kwargs):
        await asyncio.sleep(DELAY)          # host latency, not page time
        WIRE_REPLIES.append(replies.pop(0))
        return await invoke_json(*args, **kwargs)

    runtime = asyncio.run(execute_plan(game, "index.html", plan, work, record_video=False,
                                       acquisition_model_call=slow_actor,
                                       pause_for_decisions=pause_for_decisions))
    return plan, runtime, work


def spent_seconds(runtime):
    """Game clock the countdown consumed across the observed playing frames."""
    playing = [e["state"]["remaining"] for e in runtime[0]["events"]
               if e["state"]["phase"] == "playing"]
    return max(playing) - min(playing)


def test_the_actor_decision_is_host_time_not_game_time(tmp_path):
    plan, runtime, work = capture(tmp_path, "stopped", pause_for_decisions=True)
    control = runtime[0]["clock_control"]
    assert control["mode"] == "decisions"
    assert control["decisions_stopped"] >= 2       # one per decision after the first fragment
    # Two decisions of DELAY host seconds each would otherwise drain part of a 10 s game.
    assert spent_seconds(runtime) < DELAY * 2
    validate_captured_runtime(plan, runtime, work)


def test_without_the_policy_the_game_clock_pays_for_the_actor_thinking(tmp_path):
    plan, runtime, work = capture(tmp_path, "running", pause_for_decisions=False)
    assert "clock_control" not in runtime[0]
    assert spent_seconds(runtime) > DELAY * 1.5
    validate_captured_runtime(plan, runtime, work)


def test_the_two_outcomes_differ_by_about_the_actor_latency(tmp_path):
    _, paused, _ = capture(tmp_path, "frozen", pause_for_decisions=True)
    _, running, _ = capture(tmp_path, "live", pause_for_decisions=False)
    assert spent_seconds(running) - spent_seconds(paused) > DELAY * 1.5

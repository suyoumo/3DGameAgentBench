"""Held key chords ("Shift+K") reach the real browser instead of failing in keyboard.down."""
import asyncio

from app.services.scene_harness import Plan, execute_plan, key_chord

GAME = """<html><body><script>
window.__arena_state = {log: []};
addEventListener('keydown', e => { if (!e.repeat) __arena_state.log.push('down:' + e.key + (e.shiftKey ? '+shift' : '')); });
addEventListener('keyup', e => __arena_state.log.push('up:' + e.key));
</script></body></html>"""


def test_key_chord_splits_modifiers_and_keeps_single_keys():
    assert key_chord("Shift+K") == ["Shift", "K"]
    assert key_chord("Control+Shift+ArrowLeft") == ["Control", "Shift", "ArrowLeft"]
    assert key_chord("K") == ["K"] and key_chord("+") == ["+"]


def test_held_and_explicit_key_chords_press_and_release_every_key(tmp_path):
    game, work = tmp_path / "game", tmp_path / "evidence"
    game.mkdir()
    work.mkdir()
    (game / "index.html").write_text(GAME)
    plan = Plan.model_validate({"summary": "chords", "scenarios": [{
        "id": "chords", "criterion_id": "C1", "goal": "held chord", "tests": "native chord input",
        "forbidden": ["change state"], "source_evidence": ["index.html:1"],
        "observe_js": "window.__arena_state",
        "actions": [{"kind": "hold", "key": "Shift+K", "ms": 50},
                    {"kind": "key_down", "key": "Shift+J"}, {"kind": "key_up", "key": "Shift+J"}]}]})
    runtime = asyncio.run(execute_plan(game, "index.html", plan, work, record_video=False))
    assert runtime[0]["events"][-1]["state"]["log"] == [
        "down:Shift+shift", "down:K+shift", "up:K", "up:Shift",
        "down:Shift+shift", "down:J+shift", "up:J", "up:Shift"]

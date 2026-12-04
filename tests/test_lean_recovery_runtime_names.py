"""Regression tests for two names the lean recovery module used without binding.

Both raised NameError only on paths the existing tests never reached:
- recover_visual_agent formats the explorer's action/read ledger entries with json.dumps, so
  every visual-agent atom whose explorer actually played crashed the whole visual channel
  (measured on HardBench T008 C9#2, 2026-12-02: {"visual": {"error": "NameError: name 'json'
  is not defined"}}).
- _json_loads (the scripted visual channel's plan parser) called parse_model_json without
  importing it, so any string reply raised NameError.
"""
from __future__ import annotations

import asyncio

import pytest

from app.services.lean_assertion import recovery
from test_lean_recovery import criteria, judged_rows, specification


def test_recover_visual_agent_formats_action_and_read_entries(tmp_path, monkeypatch):
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"png")
    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["UNKNOWN", "PASS"])
    rows[0]["diagnostics"][0]["unknown_reason"] = "needs_visual"

    async def fake_run_agent(**kwargs):
        return {
            "status": "PASS", "claim": "visible after the key press", "cites": ["L3"],
            "substantiated": True, "mechanized": True, "unsubstantiated_because": None,
            "turns": 4, "wall_budget_exceeded": False, "input_performed": True,
            "ledger": {"entries": [
                {"id": "L1", "kind": "action", "frame": 10, "payload": {"key": "Space", "frames": 30}},
                {"id": "L2", "kind": "read", "frame": 40, "payload": {"phase": "playing", "paused": False}},
                {"id": "L3", "kind": "screenshot", "frame": 40, "payload": {"path": str(shot), "caption": "ok"}},
            ]},
            "transcript": [],
        }

    prompts = []

    async def agree_judge(messages, harness_id, timeout, images=None):
        prompts.append(str(messages))
        return {"answer": "yes", "what_is_visible": "visible", "confidence": "high"}

    monkeypatch.setattr("app.services.lean_assertion.agent_loop.run_agent", fake_run_agent)
    merged, summary = asyncio.run(recovery.recover_visual_agent(
        results=rows, specification=spec, criteria=criteria(spec),
        source=tmp_path, entry="index.html", task_prompt="T",
        model_call=agree_judge, harness_id="exp", judge_harness_id="judge"))

    assert "error" not in summary
    assert summary["visual_agent_reports"][0]["dual_judge_agreed"] is True
    assert merged[0]["diagnostics"][0]["status"] == "PASS"


def test_json_loads_parses_a_string_reply():
    assert recovery._json_loads('{"plan": []}', "visual plan") == {"plan": []}


def test_json_loads_still_names_an_empty_reply():
    with pytest.raises(ValueError, match="empty reply"):
        recovery._json_loads("  ", "visual plan")


def test_wall_budget_starts_after_the_browser_slot_is_acquired(tmp_path):
    """Time queued for the process-wide browser slot is not charged to the agent's wall budget.

    LeanBrowserPool.new_context waits on the same semaphore execute_plan holds for a whole scene
    capture. Measured on HardBench T008 C9#1 (2026-12-02, --workers 2): the other parent's capture
    held it for ten minutes, so both atoms ended with turns 0 and wall_budget_exceeded before
    their first model call.
    """
    from contextlib import asynccontextmanager
    from pathlib import Path
    from unittest.mock import patch

    from app.services.lean_assertion import agent_loop

    entry = tmp_path / "index.html"
    entry.write_text("<html><body>ready</body></html>", encoding="utf-8")
    fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

    class FakeKeyboard:
        async def down(self, key):
            return None

        async def up(self, key):
            return None

    class FakeMouse:
        async def click(self, x, y):
            return None

    class FakePage:
        keyboard, mouse = FakeKeyboard(), FakeMouse()

        def on(self, event, cb):
            return None

        async def goto(self, url, wait_until="load", timeout=30000):
            return None

        async def evaluate(self, script, arg=None):
            return {"phase": "ready"} if "__arena_state" in str(script) else []

        async def screenshot(self, path, type="png"):
            Path(path).write_bytes(fake_png)

    class FakeContext:
        async def add_init_script(self, script):
            return None

        async def new_page(self):
            return FakePage()

    class QueuedPool:
        """Hands out a context only after another holder releases the browser slot."""

        def new_context(self, *, viewport=None):
            @asynccontextmanager
            async def _cm():
                await asyncio.sleep(1.5)
                yield FakeContext(), "http://127.0.0.1:1/index.html"
            return _cm()

    calls = []

    async def model_call(prompt, harness_id, timeout):
        calls.append(timeout)
        return {"tool": "verdict", "status": "UNKNOWN", "claim": "nothing observed", "cites": []}

    async def _run():
        with (
            patch.object(agent_loop, "_game_listeners", return_value=[]),
            patch("app.services.lean_assertion.state_pass.settle", return_value=None),
        ):
            return await agent_loop.run_agent(
                entry=entry,
                atom={"atom_id": "T999.cp1.C1.a01", "check": "banner shows", "contract": {}},
                target=None, model_call=model_call, harness_id="h", timeout=30,
                shot_dir=tmp_path / "shots", browser_pool=QueuedPool(),
                budget={"max_turns": 2, "max_frames": 50, "max_screenshots": 2, "max_wall_seconds": 1})

    outcome = asyncio.run(_run())
    assert calls, "the agent never reached its first model call"
    assert outcome["turns"] >= 1
    assert not outcome.get("wall_budget_exceeded")

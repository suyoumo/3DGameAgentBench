"""Tests for direct multimodal visual explorer, Turn-0 boot capture, and key-legend extraction."""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

import pytest

from app.services.lean_assertion import agent_loop


def test_visible_hints_js_captures_two_column_key_legend_and_generic_controls():
    js = agent_loop.VISIBLE_HINTS_JS
    assert "el.children.length === 2" in js
    assert "window.getComputedStyle(el)" in js
    assert "add(`${a}: ${b}`)" in js
    # Must remain game-agnostic (no T009-specific football tokens)
    for token in ("header", "goalkeeper", "keeper", "tackle"):
        assert token not in js.lower()


def test_multimodal_explorer_attaches_boot_screenshot_and_skips_look_caption(tmp_path: Path):
    """For visual atoms, Turn-0 captures a free boot PNG and attaches it directly to model_call.

    When model_call accepts `images`, `look` should NOT make a redundant secondary caption VLM call.
    """
    entry = tmp_path / "index.html"
    entry.write_text("<html><body><div><kbd>Q</kbd><span>Switch mode</span></div></body></html>", encoding="utf-8")

    atom = {
        "id": "T999.cp1.C1.a01",
        "requirement_id": "T999.cp1.C1.a01",
        "check": "HUD shows mode indicator on Ready screen",
        "dimension": "VISUAL",
        "contract": {
            "evidence": [{"kind": "image", "description": "screenshot of Ready screen"}]
        },
    }

    fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    seen_calls: list[dict] = []

    class FakeKeyboard:
        async def down(self, key):
            return None

        async def up(self, key):
            return None

    class FakeMouse:
        async def click(self, x, y):
            return None

    class FakePage:
        def __init__(self):
            self.keyboard = FakeKeyboard()
            self.mouse = FakeMouse()

        async def add_init_script(self, script):
            return None

        def on(self, event, cb):
            return None

        async def goto(self, url, wait_until="load", timeout=30000):
            return None

        async def evaluate(self, script, arg=None):
            if "VISIBLE_HINTS_JS" in str(script) or "querySelectorAll('body *')" in str(script):
                return ["Q: Switch mode"]
            if "window.__step" in str(script):
                return None
            if "__arena_state" in str(script):
                return {"phase": "ready"}
            return []

        async def screenshot(self, path, type="png"):
            Path(path).write_bytes(fake_png)

    class FakeContext:
        async def add_init_script(self, script):
            return None

        async def new_page(self):
            return FakePage()

        async def close(self):
            return None

    class FakeBrowser:
        async def new_context(self, **kwargs):
            return FakeContext()

        async def close(self):
            return None

    class FakeChromium:
        async def launch(self, **kwargs):
            return FakeBrowser()

    class FakePW:
        def __init__(self):
            self.chromium = FakeChromium()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    async def fake_model_call(prompt, harness_id, timeout, *, images=None):
        seen_calls.append({"prompt": prompt, "images": list(images or [])})
        if len(seen_calls) == 1:
            # First turn: take one extra `look` to verify no secondary caption VLM call is made
            return {"tool": "look", "name": "check_hud"}
        # Second turn: submit verdict citing the boot screenshot
        return {"tool": "verdict", "status": "PASS", "cites": ["E1", "E2"], "reasoning": "Visible in boot and look frames"}

    async def _run():
        with (
            patch("playwright.async_api.async_playwright", return_value=FakePW()),
            patch.object(agent_loop, "_game_listeners", return_value=["KeyQ", "KeyH"]),
            patch("app.services.lean_assertion.state_pass.settle", return_value=None),
        ):
            return await agent_loop.run_agent(
                entry=entry,
                atom=atom,
                target=None,
                model_call=fake_model_call,
                harness_id="deepseek-api+k3.1-pro-highspeed",
                timeout=30,
                shot_dir=tmp_path / "shots",
                budget={"max_turns": 4, "max_frames": 200, "max_screenshots": 6, "max_reads": 10},
            )

    res = asyncio.run(_run())
    # Exactly 2 explorer turns — NO extra caption VLM call on `look`!
    assert len(seen_calls) == 2
    # Turn 1 already received the Turn-0 free boot screenshot
    assert len(seen_calls[0]["images"]) == 1
    assert seen_calls[0]["images"][0].endswith("00-boot.png")
    user_msg_1 = seen_calls[0]["prompt"]["messages"][0]["content"]
    assert "ATTACHED LIVE SCREENSHOTS" in user_msg_1
    assert "Q: Switch mode" in user_msg_1
    assert "KeyQ" in user_msg_1
    # Turn 2 received both boot.png and look1.png
    assert len(seen_calls[1]["images"]) == 2
    assert seen_calls[1]["images"][1].endswith("01-look1.png")
    # Explorer never self-publishes PASS; it returns the ledger with both frozen screenshots
    entries = res["ledger"]["entries"] if isinstance(res["ledger"], dict) else res["ledger"]
    shot_entries = [e for e in entries if isinstance(e, dict) and e.get("kind") == "screenshot"]
    assert len(shot_entries) == 2
    assert res["status"] == "UNKNOWN"


def test_text_only_model_call_without_images_kwarg_does_not_crash(tmp_path: Path):
    """If a test or text-only stub model_call does not accept `images`, run_agent stays backward-compatible."""
    entry = tmp_path / "index.html"
    entry.write_text("<html><body></body></html>", encoding="utf-8")

    atom = {
        "id": "T999.cp1.C1.a02",
        "requirement_id": "T999.cp1.C1.a02",
        "check": "HUD visible",
        "dimension": "VISUAL",
        "contract": {
            "evidence": [{"kind": "image"}]
        },
    }
    fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    calls = []

    class FakePage:
        async def add_init_script(self, script):
            return None

        def on(self, event, cb):
            return None

        async def goto(self, url, wait_until="load", timeout=30000):
            return None

        async def evaluate(self, script, arg=None):
            return []

        async def screenshot(self, path, type="png"):
            Path(path).write_bytes(fake_png)

    class FakeContext:
        async def add_init_script(self, script):
            return None

        async def new_page(self):
            return FakePage()

        async def close(self):
            return None

    class FakeBrowser:
        async def new_context(self, **kwargs):
            return FakeContext()

        async def close(self):
            return None

    class FakePW:
        def __init__(self):
            self.chromium = type("C", (), {"launch": lambda self, **kw: asyncio.sleep(0, result=FakeBrowser())})()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    async def text_only_model_call(prompt, harness_id, timeout):
        calls.append(prompt)
        return {"tool": "verdict", "status": "UNKNOWN", "cites": ["E1"], "reasoning": "cannot see images"}

    async def _run():
        with (
            patch("playwright.async_api.async_playwright", return_value=FakePW()),
            patch.object(agent_loop, "_game_listeners", return_value=[]),
            patch("app.services.lean_assertion.state_pass.settle", return_value=None),
        ):
            return await agent_loop.run_agent(
                entry=entry,
                atom=atom,
                target=None,
                model_call=text_only_model_call,
                harness_id="test-harness",
                timeout=30,
                shot_dir=tmp_path / "shots",
                budget={"max_turns": 2, "max_frames": 100, "max_screenshots": 4, "max_reads": 5},
            )

    res = asyncio.run(_run())
    assert len(calls) == 1
    assert "ATTACHED LIVE SCREENSHOTS" not in calls[0]["messages"][0]["content"]
    assert res["status"] == "UNKNOWN"


def test_steer_closed_loop_navigation_and_missing_paths_guard(tmp_path: Path):
    """Verify `steer` drives real keyboard events until STOP, captures screenshots,
    is recognized by `_input_performed`, and aborts immediately on missing_paths."""
    entry = tmp_path / "index.html"
    entry.write_text("<html><body><canvas></canvas></body></html>", encoding="utf-8")

    atom = {
        "atom_id": "T998.cp1.C1.a01",
        "check": "Reach target x >= 2 and verify visual state",
        "expect": "Target reached",
        "contract": {
            "input_or_trigger": "steer toward target",
            "evidence": [{"kind": "image"}],
        },
    }

    fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    key_events: list[tuple[str, str]] = []
    state = {"x": 0}

    class FakeKeyboard:
        async def down(self, key):
            key_events.append(("down", key))

        async def up(self, key):
            key_events.append(("up", key))

    class FakeMouse:
        async def click(self, x, y, button="left"):
            return None

    class FakePage:
        def __init__(self):
            self.keyboard = FakeKeyboard()
            self.mouse = FakeMouse()

        async def goto(self, url, wait_until="load", timeout=30000):
            return None

        async def evaluate(self, script, arg=None):
            s = str(script)
            if "STEER_EVAL_JS" in s or "steer control_js cannot mutate" in s:
                body = str(arg or "")
                if "nonexistent" in body:
                    return {"ok": False, "err": "missing_paths: nonexistent", "missing_paths": ["nonexistent"], "stop": True, "keys": []}
                if state["x"] >= 2:
                    return {"ok": True, "stop": True, "keys": []}
                return {"ok": True, "stop": False, "keys": ["d"]}
            if "window.__step" in s:
                if ("down", "d") in key_events and key_events.count(("down", "d")) > key_events.count(("up", "d")):
                    state["x"] += 1
                return None
            if "__arena_state" in s:
                return {"x": state["x"]}
            return []

        async def screenshot(self, path, type="png"):
            Path(path).write_bytes(fake_png)

    class FakeContext:
        async def add_init_script(self, script):
            return None

        async def new_page(self):
            return FakePage()

        async def close(self):
            return None

    class FakeBrowser:
        def is_connected(self):
            return True

        async def new_context(self, **kwargs):
            return FakeContext()

        async def close(self):
            return None

    class FakePW:
        def __init__(self):
            self.chromium = type("C", (), {"launch": lambda self, **kw: asyncio.sleep(0, result=FakeBrowser())})()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    turn = {"n": 0}

    async def fake_model_call(prompt, harness_id, timeout, *, images=None):
        turn["n"] += 1
        if turn["n"] == 1:
            # First test missing_paths guard
            return {"tool": "steer", "control_js": "return S.nonexistent ? ['d'] : 'STOP';", "label": "bad_field"}
        if turn["n"] == 2:
            # Second test real closed-loop navigation until STOP
            return {"tool": "steer", "control_js": "return S.x >= 2 ? 'STOP' : ['d'];", "max_frames": 100, "step_size": 10, "label": "reach_x"}
        return {"tool": "verdict", "status": "PASS", "claim": "Reached x=2", "cites": ["L6"]}

    async def _run():
        with (
            patch("playwright.async_api.async_playwright", return_value=FakePW()),
            patch.object(agent_loop, "_game_listeners", return_value=[]),
            patch("app.services.lean_assertion.state_pass.settle", return_value=None),
        ):
            return await agent_loop.run_agent(
                entry=entry,
                atom=atom,
                target="S.x >= 2",
                model_call=fake_model_call,
                harness_id="test-harness",
                timeout=30,
                shot_dir=tmp_path / "shots",
                budget={"max_turns": 5, "max_frames": 300, "max_screenshots": 6},
                skip_submission_audit=True,
            )

    res = asyncio.run(_run())
    assert state["x"] >= 2
    assert ("down", "d") in key_events and ("up", "d") in key_events
    assert res["input_performed"] is True
    entries = res["ledger"]["entries"]
    steer_entries = [e for e in entries if e["kind"] == "action" and isinstance(e["payload"], dict) and "steer" in e["payload"]]
    assert len(steer_entries) == 2
    assert "missing_paths" in str(steer_entries[0]["payload"].get("error"))
    assert steer_entries[1]["payload"]["stopped"] is True
    assert steer_entries[1]["payload"]["frames_stepped"] == 20


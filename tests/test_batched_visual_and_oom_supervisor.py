"""Offline unit tests for batched parent-shared dual visual judging and OOM load control."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from app.services.lean_assertion.load_control import (
    DEFAULT_LIMITS_FILE,
    DynamicConcurrencyGate,
    compute_next_concurrency,
    write_limits_atomic,
)
from app.services.lean_assertion.visual import (
    dual_judge_visual_batch,
    order_screenshots_chronologically,
)


def test_order_screenshots_chronologically_preserves_ledger_frame_order():
    entries = [
        {"id": "L1", "kind": "screenshot", "frame": 20, "payload": {"path": "/a/00-boot.png"}},
        {"id": "L2", "kind": "action", "frame": 40, "payload": {"keys": ["Enter"]}},
        {"id": "L3", "kind": "screenshot", "frame": 50, "payload": {"path": "/a/01-start.png"}},
        {"id": "L4", "kind": "screenshot", "frame": 90, "payload": {"path": "/a/02-after.png"}},
        {"id": "L5", "kind": "screenshot", "frame": 120, "payload": {"path": "/a/03-end.png"}},
    ]
    # Scrambled input order (e.g., cited late frame before earlier frames)
    ordered = order_screenshots_chronologically(
        entries,
        ["/a/03-end.png", "/a/01-start.png", "/a/02-after.png", "/a/01-start.png"],
        limit=6,
    )
    assert ordered == ["/a/01-start.png", "/a/02-after.png", "/a/03-end.png"]


def test_dual_judge_visual_batch_consensus_arbitration_and_unknown_guard(tmp_path: Path):
    shot = tmp_path / "01-live.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

    items = [
        {"atom_id": "A1", "check": "HUD shows LOOT 0"},
        {"atom_id": "A2", "check": "Split judge PASS vs FAIL resolved by 3rd slot"},
        {"atom_id": "A3", "check": "Unanimous FAIL guarded when explorer_unknown=True"},
        {"atom_id": "A4", "check": "Missing item fails closed to UNKNOWN"},
    ]

    call_idx = {"n": 0}

    async def fake_model_call(prompt, harness_id, timeout, *, images=None):
        call_idx["n"] += 1
        n = call_idx["n"]
        if n == 1:
            return {
                "results": {
                    "A1": {"answer": "yes", "what_is_visible": "LOOT 0", "missing": "", "confidence": "high"},
                    "A2": {"answer": "yes", "what_is_visible": "ok", "missing": "", "confidence": "high"},
                    "A3": {"answer": "no", "what_is_visible": "missing", "missing": "", "confidence": "high"},
                }
            }
        if n == 2:
            return {
                "results": {
                    "A1": {"answer": "yes", "what_is_visible": "LOOT 0", "missing": "", "confidence": "medium"},
                    "A2": {"answer": "no", "what_is_visible": "bad", "missing": "", "confidence": "medium"},
                    "A3": {"answer": "no", "what_is_visible": "missing", "missing": "", "confidence": "high"},
                }
            }
        # 3rd tie-break call should only be asked for A2
        text = prompt["messages"][0]["content"]
        assert '"A2"' in text
        assert '"A1"' not in text
        return {
            "results": {
                "A2": {"answer": "yes", "what_is_visible": "confirmed", "missing": "", "confidence": "high"},
            }
        }

    res = asyncio.run(
        dual_judge_visual_batch(
            model_call=fake_model_call,
            harness_id="test+vlm",
            timeout=30,
            images=[str(shot)],
            items=items,
            parent_text="HUD test",
            action_log="frame 20: state {\"loot\": 0}",
            repeats=2,
            arbitration_repeats=1,
            explorer_unknown=True,
        )
    )
    assert call_idx["n"] == 3
    assert res["A1"]["status"] == "PASS" and res["A1"]["agreed"] is True
    assert res["A2"]["status"] == "PASS" and res["A2"]["arbitrated"] is True
    # explorer_unknown=True downgrades FAIL to UNKNOWN while keeping clear PASS
    assert res["A3"]["status"] == "UNKNOWN"
    assert res["A3"]["unknown_reason"] == "precondition_unverified_downgraded_fail"
    assert res["A4"]["status"] == "UNKNOWN"


def test_compute_next_concurrency_oom_only_guard_and_recovery():
    # Healthy free memory stays at max
    c, st, mode = compute_next_concurrency(current=12, mem_free_pct=45, min_conc=4, max_conc=12)
    assert (c, mode) == (12, "full")

    # Guard band (<16%) steps down by 1
    c, st, mode = compute_next_concurrency(current=12, mem_free_pct=14, min_conc=4, max_conc=12)
    assert (c, st, mode) == (11, 0, "oom_guard")

    # Critical band (<10%) drops fast by 3, bounded by min_conc
    c, st, mode = compute_next_concurrency(current=6, mem_free_pct=8, min_conc=4, max_conc=12)
    assert (c, st, mode) == (4, 0, "oom_critical")

    # Recovery requires 2 consecutive calm ticks (>=22%)
    c1, st1, m1 = compute_next_concurrency(current=4, mem_free_pct=30, min_conc=4, max_conc=12, calm_streak=0)
    assert (c1, st1, m1) == (4, 1, "recovering")
    c2, st2, m2 = compute_next_concurrency(current=c1, mem_free_pct=30, min_conc=4, max_conc=12, calm_streak=st1)
    assert (c2, st2, m2) == (5, 0, "scaling_up")


def test_dynamic_concurrency_gate_tracks_limits_file(tmp_path: Path):
    limits_file = tmp_path / "runtime_limits.json"
    write_limits_atomic(limits_file, {"per_channel_concurrency": 2})
    gate = DynamicConcurrencyGate(max_limit=10, limits_file=limits_file, poll_interval_s=0.05)
    assert gate.current_limit() == 2

    # Never default limits file to /tmp
    assert not str(DEFAULT_LIMITS_FILE).startswith("/tmp/")
    assert not str(DEFAULT_LIMITS_FILE).startswith("/private/tmp/")

    async def _run():
        peak = 0
        active = 0

        async def worker():
            nonlocal active, peak
            async with gate:
                active += 1
                peak = max(peak, active)
                await asyncio.sleep(0.05)
                active -= 1

        await asyncio.gather(*(worker() for _ in range(5)))
        return peak

    assert asyncio.run(_run()) <= 2


def test_stepped_clock_exposes_real_wall_now_and_step_until_checks_it():
    from app.services.lean_assertion import agent_loop

    clock_js = (Path(agent_loop.__file__).parent / "stepped_clock.js").read_text(encoding="utf-8")
    assert "window.__arena_real_now" in clock_js
    assert "_realPerfNow" in clock_js

    src = Path(agent_loop.__file__).read_text(encoding="utf-8")
    assert "window.__arena_real_now" in src
    assert "timed_out: true" in src
    assert "steer_wall_cap" in src


def test_closure_vars_and_arrow_transition_functions_extracted():
    from app.services.lean_assertion.agent_loop import (
        _extract_closure_vars,
        _inject_closure_bridge_html,
    )

    sample_html = (
        "<html><body><script>(function(){\n"
        "const G = { phase: 'title', score: 0 };\n"
        "let playerState = { hp: 100 };\n"
        "const startMatch = (round) => { G.phase = 'play'; };\n"
        "function triggerBossWave() {}\n"
        "})();</script></body></html>"
    )
    patched, fns = _inject_closure_bridge_html(sample_html)
    assert "window.__eval_bridge" in patched
    assert "startMatch" in fns
    assert "triggerBossWave" in fns
    cvars = _extract_closure_vars(sample_html)
    assert "G" in cvars
    assert "playerState" in cvars


def test_probe_js_readonly_guard_and_read_function_source(tmp_path: Path):
    from app.services.lean_assertion.agent_loop import (
        _check_probe_js_readonly,
        read_function_source,
        trigger_is_required,
    )

    assert _check_probe_js_readonly("({x: player.x, count: LOOT.filter(l => !l.taken).length})") is None
    assert _check_probe_js_readonly("player.x === 0 && score >= 10") is None
    # Read-only access to window.__arena_state, local const/destructuring/containers, and selectors are allowed
    assert _check_probe_js_readonly("(() => { const s = window.__arena_state; return {s, px: player.x}; })()") is None
    assert _check_probe_js_readonly("(() => { const out = {}; const {x} = player; out['x'] = x; return out; })()") is None
    assert _check_probe_js_readonly("document.querySelector('[aria-pressed=\"true\"]') !== null") is None
    assert _check_probe_js_readonly("window.__arena_state.score = 999") is not None
    assert _check_probe_js_readonly("player.x = 5") is not None
    assert _check_probe_js_readonly("document.body.innerHTML") is not None

    # Passive observation 'do' must not trigger boot_trigger_blocked
    assert trigger_is_required({"contract": {"input_or_trigger": "观察标题页实际渲染"}}) is False
    assert trigger_is_required({"contract": {"input_or_trigger": "按 Enter 开始游戏"}}) is True

    # Strict-mode steer must not include forbidden 'eval' parameter name
    src = Path(__import__("app.services.lean_assertion.agent_loop", fromlist=["agent_loop"]).__file__).read_text(encoding="utf-8")
    assert "'Function', 'eval'" not in src

    html = tmp_path / "index.html"
    html.write_text(
        "<script>\n"
        "const LOOT = [{name: 'vase', value: 40, weight: 1}];\n"
        "function calcSpeed(w) {\n"
        "  return 4 * (1 - 0.15 * w);\n"
        "}\n"
        "</script>\n",
        encoding="utf-8",
    )
    fn_res = read_function_source(html, "calcSpeed")
    assert fn_res["start_line"] == 3
    assert any("0.15" in ln for ln in fn_res["lines"])
    const_res = read_function_source(html, "LOOT")
    assert any("vase" in ln for ln in const_res["lines"])




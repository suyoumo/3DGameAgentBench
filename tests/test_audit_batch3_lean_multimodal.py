"""Regression tests for Blind Audit Batch 3 (Lean Assertion, Multimodal Explorer, Hybrid Coherence & Dispatch)."""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from app.services.lean_assertion import agent_loop, dispatch, physical_safety, recovery, router


def _fake_pw_factory(fake_png: bytes, *, state_fn=None):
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
            s = str(script)
            if "Object.keys(window.__arena_state" in s:
                st = state_fn() if state_fn else {"phase": "ready", "score": 0}
                return list(st.keys())
            if "missingPaths" in s and "new Function('S'" in s:
                return {"ok": True, "truthy": True, "type": "boolean", "raw": "true", "missing_paths": []}
            if "window.__step" in s:
                return None
            if "__arena_state" in s:
                return state_fn() if state_fn else {"phase": "ready", "score": 0}
            return []

        async def screenshot(self, path, type="png"):
            Path(path).write_bytes(fake_png)

        async def close(self):
            return None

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

    return FakePW()


# ---------------------------------------------------------------------------
# P0-6: Turn-0 boot shot + crashed explorer + final-turn incoherence cannot
# produce false PASS or false FAIL
# ---------------------------------------------------------------------------

def test_triggered_atom_blocks_zero_input_boot_pass_and_crashed_explorer_blocks_dual_judge(tmp_path):
    entry = tmp_path / "index.html"
    entry.write_text("<html><body></body></html>", encoding="utf-8")
    fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

    triggered_atom = {
        "atom_id": "A1",
        "check": "Pressing Space makes player jump",
        "input_or_trigger": "Press Space",
        "contract": {
            "input_or_trigger": "Press Space",
            "evidence": [{"kind": "image"}],
        },
    }

    # Probe 5a: 0-input PASS citing Turn-0 boot shot L2 -> must stay UNKNOWN
    async def boot_pass_mc(prompt, harness_id, timeout, *, images=None, call_role=None):
        return {"tool": "verdict", "status": "PASS", "cites": ["L2"], "claim": "looks ok on boot"}

    with (
        patch("playwright.async_api.async_playwright", return_value=_fake_pw_factory(fake_png)),
        patch.object(agent_loop, "_game_listeners", return_value=[]),
        patch("app.services.lean_assertion.state_pass.settle", return_value=None),
    ):
        res_5a = asyncio.run(agent_loop.run_agent(
            entry=entry, atom=triggered_atom, target=None, model_call=boot_pass_mc,
            harness_id="deepseek-api+k3.1-pro-highspeed", timeout=30,
            shot_dir=tmp_path / "shots5a", skip_submission_audit=True,
            budget={"max_turns": 3, "max_frames": 200, "max_screenshots": 4},
        ))
    assert res_5a["status"] == "UNKNOWN"
    assert res_5a["cited_only_boot"] is True
    assert res_5a["input_performed"] is False
    assert "boot_frame_cannot_evidence_triggered_atom" in (res_5a["unsubstantiated_because"] or "")

    # Probe 5b: explorer crashes on Turn 1 -> explorer_completed is False -> recover_f3 MUST NOT call dual_judge_visual
    dual_calls = []

    async def crashing_mc(prompt, harness_id, timeout, *, images=None, call_role=None):
        raise RuntimeError("transient explorer boom")

    async def forbidden_dual(**kwargs):
        dual_calls.append(kwargs)
        return {"agreed": True, "status": "FAIL", "reasoning": "should never run", "slots": []}

    spec = {
        "input": {"rubrics": [{"id": "C1", "description": "C1", "weight": 1.0}]},
        "detailed_rubrics": {
            "rubrics": [{
                "criterion_id": "C1",
                "original_text": "C1",
                "atoms": [{
                    "id": "A1",
                    "check": "Ready screen shows HUD",
                    "dimension": "VISUAL",
                    "contract": {"evidence": [{"kind": "image"}]},
                }],
            }]
        },
    }
    seed_results = [{
        "criterion_id": "C1",
        "passed": False,
        "evidence_type": "undiscover",
        "scene_status": "UNKNOWN",
        "diagnostics": [{
            "id": "A1/default",
            "atom_id": "A1",
            "case_id": "default",
            "dimension": "VISUAL",
            "category": "visual",
            "role": "required",
            "status": "UNKNOWN",
            "unknown_reason": "insufficient_evidence",
            "judgment_completed": False,
            "reasoning": "seed",
        }],
    }]

    with (
        patch("playwright.async_api.async_playwright", return_value=_fake_pw_factory(fake_png)),
        patch.object(agent_loop, "_game_listeners", return_value=[]),
        patch("app.services.lean_assertion.state_pass.settle", return_value=None),
        patch("app.services.lean_assertion.visual.dual_judge_visual", forbidden_dual),
    ):
        merged, summary = asyncio.run(recovery.recover_f3(
            results=seed_results,
            specification=spec,
            criteria=[{"id": "C1", "description": "C1", "weight": 1.0}],
            source=tmp_path,
            entry="index.html",
            task_prompt="demo",
            model_call=crashing_mc,
            harness_id="deepseek-api+k3.1-pro-highspeed",
            shot_root=tmp_path / "f3shots",
            turns=2,
        ))
    assert dual_calls == []
    assert summary["f3_reports"][0]["status"] == "UNKNOWN"
    assert merged[0]["diagnostics"][0]["status"] == "UNKNOWN"


# ---------------------------------------------------------------------------
# P0-7: Hybrid frame-coherence check enforced on tool==assert and lo < frame <= hi
# ---------------------------------------------------------------------------

def test_hybrid_shots_coherent_catches_step_end_action_and_assert_tool_enforces_it():
    ledger = agent_loop.Ledger()
    boot_shot = ledger.add("screenshot", 20, {"path": "00-boot.png", "is_boot": True})
    ledger.add("action", 51, {"keys": ["Space"], "frames": 30})
    # Assert immediately after keys shares frame 51 with the action entry -> MUST NOT be coherent with boot@20
    assert agent_loop._hybrid_shots_coherent(ledger, 51, [boot_shot]) is False
    # Fresh screenshot at frame 51 after the action IS coherent with assert@51
    post_shot = ledger.add("screenshot", 51, {"path": "01-after.png"})
    assert agent_loop._hybrid_shots_coherent(ledger, 51, [post_shot]) is True
    # Screenshot at frame 55 with no intervening action is within drift -> coherent
    post_shot2 = ledger.add("screenshot", 55, {"path": "02-after.png"})
    assert agent_loop._hybrid_shots_coherent(ledger, 51, [post_shot2]) is True


# ---------------------------------------------------------------------------
# P0-8 & B-P1-5: assert_status rejects missing_paths even when truthy=True,
# and PREDICATE_JS skips Proxy wrapping on Float32Array / Map / Set / Date
# ---------------------------------------------------------------------------

def test_assert_status_rejects_truthy_predicate_with_missing_paths():
    status, reason = agent_loop.assert_status(
        evaluation={"ok": True, "truthy": True, "type": "boolean", "raw": "true",
                    "missing_paths": ["player.clipping"]},
        absent=[],
        vacuity=None,
        trigger_required=False,
        fields=["player"],
        expr="!S.player.clipping",
    )
    assert status == "UNKNOWN"
    assert "nested_state_field_missing" in reason


def test_predicate_js_handles_typed_array_and_missing_nested_field_in_node():
    js_driver = f"""
    const fn = {agent_loop.PREDICATE_JS};
    globalThis.window = {{ __arena_state: {{ player: {{ hp: 100 }}, buf: new Float32Array([1, 2, 3]) }} }};
    console.log(JSON.stringify({{
      negMissing: fn("!S.player.clipping"),
      typedLen: fn("S.buf.length === 3"),
    }}));
    """
    proc = subprocess.run(["node", "-e", js_driver], capture_output=True, text=True, check=True)
    out = json.loads(proc.stdout)
    assert out["negMissing"]["ok"] is True
    assert out["negMissing"]["missing_paths"] == ["player.clipping"]
    assert out["typedLen"]["ok"] is True
    assert out["typedLen"]["truthy"] is True


# ---------------------------------------------------------------------------
# P0-9: evidence_any_of mixing {image, state} and {image, source} cannot bypass
# mechanization in recover_visual_agent
# ---------------------------------------------------------------------------

def test_recover_visual_agent_enforces_mechanization_on_evidence_any_of_state_or_source(tmp_path):
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    spec = {
        "input": {"rubrics": [{"id": "C1", "description": "C1", "weight": 1.0}]},
        "detailed_rubrics": {
            "rubrics": [{
                "criterion_id": "C1",
                "original_text": "C1",
                "atoms": [{
                    "id": "A1",
                    "check": "HUD and state match",
                    "dimension": "VISUAL",
                    "contract": {
                        "evidence": [{"kind": "image"}],
                        "evidence_any_of": [[{"kind": "state"}], [{"kind": "source"}]],
                    },
                }],
            }]
        },
    }
    seed_results = [{
        "criterion_id": "C1",
        "passed": False,
        "evidence_type": "undiscover",
        "scene_status": "UNKNOWN",
        "diagnostics": [{
            "id": "A1/default",
            "atom_id": "A1",
            "case_id": "default",
            "dimension": "VISUAL",
            "category": "visual",
            "role": "required",
            "status": "UNKNOWN",
            "unknown_reason": "insufficient_evidence",
            "judgment_completed": False,
            "reasoning": "seed",
        }],
    }]

    async def fake_run_agent(**kwargs):
        return {
            "status": "PASS",
            "state_status": None,
            "claim": "saw hud and read state",
            "cites": ["L1", "L2"],
            "substantiated": True,
            "explorer_completed": True,
            "input_performed": True,
            "cited_only_boot": False,
            "mechanized": False,
            "turns": 2,
            "error": None,
            "ledger": {
                "entries": [
                    {"id": "L1", "kind": "read", "frame": 20, "payload": {"score": 1}},
                    {"id": "L2", "kind": "screenshot", "frame": 20, "payload": {"path": str(shot)}},
                ]
            },
        }

    async def fake_dual(**kwargs):
        return {"agreed": True, "status": "PASS", "reasoning": "vision says yes", "slots": []}

    with (
        patch("app.services.lean_assertion.agent_loop.run_agent", fake_run_agent),
        patch("app.services.lean_assertion.visual.dual_judge_visual", fake_dual),
    ):
        merged, summary = asyncio.run(recovery.recover_visual_agent(
            results=seed_results,
            specification=spec,
            criteria=[{"id": "C1", "description": "C1", "weight": 1.0}],
            source=tmp_path,
            entry="index.html",
            task_prompt="demo",
            model_call=lambda *a, **k: None,
            harness_id="deepseek-api+k3.1-pro-highspeed",
            shot_root=tmp_path / "vis",
        ))
    rep = summary["visual_agent_reports"][0]
    assert rep["status"] == "UNKNOWN"
    assert rep["reason"] == "unmechanized_state_half"
    assert merged[0]["diagnostics"][0]["status"] == "UNKNOWN"


# ---------------------------------------------------------------------------
# P0-10 & B-P1-6: legacy recovery.merge preserves case_id; dispatch.run_repeated
# honors limits[channel]; verify_terminal catches per-case BLOCKED_ADAPTER
# ---------------------------------------------------------------------------

def test_legacy_merge_preserves_frozen_case_id_and_dispatch_limits_and_verify_terminal():
    spec = {
        "input": {"rubrics": [{"id": "C1", "description": "C1", "weight": 1.0}]},
        "detailed_rubrics": {"rubrics": [{"criterion_id": "C1", "atoms": [{"id": "A1", "check": "x"}]}]},
    }
    seed = [{
        "criterion_id": "C1",
        "passed": False,
        "evidence_type": "undiscover",
        "scene_status": "UNKNOWN",
        "diagnostics": [{
            "id": "A1/c1",
            "atom_id": "A1",
            "case_id": "c1",
            "dimension": "gameplay",
            "category": "functional",
            "role": "required",
            "status": "UNKNOWN",
            "unknown_reason": "insufficient_evidence",
            "judgment_completed": False,
            "reasoning": "seed",
        }],
    }]
    decided = {
        "A1": {
            "id": "A1/state-assertion",
            "atom_id": "A1",
            "case_id": "state-assertion",
            "status": "PASS",
            "judgment_completed": True,
            "reasoning": "ok",
        }
    }
    merged, _ = recovery.merge(seed, decided, criteria=[{"id": "C1", "description": "C1"}], specification=spec)
    assert merged[0]["diagnostics"][0]["case_id"] == "c1"
    assert merged[0]["diagnostics"][0]["id"] == "A1/c1"
    assert merged[0]["scene_status"] == "PASS"

    # verify_terminal must NOT let PASS on case2 mask BLOCKED_ADAPTER on case1
    vt = dispatch.verify_terminal(
        [{"criterion_id": "C1", "diagnostics": [
            {"atom_id": "A1", "case_id": "c1", "status": "BLOCKED_ADAPTER"},
            {"atom_id": "A1", "case_id": "c2", "status": "PASS"},
        ]}],
        ["A1"],
    )
    assert vt["ok"] is False
    assert vt["missing"] == ["A1"]


# ---------------------------------------------------------------------------
# B-P1-2 / B-P1-3 / B-P1-4 / B-P2-1 / B-P2-2 / B-P2-3
# ---------------------------------------------------------------------------

def test_unparseable_json_retries_instead_of_aborting_and_text_only_harness_skips_images(tmp_path):
    entry = tmp_path / "index.html"
    entry.write_text("<html><body></body></html>", encoding="utf-8")
    fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    seen = []

    async def flaky_mc(prompt, harness_id, timeout, *, images=None, call_role=None):
        seen.append({"images": images, "call_role": call_role})
        if len(seen) == 1:
            return "not valid json at all"
        return {"tool": "verdict", "status": "UNKNOWN", "cites": ["L1"], "claim": "recovered on turn 2"}

    atom = {
        "atom_id": "A2",
        "check": "HUD visible",
        "contract": {"evidence": [{"kind": "image"}], "input_or_trigger": "Press H"},
    }
    # Verify render_observation falls back to contract.input_or_trigger
    obs = agent_loop.render_observation(atom, "", agent_loop.Ledger(), {"turns": 5}, [])
    assert '"input_or_trigger": "Press H"' in obs

    with (
        patch("playwright.async_api.async_playwright", return_value=_fake_pw_factory(fake_png)),
        patch.object(agent_loop, "_game_listeners", return_value=[]),
        patch("app.services.lean_assertion.state_pass.settle", return_value=None),
    ):
        res = asyncio.run(agent_loop.run_agent(
            entry=entry, atom=atom, target=None, model_call=flaky_mc,
            harness_id="deepseek-api+deepseek-chat", timeout=30,
            shot_dir=tmp_path / "shots_retry", skip_submission_audit=True,
            budget={"max_turns": 5, "max_frames": 200, "max_screenshots": 4},
        ))
    assert res["turns"] == 2
    assert res["error"] is None
    assert all(call["images"] is None for call in seen)
    assert all(call["call_role"] == "explorer" for call in seen)


def test_physical_safety_single_target_and_router_compound_needs_and_arrival_blocked():
    measurement = {
        "objects": [
            {"name": "ball", "visible": True, "world_box": {"min": [0, 0, 0], "max": [1, 1, 1]}},
            {"name": "wall", "visible": True, "world_box": {"min": [0.5, 0, 0], "max": [2, 2, 2]}},
        ]
    }
    rep = physical_safety.physical_safety_report(measurement, target_substrings=["ball"])
    assert rep["interpenetration"]["pairs_checked"] == 1
    assert rep["interpenetration"]["status"] == "FAIL"
    assert rep["status"] == "FAIL"

    # Single isolated object -> UNKNOWN/insufficient_objects instead of vacuous PASS
    solo = {"objects": [{"name": "ball", "visible": True, "world_box": {"min": [0, 0, 0], "max": [1, 1, 1]}}]}
    solo_rep = physical_safety.check_interpenetration(solo, group_a_substrings=["ball"])
    assert solo_rep["status"] == "UNKNOWN" and solo_rep["unknown_reason"] == "insufficient_objects"

    # Compound route_for preserves per-channel needs
    rt = router.route_for({"feasible": False, "infeasible_reason": "unmet_completion_precondition_and_insufficient_evidence"})
    assert all(ch["needs"] is not None for ch in rt["channels"])

    # arrival_candidates admits recoverable BLOCKED_ADAPTER when allow_blocked_adapter=True
    blocked_rows = [{
        "criterion_id": "C1",
        "diagnostics": [{
            "id": "A1/default", "atom_id": "A1", "case_id": "default",
            "status": "BLOCKED_ADAPTER", "unknown_reason": "unplanned_by_builder",
            "failure_category": "evaluator_error",
        }],
    }]
    cands = recovery.arrival_candidates(blocked_rows, allow_blocked_adapter=True)
    assert len(cands) == 1

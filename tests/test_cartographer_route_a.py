"""Offline unit tests for Route A Full-Source Cartographer & strict dual-judge gating."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from app.services.lean_assertion.agent_loop import (
    _check_probe_js_readonly,
    _check_steer_control_js,
    _check_step_until_expr_readonly,
)
from app.services.lean_assertion.cartographer import (
    _extract_json,
    _is_nav_context_error,
    _is_pv_true_ec_false_unknown,
    _prepare_clean_source,
    _safe,
    _sanitize_scenario_steps,
    _scenario_missed_goal_labels,
    _scenario_missed_goals,
    batch_atoms_by_parent,
    format_scenario_timeline_for_judge,
    judge_scenario_atoms,
    merge_scenario_verdicts,
    select_strided_shots,
)
from app.services.lean_assertion.visual import dual_judge_visual_batch
from app.services import trajectory_evaluator
from scripts.run_route_a_cartographer import load_legacy_pass_ids


def test_probe_js_readonly_allows_comma_separated_const_declarations():
    js = (
        "(()=>{const s=window.__arena_state; if(!s) return null; "
        "const p=s.mount.position, v=s.mount.velocity; "
        "return {x:p.x, vx:v.x};})()"
    )
    assert _check_probe_js_readonly(js) is None
    # External mutation must still be blocked
    assert _check_probe_js_readonly("(()=>{const s=window.__arena_state; s.score = 999; return s;})()") is not None


def test_extract_json_handles_fences_and_rejects_empty():
    assert _extract_json('```json\n{"ok": true}\n```') == {"ok": True}
    assert _extract_json('prefix {"a": 1} suffix') == {"a": 1}
    with pytest.raises(ValueError, match="Empty model response"):
        _extract_json("   ")


def test_prepare_clean_source_strips_styles_and_base64(tmp_path: Path):
    html = tmp_path / "index.html"
    b64 = "A" * 200
    html.write_text(
        f"<style>.huge {{ color: red; }}</style>\n"
        f"<script>\nconst IMG = 'data:image/png;base64,{b64}';\nconst score = 0;\n</script>\n",
        encoding="utf-8",
    )
    cleaned = _prepare_clean_source(html)
    assert ".huge" not in cleaned
    assert "data:<B64>" in cleaned
    assert "const score = 0;" in cleaned


def test_batch_atoms_by_parent_splits_oversized_parents():
    atoms = [{"atom_id": f"A{i}", "parent_id": "C11#1"} for i in range(45)]
    atoms += [{"atom_id": f"B{i}", "parent_id": "C11#2"} for i in range(5)]
    batches = batch_atoms_by_parent(atoms, max_batch_size=18)
    assert all(len(b) <= 18 for b in batches)
    flat_ids = [it["atom_id"] for b in batches for it in b]
    assert len(flat_ids) == 50
    assert set(flat_ids) == {it["atom_id"] for it in atoms}


def test_scenario_missed_goals_detects_steer_step_until_and_errors():
    pack = {
        "events": [
            {"op": "steer", "label": "go_paint", "stopped": False, "stepped": 600, "stalled": True},
            {"op": "steer", "label": "go_vase", "stopped": True, "stepped": 120},
            {"op": "step_until", "label": "wait_catch", "reached": False, "expr": "S.phase==='caught'"},
        ],
        "errors": ["inspect_rejected: bad"],
    }
    misses = _scenario_missed_goals(pack)
    assert len(misses) == 3
    assert any("go_paint" in m and "stalled" in m for m in misses)
    assert any("wait_catch" in m for m in misses)
    assert any("inspect_rejected" in m for m in misses)


def test_sanitize_scenario_steps_fixes_empty_click_and_string_mouse_dx():
    steps = _sanitize_scenario_steps(
        [
            {"op": "click", "text": "", "frames": 15},
            {"op": "mouse", "action": "move", "dx": "S.target.x - S.player.x", "dy": "12.5", "frames": 5},
            "plain string ignored",
        ]
    )
    assert len(steps) == 2
    assert steps[0]["x"] == 640 and steps[0]["y"] == 360
    assert steps[1]["dx"] == 0.0 and steps[1]["dy"] == 12.5


def test_format_timeline_preserves_trailing_keys_diffs_and_errors():
    big_probe = {
        "entities": [{"id": i, "name": f"ship_entity_{i}", "x": i * 2.123, "z": i * 3.456, "hp": 100} for i in range(50)],
        "zones": [{"zone": f"sector_{i}", "radius": 15 + i, "active": True, "owner": "navy"} for i in range(20)],
        "player": {"x": 0, "z": 0},
        "reload": 1.5,
        "repairs": 2,
        "audio_len": 3,
    }
    probe_after = {**big_probe, "repairs": 1, "audio_len": 4}
    pack = {
        "events": [
            {"frame": 20, "op": "inspect", "label": "init", "probe": big_probe, "arena_state": {}},
            {"frame": 60, "op": "inspect", "label": "after", "probe": probe_after, "arena_state": {}},
            {"frame": 80, "op": "reload", "label": "fresh"},
            {"frame": 100, "op": "inspect", "label": "post_reload", "probe": None, "probe_error": "RefErr: foo", "arena_state": {}},
        ],
        "errors": ["steer(go_boss): TypeError"],
    }
    txt = format_scenario_timeline_for_judge(pack)
    assert '"repairs": 2' in txt
    assert '"audio_len": 3' in txt
    assert "probe_diff(vs f=20)" in txt
    assert '"repairs": 1' in txt
    assert "probe_error=RefErr: foo" in txt
    assert "SCENARIO_EXECUTION_ERRORS" in txt


def test_select_strided_shots_keeps_first_and_last(tmp_path: Path):
    shots = []
    for i in range(14):
        p = tmp_path / f"{i:02d}.png"
        p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
        shots.append({"file": p.name, "frame": i * 10, "label": f"s{i}", "path": str(p)})
    picked = select_strided_shots(shots, limit=8, allowed_dir=tmp_path)
    assert len(picked) == 8
    assert picked[0]["file"] == "00.png"
    assert picked[-1]["file"] == "13.png"


def test_merge_scenario_verdicts_keeps_conflict_sticky():
    v = merge_scenario_verdicts(
        [
            {"A1": {"status": "PASS", "reason": None}},
            {"A1": {"status": "FAIL", "reason": None}},
            {"A1": {"status": "PASS", "reason": None}},
        ]
    )
    assert v["A1"]["status"] == "UNKNOWN"
    assert v["A1"]["reason"] == "cross_scenario_conflict"


def test_load_legacy_pass_ids_reads_flat_state_pass_json(tmp_path: Path):
    sp = tmp_path / "state_pass" / "opus5.5" / "T008.json"
    sp.parent.mkdir(parents=True)
    sp.write_text(
        json.dumps(
            {
                "diagnostics": [
                    {"atom_id": "T008.sp.1", "status": "PASS"},
                    {"atom_id": "T008.sp.2", "status": "UNKNOWN"},
                ]
            }
        ),
        encoding="utf-8",
    )
    vh = tmp_path / "visual_hybrid" / "opus5.5" / "T008" / "a1" / "result.json"
    vh.parent.mkdir(parents=True)
    vh.write_text(json.dumps({"atom_id": "T008.vh.1", "status": "PASS"}), encoding="utf-8")
    ids = load_legacy_pass_ids(tmp_path, "opus5.5", "T008")
    assert ids == {"T008.sp.1", "T008.vh.1"}


def test_judge_scenario_atoms_strict_precondition_gating_for_pass_and_fail():
    atoms_map = {
        "A_PASS": {"atom_id": "A_PASS", "bucket": "state_only", "has_visual": False, "atom": {"check": "score increments"}},
        "A_PASS_UNVERIFIED": {"atom_id": "A_PASS_UNVERIFIED", "bucket": "state_only", "has_visual": False, "atom": {"check": "unverified pass"}},
        "A_FAIL_OK": {"atom_id": "A_FAIL_OK", "bucket": "state_only", "has_visual": False, "atom": {"check": "no distance readout"}},
        "A_FAIL_UNVERIFIED": {"atom_id": "A_FAIL_UNVERIFIED", "bucket": "state_only", "has_visual": False, "atom": {"check": "escape works"}},
        "A_TIE_OK": {"atom_id": "A_TIE_OK", "bucket": "state_only", "has_visual": False, "atom": {"check": "pause freezes clock"}},
        "A_TIE_BLOCKED_PV": {"atom_id": "A_TIE_BLOCKED_PV", "bucket": "state_only", "has_visual": False, "atom": {"check": "talent selected"}},
    }
    pack = {
        "scenario_id": "S1",
        "description": "test",
        "atom_ids": list(atoms_map.keys()),
        "events": [{"frame": 20, "op": "inspect", "label": "init", "arena_state": {"score": 0}, "probe": {}}],
        "shots": [],
        "source_snippets": [],
    }
    calls = {"n": 0}

    async def fake_llm(sys_p, user_p, imgs, effort, timeout, max_tokens, allow_fb):
        calls["n"] += 1
        assert effort == "xhigh"
        assert max_tokens == 24576
        n = calls["n"]
        if n == 1:
            return (
                {
                    "results": {
                        "A_PASS": {"precondition_verified": True, "evidence_complete": True, "answer": "yes", "evidence": "ok", "missing": "", "confidence": "high"},
                        "A_PASS_UNVERIFIED": {"precondition_verified": False, "answer": "yes", "evidence": "guessed", "missing": "", "confidence": "high"},
                        "A_FAIL_OK": {"precondition_verified": True, "evidence_complete": True, "answer": "no", "evidence": "readout shown", "missing": "", "confidence": "high"},
                        "A_FAIL_UNVERIFIED": {"precondition_verified": False, "answer": "no", "evidence": "not reached", "missing": "", "confidence": "high"},
                        "A_TIE_OK": {"precondition_verified": True, "evidence_complete": True, "answer": "yes", "evidence": "frozen", "missing": "", "confidence": "high"},
                        "A_TIE_BLOCKED_PV": {"precondition_verified": True, "evidence_complete": True, "answer": "yes", "evidence": "ok", "missing": "", "confidence": "high"},
                    }
                },
                {},
            )
        if n == 2:
            return (
                {
                    "results": {
                        "A_PASS": {"precondition_verified": True, "evidence_complete": True, "answer": "yes", "evidence": "ok", "missing": "", "confidence": "medium"},
                        "A_PASS_UNVERIFIED": {"precondition_verified": False, "answer": "yes", "evidence": "guessed", "missing": "", "confidence": "high"},
                        "A_FAIL_OK": {"precondition_verified": True, "evidence_complete": True, "answer": "no", "evidence": "readout shown", "missing": "", "confidence": "high"},
                        "A_FAIL_UNVERIFIED": {"precondition_verified": False, "answer": "no", "evidence": "not reached", "missing": "", "confidence": "high"},
                        "A_TIE_OK": {"precondition_verified": True, "evidence_complete": True, "answer": "unknown", "evidence": "", "missing": "cautious", "confidence": "medium"},
                        "A_TIE_BLOCKED_PV": {"precondition_verified": False, "answer": "unknown", "evidence": "", "missing": "talent missing", "confidence": "high"},
                    }
                },
                {},
            )
        # 3rd tie-break slot must ONLY evaluate A_TIE_OK (NOT A_TIE_BLOCKED_PV!)
        assert '"A_TIE_OK"' in user_p
        assert '"A_TIE_BLOCKED_PV"' not in user_p
        return (
            {
                "results": {
                    "A_TIE_OK": {"precondition_verified": True, "evidence_complete": True, "answer": "yes", "evidence": "confirmed frozen", "missing": "", "confidence": "medium"},
                }
            },
            {},
        )

    out = asyncio.run(judge_scenario_atoms(pack, atoms_map, fake_llm))
    assert calls["n"] == 3
    assert out["A_PASS"]["status"] == "PASS"
    assert out["A_PASS_UNVERIFIED"]["status"] == "UNKNOWN"
    assert out["A_PASS_UNVERIFIED"]["reason"] == "pass_requires_verified_precondition"
    assert out["A_FAIL_OK"]["status"] == "FAIL"
    assert out["A_FAIL_UNVERIFIED"]["status"] == "UNKNOWN"
    assert out["A_FAIL_UNVERIFIED"]["reason"] == "fail_requires_verified_high"
    assert out["A_TIE_OK"]["status"] == "PASS" and out["A_TIE_OK"].get("arbitrated") is True
    assert out["A_TIE_BLOCKED_PV"]["status"] == "UNKNOWN"
    assert out["A_TIE_BLOCKED_PV"]["reason"] == "repeat_disagreement"


def test_sanitize_and_format_replay_compare_and_reload_storage():
    steps = _sanitize_scenario_steps(
        [
            {
                "op": "replay_compare",
                "label": "det_check",
                "steps": [
                    {"op": "keys", "keys": ["Enter"], "frames": 10},
                    {"op": "replay_compare", "steps": [{"op": "step", "frames": 5}]},
                    {"op": "inspect", "label": "end"},
                ],
            }
        ]
    )
    assert len(steps) == 1
    assert steps[0]["op"] == "replay_compare"
    # Nested replay_compare must be stripped to prevent recursion
    assert [s["op"] for s in steps[0]["steps"]] == ["keys", "inspect"]

    pack = {
        "events": [
            {
                "frame": 40,
                "op": "reload",
                "label": "fresh",
                "storage_before": {"best_score": "100"},
                "storage_after": {"best_score": "100"},
            },
            {
                "frame": 40,
                "op": "replay_compare",
                "label": "det_check",
                "steps_count": 2,
                "identical": True,
                "diff": {},
                "run_a_final": {"probe": {"x": 1.25}, "arena_state": {"score": 10}},
                "run_b_final": {"probe": {"x": 1.25}, "arena_state": {"score": 10}},
            },
        ],
        "errors": [],
    }
    txt = format_scenario_timeline_for_judge(pack)
    assert "RELOAD" in txt and "best_score" in txt
    assert "REPLAY_COMPARE" in txt and '"identical": true' in txt


def test_format_timeline_includes_sample_60hz_stats_and_keyframes():
    pack = {
        "events": [
            {
                "frame": 110,
                "op": "sample_60hz",
                "label": "jump_arc",
                "keys": ["Space"],
                "frames": 90,
                "every": 2,
                "samples_count": 46,
                "numeric_stats": {"P.player.y": {"first": 0.0, "last": 0.0, "min": 0.0, "max": 2.45, "max_step_delta": 0.18, "changes": 42}},
                "keyframes": [{"f": 20, "P.player.y": 0.0}, {"f": 64, "P.player.y": 2.45}, {"f": 110, "P.player.y": 0.0}],
            }
        ],
        "errors": [],
    }
    txt = format_scenario_timeline_for_judge(pack)
    assert "SAMPLE_60HZ" in txt
    assert '"max": 2.45' in txt
    assert '"samples_count": 46' in txt


def test_adversarial_probe_and_step_until_mutation_guards():
    # Audit P0: Reflect.set, Object.defineProperty, Array.sort, Map.set, ++ must be rejected
    assert _check_probe_js_readonly('Reflect.set(window.__arena_state, "phase", "battle")') is not None
    assert _check_probe_js_readonly('Object.defineProperty(window.__arena_state, "score", {value: 99})') is not None
    assert _check_probe_js_readonly("items.sort()") is not None
    assert _check_probe_js_readonly("cache.set('k', 1)") is not None
    assert _check_probe_js_readonly("score++") is not None

    # Audit P0: step_until expr must reject globalThis / mutations
    assert _check_step_until_expr_readonly("(() => { globalThis.__arena_probe_mutation = 123; return true; })()") is not None
    assert _check_step_until_expr_readonly("S.score = 100") is not None
    # Legitimate read-only predicate passes
    assert _check_step_until_expr_readonly("S.__probe && S.__probe.alarm === true") is None


def test_adversarial_rejudge_shot_validation_rejects_txt_and_traversal(tmp_path: Path):
    shots_dir = tmp_path / "shots"
    shots_dir.mkdir()
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    fake_txt = shots_dir / "not_an_image.txt"
    fake_txt.write_text("sensitive local file", encoding="utf-8")
    good_png = shots_dir / "01-ok.png"
    good_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

    shots = [
        {"file": "secret.png", "frame": 10, "label": "escape", "path": str(outside)},
        {"file": "not_an_image.txt", "frame": 20, "label": "txt", "path": str(fake_txt)},
        {"file": "01-ok.png", "frame": 30, "label": "ok", "path": str(good_png), "sha256": "badhash"},
        {"file": "01-ok.png", "frame": 40, "label": "ok_real", "path": str(good_png)},
    ]
    picked = select_strided_shots(shots, limit=8, allowed_dir=shots_dir)
    assert len(picked) == 1
    assert picked[0]["label"] == "ok_real"


def test_adversarial_safe_id_prevents_traversal_and_long_collisions():
    assert _safe(".") not in {".", ".."}
    assert _safe("..") not in {".", ".."}
    id1 = "T008.cp9.C9_very_long_identifier_prefix_1234567890_abcdefghijklmnopqrstuvwxyz_A"
    id2 = "T008.cp9.C9_very_long_identifier_prefix_1234567890_abcdefghijklmnopqrstuvwxyz_B"
    assert _safe(id1) != _safe(id2)


def test_adversarial_host_gates_fail_closed_on_crash_missing_visual_and_missing_conf():
    atoms_map = {
        "A_VIS": {"atom_id": "A_VIS", "bucket": "pure_visual", "has_visual": True, "atom": {"check": "HUD visible"}},
        "A_NO_CONF": {"atom_id": "A_NO_CONF", "bucket": "state_only", "has_visual": False, "atom": {"check": "score ok"}},
    }
    crashed_pack = {
        "scenario_id": "S_CRASH",
        "description": "crashed",
        "atom_ids": ["A_VIS", "A_NO_CONF"],
        "events": [],
        "shots": [],
        "errors": ["scenario_exception: TimeoutError"],
    }

    async def always_pass_llm(*args, **kwargs):
        return (
            {
                "results": {
                    "A_VIS": {"precondition_verified": True, "answer": "yes", "evidence": "ok", "missing": "", "confidence": "high"},
                    "A_NO_CONF": {"precondition_verified": True, "answer": "yes", "evidence": "ok", "missing": "", "confidence": ""},
                }
            },
            {},
        )

    # 1. Fatal scenario error must fail-closed BEFORE calling LLM
    out_crash = asyncio.run(judge_scenario_atoms(crashed_pack, atoms_map, always_pass_llm))
    assert out_crash["A_VIS"]["status"] == "UNKNOWN" and out_crash["A_VIS"]["reason"] == "scenario_execution_error"

    # 2. Missing screenshots for visual atom + missing confidence for state atom must fail-closed
    clean_pack = {**crashed_pack, "scenario_id": "S_CLEAN", "errors": []}
    out_clean = asyncio.run(judge_scenario_atoms(clean_pack, atoms_map, always_pass_llm))
    assert out_clean["A_VIS"]["status"] == "UNKNOWN" and out_clean["A_VIS"]["reason"] == "missing_visual_evidence"
    assert out_clean["A_NO_CONF"]["status"] == "UNKNOWN" and out_clean["A_NO_CONF"]["reason"] == "low_or_missing_confidence"


def test_adversarial_visual_batch_blocks_explicit_precondition_false(tmp_path: Path):
    shot = tmp_path / "01.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

    async def fake_vlm(*args, **kwargs):
        return {"results": {"A1": {"precondition_verified": False, "answer": "yes", "what_is_visible": "x", "confidence": "high"}}}

    res = asyncio.run(
        dual_judge_visual_batch(
            model_call=fake_vlm,
            harness_id="test",
            timeout=30,
            images=[str(shot)],
            items=[{"atom_id": "A1", "check": "test"}],
            parent_text="p",
            action_log="log",
            repeats=2,
        )
    )
    assert res["A1"]["status"] == "UNKNOWN"
    assert res["A1"]["unknown_reason"] == "precondition_unverified"


def test_merge_conflict_preserves_conflicting_verdicts_and_runner_in_fingerprint():
    v = merge_scenario_verdicts(
        [
            {"A1": {"scenario_id": "S1", "status": "PASS", "reasoning": "ok in S1"}},
            {"A1": {"scenario_id": "S2", "status": "FAIL", "reasoning": "bad in S2"}},
            {"A1": {"scenario_id": "S3", "status": "PASS", "reasoning": "ok in S3"}},
        ]
    )
    assert v["A1"]["status"] == "UNKNOWN"
    assert v["A1"]["reason"] == "cross_scenario_conflict"
    assert len(v["A1"]["conflicting_verdicts"]) == 3
    assert "scripts/run_route_a_cartographer.py" in trajectory_evaluator.evaluator_files()


def test_v51_sanitize_and_readonly_refinements():
    steps = _sanitize_scenario_steps(
        [
            {"op": "keys", "keys": ["PgUp", "Esc"], "frames": 5},
            {"op": "step_until", "expr": "S.__arena_state.phase === 'play' && S.__probe.rect.top > 0"},
            {"op": "steer", "control_js": "if (S.__arena_state.score > 1) return 'STOP'; return ['w'];"},
        ]
    )
    assert steps[0]["keys"] == ["PageUp", "Escape"]
    assert steps[1]["expr"] == "S.phase === 'play' && S.__probe.rect.top > 0"
    assert _check_step_until_expr_readonly(steps[1]["expr"]) is None
    assert _check_steer_control_js(steps[2]["control_js"]) is None
    # Bare `top` / `window` still blocked
    assert _check_steer_control_js("return top.location ? 'STOP' : ['w'];") is not None
    # Non-mutating slice().sort() and local loop counter allowed; external mutations still blocked
    assert _check_probe_js_readonly("(() => { let i = 0; i++; return arr.slice().sort((a,b)=>a-b); })()") is None
    assert _check_probe_js_readonly("items.sort()") is not None
    assert _check_probe_js_readonly("score++") is not None


def test_v51_judge_mech_retry_evidence_complete_tiebreak_and_3of3_fail():
    atoms_map = {
        "A_VIS_EMPTY": {"atom_id": "A_VIS_EMPTY", "bucket": "pure_visual", "has_visual": True, "atom": {"check": "HUD visible"}},
        "A_MECH_RETRY": {"atom_id": "A_MECH_RETRY", "bucket": "state_only", "has_visual": False, "atom": {"check": "score ok"}},
        "A_EC_TIE": {"atom_id": "A_EC_TIE", "bucket": "state_only", "has_visual": False, "atom": {"check": "timer ok"}},
        "A_FAIL_3OF3": {"atom_id": "A_FAIL_3OF3", "bucket": "state_only", "has_visual": False, "atom": {"check": "formula ok"}},
    }
    pack = {
        "scenario_id": "S_V51",
        "description": "v5.1 judge tests",
        "atom_ids": list(atoms_map.keys()),
        "events": [{"frame": 20, "op": "inspect", "label": "init", "arena_state": {"score": 1}, "probe": {}}],
        "shots": [],
        "errors": [],
    }
    call_log: list[str] = []

    async def fake_llm(sys_p, user_p, imgs, effort, timeout, max_tokens, allow_fb):
        call_log.append(user_p)
        # Visual atom with no shots must be short-circuited BEFORE calling LLM!
        assert '"A_VIS_EMPTY"' not in user_p
        n = len(call_log)
        if n == 1:
            return (
                {
                    "results": {
                        "A_MECH_RETRY": {"precondition_verified": True, "evidence_complete": True, "answer": "yes", "evidence": "ok", "confidence": "high"},
                        "A_EC_TIE": {"precondition_verified": True, "evidence_complete": True, "answer": "yes", "evidence": "ok", "confidence": "high"},
                        "A_FAIL_3OF3": {"precondition_verified": True, "evidence_complete": True, "answer": "no", "evidence": "wrong formula", "confidence": "high"},
                    }
                },
                {},
            )
        if n == 2:
            return (
                {
                    "results": {
                        # A_MECH_RETRY omitted -> triggers single-slot retry!
                        "A_EC_TIE": {"precondition_verified": False, "evidence_complete": False, "answer": "unknown", "missing": "truncated", "confidence": "medium"},
                        "A_FAIL_3OF3": {"precondition_verified": True, "evidence_complete": True, "answer": "no", "evidence": "wrong formula", "confidence": "medium"},
                    }
                },
                {},
            )
        if n == 3:
            # Mechanical retry of Slot 2 for A_MECH_RETRY only
            assert '"A_MECH_RETRY"' in user_p and '"A_EC_TIE"' not in user_p
            return (
                {
                    "results": {
                        "A_MECH_RETRY": {"precondition_verified": True, "evidence_complete": True, "answer": "yes", "evidence": "ok retry", "confidence": "high"},
                    }
                },
                {},
            )
        # Slot 3 tie-break + 3-of-3 FAIL confirmation
        assert '"A_EC_TIE"' in user_p and '"A_FAIL_3OF3"' in user_p
        return (
            {
                "results": {
                    "A_EC_TIE": {"precondition_verified": True, "evidence_complete": True, "answer": "yes", "evidence": "confirmed", "confidence": "medium"},
                    "A_FAIL_3OF3": {"precondition_verified": True, "evidence_complete": True, "answer": "no", "evidence": "confirmed bug", "confidence": "high"},
                }
            },
            {},
        )

    out = asyncio.run(judge_scenario_atoms(pack, atoms_map, fake_llm))
    assert out["A_VIS_EMPTY"]["status"] == "UNKNOWN" and out["A_VIS_EMPTY"]["reason"] == "missing_visual_evidence"
    assert out["A_MECH_RETRY"]["status"] == "PASS"
    assert out["A_EC_TIE"]["status"] == "PASS" and out["A_EC_TIE"].get("arbitrated") is True
    assert out["A_FAIL_3OF3"]["status"] == "FAIL" and out["A_FAIL_3OF3"].get("arbitrated") is True


def test_tier_a_nav_error_click_miss_and_pv_true_ec_false_helpers():
    assert _is_nav_context_error(RuntimeError("Page.evaluate: Execution context was destroyed, most likely because of a navigation"))
    assert not _is_nav_context_error(RuntimeError("Timeout 3000ms exceeded"))

    pack = {
        "events": [
            {
                "op": "click",
                "text": "Start Expedition",
                "clicked": False,
                "clickable_candidates": [{"tag": "button", "id": "#start-btn", "text": "Begin", "x": 640, "y": 420}],
            }
        ],
        "errors": [],
    }
    misses = _scenario_missed_goals(pack)
    assert len(misses) == 1 and "Start Expedition" in misses[0] and "#start-btn" in misses[0]
    assert "click:Start Expedition" in _scenario_missed_goal_labels(pack)

    assert _is_pv_true_ec_false_unknown(
        {
            "status": "UNKNOWN",
            "slots": [
                {"status": "UNKNOWN", "precondition_verified": True, "evidence_complete": False},
                {"status": "UNKNOWN", "precondition_verified": True, "evidence_complete": False},
            ],
        }
    )
    assert not _is_pv_true_ec_false_unknown(
        {
            "status": "UNKNOWN",
            "slots": [
                {"status": "UNKNOWN", "precondition_verified": False, "evidence_complete": True},
            ],
        }
    )


def test_tier_b_missed_goals_surfaces_timeout_zero_input_and_end_probe():
    pack = {
        "events": [
            {
                "op": "steer",
                "label": "walk_to_gate",
                "stopped": False,
                "stepped": 300,
                "timed_out": True,
                "zero_input_frames": 180,
                "last_keys": [],
                "end_probe": {"player": {"x": 1.5, "z": -2.0}},
            },
            {
                "op": "step_until",
                "label": "wait_boss",
                "reached": False,
                "timed_out": True,
                "expr": "S.phase === 'boss'",
                "end_probe": {"phase": "playing"},
            },
        ],
        "errors": [],
    }
    misses = _scenario_missed_goals(pack)
    assert len(misses) == 2
    assert "timed_out" in misses[0] and "zero_input=180f" in misses[0] and "last_keys=[]" in misses[0] and "end_probe=" in misses[0]
    assert "timed_out" in misses[1] and "end_probe=" in misses[1]


def test_harness_blur_suppresses_keyup_repeat_and_pixel_diff(tmp_path: Path):
    from PIL import Image
    from app.services.lean_assertion.cartographer import _compute_image_pixel_diff, _key_to_dom_code

    # 1. DOM key code mapping
    assert _key_to_dom_code("w") == "KeyW"
    assert _key_to_dom_code("h") == "KeyH"
    assert _key_to_dom_code("1") == "Digit1"
    assert _key_to_dom_code(" ") == "Space"
    assert _key_to_dom_code("ShiftLeft") == "ShiftLeft"

    # 2. Host-verified pixel diff
    p1 = tmp_path / "img1.png"
    p2 = tmp_path / "img2.png"
    p3 = tmp_path / "img3.png"
    # Identical images -> 0% diff
    im1 = Image.new("RGB", (64, 64), color=(100, 150, 200))
    im1.save(p1)
    im1.save(p2)
    diff_same = _compute_image_pixel_diff(p1, p2)
    assert diff_same is not None
    assert diff_same["changed_pct"] == 0.0
    assert diff_same["max_ch_diff"] == 0
    assert diff_same["mae"] == 0.0

    # Half pixels modified above threshold
    im3 = Image.new("RGB", (64, 64), color=(100, 150, 200))
    for y in range(32):
        for x in range(64):
            im3.putpixel((x, y), (200, 20, 50))
    im3.save(p3)
    diff_diff = _compute_image_pixel_diff(p1, p3)
    assert diff_diff is not None
    assert diff_diff["changed_pct"] == 50.0
    assert diff_diff["max_ch_diff"] > 50
    assert diff_diff["mae"] > 2.0







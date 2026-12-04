"""Offline unit tests for Route A Full-Source Cartographer & strict dual-judge gating."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from app.services.lean_assertion.agent_loop import _check_probe_js_readonly
from app.services.lean_assertion.cartographer import (
    _extract_json,
    _prepare_clean_source,
    _sanitize_scenario_steps,
    _scenario_missed_goals,
    batch_atoms_by_parent,
    format_scenario_timeline_for_judge,
    judge_scenario_atoms,
    merge_scenario_verdicts,
    select_strided_shots,
)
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
        p.write_bytes(b"png")
        shots.append({"file": p.name, "frame": i * 10, "label": f"s{i}", "path": str(p)})
    picked = select_strided_shots(shots, limit=8)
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
                        "A_PASS": {"precondition_verified": True, "answer": "yes", "evidence": "ok", "missing": "", "confidence": "high"},
                        "A_PASS_UNVERIFIED": {"precondition_verified": False, "answer": "yes", "evidence": "guessed", "missing": "", "confidence": "high"},
                        "A_FAIL_OK": {"precondition_verified": True, "answer": "no", "evidence": "readout shown", "missing": "", "confidence": "high"},
                        "A_FAIL_UNVERIFIED": {"precondition_verified": False, "answer": "no", "evidence": "not reached", "missing": "", "confidence": "high"},
                        "A_TIE_OK": {"precondition_verified": True, "answer": "yes", "evidence": "frozen", "missing": "", "confidence": "high"},
                        "A_TIE_BLOCKED_PV": {"precondition_verified": True, "answer": "yes", "evidence": "ok", "missing": "", "confidence": "high"},
                    }
                },
                {},
            )
        if n == 2:
            return (
                {
                    "results": {
                        "A_PASS": {"precondition_verified": True, "answer": "yes", "evidence": "ok", "missing": "", "confidence": "medium"},
                        "A_PASS_UNVERIFIED": {"precondition_verified": False, "answer": "yes", "evidence": "guessed", "missing": "", "confidence": "high"},
                        "A_FAIL_OK": {"precondition_verified": True, "answer": "no", "evidence": "readout shown", "missing": "", "confidence": "high"},
                        "A_FAIL_UNVERIFIED": {"precondition_verified": False, "answer": "no", "evidence": "not reached", "missing": "", "confidence": "high"},
                        "A_TIE_OK": {"precondition_verified": True, "answer": "unknown", "evidence": "", "missing": "cautious", "confidence": "medium"},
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
                    "A_TIE_OK": {"precondition_verified": True, "answer": "yes", "evidence": "confirmed frozen", "missing": "", "confidence": "medium"},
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

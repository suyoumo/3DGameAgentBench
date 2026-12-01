"""Regression tests for vetted P9 accuracy, solidity, and efficiency fixes."""
from __future__ import annotations

import asyncio
import json

from app.services.lean_assertion import presplit, router, state_pass, visual
from app.services.score_statistics import judged_only_track


def test_visual_presence_prompt_avoids_double_negation_and_rejects_dual_low():
    # atom_says_present=False asks positively whether forbidden defect is visible:
    # yes -> FAIL, no -> PASS.
    prompt_neg = visual.visual_prompt(
        check="overlapping HUD text is visible",
        atom_says_present=False,
    )
    assert "do NOT invert polarity" in prompt_neg
    assert visual.verdict_from_answer({"answer": "yes", "confidence": "high"}, atom_says_present=False)["status"] == "FAIL"
    assert visual.verdict_from_answer({"answer": "no", "confidence": "HIGH"}, atom_says_present=False)["status"] == "PASS"

    # Dual low-confidence agreement must fail closed to UNKNOWN
    async def low_conf_call(*_args, **_kwargs):
        return {"answer": "yes", "what_is_visible": "unclear blur", "missing": "", "confidence": "LOW"}

    res = asyncio.run(visual.dual_judge_visual(
        model_call=low_conf_call,
        harness_id="deepseek-api+MiniMax-M3.1-Flash",
        timeout=30,
        images=["/tmp/fake.png"],
        check="player is visible",
        repeats=2,
    ))
    assert res["status"] == "UNKNOWN"
    assert res["unknown_reason"] == "low_visual_confidence"
    assert res["agreed"] is False


def test_expand_keys_splits_chords_and_preserves_space():
    assert state_pass.expand_keys("W+Shift+D") == ["W", "Shift", "D"]
    assert state_pass.expand_keys(["Space", "KeyA+KeyW"]) == [" ", "a", "w"]
    assert state_pass.expand_keys(" ") == [" "]
    assert state_pass.expand_keys("") == []


def test_score_statistics_judged_only_track_computes_real_bounds():
    parents = [
        {"criterion_id": "C1", "weight": 2.0, "judged_only_status": "PASS", "judged_atom_cases": 1, "undecided_atom_cases": 0},
        {"criterion_id": "C2", "weight": 1.0, "judged_only_status": "FAIL", "judged_atom_cases": 1, "undecided_atom_cases": 0},
        {"criterion_id": "C3", "weight": 1.0, "judged_only_status": None, "judged_atom_cases": 0, "undecided_atom_cases": 1},
    ]
    track = judged_only_track(parents)
    # Earned=2, measured=3, total=4 -> lower=0.5, upper=(2+1)/4=0.75
    assert track["combined"]["score_bounds"]["lower"] == 0.5
    assert track["combined"]["score_bounds"]["upper"] == 0.75


def test_router_routes_unreachable_target_and_host_validation_rejected():
    for reason in ("unreachable_target", "unreached_target", "unmet_native_precondition", "target_state_not_reached"):
        r = router.route_for({"feasible": False, "infeasible_reason": reason})
        assert r["channel"] == "arrival", reason
        assert r["available"] is True
    r_host = router.route_for({"feasible": False, "infeasible_reason": "host_validation_rejected"})
    assert r_host["channel"] == "F1_state_assertion"


def test_presplit_pure_visual_excludes_mandatory_source():
    atom_img_src = {
        "id": "A1",
        "contract": {
            "evidence": [{"kind": "image"}, {"kind": "source"}],
            "cases": [],
        },
    }
    assert presplit.classify_atom_route(atom_img_src) == "general_scene"

    atom_img_only = {
        "id": "A2",
        "contract": {
            "evidence": [{"kind": "image"}],
            "cases": [],
        },
    }
    assert presplit.classify_atom_route(atom_img_only) == "pure_visual"

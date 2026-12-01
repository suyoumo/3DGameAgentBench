"""Tests for accuracy improvements:
1. Native-only BLOCKED_ADAPTER:evaluator_error recovery in lean channels.
2. Plan validation repair hints and BUILD_PROMPT schema invariants.
3. Optional 3rd-slot majority arbitration in dual_judge_visual (fail-closed).
"""
from __future__ import annotations

import asyncio
import pytest

from app.services import scene_harness
from app.services.lean_assertion import recovery, visual
from test_atomic_scene import criteria, specification


def _blocked_part(*, unknown_reason=None, cause="evaluator_error", status="BLOCKED_ADAPTER"):
    return {
        "id": "C1.a1/default",
        "atom_id": "C1.a1",
        "case_id": "default",
        "criterion_id": "C1",
        "case_text": "case",
        "dimension": "FUNCTIONAL",
        "category": "BEHAVIOR",
        "role": "CORE",
        "status": status,
        "cause": cause,
        "judgment_completed": False,
        "unknown_reason": unknown_reason,
        "evidence_refs": [],
    }


def _rows_with(part):
    return [{"criterion_id": "C1", "diagnostics": [part]}]


# --- 1. Native-only BLOCKED_ADAPTER recovery ---------------------------------


def test_channel_eligible_admits_blocked_adapter_evaluator_error_only_when_enabled():
    part = _blocked_part(unknown_reason=None, cause="evaluator_error")
    assert recovery.channel_eligible(part) is False
    assert recovery.channel_eligible(part, allow_blocked_adapter=True) is True

    # Non-evaluator_error or custom refusal reason stays excluded even when enabled.
    custom = _blocked_part(unknown_reason="adapter_defect", cause="evaluator_error")
    assert recovery.channel_eligible(custom, allow_blocked_adapter=True) is False
    other_cause = _blocked_part(unknown_reason=None, cause="host_security_ban")
    assert recovery.channel_eligible(other_cause, allow_blocked_adapter=True) is False

    # Decided PASS/FAIL is never eligible.
    assert recovery.channel_eligible({"status": "PASS"}, allow_blocked_adapter=True) is False
    assert recovery.channel_eligible({"status": "FAIL"}, allow_blocked_adapter=True) is False


def test_selectors_and_merge_recover_blocked_adapter_when_enabled():
    spec = {**specification(), "assurance_mode": "advisory_audit"}
    rows = _rows_with(_blocked_part(unknown_reason=None, cause="evaluator_error"))

    # Default off preserves existing strict behavior.
    assert not recovery.state_agent_candidates(spec, rows)
    assert not recovery.visual_candidates(rows)
    assert not recovery.candidates(rows)

    # Enabled admits evaluator_error BLOCKED_ADAPTER to native lean channels.
    assert recovery.state_agent_candidates(spec, rows, allow_blocked_adapter=True)
    assert recovery.visual_candidates(rows, allow_blocked_adapter=True)
    assert recovery.candidates(rows, allow_blocked_adapter=True)

    decided = {
        "C1.a1": {
            "atom_id": "C1.a1",
            "case_id": "state-agent",
            "status": "PASS",
            "criterion_id": "C1",
            "reasoning": "host predicate evaluated true on unmodified game",
            "judgment_completed": True,
            "evidence_refs": [{"scenario_id": "lean_state_agent", "kind": "state", "record": "lean-assertion-trace"}],
        }
    }
    merged_off, notes_off = recovery.merge(rows, decided, criteria=criteria(spec))
    assert notes_off["not_replaced"] == ["C1.a1"]
    assert merged_off[0]["diagnostics"][0]["status"] == "BLOCKED_ADAPTER"

    merged_on, notes_on = recovery.merge(
        rows, decided, criteria=criteria(spec), allow_blocked_adapter=True
    )
    assert "C1" in notes_on
    assert merged_on[0]["passed"] is True
    assert merged_on[0]["evidence_type"] == "scene_harness"


# --- 2. Plan validation repair hints & BUILD_PROMPT --------------------------


def test_build_prompt_states_unprepared_page_schema_invariants():
    prompt = scene_harness.BUILD_PROMPT
    assert "required_phase" in prompt
    assert "observe_before_action" in prompt
    assert 'prepare_js="null"' in prompt


@pytest.mark.parametrize(
    "msg,expected_fragment",
    [
        ("ValueError: required_phase requires an unprepared original page", "required_phase"),
        ("ValueError: observe_before_action requires a fresh unprepared page, waits, then a native input", "observe_before_action"),
        ("ValueError: action_response requires an unprepared original page, native input, then waits only", "action_response"),
        ("List should have at most 60 items after validation", "<= 60 actions"),
    ],
)
def test_plan_validation_repair_hint_matches_top_errors(msg, expected_fragment):
    hint = scene_harness._plan_validation_repair_hint(ValueError(msg))
    assert "Repair hint:" in hint
    assert expected_fragment in hint


def test_plan_validation_repair_hint_empty_for_unrelated_error():
    assert scene_harness._plan_validation_repair_hint(RuntimeError("network timeout")) == ""


# --- 3. Visual 3rd-slot tie-break arbitration --------------------------------


def test_dual_judge_visual_arbitration_resolves_clean_split_with_high_confidence(tmp_path):
    shot = tmp_path / "frame.png"
    shot.write_bytes(b"png")
    replies = iter([
        {"answer": "yes", "what_is_visible": "banner visible", "confidence": "high"},
        {"answer": "no", "what_is_visible": "unclear", "confidence": "medium"},
        {"answer": "yes", "what_is_visible": "banner clearly visible", "confidence": "medium"},
    ])
    calls = []

    async def model_call(messages, harness_id, timeout, images=None):
        calls.append(len(calls) + 1)
        return next(replies)

    res = asyncio.run(visual.dual_judge_visual(
        model_call=model_call, harness_id="judge", timeout=60,
        images=[str(shot)], check="banner appears",
        repeats=2, arbitration_repeats=1,
    ))
    assert len(calls) == 3
    assert res["status"] == "PASS"
    assert res["agreed"] is True
    assert res["arbitrated"] is True
    assert [s["status"] for s in res["slots"]] == ["PASS", "FAIL", "PASS"]


def test_dual_judge_visual_arbitration_rejects_low_confidence_majority(tmp_path):
    shot = tmp_path / "frame.png"
    shot.write_bytes(b"png")
    replies = iter([
        {"answer": "yes", "what_is_visible": "maybe", "confidence": "low"},
        {"answer": "no", "what_is_visible": "not seen", "confidence": "high"},
        {"answer": "yes", "what_is_visible": "maybe", "confidence": "high"},
    ])

    async def model_call(messages, harness_id, timeout, images=None):
        return next(replies)

    res = asyncio.run(visual.dual_judge_visual(
        model_call=model_call, harness_id="judge", timeout=60,
        images=[str(shot)], check="banner appears",
        repeats=2, arbitration_repeats=1,
    ))
    assert res["status"] == "UNKNOWN"
    assert res["agreed"] is False
    assert res["arbitrated"] is True
    assert res["unknown_reason"] == "repeat_disagreement"


def test_dual_judge_visual_arbitration_never_runs_on_agreement_or_error(tmp_path):
    shot = tmp_path / "frame.png"
    shot.write_bytes(b"png")

    # 1) Unanimous agreement -> only 2 calls, never 3.
    calls_agree = []

    async def model_agree(messages, harness_id, timeout, images=None):
        calls_agree.append(1)
        return {"answer": "no", "what_is_visible": "absent", "confidence": "high"}

    res1 = asyncio.run(visual.dual_judge_visual(
        model_call=model_agree, harness_id="judge", timeout=60,
        images=[str(shot)], check="banner appears",
        repeats=2, arbitration_repeats=1,
    ))
    assert len(calls_agree) == 2
    assert res1["status"] == "FAIL" and res1["arbitrated"] is False

    # 2) One slot errors -> fail closed, never arbitrate.
    calls_err = []

    async def model_err(messages, harness_id, timeout, images=None):
        calls_err.append(1)
        if len(calls_err) == 1:
            return {"answer": "yes", "what_is_visible": "ok", "confidence": "high"}
        raise RuntimeError("429 quota")

    res2 = asyncio.run(visual.dual_judge_visual(
        model_call=model_err, harness_id="judge", timeout=60,
        images=[str(shot)], check="banner appears",
        repeats=2, arbitration_repeats=1,
    ))
    assert len(calls_err) == 2
    assert res2["status"] == "UNKNOWN" and res2["agreed"] is False

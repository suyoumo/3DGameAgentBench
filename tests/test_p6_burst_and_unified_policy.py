"""Tests for P6-4: chronological burst sequence capture and multi-frame visual dual-judge prompt."""
from __future__ import annotations

import asyncio

from app.services.lean_assertion import agent_loop, visual


def test_visual_prompt_switches_to_chronological_sequence_for_multiple_images():
    single = visual.visual_prompt(check="banner appears", image_count=1)
    assert "ONE screenshot" in single

    seq = visual.visual_prompt(check="hamster completes one forward flip", image_count=4)
    assert "CHRONOLOGICAL SEQUENCE of 4 screenshots" in seq


def test_dual_judge_visual_forwards_up_to_six_chronological_frames(tmp_path):
    shots = []
    for i in range(6):
        p = tmp_path / f"f{i}.png"
        p.write_bytes(b"png")
        shots.append(str(p))

    seen = []

    async def model_call(messages, harness_id, timeout, images=None):
        seen.append((messages["messages"][0]["content"], list(images or [])))
        return {"answer": "yes", "what_is_visible": "full flip across 6 frames", "confidence": "high"}

    res = asyncio.run(visual.dual_judge_visual(
        model_call=model_call, harness_id="judge", timeout=60,
        images=shots, check="completes one forward flip", repeats=2,
    ))
    assert res["status"] == "PASS" and res["agreed"] is True
    assert len(seen) == 2
    assert all(len(imgs) == 6 for _, imgs in seen)
    assert all("CHRONOLOGICAL SEQUENCE of 6 screenshots" in prompt for prompt, _ in seen)


def test_agent_system_prompt_documents_burst_tool():
    assert '"tool": "burst"' in agent_loop.AGENT_SYSTEM_PROMPT

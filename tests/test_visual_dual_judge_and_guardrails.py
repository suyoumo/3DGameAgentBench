"""Tests for independent dual visual judging, lean wall-clock/atom guardrails,
scene_harness drift-warn consistency, and student slice root relocation.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from app.services.lean_assertion import agent_loop, recovery, visual
from scripts import student_slices
from test_lean_recovery import criteria, judged_rows, specification


def test_dual_judge_visual_agrees_on_two_independent_passes(tmp_path):
    shot = tmp_path / "frame.png"
    shot.write_bytes(b"png")
    calls = []

    async def model_call(messages, harness_id, timeout, images=None):
        calls.append((harness_id, images))
        return {"answer": "yes", "what_is_visible": "banner shown", "confidence": "high"}

    res = asyncio.run(visual.dual_judge_visual(
        model_call=model_call, harness_id="codex+gpt-6.1-terra@xhigh",
        timeout=60, images=[str(shot)], check="banner appears"))
    assert res["status"] == "PASS"
    assert res["agreed"] is True
    assert len(calls) == 2
    assert all(h == "codex+gpt-6.1-terra@xhigh" for h, _ in calls)


def test_dual_judge_visual_disagreement_downgrades_to_unknown(tmp_path):
    shot = tmp_path / "frame.png"
    shot.write_bytes(b"png")
    replies = iter([
        {"answer": "yes", "what_is_visible": "seen", "confidence": "high"},
        {"answer": "no", "what_is_visible": "not seen", "confidence": "high"},
    ])

    async def model_call(messages, harness_id, timeout, images=None):
        return next(replies)

    res = asyncio.run(visual.dual_judge_visual(
        model_call=model_call, harness_id="judge", timeout=60,
        images=[str(shot)], check="banner appears"))
    assert res["status"] == "UNKNOWN"
    assert res["agreed"] is False
    assert res["unknown_reason"] == "repeat_disagreement"
    assert [s["status"] for s in res["slots"]] == ["PASS", "FAIL"]


def test_dual_judge_visual_fails_closed_when_one_slot_errors(tmp_path):
    shot = tmp_path / "frame.png"
    shot.write_bytes(b"png")
    count = {"n": 0}

    async def model_call(messages, harness_id, timeout, images=None):
        count["n"] += 1
        if count["n"] == 1:
            return {"answer": "yes", "what_is_visible": "seen", "confidence": "high"}
        raise RuntimeError("transient outage")

    res = asyncio.run(visual.dual_judge_visual(
        model_call=model_call, harness_id="judge", timeout=60,
        images=[str(shot)], check="banner appears"))
    assert res["status"] == "UNKNOWN"
    assert res["agreed"] is False
    assert len(res["slots"]) == 2


def test_recover_f3_ignores_agent_opinion_and_uses_formal_dual_judge(tmp_path, monkeypatch):
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"png")
    spec = specification(cases=["only"], visual=True)
    # Force pure visual contract (no state)
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"] = [{"kind": "image"}]
    rows = judged_rows(spec, ["UNKNOWN", "PASS"])
    rows[0]["diagnostics"][0]["unknown_reason"] = "needs_visual"

    async def fake_run_agent(**kwargs):
        # Explorer agent says FAIL, but frozen screenshot is dual-judged PASS by formal judge.
        assert kwargs["harness_id"] == "explorer-fast"
        assert kwargs["budget"]["max_wall_seconds"] == 180
        return {
            "status": "FAIL",
            "claim": "agent thought fail",
            "cites": ["L1"],
            "substantiated": True,
            "unsubstantiated_because": None,
            "turns": 3,
            "wall_budget_exceeded": False,
            "ledger": {"entries": [{"id": "L1", "kind": "screenshot",
                                    "payload": {"path": str(shot), "caption": "ok"}}]},
            "transcript": [],
        }

    seen_judges = []

    async def judge_call(messages, harness_id, timeout, images=None):
        seen_judges.append((harness_id, images))
        return {"answer": "yes", "what_is_visible": "clear PASS", "confidence": "high"}

    monkeypatch.setattr("app.services.lean_assertion.agent_loop.run_agent", fake_run_agent)
    merged, summary = asyncio.run(recovery.recover_f3(
        results=rows, specification=spec, criteria=criteria(spec),
        source=tmp_path, entry="index.html", task_prompt="T",
        model_call=judge_call, harness_id="explorer-fast",
        judge_harness_id="codex+gpt-6.1-terra@xhigh",
        max_wall_seconds=180, independent_repeats=2))

    assert len(seen_judges) == 2
    assert all(h == "codex+gpt-6.1-terra@xhigh" for h, _ in seen_judges)
    part = merged[0]["diagnostics"][0]
    assert part["status"] == "PASS"
    assert part["f3"]["independent_judgments"] == 2
    assert part["f3"]["explorer_harness"] == "explorer-fast"
    assert part["f3"]["judge_harness"] == "codex+gpt-6.1-terra@xhigh"
    assert summary["f3_reports"][0]["dual_judge_agreed"] is True


def test_recover_f3_keeps_unknown_when_dual_judge_disagrees(tmp_path, monkeypatch):
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"png")
    spec = specification(cases=["only"], visual=True)
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"] = [{"kind": "image"}]
    rows = judged_rows(spec, ["UNKNOWN", "PASS"])
    rows[0]["diagnostics"][0]["unknown_reason"] = "needs_visual"

    async def fake_run_agent(**kwargs):
        return {
            "status": "PASS", "claim": "looks good", "cites": ["L1"],
            "substantiated": True, "unsubstantiated_because": None,
            "turns": 2, "wall_budget_exceeded": False,
            "ledger": {"entries": [{"id": "L1", "kind": "screenshot",
                                    "payload": {"path": str(shot), "caption": "ok"}}]},
            "transcript": [],
        }

    replies = iter([
        {"answer": "yes", "what_is_visible": "yes", "confidence": "high"},
        {"answer": "no", "what_is_visible": "no", "confidence": "high"},
    ])

    async def split_judge(messages, harness_id, timeout, images=None):
        return next(replies)

    monkeypatch.setattr("app.services.lean_assertion.agent_loop.run_agent", fake_run_agent)
    merged, summary = asyncio.run(recovery.recover_f3(
        results=rows, specification=spec, criteria=criteria(spec),
        source=tmp_path, entry="index.html", task_prompt="T",
        model_call=split_judge, harness_id="h", judge_harness_id="j"))

    assert merged[0]["diagnostics"][0]["status"] == "UNKNOWN"
    assert summary["f3_reports"][0]["status"] == "UNKNOWN"
    assert summary["f3_reports"][0]["reason"] == "repeat_disagreement"


def test_recover_visual_agent_requires_dual_judge_agreement(tmp_path, monkeypatch):
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"png")
    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["UNKNOWN", "PASS"])
    rows[0]["diagnostics"][0]["unknown_reason"] = "needs_visual"

    async def fake_run_agent(**kwargs):
        return {
            "status": "PASS", "claim": "visible and state ok", "cites": ["L1"],
            "substantiated": True, "mechanized": True, "unsubstantiated_because": None,
            "turns": 4, "wall_budget_exceeded": False,
            "ledger": {"entries": [{"id": "L1", "kind": "screenshot",
                                    "payload": {"path": str(shot), "caption": "ok"}}]},
            "transcript": [],
        }

    calls = []

    async def agree_judge(messages, harness_id, timeout, images=None):
        calls.append(harness_id)
        return {"answer": "yes", "what_is_visible": "visible", "confidence": "high"}

    monkeypatch.setattr("app.services.lean_assertion.agent_loop.run_agent", fake_run_agent)
    merged, summary = asyncio.run(recovery.recover_visual_agent(
        results=rows, specification=spec, criteria=criteria(spec),
        source=tmp_path, entry="index.html", task_prompt="T",
        model_call=agree_judge, harness_id="exp", judge_harness_id="codex+gpt-6.1-terra@xhigh"))

    assert calls == ["codex+gpt-6.1-terra@xhigh", "codex+gpt-6.1-terra@xhigh"]
    assert merged[0]["diagnostics"][0]["status"] == "PASS"
    assert summary["visual_agent_reports"][0]["dual_judge_agreed"] is True


def test_agent_loop_remaining_timeout_respects_wall_clock_deadline():
    assert agent_loop._remaining_call_timeout(600, None) == 600
    assert agent_loop._remaining_call_timeout(600, time.monotonic() - 1) is None
    rem = agent_loop._remaining_call_timeout(600, time.monotonic() + 25)
    assert rem is not None and 0 < rem <= 25.0


def test_lean_agent_verdicts_pass_attach_evidence_contracts_without_discarding(tmp_path, monkeypatch):
    """End-to-end guard against the real production failure:
    `ValueError: accepted PASS/FAIL requires evidence references`
    when recover_state_agent / recover_f3 / recover_visual_agent published evidence_refs=[].
    """
    from app.services.evidence_contract import attach_evidence_contracts

    shot = tmp_path / "shot.png"
    shot.write_bytes(b"png")
    plan_path = tmp_path / "plan.json"
    runtime_path = tmp_path / "runtime.json"
    plan_path.write_text("{}", encoding="utf-8")
    runtime_path.write_text("[]", encoding="utf-8")

    spec = specification(cases=["only"], visual=True)
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"] = [{"kind": "image"}]
    rows = judged_rows(spec, ["UNKNOWN", "PASS"])
    rows[0]["diagnostics"][0]["unknown_reason"] = "needs_visual"

    async def fake_run_agent(**kwargs):
        return {
            "status": "PASS", "claim": "ok", "cites": ["L1"],
            "substantiated": True, "unsubstantiated_because": None,
            "turns": 2, "wall_budget_exceeded": False,
            "ledger": {"entries": [{"id": "L1", "kind": "screenshot",
                                    "payload": {"path": str(shot), "caption": "ok"}}]},
            "transcript": [],
        }

    async def agree_judge(messages, harness_id, timeout, images=None):
        return {"answer": "yes", "what_is_visible": "visible", "confidence": "high"}

    monkeypatch.setattr("app.services.lean_assertion.agent_loop.run_agent", fake_run_agent)
    merged, _ = asyncio.run(recovery.recover_f3(
        results=rows, specification=spec, criteria=criteria(spec),
        source=tmp_path, entry="index.html", task_prompt="T",
        model_call=agree_judge, harness_id="exp", judge_harness_id="codex+gpt-6.1-terra@xhigh"))

    # Must attach and validate cleanly without raising ValueError!
    meta = attach_evidence_contracts(
        merged, work=tmp_path, harness_id="codex+gpt-6.1-terra@xhigh",
        spec_sha256="a" * 64, source_hashes={"index.html": "b" * 64},
        plan_path=plan_path, runtime_path=runtime_path)
    assert meta["evidence_contract_version"]
    diag0 = merged[0]["diagnostics"][0]
    assert diag0["status"] == "PASS"
    assert diag0["evidence_contract"]["evidence_method"] == "lean_channel"
    assert diag0["evidence_contract"]["admission_status"] == "accepted"
    assert diag0["evidence_contract"]["evidence_refs"]


def test_student_slices_relocate_rewrites_machine_specific_roots(tmp_path):
    spec_root = tmp_path / "specs"
    runs_root = tmp_path / "local_runs"
    game_dir = runs_root / "T009_demo" / "gpt6-astra" / "builds" / "001" / "checkpoints" / "cp5" / "game"
    game_dir.mkdir(parents=True)
    (game_dir / "index.html").write_text("<html></html>", encoding="utf-8")

    traj = spec_root / "T009" / "gpt6-astra" / "parent_shards" / "parent_shard_H01" / "prepared" / "trajectory.json"
    traj.parent.mkdir(parents=True)
    traj.write_text(json.dumps({
        "root": "/Users/other_machine/Desktop/HardBench/T009_demo/gpt6-astra/builds/001/checkpoints/cp5/game",
        "rounds": [],
    }), encoding="utf-8")

    res = student_slices.relocate_roots(spec_root, runs_root)
    assert res["updated"] == 1
    assert res["missing"] == []
    updated = json.loads(traj.read_text(encoding="utf-8"))
    assert Path(updated["root"]) == game_dir.resolve()

"""Regression tests for Round 2/5 accuracy, frame coherence, and arbitration fixes."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.services import scene_harness, scene_repeat
from app.services.lean_assertion import agent_loop, dispatch as lean_dispatch, recovery


def test_slots_disagree_detects_post_isolation_host_rejection():
    v1 = {"scenarios": [{"id": "s1", "checks": [
        {"atom_id": "a1", "case_id": "c1", "status": "PASS"},
    ]}]}
    v2 = {"scenarios": [{"id": "s1", "checks": [
        {"atom_id": "a1", "case_id": "c1", "status": "PASS"},
    ]}]}
    # Without isolation, both look identical (PASS == PASS)
    assert scene_harness._slots_disagree([v1, v2]) is False

    # When slot 2 was isolated by host validation to host_validation_rejected, arbitration must trigger!
    checked0 = [{"diagnostics": [{"scenario_id": "s1", "atom_id": "a1", "case_id": "c1",
                                  "status": "PASS", "unknown_reason": None}]}]
    checked1 = [{"diagnostics": [{"scenario_id": "s1", "atom_id": "a1", "case_id": "c1",
                                  "status": "UNKNOWN", "unknown_reason": "host_validation_rejected"}]}]
    assert scene_harness._slots_disagree([v1, v2], checked_slots=[checked0, checked1]) is True


def test_dispatch_run_repeated_copies_winning_run_evidence_refs_not_last_unknown(monkeypatch):
    criteria = [{"id": "p1", "description": "Score increases", "weight": 1.0}]
    seed_results = [{
        "criterion_id": "p1",
        "passed": False,
        "scene_status": "UNKNOWN",
        "diagnostics": [{
            "id": "a1/c1", "atom_id": "a1", "case_id": "c1", "status": "UNKNOWN",
            "dimension": "gameplay", "category": "core", "role": "requirement",
            "reasoning": "initial", "unknown_reason": "insufficient_evidence",
            "judgment_completed": False, "evidence_refs": [],
        }],
    }]

    calls = 0

    async def fake_recover(*, results, **kwargs):
        nonlocal calls
        calls += 1
        diag = results[0]["diagnostics"][0]
        if calls in {1, 2}:
            diag["status"] = "PASS"
            diag["judgment_completed"] = True
            diag["unknown_reason"] = None
            diag["reasoning"] = f"verified PASS on run {calls}"
            diag["evidence_refs"] = [{"scenario_id": "lean_state", "kind": "state", "record": "lean-assertion-trace"}]
            diag["evaluator_route"] = "lean_state_assertion"
        else:
            # Repeat 3 fails/times out as UNKNOWN with empty evidence_refs
            diag["status"] = "UNKNOWN"
            diag["judgment_completed"] = False
            diag["unknown_reason"] = "timeout"
            diag["reasoning"] = "run 3 timed out"
            diag["evidence_refs"] = []
        return results, {"decided": 1 if calls in {1, 2} else 0}

    monkeypatch.setattr(recovery, "recover", fake_recover)
    plan = lean_dispatch.Plan(task="T001", buckets={"state": ["a1"]})
    out, _rep = asyncio.run(lean_dispatch.run_plan(
        plan=plan,
        results=seed_results,
        specification={"detailed_rubrics": {"rubrics": []}},
        criteria=criteria,
        source="/tmp",
        entry="index.html",
        task_prompt="demo",
        model_call=None,
        harness_id="deepseek-api+MiniMax-M3.1-Flash",
        repeats=3,
    ))
    diag = out[0]["diagnostics"][0]
    assert diag["status"] == "PASS"
    assert diag["evidence_refs"] == [{"scenario_id": "lean_state", "kind": "state", "record": "lean-assertion-trace"}]
    assert diag["evaluator_route"] == "lean_state_assertion"
    assert "verified PASS on run 1" in diag["reasoning"]
    assert "run 3 timed out" not in diag["reasoning"]


def test_recover_state_agent_threads_formal_judge_harness_to_run_agent(tmp_path, monkeypatch):
    seen_kwargs = []

    async def fake_run_agent(**kwargs):
        seen_kwargs.append(kwargs)
        return {
            "status": "UNKNOWN", "claim": "mocked", "cites": [],
            "substantiated": False, "mechanized": False, "turns": 1,
            "ledger": {"entries": []},
        }

    monkeypatch.setattr(agent_loop, "run_agent", fake_run_agent)
    spec = {
        "detailed_rubrics": {"rubrics": [{
            "criterion_id": "C1",
            "atoms": [{
                "id": "A1", "check": "score > 0",
                "contract": {"evidence": [{"kind": "state"}]},
            }],
        }]}
    }
    results = [{
        "criterion_id": "C1", "status": "UNKNOWN",
        "diagnostics": [{
            "id": "A1/c1", "atom_id": "A1", "case_id": "c1",
            "status": "UNKNOWN", "unknown_reason": "missing_judgment",
        }],
    }]
    (tmp_path / "index.html").write_text("<html></html>")

    asyncio.run(recovery.recover_state_agent(
        results=results,
        specification=spec,
        criteria=[{"id": "C1"}],
        source=tmp_path,
        entry="index.html",
        task_prompt="test",
        model_call=None,
        harness_id="deepseek-api+GLM-5.3-Flash",
        judge_harness_id="codex+gpt-6.1-terra@xhigh",
    ))
    assert len(seen_kwargs) == 1
    assert seen_kwargs[0]["harness_id"] == "deepseek-api+GLM-5.3-Flash"
    assert seen_kwargs[0]["audit_harness_id"] == "codex+gpt-6.1-terra@xhigh"


def test_scene_repeat_segmented_host_rejected_stays_incomplete(monkeypatch):
    from app.services import atomic_scene

    v1 = {"scenarios": [
        {"id": "s1", "checks": [{"atom_id": "a1", "case_id": "c1", "status": "PASS", "reasoning": "bad"}]},
        {"id": "s2", "checks": [{"atom_id": "a1", "case_id": "c1", "status": "PASS", "reasoning": "ok"}]},
    ]}
    v2 = {"scenarios": [
        {"id": "s1", "checks": [{"atom_id": "a1", "case_id": "c1", "status": "PASS", "reasoning": "bad"}]},
        {"id": "s2", "checks": [{"atom_id": "a1", "case_id": "c1", "status": "PASS", "reasoning": "ok"}]},
    ]}

    def fake_aggregate_atomic(plan, verdict, criteria, specification, runtime, work, **kwargs):
        c_s1 = verdict["scenarios"][0]["checks"][0]
        if c_s1["reasoning"] == "bad":
            return [{
                "criterion_id": "p1", "scene_status": "UNKNOWN",
                "diagnostics": [{
                    "id": "a1/c1", "scenario_id": "s1", "atom_id": "a1", "case_id": "c1",
                    "status": "UNKNOWN", "judgment_completed": False,
                    "unknown_reason": "host_validation_rejected", "reasoning": "bad seg1",
                }],
            }]
        return [{
            "criterion_id": "p1", "scene_status": "UNKNOWN",
            "diagnostics": [{
                "id": "a1/c1", "scenario_id": "s1", "atom_id": "a1", "case_id": "c1",
                "status": "UNKNOWN", "judgment_completed": False,
                "unknown_reason": c_s1.get("unknown_reason"), "reasoning": c_s1.get("reasoning", ""),
            }],
        }]

    monkeypatch.setattr(atomic_scene, "aggregate_atomic", fake_aggregate_atomic)
    seg1 = SimpleNamespace(atom_id="a1", case_id="c1", segment=SimpleNamespace(index=1, count=2, covers="part1"))
    seg2 = SimpleNamespace(atom_id="a1", case_id="c1", segment=SimpleNamespace(index=2, count=2, covers="part2"))
    plan = SimpleNamespace(scenarios=[
        SimpleNamespace(id="s1", atomic_checks=[seg1]),
        SimpleNamespace(id="s2", atomic_checks=[seg2]),
    ])
    results, _merged, _meta = scene_repeat.fusion_repeat_judgments(
        plan, [v1, v2],
        criteria=[{"id": "p1"}],
        specification={"detailed_rubrics": {"rubrics": []}},
        runtime=[], work=None,
    )
    diag = results[0]["diagnostics"][0]
    assert diag["status"] == "UNKNOWN"
    assert diag["judgment_completed"] is False
    assert diag["repeat_summary"]["judgments_completed"] is False
    assert diag["repeat_summary"]["completed_repeats"] == 0

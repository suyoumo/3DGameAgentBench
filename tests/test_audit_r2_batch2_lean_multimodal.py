"""Regression tests for Round 2 Blind Audit Batch 2 (Lean Assertion & Multimodal Recovery)."""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

from app.services.lean_assertion import agent_loop, dispatch, physical_safety, recovery


# ---------------------------------------------------------------------------
# B-P0-1: Dict-shaped citations {"id": "L2"} normalized in boot check & LedgerView
# ---------------------------------------------------------------------------

def test_dict_citations_cannot_bypass_boot_shot_guard_or_ledger_view():
    ledger = agent_loop.Ledger()
    boot = ledger.add("screenshot", 0, {"path": "/tmp/boot.png", "is_boot": True})
    assert agent_loop._cited_only_boot_shots(ledger, [{"id": boot.id}]) is True
    assert agent_loop._cite_id({"id": boot.id}) == boot.id

    view = recovery._LedgerView({"entries": [{"id": boot.id, "kind": "screenshot"}]})
    assert view.kind_of({"id": boot.id}) == "screenshot"
    assert view.kind_of(boot.id) == "screenshot"


# ---------------------------------------------------------------------------
# B-P0-2: Conjunctive {state, image} contract rejects partial evidence PASS
# ---------------------------------------------------------------------------

def test_contract_covered_rejects_conjunctive_pass_missing_image_or_state():
    atom = {
        "atom_id": "C1.a1",
        "contract": {
            "evidence": [{"kind": "state"}, {"kind": "image"}],
        },
    }
    # State-only PASS on conjunctive {state, image} -> refused
    gap_img = recovery.contract_covered(atom, {
        "status": "PASS",
        "evidence_refs": [{"kind": "state", "record": "combined-log"}],
    })
    assert gap_img is not None and "screenshot" in gap_img

    # Image-only PASS on conjunctive {state, image} -> refused
    gap_state = recovery.contract_covered(atom, {
        "status": "PASS",
        "evidence_refs": [{"kind": "image", "record": "combined-log"}],
    })
    assert gap_state is not None and "read" in gap_state

    # Both present -> covered
    ok = recovery.contract_covered(atom, {
        "status": "PASS",
        "evidence_refs": [
            {"kind": "state", "record": "combined-log"},
            {"kind": "image", "record": "combined-log"},
        ],
    })
    assert ok is None


# ---------------------------------------------------------------------------
# B-P0-3: recovery.merge preserves original required_case_count
# ---------------------------------------------------------------------------

def test_recovery_merge_never_shrinks_required_case_count_into_false_pass():
    criteria = [{"id": "C1", "description": "d", "weight": 1}]
    results = [{
        "criterion_id": "C1",
        "scene_status": "UNKNOWN",
        "passed": False,
        "required_case_count": 3,
        "completed_case_count": 1,
        "diagnostics": [
            {"id": "C1.a1/c1", "atom_id": "C1.a1", "case_id": "c1", "status": "PASS",
             "judgment_completed": True, "dimension": "gameplay", "category": "c", "role": "r", "reasoning": "ok"},
            {"id": "C1.a2/c1", "atom_id": "C1.a2", "case_id": "c1", "status": "UNKNOWN",
             "unknown_reason": "state_field_missing", "judgment_completed": False,
             "dimension": "gameplay", "category": "c", "role": "r", "reasoning": "missing"},
        ],
    }]
    decided = {
        ("C1.a2", "c1"): {
            "status": "PASS",
            "judgment_completed": True,
            "reasoning": "recovered",
            "evidence_refs": [{"kind": "state", "record": "lean"}],
        }
    }
    merged, _ = recovery.merge(results, decided, criteria=criteria)
    assert merged[0]["required_case_count"] == 3
    assert merged[0]["scene_status"] == "UNKNOWN"
    assert merged[0]["passed"] is False
    assert merged[0]["judgments_completed"] is False


# ---------------------------------------------------------------------------
# B-P0-4: dispatch.mark_unreached preserves BLOCKED_ADAPTER & syncs stale parent
# ---------------------------------------------------------------------------

def test_mark_unreached_preserves_blocked_adapter_and_downgrades_stale_pass_parent():
    rows = [{
        "criterion_id": "C1",
        "scene_status": "PASS",
        "passed": True,
        "judgments_completed": True,
        "diagnostics": [
            {"atom_id": "C1.a1", "status": "BLOCKED_ADAPTER", "judgment_completed": False},
            {"atom_id": "C1.a2", "status": "UNKNOWN", "judgment_completed": False},
        ],
    }]
    out = dispatch.mark_unreached(rows, ["C1.a1", "C1.a2"], status_reason="channel_skipped", reason="skipped")
    assert out[0]["diagnostics"][0]["status"] == "BLOCKED_ADAPTER"
    assert out[0]["diagnostics"][1]["unknown_reason"] == "channel_skipped"
    assert out[0]["scene_status"] == "UNKNOWN"
    assert out[0]["passed"] is False


# ---------------------------------------------------------------------------
# B-P1: physical_safety accepts both world_box and box; arrival_candidates compound reasons
# ---------------------------------------------------------------------------

def test_physical_safety_world_aabb_accepts_box_key():
    aabb = physical_safety.world_aabb({"box": {"min": [0, 1, 2], "max": [3, 4, 5]}, "visible": True})
    assert aabb == ([0.0, 1.0, 2.0], [3.0, 4.0, 5.0])


def test_arrival_candidates_matches_target_state_not_reached_and_compound_and_reasons():
    results = [{
        "criterion_id": "C1",
        "diagnostics": [
            {"atom_id": "C1.a1", "case_id": "c1", "status": "UNKNOWN",
             "unknown_reason": "target_state_not_reached", "judgment_completed": False},
            {"atom_id": "C1.a2", "case_id": "c1", "status": "UNKNOWN",
             "unknown_reason": "needs_visual_and_precondition_unreachable", "judgment_completed": False},
        ],
    }]
    cands = recovery.arrival_candidates(results)
    atom_ids = {c[1] for c in cands}
    assert atom_ids == {"C1.a1", "C1.a2"}


def test_audit_predicate_passes_call_role_judge():
    seen_roles = []

    async def fake_model_call(messages, harness_id, timeout, *, call_role=None):
        seen_roles.append(call_role)
        return {"faithful": "yes", "requirement_it_actually_checks": "score", "why": "ok"}

    res = asyncio.run(agent_loop._audit_predicate(
        model_call=fake_model_call,
        harness_id="h",
        timeout=30,
        atom={"check": "score increases"},
        expr="S.score > 0",
        observed={"ok": True, "truthy": True},
    ))
    assert res["ok"] is True
    assert seen_roles == ["judge"]

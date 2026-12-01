"""Regression tests for Round 4/5 accuracy, step-jump, diagnostics, and CI fixes."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from app.services import atomic_scene, scene_repeat
from app.services.evidence_routing import STATE_TRANSITION_EVENT_REQUIREMENT
from app.services.lean_assertion import recovery


def test_case_shot_dir_sanitizes_traversal_and_special_chars(tmp_path):
    p = recovery._case_shot_dir(tmp_path, "T003.a01", "../case: 1/bad")
    assert p.parent == tmp_path
    assert ".." not in p.name
    assert "/" not in p.name
    assert ":" not in p.name


def test_state_transition_event_allows_prepared_bracket_after_non_null_prepare_js():
    """A validated non-null prepare_js followed by 1 native action has 2 distinct timed
    state observations (prepared -> action), while original -> prepared is still forbidden."""
    runtime = {
        "preparation": {
            "validated": True,
            "expression": "window.__evalHarness.setPos(10)",
            "after_action_index": 0,
        },
        "events": [
            {
                "stage": "original",
                "t_ms": 0,
                "state": {"score": 0},
                "capture": {"observation": {"host_start": {"monotonic_ms": 0}, "host_end": {"monotonic_ms": 5}}},
            },
            {
                "stage": "prepared",
                "t_ms": 100,
                "state": {"score": 0},
                "capture": {"observation": {"host_start": {"monotonic_ms": 100}, "host_end": {"monotonic_ms": 105}}},
            },
            {
                "stage": "action",
                "action_index": 0,
                "t_ms": 250,
                "state": {"score": 10},
                "capture": {"observation": {"host_start": {"monotonic_ms": 250}, "host_end": {"monotonic_ms": 255}}},
            },
        ],
    }
    atom = {
        "contract": {
            "evidence": [{"kind": "state", "requirement": STATE_TRANSITION_EVENT_REQUIREMENT}],
        },
        "template": {"throughout": False, "temporal_mode": None},
    }
    # Citing prepared (event 1) + action (event 2) must pass!
    gap_ok = atomic_scene._evidence_gap(
        atom,
        [
            ({"kind": "state", "event_index": 1}, runtime["events"][1]),
            ({"kind": "state", "event_index": 2}, runtime["events"][2]),
        ],
        status="PASS",
        runtime=runtime,
    )
    assert gap_ok is None

    # Citing original (event 0) + action (event 2) under non-null prepare_js must be rejected!
    gap_bad = atomic_scene._evidence_gap(
        atom,
        [
            ({"kind": "state", "event_index": 0}, runtime["events"][0]),
            ({"kind": "state", "event_index": 2}, runtime["events"][2]),
        ],
        status="PASS",
        runtime=runtime,
    )
    assert gap_bad is not None and "two distinct timed" in gap_bad


def test_scene_repeat_non_atomic_majority_updates_scenario_from_winner(monkeypatch):
    """In legacy non-atomic 3-slot arbitration, if slot 0 is minority FAIL and slots 1 & 2
    are PASS, merged scenario must take PASS from winner rather than staying FAIL."""
    from app.services import scene_harness

    v0 = {"scenarios": [{"id": "s1", "status": "FAIL", "reasoning": "minority fail"}]}
    v1 = {"scenarios": [{"id": "s1", "status": "PASS", "reasoning": "majority pass 1"}]}
    v2 = {"scenarios": [{"id": "s1", "status": "PASS", "reasoning": "majority pass 2"}]}

    def fake_aggregate(plan, verdict, criteria):
        s = verdict["scenarios"][0]
        return [{
            "criterion_id": "C1",
            "scene_status": s["status"],
            "diagnostics": [{"id": "s1", "status": s["status"], "reasoning": s["reasoning"]}],
        }]

    monkeypatch.setattr(scene_harness, "aggregate", fake_aggregate)
    plan = SimpleNamespace(scenarios=[SimpleNamespace(id="s1", atomic_checks=[])])
    results, merged, _meta = scene_repeat.fusion_repeat_judgments(
        plan, [v0, v1, v2],
        criteria=[{"id": "C1"}],
        specification=None,
        runtime=[],
    )
    assert merged["scenarios"][0]["status"] == "PASS"
    assert merged["scenarios"][0]["reasoning"] == "majority pass 1"
    assert results[0]["scene_status"] == "PASS"


def test_assert_status_refuses_false_fail_when_state_unchanged_and_no_goal():
    from app.services.lean_assertion.agent_loop import assert_status

    status, reason = assert_status(
        evaluation={"ok": True, "truthy": False, "type": "boolean"},
        absent=[],
        vacuity={"ok": True, "truthy": False},
        trigger_required=True,
        fields=["score"],
        expr="S.score > 0",
        input_performed=True,
        goal_reached=None,
        state_changed_since_boot=False,
    )
    assert status == "UNKNOWN"
    assert reason and "precondition_not_reached" in reason

    # Once state has genuinely changed since boot, false evaluation is a real FAIL.
    status2, reason2 = assert_status(
        evaluation={"ok": True, "truthy": False, "type": "boolean"},
        absent=[],
        vacuity={"ok": True, "truthy": False},
        trigger_required=True,
        fields=["score"],
        expr="S.score > 0",
        input_performed=True,
        goal_reached=None,
        state_changed_since_boot=True,
    )
    assert status2 == "FAIL"
    assert reason2 is None


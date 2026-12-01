"""Tests for anonymous audit #1 fixes:
1. Pre-flight mergeability check in lean candidate selectors (skip multi-case / prerequisite-excluded atoms).
2. visual_candidates contract filtering & exclusion of atoms already attempted by f3/state_agent.
3. skip_submission_audit passed by recover_f3 & recover_visual_agent (avoid duplicate single VLM audit before dual_judge_visual).
4. Legacy 0%-yield scripted channels gated behind ARENA_LEAN_SCRIPTED_CHANNELS (default False).
5. Host-certified native-only plan review bypass helper (_is_native_only_plan).
6. Student runner default efficiency flags (640px image resize, concurrency=2, native review bypass).
"""
from __future__ import annotations

import asyncio

from app.services import scene_harness
from app.services.lean_assertion import recovery
from scripts import run_student_eval
from test_atomic_scene import criteria, specification


def _diag(atom_id, case_id="case-1", status="UNKNOWN", unknown_reason="insufficient_evidence", **extra):
    return {
        "id": f"{atom_id}/{case_id}",
        "atom_id": atom_id,
        "case_id": case_id,
        "criterion_id": "C1",
        "case_text": "check",
        "dimension": "FUNCTIONAL",
        "category": "BEHAVIOR",
        "role": "CORE",
        "status": status,
        "judgment_completed": status in {"PASS", "FAIL"},
        "unknown_reason": unknown_reason,
        "evidence_refs": [],
        **extra,
    }


def test_selectors_skip_multi_case_and_prerequisite_excluded_atoms():
    spec = specification(cases=["c1", "c2"], visual=True)
    # C1.a1 has 2 cases (unmergeable); C1.a2 has 1 case but prerequisite_cases set (unmergeable).
    rows = [{
        "criterion_id": "C1",
        "diagnostics": [
            _diag("C1.a1", "case-1"),
            _diag("C1.a1", "case-2"),
            _diag("C1.a2", "case-1", prerequisite_cases=["C0.a1/case-1"]),
        ],
    }]
    assert recovery.candidates(rows) == []
    assert recovery.visual_candidates(rows) == []
    assert recovery.state_agent_candidates(spec, rows) == []
    assert recovery.f3_candidates(spec, rows) == []

    # Single-case clean UNKNOWN atom IS selected.
    clean_rows = [{"criterion_id": "C1", "diagnostics": [_diag("C1.a1", "case-1")]}]
    assert len(recovery.candidates(clean_rows)) == 1
    assert len(recovery.visual_candidates(clean_rows)) == 1


def test_visual_candidates_filters_by_visual_contract_and_excludes_attempted():
    spec = specification(cases=["only"], visual=True)
    # C1.a1 is state-only, C1.a2 has image evidence.
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"] = [{"kind": "state"}]
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][1]["contract"]["evidence"] = [{"kind": "image"}]
    rows = [{
        "criterion_id": "C1",
        "diagnostics": [_diag("C1.a1"), _diag("C1.a2")],
    }]

    selected = recovery.visual_candidates(rows, specification=spec)
    assert [atom_id for _, atom_id, _, _ in selected] == ["C1.a2"]

    # Already attempted in f3 -> excluded from visual_agent fallback.
    assert recovery.visual_candidates(rows, specification=spec, exclude_atoms={"C1.a2"}) == []


def test_recover_f3_and_visual_agent_skip_redundant_submission_audit(tmp_path, monkeypatch):
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"png")
    spec = specification(cases=["only"], visual=True)
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"] = [{"kind": "image"}]
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][1]["contract"]["evidence"] = [
        {"kind": "state"}, {"kind": "image"}
    ]
    rows = [{"criterion_id": "C1", "diagnostics": [_diag("C1.a1", unknown_reason="needs_visual"),
                                                    _diag("C1.a2", unknown_reason="needs_visual")]}]
    seen_flags = []

    async def fake_run_agent(**kwargs):
        seen_flags.append(kwargs.get("skip_submission_audit"))
        return {
            "status": "PASS",
            "claim": "ok",
            "cites": ["L1"],
            "substantiated": True,
            "unsubstantiated_because": None,
            "turns": 2,
            "wall_budget_exceeded": False,
            "ledger": {"entries": [{"id": "L1", "kind": "screenshot",
                                    "payload": {"path": str(shot), "caption": "ok"}}]},
            "transcript": [],
        }

    async def judge_call(messages, harness_id, timeout, images=None):
        return {"answer": "yes", "what_is_visible": "visible", "confidence": "high"}

    monkeypatch.setattr("app.services.lean_assertion.agent_loop.run_agent", fake_run_agent)
    asyncio.run(recovery.recover_f3(
        results=rows, specification=spec, criteria=criteria(spec),
        source=tmp_path, entry="index.html", task_prompt="T",
        model_call=judge_call, harness_id="exp", judge_harness_id="judge",
    ))
    asyncio.run(recovery.recover_visual_agent(
        results=rows, specification=spec, criteria=criteria(spec),
        source=tmp_path, entry="index.html", task_prompt="T",
        model_call=judge_call, harness_id="exp", judge_harness_id="judge",
        exclude_atoms={"C1.a1"},
    ))
    assert seen_flags == [True, True]


def test_is_native_only_plan_strictly_checks_insertions_prepare_and_purity():
    base_scene = {
        "id": "s1",
        "criterion_id": "C1",
        "goal": "check",
        "tests": ["check"],
        "forbidden": ["none"],
        "source_evidence": [{"path": "index.html", "quote": "line 1"}],
        "dimension": "FUNCTIONAL",
        "prepare_js": "null",
        "actions": [{"kind": "wait", "ms": 100}],
    }
    clean = scene_harness.Plan.model_validate({
        "version": 1, "summary": "native", "insertions": [], "scenarios": [base_scene]
    })
    # source_evidence dict was normalized into a readable string instead of rejecting the plan.
    assert clean.scenarios[0].source_evidence == ["path=index.html; quote=line 1"]
    assert scene_harness._is_native_only_plan(clean, []) is True
    assert scene_harness._is_native_only_plan(clean, [{"finding": "mutating"}]) is False

    with_prepare = scene_harness.Plan.model_validate({
        "version": 1, "summary": "prep", "insertions": [],
        "scenarios": [{**base_scene, "prepare_js": "window.x = 1"}]
    })
    assert scene_harness._is_native_only_plan(with_prepare, []) is False

    with_insertion = scene_harness.Plan.model_validate({
        "version": 1, "summary": "ins",
        "insertions": [{"path": "index.html", "before": "</body>", "code": "// noop", "rationale": "test"}],
        "scenarios": [base_scene],
    })
    assert scene_harness._is_native_only_plan(with_insertion, []) is False


def test_unknown_reason_colon_prefix_matches_lean_selectors():
    spec = specification(cases=["only"], visual=True)
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"] = [{"kind": "state"}]
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][1]["contract"]["evidence"] = [{"kind": "image"}]
    rows = [{
        "criterion_id": "C1",
        "diagnostics": [
            _diag("C1.a1", unknown_reason="insufficient_evidence: timed sample missed transition"),
            _diag("C1.a2", unknown_reason="insufficient_evidence: screenshot occluded"),
        ],
    }]
    assert [r[1] for r in recovery.candidates(rows)] == ["C1.a1", "C1.a2"]
    assert [r[1] for r in recovery.state_agent_candidates(spec, rows)] == ["C1.a1"]
    assert [r[1] for r in recovery.f3_candidates(spec, rows)] == ["C1.a2"]
    assert [r[1] for r in recovery.visual_candidates(rows, specification=spec)] == ["C1.a2"]


def test_browser_key_code_aliases_and_scene_clock_alias_and_batch_js_check():
    from app.services import browser_keys, scene_clock, scene_syntax

    assert browser_keys.canonical_browser_key("KeySpace") == "Space"
    assert browser_keys.canonical_browser_key("Shift+KeyA+Comma") == "Shift+a+,"
    assert browser_keys.canonical_browser_key("Digit1+ArrowLeft") == "1+ArrowLeft"
    assert scene_clock.freezes_decisions is scene_clock.pauses_for_decisions

    good_plan = scene_harness.Plan.model_validate({
        "version": 1, "summary": "ok", "insertions": [],
        "scenarios": [{
            "id": "s1", "criterion_id": "C1", "goal": "g", "tests": "t",
            "forbidden": ["none"], "source_evidence": ["index.html:1"],
            "observe_js": "({x: 1})", "actions": [{"kind": "wait", "ms": 50}],
        }],
    })
    scene_syntax.check_plan_javascript(good_plan)

    bad_plan = scene_harness.Plan.model_validate({
        "version": 1, "summary": "bad", "insertions": [],
        "scenarios": [{
            "id": "s1", "criterion_id": "C1", "goal": "g", "tests": "t",
            "forbidden": ["none"], "source_evidence": ["index.html:1"],
            "observe_js": "function(((", "actions": [{"kind": "wait", "ms": 50}],
        }],
    })
    import pytest
    with pytest.raises(ValueError, match="s1.observe_js: JavaScript syntax error"):
        scene_syntax.check_plan_javascript(bad_plan)


def test_dual_judge_visual_arbitrates_decisive_vs_non_error_unknown(tmp_path):
    from app.services.lean_assertion import visual

    shot = tmp_path / "frame.png"
    shot.write_bytes(b"png")
    replies = iter([
        {"answer": "yes", "what_is_visible": "banner visible", "confidence": "high"},
        {"answer": "unknown", "missing": "unsure", "confidence": "low"},
        {"answer": "yes", "what_is_visible": "banner clearly visible", "confidence": "high"},
    ])
    calls = []

    async def model_call(messages, harness_id, timeout, images=None):
        calls.append(1)
        return next(replies)

    res = asyncio.run(visual.dual_judge_visual(
        model_call=model_call, harness_id="judge", timeout=60,
        images=[str(shot)], check="banner visible", repeats=2, arbitration_repeats=1,
    ))
    assert len(calls) == 3
    assert res["status"] == "PASS" and res["agreed"] is True and res["arbitrated"] is True


def test_detect_non_configurable_arena_state(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "index.html").write_text(
        "<script>Object.defineProperty(window, '__arena_state', { get() { return {}; } });</script>",
        encoding="utf-8",
    )
    assert scene_harness._detect_non_configurable_arena_state(src) == "index.html"

    (src / "index.html").write_text(
        "<script>Object.defineProperty(window, '__arena_state', { configurable: true, get() { return {}; } });</script>",
        encoding="utf-8",
    )
    assert scene_harness._detect_non_configurable_arena_state(src) is None


def test_audit_partition_respects_allow_uncertain_bridge():
    from app.services import scene_targeted_repair as targeted

    plan = {"scenarios": [{"id": "s1", "atomic_checks": []}, {"id": "s2", "atomic_checks": []}]}
    audit = {
        "checked_scenario_ids": ["s1", "s2"],
        "bridge_safety": "uncertain",
        "bridge_reason": "unverified helper",
        "issues": [{"kind": "adapter", "scenario_ids": ["s1"], "reason": "bad wait"}],
    }
    _, _, global_strict = targeted.audit_partition(plan, audit, {"s1", "s2"}, allow_uncertain_bridge=False)
    assert global_strict is True
    clean, flagged, global_down = targeted.audit_partition(plan, audit, {"s1", "s2"}, allow_uncertain_bridge=True)
    assert global_down is False
    assert clean == ["s2"] and flagged == ["s1"]


def test_deterministic_capture_markers_include_reload_unknown_key_and_allow_blur_boot_retry():
    for msg in (
        "reload did not create a new document time origin",
        'Keyboard.down: Unknown key: "KeySpace"',
    ):
        assert scene_harness.deterministic_capture_failure(RuntimeError(msg)) is True
    for transient in (
        "blur timed out waiting for focus=False",
        "game boot readiness timed out",
    ):
        assert scene_harness.deterministic_capture_failure(RuntimeError(transient)) is False


def test_student_runner_enables_new_efficiency_defaults(tmp_path):
    env = run_student_eval.build_runtime_env(
        {"PATH": "/usr/bin"},
        runtime_dir=tmp_path / "rt",
        server_port=8424,
        preview_port=8415,
        allow_drift=False,
    )
    assert env["ARENA_JUDGE_IMAGE_MAX_WIDTH"] == "640"
    assert env["ARENA_LEAN_ATOM_CONCURRENCY"] == "2"
    assert env["ARENA_SKIP_REVIEW_FOR_NATIVE_ONLY_PLAN"] == "true"

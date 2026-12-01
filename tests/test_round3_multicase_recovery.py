"""Round 3/5 Worker C: Safe Multi-Case Lean Recovery ((atom_id, case_id) dual-key support)."""
from __future__ import annotations

import asyncio
import copy
from pathlib import Path

from app.services.atomic_scene import aggregate_atomic
from app.services.lean_assertion import recovery
from app.services.scene_harness import Plan
from test_atomic_scene import candidate, criteria, failure_evidence, records, specification, verdict


def _judged_two_case_rows(statuses, *, visual=False, evidence_kinds=None):
    spec = specification(cases=["first branch behavior", "second branch behavior"], visual=visual)
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    if evidence_kinds is not None:
        atom["contract"]["evidence"] = [{"kind": k} for k in evidence_kinds]
    raw = verdict(spec)
    checks = raw["scenarios"][0]["checks"]
    for idx, (check, status) in enumerate(zip(checks, statuses, strict=True)):
        check.update(
            status=status,
            reasoning=f"observed {status}",
            unknown_reason="insufficient_evidence" if status == "UNKNOWN" else None,
        )
        if evidence_kinds and "image" in evidence_kinds:
            check["evidence_refs"] = [{"kind": "image", "event_index": 1}]
        if status == "FAIL":
            check["failure_evidence"] = failure_evidence(spec, idx)
    rows = aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, records())
    return spec, rows


def _lean_case_diag(atom_id, case_id, status="PASS", scenario_id="lean_state_agent"):
    return {
        "id": f"{atom_id}/{case_id}",
        "scenario_id": scenario_id,
        "criterion_id": "C1",
        "atom_id": atom_id,
        "case_id": case_id,
        "case_text": "overridden-by-frozen",
        "status": status,
        "reasoning": f"lean {status} on {case_id}",
        "judgment_completed": status in {"PASS", "FAIL"},
        "unknown_reason": None,
        "evidence_refs": [{"scenario_id": scenario_id, "kind": "state", "record": "lean-assertion-trace"}],
        "evaluator_route": "lean_state_assertion",
    }


def test_legacy_str_key_in_merge_still_refuses_multi_case_atom():
    spec, rows = _judged_two_case_rows(["UNKNOWN", "UNKNOWN"], evidence_kinds=["state"])
    before = copy.deepcopy(rows)
    merged, notes = recovery.merge(
        rows,
        {"C1.a1": _lean_case_diag("C1.a1", "state-assertion", "PASS")},
        criteria=criteria(spec),
        specification=spec,
    )
    assert merged == before
    assert notes["not_replaced"] == ["C1.a1"]
    assert "2 frozen cases; the channel decides one" in notes["not_replaced_reasons"]["C1.a1"]


def test_dual_key_merge_updates_only_target_case_and_preserves_sibling_unknown():
    spec, rows = _judged_two_case_rows(["UNKNOWN", "UNKNOWN"], evidence_kinds=["state"])
    orig_case1 = copy.deepcopy(rows[0]["diagnostics"][0])
    orig_case2 = copy.deepcopy(rows[0]["diagnostics"][1])

    merged, notes = recovery.merge(
        rows,
        {("C1.a1", "case-1"): _lean_case_diag("C1.a1", "case-1", "PASS")},
        criteria=criteria(spec),
        specification=spec,
    )
    parent = merged[0]
    assert parent["required_case_count"] == 2
    assert parent["judged_atom_cases"] == 1
    assert parent["undecided_atom_cases"] == 1
    assert parent["scene_status"] == "UNKNOWN"
    assert parent["atoms"][0]["status"] == "UNKNOWN"
    assert notes == {"C1": ["C1.a1/case-1"]}

    d1, d2 = parent["diagnostics"]
    assert d1["id"] == orig_case1["id"]
    assert d1["case_id"] == "case-1"
    assert d1["case_text"] == orig_case1["case_text"]
    assert d1["dimension"] == orig_case1["dimension"]
    assert d1["category"] == orig_case1["category"]
    assert d1["role"] == orig_case1["role"]
    assert d1["status"] == "PASS"
    assert d1["judgment_completed"] is True
    assert d2 == orig_case2


def test_dual_key_merge_preserves_sibling_fail_and_refuses_overwriting_decided_case():
    spec, rows = _judged_two_case_rows(["FAIL", "UNKNOWN"], evidence_kinds=["state"])
    merged, notes = recovery.merge(
        rows,
        {
            ("C1.a1", "case-1"): _lean_case_diag("C1.a1", "case-1", "PASS"),
            ("C1.a1", "case-2"): _lean_case_diag("C1.a1", "case-2", "PASS"),
        },
        criteria=criteria(spec),
        specification=spec,
    )
    parent = merged[0]
    assert parent["required_case_count"] == 2
    assert parent["completed_case_count"] == 2
    assert parent["scene_status"] == "FAIL"
    assert parent["atoms"][0]["status"] == "FAIL"
    assert parent["diagnostics"][0]["status"] == "FAIL"
    assert parent["diagnostics"][1]["status"] == "PASS"
    assert notes["C1"] == ["C1.a1/case-2"]
    assert notes["not_replaced"] == ["C1.a1/case-1"]


def test_dual_key_merge_promotes_atom_to_pass_only_when_both_cases_pass():
    spec, rows = _judged_two_case_rows(["UNKNOWN", "UNKNOWN"], evidence_kinds=["state"])
    after_one, _ = recovery.merge(
        rows,
        {("C1.a1", "case-1"): _lean_case_diag("C1.a1", "case-1", "PASS")},
        criteria=criteria(spec),
        specification=spec,
    )
    assert after_one[0]["scene_status"] == "UNKNOWN"
    assert after_one[0]["atoms"][0]["status"] == "UNKNOWN"

    after_both, notes = recovery.merge(
        after_one,
        {("C1.a1", "case-2"): _lean_case_diag("C1.a1", "case-2", "PASS")},
        criteria=criteria(spec),
        specification=spec,
    )
    assert after_both[0]["required_case_count"] == 2
    assert after_both[0]["completed_case_count"] == 2
    assert after_both[0]["scene_status"] == "PASS"
    assert after_both[0]["passed"] is True
    assert after_both[0]["atoms"][0]["status"] == "PASS"
    assert notes == {"C1": ["C1.a1/case-2"]}


def test_dual_key_merge_enforces_per_case_prerequisite_and_contract():
    spec, rows = _judged_two_case_rows(["UNKNOWN", "UNKNOWN"], evidence_kinds=["state"])
    rows[0]["diagnostics"][0]["score_exclusion_reason"] = "unmet_prerequisite"

    merged, notes = recovery.merge(
        rows,
        {
            ("C1.a1", "case-1"): _lean_case_diag("C1.a1", "case-1", "PASS"),
            ("C1.a1", "case-2"): _lean_case_diag("C1.a1", "case-2", "PASS"),
        },
        criteria=criteria(spec),
        specification=spec,
    )
    assert merged[0]["diagnostics"][0]["status"] == "UNKNOWN"
    assert merged[0]["diagnostics"][1]["status"] == "PASS"
    assert notes["C1"] == ["C1.a1/case-2"]
    assert notes["not_replaced"] == ["C1.a1/case-1"]
    assert "prerequisite" in notes["not_replaced_reasons"]["C1.a1/case-1"]


def test_recover_state_agent_recovers_multicase_atom_with_isolated_shot_dirs_and_case_text(
    tmp_path, monkeypatch
):
    spec, rows = _judged_two_case_rows(["UNKNOWN", "UNKNOWN"], evidence_kinds=["state"])
    seen_calls = []

    async def fake_run_agent(**kwargs):
        seen_calls.append({"atom": kwargs["atom"], "shot_dir": Path(kwargs["shot_dir"])})
        return {
            "status": "PASS",
            "claim": "predicate passed",
            "cites": ["L1"],
            "substantiated": True,
            "unsubstantiated_because": None,
            "mechanized": True,
            "verdict_basis": "host_evaluated_predicate",
            "predicate": {
                "predicate": "S.ok === true",
                "status": "PASS",
                "unknown_reason": None,
                "evaluated": {"raw": "true"},
            },
            "turns": 2,
            "ledger": {"entries": []},
            "transcript": [],
        }

    monkeypatch.setattr("app.services.lean_assertion.agent_loop.run_agent", fake_run_agent)
    merged, summary = asyncio.run(recovery.recover_state_agent(
        results=rows,
        specification=spec,
        criteria=criteria(spec),
        source=tmp_path,
        entry="index.html",
        task_prompt="T",
        model_call=None,
        harness_id="exp",
        shot_root=tmp_path / "shots",
    ))

    assert len(seen_calls) == 2
    assert seen_calls[0]["shot_dir"] != seen_calls[1]["shot_dir"]
    assert seen_calls[0]["shot_dir"].name == "C1.a1__case-1"
    assert seen_calls[1]["shot_dir"].name == "C1.a1__case-2"
    assert "first branch behavior" in seen_calls[0]["atom"]["check"]
    assert "case-1" in seen_calls[0]["atom"]["check"]
    assert "second branch behavior" in seen_calls[1]["atom"]["check"]
    assert "case-2" in seen_calls[1]["atom"]["check"]

    assert merged[0]["required_case_count"] == 2
    assert merged[0]["completed_case_count"] == 2
    assert merged[0]["scene_status"] == "PASS"
    assert [d["id"] for d in merged[0]["diagnostics"]] == ["C1.a1/case-1", "C1.a1/case-2"]
    assert [r["case_id"] for r in summary["state_agent_reports"]] == ["case-1", "case-2"]


def test_recover_f3_recovers_only_unknown_sibling_with_isolated_shot_dir_and_case_text(
    tmp_path, monkeypatch
):
    shot = tmp_path / "frame.png"
    shot.write_bytes(b"png")
    spec, rows = _judged_two_case_rows(["FAIL", "UNKNOWN"], visual=False, evidence_kinds=["image"])
    rows[0]["diagnostics"][1]["unknown_reason"] = "needs_visual"
    seen_agent = []
    seen_judge_checks = []

    async def fake_run_agent(**kwargs):
        seen_agent.append({"atom": kwargs["atom"], "shot_dir": Path(kwargs["shot_dir"])})
        return {
            "status": "PASS",
            "claim": "captured",
            "cites": ["L1"],
            "substantiated": True,
            "unsubstantiated_because": None,
            "turns": 2,
            "wall_budget_exceeded": False,
            "ledger": {"entries": [{"id": "L1", "kind": "screenshot",
                                    "payload": {"path": str(shot), "caption": "ok"}}]},
            "transcript": [],
        }

    async def fake_dual_judge(**kwargs):
        seen_judge_checks.append(kwargs["check"])
        return {
            "status": "PASS",
            "agreed": True,
            "reasoning": "clearly visible",
            "slots": [{"answer": "yes"}, {"answer": "yes"}],
        }

    monkeypatch.setattr("app.services.lean_assertion.agent_loop.run_agent", fake_run_agent)
    monkeypatch.setattr("app.services.lean_assertion.visual.dual_judge_visual", fake_dual_judge)

    merged, summary = asyncio.run(recovery.recover_f3(
        results=rows,
        specification=spec,
        criteria=criteria(spec),
        source=tmp_path,
        entry="index.html",
        task_prompt="T",
        model_call=None,
        harness_id="exp",
        judge_harness_id="judge",
        shot_root=tmp_path / "f3-shots",
    ))

    # Only the UNKNOWN sibling (case-2) was run; the already-decided FAIL (case-1) was untouched.
    assert len(seen_agent) == 1
    assert seen_agent[0]["shot_dir"].name == "C1.a1__case-2"
    assert "second branch behavior" in seen_agent[0]["atom"]["check"]
    assert len(seen_judge_checks) == 1
    assert "second branch behavior" in seen_judge_checks[0]

    assert merged[0]["required_case_count"] == 2
    assert merged[0]["diagnostics"][0]["status"] == "FAIL"
    assert merged[0]["diagnostics"][1]["status"] == "PASS"
    assert merged[0]["scene_status"] == "FAIL"
    assert summary["f3_attempted"] == 1
    assert summary["f3_reports"][0]["case_id"] == "case-2"


def test_exclude_atoms_supports_per_case_tuple_without_skipping_sibling():
    spec, rows = _judged_two_case_rows(["UNKNOWN", "UNKNOWN"], visual=False, evidence_kinds=["image"])
    # Default allow_multi_case=False keeps legacy selector behavior (returns []).
    assert recovery.visual_candidates(rows, specification=spec) == []
    assert recovery.f3_candidates(spec, rows) == []

    # With allow_multi_case=True, excluding ("C1.a1", "case-1") leaves ("C1.a1", "case-2").
    vis = recovery.visual_candidates(
        rows,
        specification=spec,
        exclude_atoms={("C1.a1", "case-1")},
        allow_multi_case=True,
    )
    assert [(a, c) for _, a, c, _ in vis] == [("C1.a1", "case-2")]

    # Excluding bare atom_id string still excludes all cases of that atom.
    assert recovery.visual_candidates(
        rows,
        specification=spec,
        exclude_atoms={"C1.a1"},
        allow_multi_case=True,
    ) == []

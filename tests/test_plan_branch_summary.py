"""Reviewed evidence branches must determine both row metadata and CLI summaries."""
import hashlib
import json
import sys

import pytest

from scripts.plan_evaluation import main, plan_specification, verified_plan_rows


def specification(alternatives, claim_type="visual_appearance"):
    return {"detailed_rubrics": {"rubrics": [{
        "criterion_id": "C1",
        "atoms": [{
            "id": "T999.cp1.C1.a1", "dimension": "LOGIC", "claim_type": claim_type,
            "template": {"observable": "frozen property", "throughout": False,
                         "temporal_mode": None},
            "source_refs": [{"kind": "dataset_atom", "quote": "frozen requirement"}],
            "contract": {
                "expected": "frozen requirement", "conditions": ["page loaded"],
                "input_or_trigger": "inspect the authorized evidence", "evidence": [],
                "evidence_any_of": [[{"kind": kind} for kind in branch]
                                   for branch in alternatives],
            },
        }],
    }]}}


def select_reviewed_branch(plan, kinds, route):
    plan["atoms"][0].update(
        route=route, selected_evidence_route=1, selected_evidence=sorted(kinds),
        override_reason="Review selected the second complete evidence branch",
        reviewed_by="reviewer",
    )


@pytest.mark.parametrize("mode", ["single", "batch"])
@pytest.mark.parametrize("alternatives,route,ready", [
    ([["source"], ["image"]], "native_visual", True),
    ([["image"], ["state"]], "runtime_state", False),
    ([["event", "state"], ["image", "state"]], "runtime_state", True),
    ([["image", "state"], ["event", "state"]], "runtime_state", False),
], ids=["repair-cross-route", "break-cross-route", "repair-same-route", "break-same-route"])
def test_cli_recomputes_summary_after_reviewed_branch_change(
        tmp_path, monkeypatch, capsys, mode, alternatives, route, ready):
    spec = specification(alternatives)
    source = tmp_path / "specs" / "specification.json"
    source.parent.mkdir()
    raw = json.dumps(spec).encode()
    source.write_bytes(raw)
    output = tmp_path / "plans" / "T999-cp01.plan.json"
    output.parent.mkdir()
    previous = plan_specification(spec, hashlib.sha256(raw).hexdigest())
    assert previous["ready_for_evaluation"] is not ready
    select_reviewed_branch(previous, alternatives[1], route)
    output.write_text(json.dumps(previous))
    args = (["--specification", str(source), "--output", str(output)] if mode == "single"
            else ["--spec-root", str(source.parent), "--output-root", str(output.parent)])
    monkeypatch.setattr(sys, "argv", ["plan_evaluation.py", *args])

    main()

    plan = json.loads(output.read_text())
    printed = json.loads(capsys.readouterr().out)
    row = plan["atoms"][0]
    errors = [] if ready else ["semantic_evidence_mismatch"]
    assert row["errors"] == errors
    assert bool(row["semantic_evidence_gap"]) is not ready
    assert plan["atoms_with_errors"] == (
        [] if ready else [{"atom_id": row["atom_id"], "errors": errors}])
    assert plan["ready_for_evaluation"] is ready
    assert plan["route_counts"] == {route: 1}
    assert row["selected_evidence_route"] == 1
    assert row["selected_evidence"] == sorted(alternatives[1])
    assert row["suggested_route"] == route
    assert row["rationale"] == {
        "native_visual": "The selected evidence branch requires rendered screenshots.",
        "runtime_state": "The selected evidence branch requires observed state/event evidence.",
    }[route]
    assert plan["preserved_overrides"] == [row["atom_id"]]
    assert printed["ready_for_evaluation" if mode == "single" else "ready"] == ready


@pytest.mark.parametrize("alternatives,claim_type,route,warning,risks", [
    ([["source"], ["image"]], "static_fact", "native_visual",
     "static_fact_declares_runtime_evidence", []),
    ([["state"], ["geometry"]], "runtime_behavior", "runtime_unsupported",
     "capability_gap_runtime_channel_not_captured", ["quantitative_measurement"]),
])
def test_verified_branch_recomputes_warnings_risks_and_rationale(
        alternatives, claim_type, route, warning, risks):
    spec = specification(alternatives, claim_type)
    plan = plan_specification(spec, "s")
    assert warning not in plan["atoms"][0]["warnings"]
    old_rationale = plan["atoms"][0]["rationale"]
    select_reviewed_branch(plan, alternatives[1], route)

    row = verified_plan_rows(spec, plan)["T999.cp1.C1.a1"]

    assert warning in row["warnings"]
    assert row["risks"] == risks
    assert row["rationale"] != old_rationale
    assert row["suggested_route"] == route


def test_branch_repair_keeps_unrelated_contract_errors():
    spec = specification([["source"], ["image"]])
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["expected"] = ""
    plan = plan_specification(spec, "s")
    select_reviewed_branch(plan, ["image"], "native_visual")

    row = verified_plan_rows(spec, plan)["T999.cp1.C1.a1"]

    assert row["errors"] == ["missing_expected"]
    assert row["semantic_evidence_gap"] is None

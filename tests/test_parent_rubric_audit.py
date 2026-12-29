import asyncio
import copy
import json
from pathlib import Path
import runpy
import sys

import pytest

from app.services.rubric_design.parent_audit import (
    audit_existing_split, audit_parent_rubrics, corrected_request,
    validate_parent_draft, verify_parent_audit,
)
from app.services.rubric_design.service import fingerprint


def request():
    return {"checkpoint": 1,
            "task_prompt": "Judge at full extension. Press R to reset scores to zero.",
            "rubrics": [{"id": "attack", "text": "Judge at release.", "weight": 2},
                        {"id": "reset", "text": "Press R to reset scores to zero.", "weight": None}],
            "history": []}


def draft():
    return {"checkpoint": 1, "parents": [
        {"criterion_id": "attack", "disposition": "revise", "revised_text": "Judge at full extension.",
         "minimum_evidence": "Native attack identity and distance at full extension.",
         "findings": [{"kind": "WRONG_JUDGMENT_TIME", "layer": "parent",
             "rubric_quote": "at release", "prompt_refs": [{"checkpoint": 1, "quote": "at full extension"}],
             "explanation": "The opponent can move between the two times.",
             "counterexample": "Release outside range, opponent enters range before full extension.",
             "suggested_action": "Use the prompt's full-extension instant."}]},
        {"criterion_id": "reset", "disposition": "keep", "revised_text": None, "findings": [],
         "minimum_evidence": "R input plus genuine pre/post scores; no per-frame trace required."}]}


def review():
    return {"approved": True, "checked_parent_ids": ["attack", "reset"], "issues": []}


def worker(candidate=None, approval=None):
    async def model(work, prompt, name, *args, **kwargs):
        assert kwargs == {"data_only": True}
        payload = json.loads((work / "request.json").read_text())
        assert "evidence" not in payload and "candidate_pool" not in payload
        return copy.deepcopy((candidate or draft()) if name == "parent-audit" else (approval or review()))
    return model


def test_reviewed_repair_preserves_denominator_weights_context_and_healthy_text(tmp_path):
    source = request()
    before = copy.deepcopy(source)
    artifact = asyncio.run(audit_parent_rubrics(source, tmp_path / "audit", model_call=worker()))
    exported = json.loads((tmp_path / "audit/corrected-request.json").read_text())
    assert source == before
    assert exported["rubrics"][0] == {**source["rubrics"][0], "text": "Judge at full extension."}
    assert exported["rubrics"][1:] == source["rubrics"][1:]
    assert exported["history"] == source["history"]
    assert artifact["dispositions"] == {"revise": 1, "keep": 1}
    assert verify_parent_audit(artifact, exported)["formal_ranking_ready"] is False
    assert (tmp_path / "audit/attempt-01/review/prompt.txt").is_file()
    with pytest.raises(FileExistsError):
        asyncio.run(audit_parent_rubrics(source, tmp_path / "audit", model_call=worker()))


def test_ambiguous_parent_is_retained_and_blocks_export_instead_of_silently_dropping(tmp_path):
    tmp_path = tmp_path / "audit"
    candidate = draft()
    row = candidate["parents"][0]
    row.update(disposition="block", revised_text=None)
    row["findings"][0].update(kind="PROMPT_AMBIGUITY", layer="prompt")
    artifact = asyncio.run(audit_parent_rubrics(request(), tmp_path, model_call=worker(candidate)))
    assert len(artifact["draft"]["parents"]) == 2
    assert artifact["corrected_request_sha256"] is None
    assert not (tmp_path / "corrected-request.json").exists()
    with pytest.raises(ValueError, match="blocked"):
        verify_parent_audit(artifact, request())


def test_measurement_gap_keeps_the_standard_and_requires_explicit_exploration(tmp_path):
    tmp_path = tmp_path / "audit"
    candidate = draft()
    row = candidate["parents"][1]
    row["findings"] = [{"kind": "UNSUPPORTED_EVIDENCE", "layer": "measurement",
        "rubric_quote": "scores to zero", "prompt_refs": [],
        "explanation": "Demonstration of an explicitly declared unavailable channel.",
        "counterexample": "No valid observation of the post-reset score was supplied.",
        "suggested_action": "Acquire the actual required observation; keep the reset rule."}]
    artifact = asyncio.run(audit_parent_rubrics(request(), tmp_path, model_call=worker(candidate)))
    exported = corrected_request(request(), candidate)
    assert exported["rubrics"][1] == request()["rubrics"][1]
    with pytest.raises(ValueError, match="measurement gaps"):
        verify_parent_audit(artifact, exported)
    assert verify_parent_audit(artifact, exported, allow_capability_gaps=True)["capability_gap_ids"] == ["reset"]


@pytest.mark.parametrize("defect", ["missing", "duplicate", "checkpoint", "false_quote", "future",
                                    "kept_edit", "kept_source_defect", "unchanged_repair",
                                    "unbound_repair", "measurement_blame", "blocked_repair",
                                    "prompt_revision"])
def test_invalid_audit_cannot_authorize_corrections(defect):
    candidate = draft()
    row = candidate["parents"][0]
    finding = row["findings"][0]
    if defect == "missing":
        candidate["parents"].pop()
    elif defect == "duplicate":
        candidate["parents"].append(copy.deepcopy(row))
    elif defect == "checkpoint":
        candidate["checkpoint"] = 2
    elif defect == "false_quote":
        finding["rubric_quote"] = "invented"
    elif defect == "future":
        finding["prompt_refs"][0]["checkpoint"] = 2
    elif defect == "kept_edit":
        candidate["parents"][1]["revised_text"] = "Reset within 200ms."
    elif defect == "kept_source_defect":
        row.update(disposition="keep", revised_text=None)
    elif defect == "unchanged_repair":
        row["revised_text"] = request()["rubrics"][0]["text"]
    elif defect == "unbound_repair":
        finding["prompt_refs"] = []
    elif defect == "measurement_blame":
        finding["layer"] = "measurement"
    elif defect == "blocked_repair":
        row["disposition"] = "block"
    else:
        finding.update(kind="PROMPT_AMBIGUITY", layer="prompt")
    with pytest.raises(ValueError):
        validate_parent_draft(candidate, request())


@pytest.mark.parametrize("defect", ["changed_artifact", "changed_request", "forged_export_hash", "incomplete_review"])
def test_downstream_gate_rechecks_exact_reviewed_request(tmp_path, defect):
    tmp_path = tmp_path / "audit"
    artifact = asyncio.run(audit_parent_rubrics(request(), tmp_path, model_call=worker()))
    exported = corrected_request(request(), draft())
    if defect == "changed_artifact":
        artifact["draft"]["parents"][1]["minimum_evidence"] = "Altered after review"
    elif defect == "changed_request":
        exported["rubrics"][1]["text"] = "Reset scores within 200ms."
    elif defect == "forged_export_hash":
        exported["rubrics"][1]["text"] = "Reset scores within 200ms."
        artifact["corrected_request_sha256"] = fingerprint(exported)
        artifact["audit_sha256"] = fingerprint({k: v for k, v in artifact.items() if k != "audit_sha256"})
    else:
        artifact["independent_review"]["checked_parent_ids"].pop()
        artifact["audit_sha256"] = fingerprint({k: v for k, v in artifact.items() if k != "audit_sha256"})
    with pytest.raises(ValueError):
        verify_parent_audit(artifact, exported)


def test_rejected_semantic_edit_requires_a_changed_repair_and_fresh_review(tmp_path):
    tmp_path = tmp_path / "audit"
    calls = []
    bad = draft()
    bad["parents"][0]["revised_text"] = "Judge at full extension within 200ms."
    async def model(work, prompt, name, *args, **kwargs):
        calls.append(name)
        payload = json.loads((work / "request.json").read_text())
        if name == "parent-audit":
            if len(calls) == 1:
                return bad
            assert payload["previous_candidate"] == bad
            assert "200ms" in payload["review_feedback"][0]["error"]
            return draft()
        if len(calls) == 2:
            return {**review(), "approved": False,
                    "issues": ["attack: added 200ms deadline rejects otherwise valid native attacks."]}
        return review()
    artifact = asyncio.run(audit_parent_rubrics(request(), tmp_path, model_call=model))
    assert artifact["attempts"] == 2
    assert calls == ["parent-audit", "parent-review"] * 2
    assert artifact["draft"]["parents"][0]["revised_text"] == "Judge at full extension."


def test_identical_rejected_draft_is_not_re_reviewed(tmp_path):
    tmp_path = tmp_path / "audit"
    calls = []
    async def model(work, prompt, name, *args, **kwargs):
        calls.append(name)
        return draft() if name == "parent-audit" else {**review(), "approved": False, "issues": ["Repair required"]}
    with pytest.raises(ValueError, match="unchanged rejected"):
        asyncio.run(audit_parent_rubrics(request(), tmp_path, model_call=model))
    assert calls == ["parent-audit", "parent-review", "parent-audit"]
    assert not (tmp_path / "parent-audit.json").exists()


def test_model_cannot_mutate_the_frozen_review_input(tmp_path):
    tmp_path = tmp_path / "audit"
    async def model(work, prompt, name, *args, **kwargs):
        (work / "request.json").write_text("{}")
        return draft()
    with pytest.raises(ValueError, match="frozen parent audit call input changed"):
        asyncio.run(audit_parent_rubrics(request(), tmp_path, model_call=model, max_attempts=1))


def old_specification():
    parents = []
    for p in request()["rubrics"]:
        cid, text = p["id"], p["text"]
        parents.append({"criterion_id": cid, "original_text": text, "weight": p["weight"],
            "requirements": [{"id": "r1", "source_quote": text, "observable": "requested state"}],
            "unresolved": [], "atoms": [{"id": cid + ".a1", "requirement_id": "r1",
                "dimension": "LOGIC", "category": "MECHANICS", "role": None,
                "role_reason": "Role not resolved", "open_questions": ["Role not resolved"],
                "template": {"property": "requested state", "observable": "requested state",
                    "numeric_mode": None, "temporal_mode": None, "throughout": False},
                "source_refs": [{"kind": "rubric", "checkpoint": 1, "criterion_id": cid,
                    "quote": text, "purpose": "requirement", "supports": "Requested state"}],
                "shared_execution_id": None,
                "contract": {"target": {"description": cid, "identity_rule": "Same event"},
                    "conditions": [], "input_or_trigger": "Native input", "expected": text,
                    "evidence": [{"kind": "state", "requirement": "Genuine resulting state"}],
                    "observation": {"start": "Before input", "end": "After input",
                                    "clock": None, "sampling": None},
                    "tolerance": {"value": None, "basis": "Not specified"}, "cases": []}}]})
    parents[1]["atoms"][0]["contract"]["expected"] += " Within 200ms."
    return {"input": request(), "detailed_rubrics": {"checkpoint": 1, "rubrics": parents}}


def test_split_review_is_blind_to_parent_findings_and_reports_new_issue_on_healthy_parent(tmp_path):
    artifact = asyncio.run(audit_parent_rubrics(request(), tmp_path / "parents", model_call=worker()))
    async def split_model(work, prompt, name, *args, **kwargs):
        payload = json.loads((work / "request.json").read_text())
        assert set(payload) == {"original_request", "candidate"}
        assert payload["original_request"] == request()
        assert "parent_disposition" not in json.dumps(payload)
        return {"rubrics": [{"criterion_id": "attack", "issues": []},
            {"criterion_id": "reset", "issues": [{"kind": "STRENGTHENED_REQUIREMENT",
                "atom_ids": ["reset.a1"], "source_quote": "reset scores to zero",
                "explanation": "Added an unauthorized completion deadline.",
                "counterexample": "A correct 300ms reset passes the parent but fails this split."}]}]}
    result = asyncio.run(audit_existing_split(artifact, old_specification(), tmp_path / "split", model_call=split_model))
    assert result["parents"][0]["parent_disposition"] == "revise"
    assert result["parents"][0]["split_issue_on_kept_parent"] is False
    assert result["parents"][1]["split_issue_on_kept_parent"] is True
    assert (tmp_path / "split/split-audit.json").is_file()


@pytest.mark.parametrize("defect", ["wrong_input", "missing_parent", "changed_original"])
def test_split_review_rejects_mismatched_or_incomplete_spec_before_a_model_call(tmp_path, defect):
    artifact = asyncio.run(audit_parent_rubrics(request(), tmp_path / "parents", model_call=worker()))
    spec = old_specification()
    if defect == "wrong_input":
        spec["input"]["task_prompt"] += " Other task"
    elif defect == "missing_parent":
        spec["detailed_rubrics"]["rubrics"].pop()
    else:
        spec["detailed_rubrics"]["rubrics"][1]["original_text"] += " new requirement"
    async def unexpected(*args, **kwargs):
        pytest.fail("Invalid source must not reach a model")
    with pytest.raises(ValueError):
        asyncio.run(audit_existing_split(artifact, spec, tmp_path / "split", model_call=unexpected))
    assert not (tmp_path / "split").exists()


@pytest.mark.parametrize("changed", [False, True])
def test_decomposition_cli_checks_parent_audit_before_remote_generation(tmp_path, monkeypatch, changed):
    audit_dir = tmp_path / "parents"
    artifact = asyncio.run(audit_parent_rubrics(request(), audit_dir, model_call=worker()))
    exported = corrected_request(request(), draft())
    if changed:
        exported["rubrics"][1]["text"] += " Within 200ms."
    input_file = tmp_path / "request.json"
    input_file.write_text(json.dumps(exported))
    script = Path(__file__).resolve().parents[1] / "scripts/decompose_rubrics.py"
    main = runpy.run_path(str(script), run_name="test_entrypoint")["main"]
    calls = []
    async def decompose(payload, destination, **kwargs):
        calls.append(payload)
        return {"detailed_rubrics": {"rubrics": [{"atoms": [], "unresolved": []}]}}
    monkeypatch.setitem(main.__globals__, "decompose_rubrics", decompose)
    monkeypatch.setattr(sys, "argv", [str(script), "--input", str(input_file),
        "--parent-audit", str(audit_dir / "parent-audit.json"), "--output", str(tmp_path / "atoms")])
    assert main() == (1 if changed else 0)
    assert len(calls) == (0 if changed else 1)

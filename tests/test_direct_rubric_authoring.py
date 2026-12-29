import asyncio
import copy
import hashlib
import json
from pathlib import Path
import runpy
import sys

import pytest

from app.services.rubric_design.direct_authoring import (
    AUTHOR_PROMPT, REVIEW_PROMPT, author_atomic_rubrics, validate_direct_draft,
)
from app.services.rubric_design.schema import Capabilities
from app.services.rubric_design.service import fingerprint
from app.services.rubric_decomposition import decompose_rubrics
from app.services.rubric_specification import specification_hash, validate_rubric_specification


def request():
    return {"checkpoint": 2,
            "task_prompt": "Judge at full extension. Press R to reset scores to zero.",
            "rubrics": [{"id": "attack", "text": "Judge at release.", "weight": 4},
                        {"id": "reset", "text": "Press R to reset scores to zero.", "weight": None}],
            "history": [{"checkpoint": 1, "task_prompt": "Press Enter to start.", "rubrics": []}]}


def draft():
    source = request()
    parents, breakdowns, coverage = [], [], []
    for index, (old, text) in enumerate(zip(source["rubrics"],
            ["Judge at full extension.", "Press R to reset scores to zero."], strict=True), 1):
        cid = f"T001-CP02-P{index:02d}"
        parents.append({"id": cid, "text": text,
            "prompt_refs": [{"checkpoint": 2, "quote": text}],
            "original_parent_ids": [old["id"]], "change_reason": "Use the actual prompt, preserving a healthy reset.",
            "testability": {"trigger": "Native input", "expected": text,
                "channels": ["state"], "coverage": "event", "status": "testable",
                "reason": "Runtime observation required; not native-calibrated.", "tolerance": None}})
        breakdowns.append({"criterion_id": cid, "original_text": text, "weight": 1.0,
            "requirements": [{"id": "r1", "source_quote": text, "observable": "Requested state"}],
            "unresolved": [], "atoms": [{"id": cid + ".a1", "requirement_id": "r1",
                "dimension": "LOGIC", "category": "MECHANICS", "role": "NEW",
                "role_reason": "Current requirement", "open_questions": [],
                "template": {"property": "Requested state", "observable": "Requested state",
                    "numeric_mode": None, "temporal_mode": None, "throughout": False},
                "source_refs": [{"kind": "rubric", "checkpoint": 2, "criterion_id": cid,
                    "quote": text, "purpose": "requirement", "supports": "Current authored requirement"},
                    {"kind": "task_prompt", "checkpoint": 2, "criterion_id": None,
                     "quote": text, "purpose": "definition", "supports": "Actual task source"}],
                "shared_execution_id": None,
                "contract": {"target": {"description": cid, "identity_rule": "Same native event"},
                    "conditions": [], "input_or_trigger": "Native input", "expected": text,
                    "evidence": [{"kind": "state", "requirement": "Genuine resulting state"}],
                    "observation": {"start": "Before input", "end": "After input", "clock": None, "sampling": None},
                    "tolerance": {"value": None, "basis": "Not specified"}, "cases": []}}]})
        coverage.append({"checkpoint": 2, "source_quote": text, "property": f"Required property {index}",
            "rubric_ids": [cid], "disposition": "covered", "reason": "Bound to a prompt-grounded new parent."})
    return {"checkpoint": 2, "parents": parents, "detailed_rubrics": {"checkpoint": 2, "rubrics": breakdowns},
        "coverage": coverage, "original_audit": [
            {"checkpoint": 2, "criterion_id": "attack", "disposition": "block", "findings": [{
                "kind": "PROMPT_CONFLICT", "rubric_quote": "at release", "prompt_refs": [{"checkpoint": 2, "quote": "at full extension"}],
                "explanation": "Release and full extension can have different distances.",
                "suggested_action": "Replace this old timing with the uniquely defined prompt timing."}]},
            {"checkpoint": 2, "criterion_id": "reset", "disposition": "keep", "findings": []}]}


def audit(issue=False):
    rows = [{"criterion_id": p["id"], "issues": []} for p in draft()["parents"]]
    if issue:
        rows[1]["issues"] = [{"kind": "STRENGTHENED_REQUIREMENT", "atom_ids": ["T001-CP02-P02.a1"],
            "source_quote": "Press R", "explanation": "Atom adds an unsupported 200ms deadline.",
            "counterexample": "Reset succeeds after 250ms; prompt has no deadline."}]
    return {"checked_original_ids": ["attack", "reset"],
            "checked_parent_ids": [p["id"] for p in draft()["parents"]],
            "issues": [], "semantic_audit": {"rubrics": rows}}


def worker(candidate=None, findings=None):
    async def model(work, prompt, name, *args, **kwargs):
        assert kwargs == {"data_only": True}
        payload = json.loads((work / "request.json").read_text())
        assert "evidence" not in payload and "evidence_archive" not in payload
        return copy.deepcopy((candidate or draft()) if name == "direct-authoring" else (findings or audit()))
    return model


def test_direct_authoring_corrects_old_basis_and_exports_compatible_new_weighted_table(tmp_path):
    source = request()
    before = copy.deepcopy(source)
    artifact = asyncio.run(author_atomic_rubrics(source, tmp_path / "run", task_id="T001", model_call=worker()))
    spec = json.loads((tmp_path / "run/detailed_rubrics.json").read_text())
    exported = json.loads((tmp_path / "run/request.json").read_text())
    assert validate_rubric_specification(spec)["input"] == exported
    assert source == before
    assert exported["task_prompt"] == source["task_prompt"] and exported["history"] == source["history"]
    assert exported["rubrics"][0]["text"] == "Judge at full extension."
    assert [r["weight"] for r in exported["rubrics"]] == [1.0, 1.0]
    assert artifact["status"] == "AUDITED_SPECIFICATION_ONLY"
    assert artifact["assurance_mode"] == "advisory_audit" and "semantic_review" not in spec
    assert artifact["readiness"]["semantic_audit_performed"] is True
    assert artifact["readiness"]["native_calibrated"] is False
    assert artifact["readiness"]["formal_ranking_ready"] is False
    assert artifact["specification_sha256"] == specification_hash(spec)
    assert fingerprint({k: v for k, v in artifact.items() if k != "authoring_sha256"}) == artifact["authoring_sha256"]
    assert (tmp_path / "run/attempt-01/audit/prompt.txt").is_file()
    with pytest.raises(FileExistsError):
        asyncio.run(author_atomic_rubrics(source, tmp_path / "run", task_id="T001", model_call=worker()))


def test_advisory_findings_are_published_honestly_without_approval_veto(tmp_path):
    candidate = draft()
    candidate["detailed_rubrics"]["rubrics"][1]["atoms"][0]["contract"]["expected"] += " Within 200ms."
    artifact = asyncio.run(author_atomic_rubrics(request(), tmp_path / "run", task_id="T001",
        model_call=worker(candidate, audit(True)), max_attempts=1))
    spec = json.loads((tmp_path / "run/detailed_rubrics.json").read_text())
    assert artifact["readiness"]["open_semantic_findings"] == 1
    assert spec["semantic_audit"]["rubrics"][1]["issues"][0]["kind"] == "STRENGTHENED_REQUIREMENT"
    assert "approved" not in spec["joint_audit"] and "semantic_review" not in spec
    assert validate_rubric_specification(spec)
    # The same issues are still a hard rejection in the unchanged legacy protocol.
    legacy = {**spec, "semantic_review": spec["semantic_audit"]}
    legacy.pop("assurance_mode")
    legacy.pop('authoring_source')
    legacy['authoring_protocol'] = 'direct_prompt_parent_atoms_v1'
    with pytest.raises(ValueError, match="unresolved semantic review"):
        validate_rubric_specification(legacy)
    forged = {**spec, "semantic_review": {"rubrics": []}}
    with pytest.raises(ValueError, match="must not claim"):
        validate_rubric_specification(forged)


def test_workspace_context_reaches_author_auditor_and_frozen_spec_and_survives_revision(tmp_path):
    package = tmp_path / 'candidate-name-private'
    package.mkdir()
    text = 'The vendor runtime is preinstalled; single HTML refers to game implementation.'
    (package / 'AGENTS.md').write_text(text)
    digest = hashlib.sha256(text.encode()).hexdigest()
    (package / 'rounds-and-scoring.json').write_text('{}')
    (package / 'manifest.json').write_text(json.dumps({'files': [{'path': 'AGENTS.md', 'sha256': digest}]}))
    references = [{'package_root': str(package), 'member': 'AGENTS.md', 'sha256': digest, 'quote': text}]
    observed = []

    async def model(work, prompt, name, *args, **kwargs):
        payload = json.loads((work / 'request.json').read_text())
        observed.append(payload['workspace_context'])
        assert str(package) not in json.dumps(payload)
        return draft() if name == 'direct-authoring' else audit()

    first = asyncio.run(author_atomic_rubrics(request(), tmp_path / 'first', task_id='T001',
        workspace_context=references, model_call=model))
    spec = json.loads((tmp_path / 'first/detailed_rubrics.json').read_text())
    assert observed == [first['workspace_context']] * 2
    assert spec['workspace_context'] == first['workspace_context']
    assert first['public_artifact_blind'] is True
    assert validate_rubric_specification(spec)
    second = asyncio.run(author_atomic_rubrics(request(), tmp_path / 'second', task_id='T001',
        revise_from=tmp_path / 'first/authoring.json', model_call=model))
    assert second['workspace_context'] == first['workspace_context']
    assert 'workspace_context_change' not in second['revised_from']
    with pytest.raises(ValueError, match='reused draft'):
        asyncio.run(author_atomic_rubrics(request(), tmp_path / 'lost-context', task_id='T001',
            reuse_draft=tmp_path / 'first/attempt-01/author/response.json', model_call=model))


def test_adding_verified_workspace_context_to_old_draft_records_changed_basis(tmp_path):
    first = asyncio.run(author_atomic_rubrics(request(), tmp_path / 'first', task_id='T001', model_call=worker()))
    assert 'workspace_context' not in first
    package = tmp_path / 'archive'
    package.mkdir()
    text = 'Preinstalled runtime may be used.'
    (package / 'AGENTS.md').write_text(text)
    digest = hashlib.sha256(text.encode()).hexdigest()
    (package / 'export-manifest.json').write_text(json.dumps({'files': [{'path': 'AGENTS.md', 'sha256': digest}]}))
    references = [{'package_root': str(package), 'member': 'AGENTS.md', 'sha256': digest, 'quote': text}]
    second = asyncio.run(author_atomic_rubrics(request(), tmp_path / 'second', task_id='T001',
        workspace_context=references, revise_from=tmp_path / 'first/authoring.json', model_call=worker()))
    assert second['revised_from']['workspace_context_change']['previous_sha256'] == fingerprint(None)
    assert second['revised_from']['workspace_context_change']['current_sha256'] == fingerprint(second['workspace_context'])
    assert second['specification_sha256'] != first['specification_sha256']


def test_bounded_revision_gets_actual_fresh_audit_after_a_changed_draft(tmp_path):
    calls = []
    bad = draft()
    bad["detailed_rubrics"]["rubrics"][1]["atoms"][0]["contract"]["expected"] += " Within 200ms."
    async def model(work, prompt, name, *args, **kwargs):
        calls.append(name)
        payload = json.loads((work / "request.json").read_text())
        if name == "direct-authoring":
            if len(calls) == 1:
                return bad
            assert payload["previous_candidate"] == bad
            assert payload["review_feedback"][0]["audit"]["semantic_audit"]["rubrics"][1]["issues"]
            return draft()
        assert "review_feedback" not in payload and "previous_candidate" not in payload
        return audit(len(calls) == 2)
    artifact = asyncio.run(author_atomic_rubrics(request(), tmp_path / "run", task_id="T001", model_call=model))
    assert calls == ["direct-authoring", "direct-review"] * 2
    assert artifact["selected_attempt"] == 2 and artifact["readiness"]["open_semantic_findings"] == 0


def test_identical_draft_does_not_reroll_audit_but_preserves_real_open_findings(tmp_path):
    calls = []
    async def model(work, prompt, name, *args, **kwargs):
        calls.append(name)
        return draft() if name == "direct-authoring" else audit(True)
    artifact = asyncio.run(author_atomic_rubrics(request(), tmp_path / "run", task_id="T001", model_call=model))
    assert calls == ["direct-authoring", "direct-review", "direct-authoring"]
    assert artifact["selected_attempt"] == 1 and artifact["readiness"]["open_semantic_findings"] == 1


@pytest.mark.parametrize("defect", ["old_omitted", "audit_quote", "future_ref", "mapping", "reused_id",
    "duplicate_parent", "weight", "coverage_quote", "coverage_scope", "coverage_omit", "atom_quote", "video_only", "source_as_supported"])
def test_structural_or_provenance_errors_remain_hard(defect):
    candidate = draft()
    parent = candidate["parents"][0]
    atom = candidate["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    if defect == "old_omitted": candidate["original_audit"].pop()
    elif defect == "audit_quote": candidate["original_audit"][0]["findings"][0]["rubric_quote"] = "Invented"
    elif defect == "future_ref": parent["prompt_refs"][0]["checkpoint"] = 3
    elif defect == "mapping": parent["original_parent_ids"] = ["unknown"]
    elif defect == "reused_id": parent["id"] = "attack"
    elif defect == "duplicate_parent": candidate["parents"].append(copy.deepcopy(parent))
    elif defect == "weight": candidate["detailed_rubrics"]["rubrics"][0]["weight"] = 4
    elif defect == "coverage_quote": candidate["coverage"][0]["source_quote"] = "Invented"
    elif defect == "coverage_scope": candidate["coverage"][0]["checkpoint"] = 1
    elif defect == "coverage_omit": candidate["coverage"].pop()
    elif defect == "atom_quote": atom["source_refs"][0]["quote"] = "Invented"
    elif defect == "video_only": atom.update(dimension="VISUAL"); atom["contract"]["evidence"] = [{"kind": "video", "requirement": "Raw video unavailable to judge"}]
    else: parent["testability"]["channels"] = ["source"]
    with pytest.raises(ValueError):
        validate_direct_draft(candidate, request(), Capabilities())


def test_unresolved_measurement_is_retained_and_not_a_native_pass(tmp_path):
    candidate = draft()
    row = candidate["detailed_rubrics"]["rubrics"][0]
    row.update(requirements=[], atoms=[], unresolved=[{"source_quote": row["original_text"], "reason": "No complete event history in declared capabilities"}])
    candidate["parents"][0]["testability"].update(status="capability_gap", coverage="continuous_state")
    candidate["coverage"][0].update(disposition="unresolved", reason="Need actual continuous history")
    artifact = asyncio.run(author_atomic_rubrics(request(), tmp_path / "run", task_id="T001", model_call=worker(candidate)))
    assert artifact["readiness"]["unresolved_parent_ids"] == [row["criterion_id"]]
    assert artifact["readiness"]["unresolved_prompt_requirements"] == 1
    spec = json.loads((tmp_path / "run/detailed_rubrics.json").read_text())
    assert validate_rubric_specification(spec)["detailed_rubrics"]["rubrics"][0]["unresolved"]


@pytest.mark.parametrize("defect", ["issue_quote", "unknown_atom", "audit_scope", "changed_mirror", "approval_field", "unknown_mode"])
def test_advisory_mode_does_not_bypass_issue_provenance_or_scope(tmp_path, defect):
    asyncio.run(author_atomic_rubrics(request(), tmp_path / "run", task_id="T001",
        model_call=worker(findings=audit(True)), max_attempts=1))
    spec = json.loads((tmp_path / "run/detailed_rubrics.json").read_text())
    issue = spec["joint_audit"]["semantic_audit"]["rubrics"][1]["issues"][0]
    if defect == "issue_quote": issue["source_quote"] = "Invented quote"
    elif defect == "unknown_atom": issue["atom_ids"] = ["invented.atom"]
    elif defect == "audit_scope": spec["joint_audit"]["checked_parent_ids"].pop()
    elif defect == "changed_mirror": spec["semantic_audit"]["rubrics"][1]["issues"] = []
    elif defect == "approval_field": spec["joint_audit"]["approved"] = True
    else: spec["assurance_mode"] = "unchecked"
    if defect in {"issue_quote", "unknown_atom"}:
        spec["semantic_audit"] = copy.deepcopy(spec["joint_audit"]["semantic_audit"])
    with pytest.raises(ValueError):
        validate_rubric_specification(spec)


def test_optional_artifacts_are_archived_but_absent_from_all_public_calls(tmp_path):
    text = "Private candidate product, never public normative input"
    sample = {"id": "e1", "candidate": "A01", "checkpoint": 2, "kind": "source", "content": text,
              "sha256": hashlib.sha256(text.encode()).hexdigest(), "image_file": None, "scope": "One product excerpt"}
    async def model(work, prompt, name, *args, **kwargs):
        material = (work / "request.json").read_text()
        assert text not in material and "evidence" not in json.loads(material)
        return draft() if name == "direct-authoring" else audit()
    artifact = asyncio.run(author_atomic_rubrics(request(), tmp_path / "run", task_id="T001", evidence=[sample], model_call=model))
    assert artifact["public_artifact_blind"] is True and artifact["hidden_status"] == "NOT_GENERATED"
    archived = json.loads((tmp_path / "run/evidence-archive.json").read_text())
    assert archived["used_for_public_generation"] is False and archived["evidence"][0]["content"] == text
    sample["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="SHA256"):
        asyncio.run(author_atomic_rubrics(request(), tmp_path / "bad", task_id="T001", evidence=[sample], model_call=model))


def test_model_mutation_cannot_publish_frozen_input(tmp_path):
    async def model(work, *args, **kwargs):
        (work / "request.json").write_text("{}")
        return draft()
    with pytest.raises(ValueError, match="frozen direct-authoring call input changed"):
        asyncio.run(author_atomic_rubrics(request(), tmp_path / "run", task_id="T001", model_call=model, max_attempts=1))
    assert not (tmp_path / "run/detailed_rubrics.json").exists()


def test_unaudited_or_incomplete_audit_is_not_fabricated_as_completed(tmp_path):
    bad = audit()
    bad["checked_original_ids"].pop()
    with pytest.raises(ValueError, match="every old parent"):
        asyncio.run(author_atomic_rubrics(request(), tmp_path / "run", task_id="T001", model_call=worker(findings=bad), max_attempts=1))
    assert not (tmp_path / "run/authoring.json").exists()


def test_later_malformed_repair_keeps_last_structural_actually_audited_draft(tmp_path):
    calls = []
    async def model(work, prompt, name, *args, **kwargs):
        calls.append(name)
        if name == "direct-review": return audit(True)
        if len(calls) == 1: return draft()
        bad = draft(); bad["coverage"][0]["source_quote"] = "invented"
        return bad
    artifact = asyncio.run(author_atomic_rubrics(request(), tmp_path / "run", task_id="T001", model_call=model))
    assert artifact["attempts"] == 2 and artifact["selected_attempt"] == 1
    assert artifact["draft"]["coverage"][0]["source_quote"] != "invented"
    assert artifact["readiness"]["open_semantic_findings"] == 1


def test_transport_timeout_does_not_discard_already_audited_draft(tmp_path):
    calls = []
    async def model(work, prompt, name, *args, **kwargs):
        calls.append(name)
        if name == 'direct-review': return audit(True)
        if len(calls) == 1: return draft()
        raise TimeoutError('model transport timed out')
    artifact = asyncio.run(author_atomic_rubrics(request(), tmp_path / 'run', task_id='T001',
        model_call=model, max_attempts=3))
    assert calls == ['direct-authoring', 'direct-review', 'direct-authoring']
    assert artifact['selected_attempt'] == 1
    assert artifact['revision_diagnostics'][-1]['error'] == 'model transport timed out'


def test_malformed_transport_json_is_repairable_within_budget(tmp_path):
    from app.services.scene_harness import InvalidAttempt
    calls = []
    async def model(work, prompt, name, *args, **kwargs):
        calls.append(name)
        if len(calls) == 1: raise InvalidAttempt('non-JSON response')
        return audit() if name == 'direct-review' else draft()
    artifact = asyncio.run(author_atomic_rubrics(request(), tmp_path / 'run', task_id='T001',
        model_call=model, max_attempts=2))
    assert artifact['selected_attempt'] == 2
    assert calls == ['direct-authoring', 'direct-authoring', 'direct-review']


def test_legacy_decomposition_resume_refuses_advisory_mode_explicitly(tmp_path):
    asyncio.run(author_atomic_rubrics(request(), tmp_path / "run", task_id="T001", model_call=worker()))
    spec = json.loads((tmp_path / "run/detailed_rubrics.json").read_text())
    with pytest.raises(ValueError, match="Legacy decomposition resume"):
        asyncio.run(decompose_rubrics(spec["input"], tmp_path / "resume", harness_id="codex+gpt-6-astra", resume_specification=spec))


@pytest.mark.parametrize('selected_harness', [None, 'codex+gpt-6.1-sol'])
def test_cli_passes_actual_input_and_model_and_budget(tmp_path, monkeypatch, capsys, selected_harness):
    namespace = runpy.run_path(str(Path(__file__).parents[1] / "scripts/author_atomic_rubrics.py"))
    path = tmp_path / "CP02.json"; path.write_text(json.dumps(request()))
    async def fake(payload, destination, **kwargs):
        assert payload == request() and kwargs["task_id"] == "T001"
        assert kwargs["harness_id"] == (selected_harness or "codex+gpt-6-astra")
        assert kwargs["max_attempts"] == 1
        return {"status": "AUDITED_SPECIFICATION_ONLY", "readiness": {"formal_ranking_ready": False}, "hidden_status": "NOT_GENERATED", "public_artifact_blind": True}
    namespace["main"].__globals__["author_atomic_rubrics"] = fake
    argv = ["author_atomic_rubrics.py", "--task-id", "T001", "--input", str(path), "--output", str(tmp_path / "new"), "--max-attempts", "1"]
    if selected_harness is not None:
        argv.extend(['--harness', selected_harness])
    monkeypatch.setattr(sys, "argv", argv)
    namespace["main"]()
    assert json.loads(capsys.readouterr().out)["public_artifact_blind"] is True


def test_prompts_state_or_and_evidence_boundaries_without_approval_veto():
    assert "OR" in AUTHOR_PROMPT and "最小充分证据" in AUTHOR_PROMPT
    assert "不能伪装" in AUTHOR_PROMPT and "期限" in AUTHOR_PROMPT
    assert "不作批准/拒绝" in REVIEW_PROMPT


@pytest.mark.parametrize('prompt', [AUTHOR_PROMPT, REVIEW_PROMPT], ids=['author', 'reviewer'])
def test_numeric_examples_and_implementation_choices_do_not_create_scoring_obligations(prompt):
    assert '规则参数/边界、题面算例、代表操作目标' in prompt
    assert '实际δ=+0.208333 s' in prompt and 'δ>+0.05 s' in prompt
    assert '50%→45 m/s' in prompt and '±0.05 s' in prompt
    assert '完整实际分支与原生运动联合核验' in prompt
    assert '两个实现都满足全部明确要求' in prompt
    assert '评估范围内的真实缺通道' in prompt


def test_unresolved_can_quote_actual_prompt_without_becoming_new_atom_authority(tmp_path):
    candidate = draft()
    quote = request()['history'][0]['task_prompt']
    candidate['detailed_rubrics']['rubrics'][0]['unresolved'] = [
        {'source_quote': quote, 'reason': 'Historical applicability needs diagnosis'}]
    artifact = asyncio.run(author_atomic_rubrics(request(), tmp_path / 'run', task_id='T001',
        model_call=worker(candidate=candidate), max_attempts=1))
    spec = json.loads((tmp_path / 'run/detailed_rubrics.json').read_text())
    assert validate_rubric_specification(spec)
    from app.services.rubric_decomposition.schema import DecompositionRequest, DetailedRubrics
    with pytest.raises(ValueError, match='unresolved requirement quote'):
        DetailedRubrics.model_validate(spec['detailed_rubrics']).validate_against(
            DecompositionRequest.model_validate(spec['input']))
    candidate['detailed_rubrics']['rubrics'][0]['unresolved'][0]['source_quote'] = 'invented missing source'
    with pytest.raises(ValueError, match='unresolved requirement quote'):
        validate_direct_draft(candidate, request(), Capabilities())
    assert artifact['readiness']['unresolved_parent_ids']


def test_reuse_generation_is_context_bound_and_gets_fresh_audit(tmp_path):
    asyncio.run(author_atomic_rubrics(request(), tmp_path / 'first', task_id='T001', model_call=worker()))
    prior = tmp_path / 'first/attempt-01/author/response.json'
    calls = []
    async def audit_only(work, prompt, name, *args, **kwargs):
        calls.append(name)
        assert name == 'direct-review'
        return audit()
    result = asyncio.run(author_atomic_rubrics(request(), tmp_path / 'second', task_id='T001',
        model_call=audit_only, max_attempts=1, reuse_draft=prior))
    assert calls == ['direct-review']
    assert result['reused_generation']['sha256'] == hashlib.sha256(prior.read_bytes()).hexdigest()
    changed = request()
    changed['task_prompt'] += ' New requirement.'
    with pytest.raises(ValueError, match='reused draft task'):
        asyncio.run(author_atomic_rubrics(changed, tmp_path / 'third', task_id='T001',
            model_call=audit_only, max_attempts=1, reuse_draft=prior))
    assert calls == ['direct-review']


def test_revision_consumes_bound_real_feedback_and_records_artifact_exposure(tmp_path):
    prior = asyncio.run(author_atomic_rubrics(request(), tmp_path / 'first', task_id='T001',
        model_call=worker(findings=audit(True)), max_attempts=1))
    report = {'status': 'CALIBRATION_REPORT', 'source_specification_sha256': prior['specification_sha256'],
        'source_unchanged': True, 'evaluator_unchanged': True,
        'selected_parent_ids': ['T001-CP02-P02'], 'measurement_feedback': {'findings': [
            {'status': 'UNKNOWN', 'route': 'evaluator_adapter', 'reason': 'Missing input edge timestamps'}]},
        'results': [{'criterion_id': 'T001-CP02-P02', 'evidence_type': 'undiscover'}]}
    calls = []
    async def model(work, prompt, name, *args, **kwargs):
        calls.append(name)
        payload = json.loads((work / 'request.json').read_text())
        assert payload['calibration_feedback'][0]['report_sha256'] == fingerprint(report)
        if name == 'direct-authoring':
            assert payload['previous_candidate'] == prior['draft']
            assert payload['review_feedback'][0]['prior_audit'] == prior['independent_audit']
        return draft() if name == 'direct-authoring' else audit()
    revised = asyncio.run(author_atomic_rubrics(request(), tmp_path / 'second', task_id='T001',
        revise_from=tmp_path / 'first/authoring.json', calibration_reports=[report],
        model_call=model, max_attempts=1))
    assert calls == ['direct-authoring', 'direct-review']
    assert revised['public_artifact_blind'] is False
    # Exposure remains explicit across a later revision without a new report.
    async def inherited_model(work, prompt, name, *args, **kwargs):
        context = json.loads((work / 'request.json').read_text())
        history = context['calibration_history']
        assert len(history) == 1
        assert history[0]['report_sha256'] == fingerprint(report)
        assert history[0]['source_specification_sha256'] == prior['specification_sha256']
        assert history[0]['native_results'] == report['results']
        assert history[0]['observed_in_authoring_sha256'] == revised['authoring_sha256']
        return draft() if name == 'direct-authoring' else audit()
    again = asyncio.run(author_atomic_rubrics(request(), tmp_path / 'third', task_id='T001',
        revise_from=tmp_path / 'second/authoring.json', model_call=inherited_model, max_attempts=1))
    assert again['public_artifact_blind'] is False
    # A further revision preserves one copy with the original source binding.
    asyncio.run(author_atomic_rubrics(request(), tmp_path / 'fourth', task_id='T001',
        revise_from=tmp_path / 'third/authoring.json', model_call=inherited_model, max_attempts=1))
    # Simulate an old, valid revision that omitted inherited context. Recover
    # observations through its pinned ancestor, never candidate prose.
    legacy_context_path = tmp_path / 'third/attempt-01/audit/request.json'
    legacy_context = json.loads(legacy_context_path.read_text())
    legacy_context.pop('calibration_history')
    legacy_context_path.write_text(json.dumps(legacy_context))
    restored_context = {k: v for k, v in legacy_context.items() if k not in {'candidate', 'generated_request'}}
    legacy = json.loads((tmp_path / 'third/authoring.json').read_text())
    legacy['context_sha256'] = fingerprint(restored_context)
    legacy.pop('authoring_sha256')
    legacy['authoring_sha256'] = fingerprint(legacy)
    (tmp_path / 'third/authoring.json').write_text(json.dumps(legacy))
    asyncio.run(author_atomic_rubrics(request(), tmp_path / 'legacy-recovery', task_id='T001',
        revise_from=tmp_path / 'third/authoring.json', model_call=inherited_model, max_attempts=1))
    empty_report = {**report, 'results': [
        {'criterion_id': 'T001-CP02-P02', 'evidence_type': 'spec_unavailable'}]}
    with pytest.raises(ValueError, match='contains no native results'):
        asyncio.run(author_atomic_rubrics(request(), tmp_path / 'infra-only', task_id='T001',
            revise_from=tmp_path / 'first/authoring.json', calibration_reports=[empty_report], model_call=model))
    assert calls == ['direct-authoring', 'direct-review']
    with pytest.raises(ValueError, match='provenance'):
        asyncio.run(author_atomic_rubrics(request(), tmp_path / 'reuse', task_id='T001',
            reuse_draft=tmp_path / 'second/attempt-01/author/response.json', model_call=worker()))
    report['source_specification_sha256'] = '0' * 64
    with pytest.raises(ValueError, match='unchanged prior specification'):
        asyncio.run(author_atomic_rubrics(request(), tmp_path / 'wrong', task_id='T001',
            revise_from=tmp_path / 'first/authoring.json', calibration_reports=[report], model_call=model))
    assert calls == ['direct-authoring', 'direct-review']


def test_revision_rejects_changed_prior_observation_context_before_model_call(tmp_path):
    prior = asyncio.run(author_atomic_rubrics(request(), tmp_path / 'first', task_id='T001',
        model_call=worker(), max_attempts=1))
    path = tmp_path / f"first/attempt-{prior['selected_attempt']:02d}/audit/request.json"
    context = json.loads(path.read_text())
    context['calibration_history'] = [{'report_sha256': 'invented'}]
    path.write_text(json.dumps(context))
    async def forbidden(*args, **kwargs):
        pytest.fail('changed prior evidence must be rejected locally')
    with pytest.raises(ValueError, match='prior calibration context fingerprint mismatch'):
        asyncio.run(author_atomic_rubrics(request(), tmp_path / 'second', task_id='T001',
            revise_from=tmp_path / 'first/authoring.json', model_call=forbidden))


def test_export_preserves_verifiable_authoring_source_and_partial_calibration(tmp_path):
    from app.services.rubric_design.direct_calibration import select_parent

    artifact = asyncio.run(author_atomic_rubrics(request(), tmp_path / 'run', task_id='T001',
        model_call=worker(), max_attempts=1))
    spec = json.loads((tmp_path / 'run/detailed_rubrics.json').read_text())
    source = spec['authoring_source']
    assert source['original_request'] == request()
    assert source['capabilities'] == artifact['capabilities']
    for key in ('checkpoint', 'parents', 'original_audit', 'coverage'):
        assert source[key] == artifact['draft'][key]
    assert validate_rubric_specification(spec) == spec
    subset = select_parent(spec, 'T001-CP02-P02')
    assert subset['authoring_source'] == source
    assert validate_rubric_specification(subset) == subset


@pytest.mark.parametrize('defect', ['old_scope', 'original_request', 'parent_mapping',
    'parent_quote', 'coverage', 'missing_source'])
def test_exported_authoring_source_is_checked(tmp_path, defect):
    asyncio.run(author_atomic_rubrics(request(), tmp_path / 'run', task_id='T001',
        model_call=worker(), max_attempts=1))
    spec = json.loads((tmp_path / 'run/detailed_rubrics.json').read_text())
    if defect == 'old_scope':
        spec['joint_audit']['checked_original_ids'] = []
    elif defect == 'original_request':
        spec['authoring_source']['original_request']['task_prompt'] += ' Extra requirement.'
    elif defect == 'parent_mapping':
        spec['authoring_source']['parents'][0]['original_parent_ids'] = ['invented']
    elif defect == 'parent_quote':
        spec['authoring_source']['parents'][0]['prompt_refs'][0]['quote'] = 'invented'
    elif defect == 'coverage':
        spec['authoring_source']['coverage'].pop()
    else:
        spec.pop('authoring_source')
    with pytest.raises(ValueError):
        validate_rubric_specification(spec)


def test_legacy_advisory_spec_is_not_rewritten_to_invent_authoring_source(tmp_path):
    asyncio.run(author_atomic_rubrics(request(), tmp_path / 'run', task_id='T001',
        model_call=worker(), max_attempts=1))
    spec = json.loads((tmp_path / 'run/detailed_rubrics.json').read_text())
    spec.pop('authoring_source', None)
    spec['authoring_protocol'] = 'direct_prompt_parent_atoms_v1'
    before = copy.deepcopy(spec)
    digest = specification_hash(spec)
    assert validate_rubric_specification(spec) == before
    assert specification_hash(validate_rubric_specification(spec)) == digest


@pytest.mark.parametrize('common,routes,supported,has_gap', [
    (['source'], [], ['state'], True),
    (['state'], [['source'], ['event']], ['state', 'event'], False),
    (['state'], [['source'], ['geometry']], ['state'], True),
    (['source'], [['state']], ['state'], True),
])
def test_atomic_evidence_capability_gap_cannot_hide_behind_parent_claim(common, routes, supported, has_gap):
    candidate = draft()
    contract = candidate['detailed_rubrics']['rubrics'][0]['atoms'][0]['contract']
    evidence = lambda kinds: [{'kind': kind, 'requirement': 'Required actual evidence'} for kind in kinds]
    contract['evidence'] = evidence(common)
    contract['evidence_any_of'] = [evidence(route) for route in routes]
    capabilities = Capabilities(channels=supported)
    if has_gap:
        with pytest.raises(ValueError, match='capability_gap'):
            validate_direct_draft(candidate, request(), capabilities)
        candidate['parents'][0]['testability'].update(status='capability_gap',
            reason='The atomic contract requires evidence outside the supplied capabilities.')
    validated, _ = validate_direct_draft(candidate, request(), capabilities)
    assert validated.detailed_rubrics.rubrics[0].atoms[0].contract.evidence[0].kind == common[0]


def test_export_rechecks_actual_atomic_capabilities(tmp_path):
    candidate = draft()
    candidate['detailed_rubrics']['rubrics'][0]['atoms'][0]['contract']['evidence'] = [
        {'kind': 'source', 'requirement': 'Original implementation'}]
    asyncio.run(author_atomic_rubrics(request(), tmp_path / 'run', task_id='T001',
        capabilities={'channels': ['state', 'source']}, model_call=worker(candidate), max_attempts=1))
    spec = json.loads((tmp_path / 'run/detailed_rubrics.json').read_text())
    spec['authoring_source']['capabilities']['channels'] = ['state']
    with pytest.raises(ValueError, match='capability_gap'):
        validate_rubric_specification(spec)


def test_actual_atomic_capability_gap_is_exported_without_deleting_the_atom(tmp_path):
    candidate = draft()
    candidate['detailed_rubrics']['rubrics'][0]['atoms'][0]['contract']['evidence'] = [
        {'kind': 'source', 'requirement': 'Original implementation'}]
    candidate['parents'][0]['testability'].update(status='capability_gap',
        reason='Original source is required by the atom but unavailable in capabilities.')
    artifact = asyncio.run(author_atomic_rubrics(request(), tmp_path / 'run', task_id='T001',
        capabilities={'channels': ['state']}, model_call=worker(candidate), max_attempts=1))
    assert artifact['readiness']['capability_gap_parent_ids'] == ['T001-CP02-P01']
    spec = json.loads((tmp_path / 'run/detailed_rubrics.json').read_text())
    assert spec['detailed_rubrics'] == candidate['detailed_rubrics']
    assert validate_rubric_specification(spec)


@pytest.mark.parametrize('partial', [False, True])
@pytest.mark.parametrize('image_in_route', [False, True])
def test_v2_export_rechecks_visual_common_image_without_changing_v1_loading(tmp_path, partial, image_in_route):
    from app.services.rubric_design.direct_calibration import select_parent

    candidate = draft()
    atom = candidate['detailed_rubrics']['rubrics'][0]['atoms'][0]
    atom['dimension'] = 'VISUAL'
    atom['contract']['evidence'] = [{'kind': 'image', 'requirement': 'Actual rendered result'}]
    asyncio.run(author_atomic_rubrics(request(), tmp_path / 'run', task_id='T001',
        model_call=worker(candidate), max_attempts=1))
    spec = json.loads((tmp_path / 'run/detailed_rubrics.json').read_text())
    if partial:
        spec = select_parent(spec, 'T001-CP02-P01')
    contract = spec['detailed_rubrics']['rubrics'][0]['atoms'][0]['contract']
    contract['evidence'] = [{'kind': 'video', 'requirement': 'Archived video'}]
    if image_in_route:
        contract['evidence_any_of'] = [[{'kind': 'image', 'requirement': 'Alternative rendered result'}]]
    atom['contract'] = copy.deepcopy(contract)
    with pytest.raises(ValueError, match='image is required'):
        validate_direct_draft(candidate, request(), Capabilities())
    with pytest.raises(ValueError, match='image is required'):
        validate_rubric_specification(spec)

    legacy = copy.deepcopy(spec)
    legacy.pop('authoring_source')
    legacy['authoring_protocol'] = 'direct_prompt_parent_atoms_v1'
    assert validate_rubric_specification(legacy) == legacy
    assert specification_hash(validate_rubric_specification(legacy)) == specification_hash(legacy)

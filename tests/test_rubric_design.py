import asyncio
import copy
import hashlib
import json

import pytest

from app.services.rubric_design.schema import (DesignRequest, HiddenDraft, PublicDraft,
    validate_hidden, validate_public)
from app.services.rubric_design.service import apply_public_revision, calibration_request, design_rubrics, fingerprint, score_tracks, validate_design_input
from app.services.rubric_design.report import audit_summary, report_design
from scripts.prepare_rubric_design import prepare


def request():
    return DesignRequest.model_validate({"task_id": "mouse", "rounds": [
        {"checkpoint": 1, "task_prompt": "A mouse runs forward. Space jumps.",
         "original_rubrics": [{"id": "C1", "text": "The mouse must run backwards.", "weight": 2}]},
        {"checkpoint": 2, "task_prompt": "Collect coins. Keep jumping."}],
        "expected_candidates": [f"A{i:02d}" for i in range(1, 6)],
        "evidence": [{"id": f"E{i}", "candidate": f"A{i:02d}", "checkpoint": 2,
            "kind": "observation", "sha256": "a" * 64,
            "content": "Rendered mouse orientation needs checking.", "scope": "final ready image description"}
            for i in range(1, 6)]})


def make_testability():
    return {"trigger": "Native game input", "expected": "Requested behavior occurs",
            "channels": ["image"], "coverage": "event", "status": "testable",
            "reason": "Native input and rendered images are available", "tolerance": None}


def public_draft():
    rows, coverage = [], []
    for cid, cp, quote in [("P1", 1, "A mouse runs forward."), ("P2", 1, "Space jumps."),
                           ("P3", 2, "Collect coins."), ("P4", 2, "Keep jumping.")]:
        rows.append({"id": cid, "checkpoint": cp, "text": quote, "observable": quote,
            "prompt_refs": [{"checkpoint": cp, "quote": quote}], "testability": make_testability()})
        coverage.append({"checkpoint": cp, "source_quote": quote, "property": quote,
            "rubric_ids": [cid], "disposition": "covered", "reason": "Explicit prompt behavior"})
    return {"public_rubrics": rows, "coverage": coverage, "original_audit": [{"checkpoint": 1,
        "criterion_id": "C1", "disposition": "block", "findings": [{"kind": "PROMPT_CONFLICT",
        "rubric_quote": "must run backwards", "prompt_refs": [{"checkpoint": 1, "quote": "runs forward"}],
        "explanation": "Forward and backward requirements conflict.", "suggested_action": "Use the actual task prompt."}]}]}


def public_revision(base=None):
    base = base or public_draft()
    changed = copy.deepcopy(base["public_rubrics"][0])
    changed["observable"] = "Mouse position after native forward input"
    return {"base_sha256": fingerprint(base), "original_audit": [], "public_upserts": [changed],
        "remove_public_ids": [], "coverage_upserts": [], "remove_coverage": []}


@pytest.mark.parametrize("defect", [None, "wrong_base", "unknown_remove", "duplicate_edit", "no_change"])
def test_targeted_public_revision_preserves_untouched_requirements_and_exact_base(defect):
    base = public_draft()
    edit = public_revision(base)
    if defect == "wrong_base":
        edit["base_sha256"] = "0" * 64
    elif defect == "unknown_remove":
        edit["remove_public_ids"] = ["invented"]
    elif defect == "duplicate_edit":
        edit["public_upserts"] *= 2
    elif defect == "no_change":
        edit["public_upserts"] = []
    if defect:
        with pytest.raises(ValueError, match="public revision"):
            apply_public_revision(base, edit)
    else:
        result = apply_public_revision(base, edit)
        validate_public(result, request())
        assert result.public_rubrics[0].observable == edit["public_upserts"][0]["observable"]
        assert result.model_dump()["public_rubrics"][1:] == base["public_rubrics"][1:]
        assert result.model_dump()["original_audit"] == base["original_audit"]
        assert result.model_dump()["coverage"] == base["coverage"]
        assert base == public_draft()


def hidden_draft():
    return {"hidden_rubrics": [{"id": "H1", "checkpoint": 2, "origin_checkpoint": 1,
        "text": "During normal forward running, mouse body orientation is coherent with travel.",
        "observable": "body orientation relative to travel", "basis": "commonsense",
        "normative_reason": "Forward running should look anatomically coherent.",
        "prompt_refs": [{"checkpoint": 1, "quote": "A mouse runs forward."}], "evidence_ids": ["E1"],
        "valid_alternative": "Intentional backward motion and strafing are allowed.",
        "distinction_from_public": "Movement direction and body facing are separate properties.",
        "final_applicability": "The final task retains the mouse and running mechanic.",
        "testability": make_testability()}], "rejected_ideas": ["Do not demand a particular mouse mesh."]}


def approved(hidden=False):
    return {"approved": True, "issues": [], "checks":
        ["hidden_fairness", "testability", "no_duplicates", "final_applicability"] if hidden else
        ["original_audit", "public_coverage", "no_added_requirements", "testability", "no_duplicates"]}


def test_audit_report_separates_measurement_gaps_from_source_defects(tmp_path):
    req, public = request().model_dump(mode="json"), public_draft()
    for cid, kind, disposition in [("C2", "UNSUPPORTED_EVIDENCE", "revise"),
                                    ("C3", "ADDED_CONSTRAINT", "revise"), ("C4", None, "keep")]:
        req["rounds"][0]["original_rubrics"].append({"id": cid, "text": "Space jumps.", "weight": 1})
        public["original_audit"].append({"checkpoint": 1, "criterion_id": cid, "disposition": disposition,
            "findings": [] if kind is None else [{"kind": kind, "rubric_quote": "Space jumps.",
                "prompt_refs": [{"checkpoint": 1, "quote": "Space jumps."}],
                "explanation": "Reviewed finding", "suggested_action": "Retain the actual prompt requirement"}]})
    async def model(work, *args, **kwargs):
        return public if work.name == "public" else (hidden_draft() if work.name == "hidden" else approved(work.name == "hidden-review"))
    design = asyncio.run(design_rubrics(req, tmp_path / "source", model_call=model))
    summary = audit_summary(design, req)
    assert summary["buckets"] == {"kept": 1, "source_conflict": 1, "measurement_only": 1, "other_revision_or_note": 1}
    assert summary["original_count"] == 4
    assert summary["formal_ranking_ready"] is False
    assert summary["parents"][0]["original_text"] == req["rounds"][0]["original_rubrics"][0]["text"]
    assert summary["parents"][0]["findings"][0]["prompt_refs"] == public["original_audit"][0]["findings"][0]["prompt_refs"]


@pytest.mark.parametrize("defect", [None, "input", "design", "review", "export"])
def test_reexport_preserves_conditional_deduplication_without_reauthoring_or_mutating_source(tmp_path, defect):
    hidden = hidden_draft()
    hidden["hidden_rubrics"][0]["distinction_from_public"] = (
        "Only fail this hidden item if movement is correct but the added tutorial is wrong. "
        "The same gameplay defect belongs to public and must not be counted twice.")
    async def model(work, *args, **kwargs):
        return public_draft() if work.name == "public" else (hidden if work.name == "hidden" else approved(work.name == "hidden-review"))
    source, output = tmp_path / "source", tmp_path / "migrated"
    design = asyncio.run(design_rubrics(request(), source, model_call=model))
    # Reproduce the legitimate old export: design review included the condition,
    # but its downstream request did not. Bind the old request as v1.3 did.
    cp2file = source / "decomposition-requests/CP02.json"
    old = json.loads(cp2file.read_text())
    old["rubrics"][-1]["text"] = hidden["hidden_rubrics"][0]["text"]
    cp2file.write_text(json.dumps(old))
    design["version"] = "1.3.0"
    design["decomposition_request_sha256"]["CP02.json"] = fingerprint(old)
    if defect == "review":
        design["independent_review"]["hidden"]["approved"] = False
    design["design_sha256"] = fingerprint({k: v for k, v in design.items() if k != "design_sha256"})
    if defect == "design":
        design["hidden_rubrics"][0]["valid_alternative"] = "Unreviewed new exception"
    (source / "design.json").write_text(json.dumps(design))
    if defect == "input":
        data = json.loads((source / "input.json").read_text())
        data["rounds"][0]["task_prompt"] += " New requirement."
        (source / "input.json").write_text(json.dumps(data))
    if defect == "export":
        cp2file.write_text(json.dumps({**old, "task_prompt": "Different task"}))
    before = {p.relative_to(source): p.read_bytes() for p in source.rglob("*.json")}
    if defect:
        with pytest.raises(ValueError):
            report_design(source, output, reexport=True)
        assert not output.exists()
        return
    report_design(source, tmp_path / "report-only")
    assert not (tmp_path / "report-only/design.json").exists()
    report_design(source, output, reexport=True)
    migrated = json.loads((output / "design.json").read_text())
    cp2 = json.loads((output / "decomposition-requests/CP02.json").read_text())
    selected, manifest = calibration_request(migrated, cp2, ["H1"])
    for field in ["observable", "distinction_from_public", "valid_alternative", "final_applicability"]:
        assert hidden["hidden_rubrics"][0][field] in selected["rubrics"][0]["text"]
    for key in ["original_audit", "public_rubrics", "hidden_rubrics", "coverage", "independent_review", "readiness"]:
        assert migrated[key] == design[key]
    assert migrated["export_migration"]["source_design_sha256"] == design["design_sha256"]
    assert migrated["export_migration"]["reviewed_fields_changed"] is False
    assert manifest["excluded_ids"] == ["P3", "P4"]
    with pytest.raises(ValueError, match="reviewed design export"):
        validate_design_input(migrated, old)
    with pytest.raises(FileExistsError):
        report_design(source, output, reexport=True)
    assert before == {p.relative_to(source): p.read_bytes() for p in source.rglob("*.json")}


@pytest.mark.parametrize("defect", ["omitted_audit", "false_quote", "future", "unbound_coverage",
    "missing_round", "fake_capability", "conflict_kept", "unsupported_audio"])
def test_original_audit_and_public_cannot_hide_unsupported_requirements(defect):
    raw, req = public_draft(), request()
    if defect == "omitted_audit":
        raw["original_audit"] = []
    elif defect == "false_quote":
        raw["original_audit"][0]["findings"][0]["rubric_quote"] = "Invented rubric"
    elif defect == "future":
        raw["public_rubrics"][0]["prompt_refs"] = [{"checkpoint": 2, "quote": "Collect coins."}]
    elif defect == "unbound_coverage":
        raw["coverage"][0]["rubric_ids"] = ["invented"]
    elif defect == "missing_round":
        raw["coverage"] = raw["coverage"][:2]
    elif defect == "conflict_kept":
        raw["original_audit"][0]["disposition"] = "keep"
    elif defect == "unsupported_audio":
        raw["public_rubrics"][0]["testability"]["channels"] = ["audio"]
    else:
        raw["public_rubrics"][0]["testability"]["coverage"] = "continuous_visual"
    with pytest.raises(ValueError):
        validate_public(PublicDraft.model_validate(raw), req)


def test_capability_gaps_and_unresolved_source_requirements_remain_visible():
    raw, req = public_draft(), request()
    raw["public_rubrics"][0]["testability"].update(coverage="continuous_visual", status="capability_gap",
        reason="Only sparse screenshots reach the judge")
    raw["coverage"].append({"checkpoint": 1, "source_quote": "A mouse", "property": "ambiguous appearance",
        "rubric_ids": [], "disposition": "unresolved", "reason": "No detailed appearance requirement"})
    validate_public(PublicDraft.model_validate(raw), req)


def test_unresolved_can_trace_related_criteria_without_claiming_coverage(tmp_path):
    # T068's real first draft linked vague "polished" to several visual criteria.
    # That is useful provenance, not a claim that aesthetics are fully specified.
    raw, req = public_draft(), request()
    raw["coverage"].append({"checkpoint": 1, "source_quote": "A mouse", "property": "appearance quality",
        "rubric_ids": ["P1", "P2"], "disposition": "unresolved", "reason": "No quality scale"})
    validate_public(PublicDraft.model_validate(raw), req)
    async def model(work, *args, **kwargs):
        return raw if work.name == "public" else (hidden_draft() if work.name == "hidden" else approved(work.name == "hidden-review"))
    artifact = asyncio.run(design_rubrics(req, tmp_path / "linked", model_call=model))
    cp1 = json.loads((tmp_path / "linked/decomposition-requests/CP01.json").read_text())
    with pytest.raises(ValueError, match="unresolved prompt requirements=1"):
        validate_design_input(artifact, cp1)
    assert validate_design_input(artifact, cp1, allow_capability_gaps=True)["unresolved_prompt_requirements"] == 1


@pytest.mark.parametrize("defect", [None, "different_input", "artifact_in_public", "legacy_input"])
def test_reuse_authoring_response_requires_same_inputs_and_fresh_independent_review(tmp_path, defect):
    prior = tmp_path / "old"
    source = prior / "attempt-01/public"
    source.mkdir(parents=True)
    req = request().model_dump(mode="json")
    prior_input = copy.deepcopy(req)
    if defect == "legacy_input":
        prior_input.pop("discovery_mode")
    (prior / "input.json").write_text(json.dumps(prior_input))
    payload = {k: req[k] for k in ["task_id", "rounds", "capabilities"]}
    if defect == "artifact_in_public":
        payload["evidence"] = req["evidence"]
    (source / "request.json").write_text(json.dumps(payload))
    (source / "response.json").write_text(json.dumps(public_draft()))
    calls = []
    async def model(work, *args, **kwargs):
        calls.append(work.name)
        assert work.name != "public", "cached authoring should avoid another generation call"
        return hidden_draft() if work.name == "hidden" else approved(work.name == "hidden-review")
    if defect == "different_input":
        req["rounds"][0]["task_prompt"] += " Different task."
    if defect in {"different_input", "artifact_in_public"}:
        with pytest.raises(ValueError, match="reused public"):
            asyncio.run(design_rubrics(req, tmp_path / "new", model_call=model, reuse_public=source))
        assert calls == []
    else:
        artifact = asyncio.run(design_rubrics(req, tmp_path / "new", model_call=model, reuse_public=source))
        assert calls == ["public-review", "hidden", "hidden-review"]
        assert artifact["independent_review"]["public"]["approved"] is True
        assert json.loads((tmp_path / "new/reused-public.json").read_text())["previous_approval_reused"] is False


def test_reuse_patch_response_reconstructs_reviewed_draft_and_reviews_it_again(tmp_path):
    reviews = 0
    async def model(work, *args, **kwargs):
        nonlocal reviews
        payload = json.loads((work / "request.json").read_text())
        if work.name == "public":
            return public_revision(payload["previous_candidate"]) if "base_sha256" in payload else public_draft()
        if work.name == "public-review":
            reviews += 1
            return {**approved(), "approved": False, "issues": ["Clarify the observable"]} if reviews == 1 else approved()
        return hidden_draft() if work.name == "hidden" else approved(True)
    original = asyncio.run(design_rubrics(request(), tmp_path / "old", model_call=model))
    async def fresh(work, *args, **kwargs):
        assert work.name != "public"
        if work.name == "public-review":
            payload = json.loads((work / "request.json").read_text())
            assert payload["public_draft"] == {k: original[k] for k in ["original_audit", "public_rubrics", "coverage"]}
        return hidden_draft() if work.name == "hidden" else approved(work.name == "hidden-review")
    result = asyncio.run(design_rubrics(request(), tmp_path / "new", model_call=fresh,
                                      reuse_public=tmp_path / "old/attempt-02/public"))
    assert result["public_authoring"]["reused_initial_draft"] is True


@pytest.mark.parametrize("tainted", [False, True])
def test_known_rejection_is_bound_to_exact_draft_before_targeted_repair(tmp_path, tainted):
    from app.services.rubric_design.prompt import REVIEW_PROMPT
    source = tmp_path / "old/attempt-02/public"
    review = source.parent / "public-review"
    source.mkdir(parents=True)
    review.mkdir()
    req = request().model_dump(mode="json")
    public_input = {k: req[k] for k in ["task_id", "rounds", "capabilities"]}
    (tmp_path / "old/input.json").write_text(json.dumps(req))
    (source / "request.json").write_text(json.dumps(public_input))
    (source / "response.json").write_text(json.dumps(public_draft()))
    payload = {**public_input, "public_draft": public_draft()}
    if tainted:
        payload["evidence"] = req["evidence"]
    (review / "request.json").write_text(json.dumps(payload))
    (review / "response.json").write_text(json.dumps({**approved(), "approved": False, "issues": ["Clarify observable"]}))
    (review / "review-request.json").write_text(json.dumps({"prompt": REVIEW_PROMPT + "\nScoped public review"}))
    calls = []
    async def model(work, *args, **kwargs):
        calls.append(work.name)
        if work.name == "public":
            current = json.loads((work / "request.json").read_text())
            assert "Clarify observable" in json.dumps(current["review_feedback"])
            return public_revision(current["previous_candidate"])
        if work.name == "public-review":
            current = json.loads((work / "request.json").read_text())
            assert current["public_draft"]["public_rubrics"][0]["observable"] == "Mouse position after native forward input"
        return hidden_draft() if work.name == "hidden" else approved(work.name == "hidden-review")
    if tainted:
        with pytest.raises(ValueError, match="reused public review"):
            asyncio.run(design_rubrics(req, tmp_path / "new", model_call=model, reuse_public=source))
        assert calls == []
    else:
        asyncio.run(design_rubrics(req, tmp_path / "new", model_call=model, reuse_public=source))
        assert calls == ["public", "public-review", "hidden", "hidden-review"]
        record = json.loads((tmp_path / "new/reused-public.json").read_text())
        assert record["known_rejection_reused"] is True and record["previous_approval_reused"] is False


@pytest.mark.parametrize("defect", ["early", "duplicate", "missing_evidence", "origin", "partial_pool", "unequal_scope"])
def test_hidden_requires_final_scope_provenance_and_complete_candidate_pool(defect):
    req, hidden = request().model_dump(mode="json"), hidden_draft()
    if defect == "partial_pool":
        req["evidence"].pop()
    elif defect == "unequal_scope":
        req["evidence"][0]["checkpoint"] = 1
    elif defect == "early":
        hidden["hidden_rubrics"][0]["checkpoint"] = 1
    elif defect == "duplicate":
        hidden["hidden_rubrics"][0]["id"] = "P1"
    elif defect == "origin":
        hidden["hidden_rubrics"][0]["origin_checkpoint"] = 2
    else:
        hidden["hidden_rubrics"][0]["evidence_ids"] = ["unknown"]
    with pytest.raises(ValueError):
        req = DesignRequest.model_validate(req)
        validate_hidden(HiddenDraft.model_validate(hidden), PublicDraft.model_validate(public_draft()), req)


def test_design_freezes_public_before_artifacts_and_revises_only_hidden(tmp_path):
    calls, private_marker = [], "PRIVATE-ARTIFACT-ISSUE"
    async def model(work, prompt, name, harness, timeout, **kwargs):
        data = json.loads((work / "request.json").read_text())
        calls.append((work.name, data))
        if work.name in {"public", "public-review"}:
            assert "evidence" not in data and "candidate_pool" not in data
            assert private_marker not in json.dumps(data)
        assert kwargs["data_only"] is True
        if work.name == "public":
            return public_draft()
        if work.name == "public-review":
            return approved()
        if work.name == "hidden":
            return hidden_draft()
        if sum(name == "hidden-review" for name, _ in calls) == 1:
            return {**approved(True), "approved": False, "issues": [private_marker]}
        assert private_marker in json.dumps(data.get("hidden_draft", {})) or len(calls) == 6
        return approved(True)
    artifact = asyncio.run(design_rubrics(request(), tmp_path / "design", model_call=model))
    assert [name for name, _ in calls] == ["public", "public-review", "hidden", "hidden-review", "hidden", "hidden-review"]
    assert private_marker in json.dumps(calls[4][1]["review_feedback"])
    assert artifact["attempt"] == 2 and artifact["policy"]["not_a_held_out_test"] is True
    assert fingerprint({k: v for k, v in artifact.items() if k != "design_sha256"}) == artifact["design_sha256"]
    cp1 = json.loads((tmp_path / "design/decomposition-requests/CP01.json").read_text())
    cp2 = json.loads((tmp_path / "design/decomposition-requests/CP02.json").read_text())
    assert [r["id"] for r in cp1["rubrics"]] == ["P1", "P2"]
    assert [r["id"] for r in cp2["rubrics"]] == ["P3", "P4", "H1"]
    assert "Intentional backward motion and strafing are allowed." in cp2["rubrics"][-1]["text"]
    assert "The final task retains" in cp2["rubrics"][-1]["text"]
    assert hidden_draft()["hidden_rubrics"][0]["observable"] in cp2["rubrics"][-1]["text"]
    assert hidden_draft()["hidden_rubrics"][0]["distinction_from_public"] in cp2["rubrics"][-1]["text"]
    assert cp2["history"][0]["rubrics"] == cp1["rubrics"]
    assert artifact["original_audit"][0]["disposition"] == "block"
    assert validate_design_input(artifact, cp1)["capability_gap_ids"] == []
    wrong = copy.deepcopy(cp1)
    wrong["rubrics"][0]["text"] = "unreviewed new criterion"
    with pytest.raises(ValueError, match="reviewed design"):
        validate_design_input(artifact, wrong)
    gap = copy.deepcopy(artifact)
    gap["public_rubrics"][0]["testability"]["status"] = "capability_gap"
    gap["design_sha256"] = fingerprint({k: v for k, v in gap.items() if k != "design_sha256"})
    with pytest.raises(ValueError, match="Known measurement gaps"):
        validate_design_input(gap, cp1)
    assert validate_design_input(gap, cp1, allow_capability_gaps=True)["capability_gap_ids"] == ["P1"]


def test_public_repairs_do_not_consume_hiddens_independent_retry_budget(tmp_path):
    calls = []
    async def model(work, *args, **kwargs):
        calls.append(work.name)
        if work.name == "public":
            payload = json.loads((work / "request.json").read_text())
            return public_revision(payload["previous_candidate"]) if "base_sha256" in payload else public_draft()
        if work.name == "hidden":
            return hidden_draft()
        hidden = work.name == "hidden-review"
        if calls.count(work.name) == 1:
            return {**approved(hidden), "approved": False, "issues": ["A targeted repair is needed"]}
        return approved(hidden)
    result = asyncio.run(design_rubrics(request(), tmp_path / "design", model_call=model, max_attempts=2))
    assert result["attempts_used"] == {"public": 2, "hidden": 2}
    assert result["attempt"] == 3
    assert calls == ["public", "public-review", "public", "public-review",
                     "hidden", "hidden-review", "hidden", "hidden-review"]


@pytest.mark.parametrize("defect", ["incomplete_review", "image_changed", "request_changed"])
def test_design_rejects_unreviewed_or_modified_inputs(tmp_path, defect):
    req = request().model_dump(mode="json")
    image = tmp_path / "image.png"
    image.write_bytes(b"original PNG bytes")
    req["evidence"][0].update(kind="image", content="", image_file=str(image),
        sha256=hashlib.sha256(image.read_bytes()).hexdigest())
    async def model(work, *args, **kwargs):
        if defect == "request_changed":
            (work / "request.json").write_text("{}")
        if work.name == "public":
            return public_draft()
        if work.name == "public-review":
            return {**approved(), "checks": []} if defect == "incomplete_review" else approved()
        if defect == "image_changed":
            image.write_bytes(b"altered")
        return hidden_draft() if work.name == "hidden" else approved(True)
    with pytest.raises(ValueError, match="No reviewed"):
        asyncio.run(design_rubrics(req, tmp_path / "bad", model_call=model, max_attempts=1))
    assert not (tmp_path / "bad/design.json").exists()


def test_separate_scores_keep_missing_items_and_cannot_mix_in_hidden_failures(tmp_path):
    design = {"public_rubrics": public_draft()["public_rubrics"], "hidden_rubrics": hidden_draft()["hidden_rubrics"]}
    design["design_sha256"] = fingerprint(design)
    result = score_tracks(design, [
        {"criterion_id": "P3", "evidence_type": "scene_harness", "passed": True},
        {"criterion_id": "H1", "evidence_type": "scene_harness", "passed": False}], 2)
    assert result["public"]["score"] is None and result["public"]["coverage"] == .5
    assert result["public"]["measured_score"] == 1
    assert result["public"]["score_exact"] is False
    assert result["public"]["not_evaluated"] == ["P4"]
    assert result["public"]["score_bounds"] == {"lower": .5, "upper": 1}
    assert result["hidden"]["score"] == 0 and result["hidden"]["coverage"] == 1
    assert result["hidden"]["score_bounds"] == {"lower": 0, "upper": 0}
    assert score_tracks(design, [], 1)["public"]["score_bounds"] == {"lower": 0, "upper": 1}
    assert score_tracks(design, [], 1)["hidden"]["declared"] == 0
    changed = copy.deepcopy(design)
    changed["hidden_rubrics"][0]["text"] = "altered criterion"
    with pytest.raises(ValueError, match="frozen"):
        score_tracks(changed, [], 2)
    with pytest.raises(ValueError, match="undeclared"):
        score_tracks(design, [{"criterion_id": "fake", "evidence_type": "scene_harness"}], 2)


def test_calibration_can_test_supported_siblings_without_hiding_other_requirements(tmp_path):
    raw = public_draft()
    raw["public_rubrics"][0]["testability"].update(channels=["audio"], status="capability_gap")
    async def model(work, *args, **kwargs):
        return raw if work.name == "public" else (hidden_draft() if work.name == "hidden" else approved(work.name == "hidden-review"))
    design = asyncio.run(design_rubrics(request(), tmp_path / "design", model_call=model))
    cp1 = json.loads((tmp_path / "design/decomposition-requests/CP01.json").read_text())
    with pytest.raises(ValueError, match="Known measurement gaps"):
        validate_design_input(design, cp1)
    selected, manifest = calibration_request(design, cp1, ["P2"])
    assert [r["id"] for r in selected["rubrics"]] == ["P2"]
    assert manifest["excluded_ids"] == ["P1"] and manifest["formal_ranking_ready"] is False
    assert cp1["rubrics"][0]["id"] == "P1"  # full frozen export is never mutated
    scored = score_tracks(design, [{"criterion_id": "P2", "evidence_type": "scene_harness", "passed": True}], 1)
    assert scored["public"]["declared"] == 2 and scored["public"]["coverage"] == .5
    assert scored["public"]["score_bounds"] == {"lower": .5, "upper": 1}
    for ids in [[], ["P2", "P2"], ["invented"], ["P1"]]:
        with pytest.raises(ValueError):
            calibration_request(design, cp1, ids)
    cp1["rubrics"][1]["text"] = "unreviewed substitute"
    with pytest.raises(ValueError, match="reviewed design"):
        calibration_request(design, cp1, ["P2"])


@pytest.mark.parametrize("outcome", ["pass", "partial_spec", "driver_error"])
def test_pilot_orchestrator_preserves_denominator_and_never_calls_evaluation_error_game_fail(tmp_path, outcome):
    from scripts.calibrate_rubric_design import calibrate
    async def author(work, *args, **kwargs):
        return public_draft() if work.name == "public" else (hidden_draft() if work.name == "hidden" else approved(work.name == "hidden-review"))
    asyncio.run(design_rubrics(request(), tmp_path / "design", model_call=author))
    source = tmp_path / "game"
    source.mkdir()
    (source / "index.html").write_text("original source")
    async def decompose(payload, destination, **kwargs):
        assert [r["id"] for r in payload["rubrics"]] == ["P2"]
        return {"publication": "partial" if outcome == "partial_spec" else "full"}
    async def evaluate(**kwargs):
        assert outcome != "partial_spec"
        assert kwargs["record_video"] is True
        if outcome == "driver_error":
            raise RuntimeError("browser unavailable")
        return [{"criterion_id": "P2", "evidence_type": "scene_harness", "passed": True}], {"directory": "evidence"}
    args = (tmp_path / "design/design.json", 1, ["P2"], source, "index.html", tmp_path / "pilot")
    if outcome == "pass":
        result = asyncio.run(calibrate(*args, decompose=decompose, evaluate=evaluate))
        assert result["selected_scoring"]["coverage"] == 1
        assert result["full_design_tracks"]["public"]["coverage"] == .5
        assert result["full_design_tracks"]["public"]["not_evaluated"] == ["P1"]
        assert result["formal_ranking_ready"] is False
    else:
        with pytest.raises((ValueError, RuntimeError)):
            asyncio.run(calibrate(*args, decompose=decompose, evaluate=evaluate))
        assert not (tmp_path / "pilot/result.json").exists()
        assert json.loads((tmp_path / "pilot/failure.json").read_text())["game_failure"] is False


def test_preparation_anonymizes_paths_and_preserves_exact_selected_content(tmp_path):
    inputs = tmp_path / "requests"
    inputs.mkdir()
    for row in request().rounds:
        (inputs / f"CP{row.checkpoint:02d}.json").write_text(json.dumps({"checkpoint": row.checkpoint,
            "task_prompt": row.task_prompt, "rubrics": [r.model_dump() for r in row.original_rubrics]}))
    source = tmp_path / "private-model-game.js"
    source.write_text("first\nsecond\nthird\n")
    candidates = [{"label": f"private-model-{n}", "files": [{"path": str(source), "checkpoint": 2,
        "kind": "source", "start_line": 2, "end_line": 2, "scope": "selected native movement"}]} for n in range(5)]
    result = prepare(inputs, candidates, tmp_path / "packed", "mouse")
    assert result.evidence[0].content == "second\n"
    assert result.evidence[0].sha256 == hashlib.sha256(b'second\n').hexdigest()
    assert hashlib.sha256(source.read_bytes()).hexdigest() in result.evidence[0].scope
    assert "private-model" not in json.dumps(result.model_dump())
    assert "private-model" in (tmp_path / "packed/private-provenance.json").read_text()
    with pytest.raises(FileExistsError):
        prepare(inputs, candidates, tmp_path / "packed", "mouse")


def discovery_request(count=3, mode="three_candidate_exploratory"):
    raw = request().model_dump(mode="json")
    raw["expected_candidates"] = raw["expected_candidates"][:count]
    raw["evidence"] = raw["evidence"][:count]
    raw["discovery_mode"] = mode
    return raw


@pytest.mark.parametrize("defect", [None, "default_three", "wrong_exploratory_count",
    "missing_evidence", "no_evidence", "duplicate_candidate", "blank_candidate",
    "candidate_whitespace", "undeclared_evidence", "unequal_scope", "unknown_mode"])
def test_three_candidate_discovery_requires_explicit_complete_same_scope(defect):
    raw = discovery_request()
    if defect == "default_three":
        raw.pop("discovery_mode")
    elif defect == "wrong_exploratory_count":
        raw = discovery_request(count=5)
    elif defect == "missing_evidence":
        raw["evidence"].pop()
    elif defect == "no_evidence":
        raw["evidence"] = []
    elif defect == "duplicate_candidate":
        raw["expected_candidates"][1] = raw["expected_candidates"][0]
    elif defect == "blank_candidate":
        raw["expected_candidates"][0] = "   "
    elif defect == "candidate_whitespace":
        raw["expected_candidates"][0] += " "
    elif defect == "undeclared_evidence":
        raw["evidence"][0]["candidate"] = "A99"
    elif defect == "unequal_scope":
        raw["evidence"][0]["checkpoint"] = 1
    elif defect == "unknown_mode":
        raw["discovery_mode"] = "formal_three"
    if defect:
        with pytest.raises(ValueError):
            DesignRequest.model_validate(raw)
    else:
        result = DesignRequest.model_validate(raw)
        assert result.discovery_mode == "three_candidate_exploratory"
        assert len(result.expected_candidates) == 3


def test_default_five_and_prompt_only_inputs_keep_their_contract():
    raw = request().model_dump(mode="json")
    raw.pop("discovery_mode")
    assert DesignRequest.model_validate(raw).discovery_mode == "five_candidate"
    raw.update(expected_candidates=[], evidence=[])
    assert not DesignRequest.model_validate(raw).expected_candidates
    raw["discovery_mode"] = "three_candidate_exploratory"
    with pytest.raises(ValueError, match="3 distinct declared"):
        DesignRequest.model_validate(raw)


def test_three_candidate_mode_is_frozen_and_only_hidden_receives_cohort(tmp_path):
    raw = discovery_request()
    async def model(work, *args, **kwargs):
        data = json.loads((work / "request.json").read_text())
        if work.name in {"public", "public-review"}:
            assert set(data) <= {"task_id", "rounds", "capabilities", "previous_candidate",
                                 "review_feedback", "public_draft"}
            assert not any(k in data for k in ["discovery_scope", "discovery_mode", "candidate_pool", "evidence"])
        else:
            assert data["candidate_pool"] == ["A01", "A02", "A03"]
            assert data["discovery_scope"] == {"discovery_mode": "three_candidate_exploratory",
                "candidate_ids": ["A01", "A02", "A03"], "candidate_count": 3, "checkpoints": [2],
                "discovery_condition": "same_cohort_exploratory", "formal_ranking_ready": False}
        return public_draft() if work.name == "public" else (hidden_draft() if work.name == "hidden" else approved(work.name == "hidden-review"))
    artifact = asyncio.run(design_rubrics(raw, tmp_path / "design", model_call=model))
    scope = artifact["discovery_scope"]
    assert scope["candidate_count"] == 3 and scope["checkpoints"] == [2]
    assert artifact["readiness"]["discovery_scope"] == scope
    assert artifact["readiness"]["formal_ranking_ready"] is False
    summary = report_design(tmp_path / "design", tmp_path / "report")
    assert summary["discovery_scope"] == scope
    assert "声明候选数：3" in (tmp_path / "report/audit-summary.md").read_text()
    report_design(tmp_path / "design", tmp_path / "reexport", reexport=True)
    migrated = json.loads((tmp_path / "reexport/design.json").read_text())
    assert migrated["discovery_scope"] == scope
    assert migrated["input_sha256"] == artifact["input_sha256"]
    corrupted = copy.deepcopy(artifact)
    corrupted["discovery_scope"]["candidate_count"] = 5
    corrupted["design_sha256"] = fingerprint({k: v for k, v in corrupted.items() if k != "design_sha256"})
    with pytest.raises(ValueError, match="scope differs"):
        audit_summary(corrupted, raw)


@pytest.mark.parametrize("defect", [None, "source_changed", "mode_changed", "scope_added"])
def test_legacy_input_hash_and_reexport_only_omit_absent_discovery_default(tmp_path, defect):
    async def model(work, *args, **kwargs):
        return public_draft() if work.name == "public" else (hidden_draft() if work.name == "hidden" else approved(work.name == "hidden-review"))
    source = tmp_path / "legacy"
    design = asyncio.run(design_rubrics(request(), source, model_call=model))
    raw = json.loads((source / "input.json").read_text())
    raw.pop("discovery_mode")
    design.pop("discovery_scope")
    design["readiness"].pop("discovery_scope")
    design["version"] = "1.4.0"
    design["input_sha256"] = fingerprint(raw)
    design["design_sha256"] = fingerprint({k: v for k, v in design.items() if k != "design_sha256"})
    (source / "design.json").write_text(json.dumps(design))
    if defect == "source_changed":
        raw["evidence"][0]["content"] += " changed"
    elif defect == "mode_changed":
        raw["discovery_mode"] = "five_candidate"
    elif defect == "scope_added":
        raw["candidate_count"] = 5
    (source / "input.json").write_text(json.dumps(raw))
    before = {p.relative_to(source): p.read_bytes() for p in source.rglob("*.json")}
    if defect:
        with pytest.raises(ValueError):
            report_design(source, tmp_path / "report", reexport=True)
        assert not (tmp_path / "report").exists()
    else:
        summary = report_design(source, tmp_path / "report", reexport=True)
        assert summary["discovery_scope"]["candidate_count"] == 5
        assert json.loads((tmp_path / "report/input.json").read_text()) == raw
        migrated = json.loads((tmp_path / "report/design.json").read_text())
        assert migrated["input_sha256"] == design["input_sha256"]
        assert migrated["export_migration"]["reviewed_fields_changed"] is False
    assert before == {p.relative_to(source): p.read_bytes() for p in source.rglob("*.json")}


@pytest.mark.parametrize("defect", [None, "default_three", "duplicate_label", "blank_label",
                                      "missing_candidate_files", "unequal_scope"])
def test_preparation_checks_private_labels_and_explicit_three_candidate_scope(tmp_path, defect):
    inputs = tmp_path / "requests"
    inputs.mkdir()
    for row in request().rounds:
        (inputs / f"CP{row.checkpoint:02d}.json").write_text(json.dumps({"checkpoint": row.checkpoint,
            "task_prompt": row.task_prompt, "rubrics": [r.model_dump() for r in row.original_rubrics]}))
    source = tmp_path / "candidate.js"
    source.write_text("selected source\n")
    candidates = [{"label": f"private-model-{n}", "files": [{"path": str(source), "checkpoint": 2,
        "kind": "source", "scope": "selected source; discovery only"}]} for n in range(3)]
    mode = "five_candidate" if defect == "default_three" else "three_candidate_exploratory"
    if defect == "duplicate_label":
        candidates[1]["label"] = candidates[0]["label"]
    elif defect == "blank_label":
        candidates[0]["label"] = " "
    elif defect == "missing_candidate_files":
        candidates[0]["files"] = []
    elif defect == "unequal_scope":
        candidates[0]["files"][0]["checkpoint"] = 1
    output = tmp_path / "packed"
    if defect:
        with pytest.raises(ValueError):
            prepare(inputs, candidates, output, "mouse", discovery_mode=mode)
        assert not output.exists()
    else:
        packed = prepare(inputs, candidates, output, "mouse", discovery_mode=mode)
        provenance = json.loads((output / "private-provenance.json").read_text())
        assert packed.expected_candidates == ["A01", "A02", "A03"]
        assert provenance["discovery_scope"]["candidate_count"] == 3
        assert provenance["discovery_scope"]["formal_ranking_ready"] is False
        assert "private-model" not in (output / "request.json").read_text()


def test_prepare_cli_passes_explicit_exploratory_mode_and_reports_scope(tmp_path, monkeypatch, capsys):
    from scripts import prepare_rubric_design as preparation
    entries = [{"label": f"model-{index}", "files": []} for index in range(3)]
    path = tmp_path / "candidates.json"
    path.write_text(json.dumps(entries))
    def pack(requests, candidates, output, task_id, *, discovery_mode):
        assert candidates == entries and task_id == "mouse"
        assert discovery_mode == "three_candidate_exploratory"
        return DesignRequest.model_validate(discovery_request())
    monkeypatch.setattr(preparation, "prepare", pack)
    monkeypatch.setattr("sys.argv", ["prepare_rubric_design.py", "--requests", str(tmp_path / "requests"),
        "--candidates", str(path), "--task-id", "mouse", "--output", str(tmp_path / "output"),
        "--discovery-mode", "three_candidate_exploratory"])
    preparation.main()
    summary = json.loads(capsys.readouterr().out)
    assert summary["candidates"] == 3
    assert summary["discovery_scope"]["discovery_mode"] == "three_candidate_exploratory"
    assert summary["discovery_scope"]["formal_ranking_ready"] is False

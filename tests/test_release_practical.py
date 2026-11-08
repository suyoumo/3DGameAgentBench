"""Practical release policy, using retained offline provider chains rather than summary booleans."""
import copy
import json

import pytest

from app.services.evidence_contract import canonical_hash, file_sha256
from app.services.release_artifacts import _parent_scores
from scripts.release_readiness import evaluate, main
from test_atomic_scene import failure_evidence
from test_release_readiness import (
    archived_release, _fixture_batches, _replace_fixture_batches,
    _refresh_run_manifest, _change_fixture_invocation,
)


def document(tmp_path, *, visual=True, failing=False, individual=False, cases=None):
    data = archived_release(tmp_path, visual=visual, individual=individual, cases=cases)
    bundle = data["artifacts"]["checkpoints"][0]
    if failing:
        bundle["candidate"] = copy.deepcopy(bundle["controls"]["negative_controls"][0])
    for key in ("rubric_review", "source_documents", "validation", "controls"):
        bundle.pop(key, None)
    data["artifacts"].pop("task_scope")
    return data


def candidate_run(data):
    return data["artifacts"]["checkpoints"][0]["candidate"]


def save_result(tmp_path, run, result):
    work = tmp_path / run["directory"]
    (work / "result.json").write_text(json.dumps(result))
    _refresh_run_manifest(work, run)


def votes(tmp_path, data, by_atom):
    """Create actual independent response chains and publish their deterministic consensus."""
    run = candidate_run(data)
    spec = json.loads((tmp_path / "spec.json").read_text())
    batches = _fixture_batches(tmp_path, run)
    assert len(batches) == 2  # This helper uses whole-case batches.
    for number, raw in enumerate(batches):
        for position, check in enumerate(raw["scenarios"][0]["checks"]):
            key = check["atom_id"], check.get("case_id", "default")
            status = by_atom.get(key, by_atom.get(key[0]))[number]
            check.update(status=status, unknown_reason="insufficient_evidence" if status == "UNKNOWN" else None)
            if status == "FAIL":
                check["failure_evidence"] = failure_evidence(spec, position)
            else:
                check.pop("failure_evidence", None)
            if status == "UNKNOWN":
                check["evidence_refs"] = []
    _replace_fixture_batches(tmp_path, run, batches)
    result = json.loads((tmp_path / run["directory"] / "result.json").read_text())
    first = {(c["atom_id"], c.get("case_id", "default")): c for c in batches[0]["scenarios"][0]["checks"]}
    for row in result["results"][0]["diagnostics"]:
        key = row["atom_id"], row.get("case_id", "default")
        values = by_atom.get(key, by_atom.get(key[0]))
        status = values[0] if len(set(values)) == 1 else "UNKNOWN"
        reason = ("repeat_disagreement" if len(set(values)) != 1 else "insufficient_evidence") if status == "UNKNOWN" else None
        refs = first[key]["evidence_refs"]
        row.update(status=status, judgment_completed=True, unknown_reason=reason, evidence_refs=refs)
        row["evidence_contract"].update(observed_verdict=status, unknown_reason=reason,
                                        coverage=0 if status == "UNKNOWN" else 1, evidence_refs=refs)
    save_result(tmp_path, run, result)


def dependencies(tmp_path, data, by_case, *, run=None):
    run = run or candidate_run(data)
    work = tmp_path / run["directory"]
    plan = json.loads((work / "plan.json").read_text())
    for check in plan["scenarios"][0]["atomic_checks"]:
        key = check["atom_id"], check.get("case_id", "default")
        check["prerequisites"] = [{"atom_id": aid, "case_id": case} for aid, case in by_case.get(key, [])]
    (work / "plan.json").write_text(json.dumps(plan))
    result = json.loads((work / "result.json").read_text())
    for row in result["results"][0]["diagnostics"]:
        row["evidence_contract"]["plan_sha256"] = file_sha256(work / "plan.json")
    save_result(tmp_path, run, result)


def test_default_policy_needs_no_quality_packet_or_external_approval_hash(tmp_path):
    data = document(tmp_path)
    report = evaluate(data, base_dir=tmp_path)
    assert report["policy"] == "practical"
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["candidate_score"] == 1
    assert report["formal_ranking"] is True
    assert report["evaluator_certified"] is False
    assert {n["kind"] for n in report["quality_notes"]} == {"rubric_review", "validation", "controls"}


def test_stable_fail_and_completed_unknown_sibling_produce_exact_zero(tmp_path):
    data = document(tmp_path, failing=True)
    votes(tmp_path, data, {"C1.a1": ["FAIL", "FAIL"], "C1.a2": ["UNKNOWN", "UNKNOWN"]})
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["candidate_score"] == report["candidate_score_lower"] == report["candidate_score_upper"] == 0
    assert report["formal_ranking"] is True
    assert report["repeatability"]["stable_unknown_pairs"] == 1
    row = json.loads((tmp_path / candidate_run(data)["directory"] / "result.json").read_text())
    assert row["results"][0]["diagnostics"][1]["evidence_contract"]["coverage"] == 0


@pytest.mark.parametrize("first", ["PASS", "UNKNOWN"])
def test_completed_unknown_without_fail_keeps_interval_and_no_point_score(tmp_path, first):
    data = document(tmp_path)
    votes(tmp_path, data, {"C1.a1": [first, first], "C1.a2": ["UNKNOWN", "UNKNOWN"]})
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == ("READY" if first == "PASS" else "INCONCLUSIVE"), report["failed_reasons"]
    assert report["usable_signal"] is (first == "PASS")
    assert report["result_status"] == "COMPLETED"
    assert report["candidate_score"] is None
    assert (report["candidate_score_lower"], report["candidate_score_upper"]) == (0, 1)
    assert report["score_status"] == "INTERVAL" and report["formal_ranking"] is False
    if first == "UNKNOWN":
        assert report["task_status"] == "INCONCLUSIVE" and report["infrastructure_ready"] is True
        assert report["recommended_action"] == "COLLECT_EVIDENCE"
        assert report["quality_ready"] is False and report["scope_quality_ready"] is False


@pytest.mark.parametrize("sibling", ["PASS", "FAIL"])
def test_flip_is_unknown_and_never_a_majority_vote_or_automatic_task_failure(tmp_path, sibling):
    data = document(tmp_path, failing=sibling == "FAIL")
    votes(tmp_path, data, {"C1.a1": [sibling, sibling], "C1.a2": ["PASS", "FAIL"]})
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["repeatability"]["flipped_pairs"] == 1
    case = report["verified_checkpoints"][0]["candidate"]["cases"][1]
    assert case["verdict"] == "UNKNOWN" and case["verdicts"] == ["PASS", "FAIL"]
    assert report["candidate_score"] == (0 if sibling == "FAIL" else None)


def test_one_extra_independent_repeat_does_not_require_rerunning_other_atoms(tmp_path):
    data = document(tmp_path, individual=True)
    run = candidate_run(data)
    batches = _fixture_batches(tmp_path, run)
    batches.append(copy.deepcopy(batches[0]))
    _replace_fixture_batches(tmp_path, run, batches)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY", report["failed_reasons"]
    assert [c["repeats"] for c in report["verified_checkpoints"][0]["candidate"]["cases"]] == [3, 2]


@pytest.mark.parametrize("defect", ["one_repeat", "completion_false", "unknown_without_reason",
                                    "unknown_fake_reference", "published_pass_over_flip", "wrong_model",
                                    "duplicate_invocation", "policy_change", "missing_visual_evidence"])
def test_practical_policy_keeps_actual_judgment_integrity_checks(tmp_path, defect):
    data = document(tmp_path)
    run = candidate_run(data)
    if defect in {"completion_false", "unknown_without_reason", "unknown_fake_reference"}:
        votes(tmp_path, data, {"C1.a1": ["PASS", "PASS"], "C1.a2": ["UNKNOWN", "UNKNOWN"]})
    if defect == "one_repeat":
        run["repeats"].pop()
    elif defect == "completion_false":
        result = json.loads((tmp_path / run["directory"] / "result.json").read_text())
        result["results"][0]["diagnostics"][1]["judgment_completed"] = False
        save_result(tmp_path, run, result)
    elif defect in {"unknown_without_reason", "unknown_fake_reference", "missing_visual_evidence"}:
        batches = _fixture_batches(tmp_path, run)
        for raw in batches:
            check = raw["scenarios"][0]["checks"][1]
            if defect == "unknown_without_reason":
                check["unknown_reason"] = ""
            else:
                check["evidence_refs"] = [{"kind": "state", "event_index": 999 if defect == "unknown_fake_reference" else 1}]
        _replace_fixture_batches(tmp_path, run, batches)
    elif defect == "published_pass_over_flip":
        batches = _fixture_batches(tmp_path, run)
        batches[1]["scenarios"][0]["checks"][1].update(
            status="FAIL", failure_evidence=failure_evidence(json.loads((tmp_path / "spec.json").read_text()), 1))
        _replace_fixture_batches(tmp_path, run, batches)
    elif defect == "wrong_model":
        _replace_fixture_batches(tmp_path, run, _fixture_batches(tmp_path, run), wrong_model_at=1)
    elif defect == "duplicate_invocation":
        run["repeats"][1] = copy.deepcopy(run["repeats"][0])
    elif defect == "policy_change":
        _change_fixture_invocation(tmp_path, run, 1, request_changes={"temperature": 0.7})
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED"
    assert report["formal_ranking"] is False
    assert report["failed_reasons"]


def test_incomplete_sibling_is_not_satisfied_by_parent_fail(tmp_path):
    data = document(tmp_path, failing=True)
    votes(tmp_path, data, {"C1.a1": ["FAIL", "FAIL"], "C1.a2": ["UNKNOWN", "UNKNOWN"]})
    run = candidate_run(data)
    batches = _fixture_batches(tmp_path, run)
    batches[1]["scenarios"][0]["checks"].pop()
    _replace_fixture_batches(tmp_path, run, batches)
    report = evaluate(data, base_dir=tmp_path)
    assert report["result_status"] == "INCOMPLETE"
    assert report["formal_ranking"] is False
    assert any("at least two independent" in r for r in report["failed_reasons"])


def test_declared_dependency_does_not_invalidate_own_unknown_judgment(tmp_path):
    data = document(tmp_path, failing=True)
    votes(tmp_path, data, {"C1.a1": ["FAIL", "FAIL"], "C1.a2": ["UNKNOWN", "UNKNOWN"]})
    run = candidate_run(data)
    work = tmp_path / run["directory"]
    plan = json.loads((work / "plan.json").read_text())
    plan["scenarios"][0]["atomic_checks"][1]["prerequisites"] = [{"atom_id": "C1.a1", "case_id": "default"}]
    (work / "plan.json").write_text(json.dumps(plan))
    result = json.loads((work / "result.json").read_text())
    for d in result["results"][0]["diagnostics"]:
        d["evidence_contract"]["plan_sha256"] = file_sha256(work / "plan.json")
    save_result(tmp_path, run, result)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["candidate_score"] == 0


@pytest.mark.parametrize("prerequisite,dependent", [("UNKNOWN", "FAIL"), ("FAIL", "PASS"), ("PASS", "FAIL")])
def test_decisive_dependent_requires_a_passed_prerequisite(tmp_path, prerequisite, dependent):
    data = document(tmp_path)
    votes(tmp_path, data, {"C1.a1": [prerequisite] * 2, "C1.a2": [dependent] * 2})
    dependencies(tmp_path, data, {("C1.a2", "default"): [("C1.a1", "default")]})
    report = evaluate(data, base_dir=tmp_path)
    checkpoint = report["verified_checkpoints"][0]
    assert checkpoint["candidate"]["statuses"]["C1.a2"] == dependent
    assert checkpoint["scoring_statuses"]["C1.a2"] == (dependent if prerequisite == "PASS" else "UNKNOWN")
    assert report["result_status"] == "COMPLETED"
    if prerequisite == "UNKNOWN":
        assert report["status"] == "INCONCLUSIVE" and report["usable_signal"] is False
        assert report["candidate_score"] is None and report["formal_ranking"] is False
    else:
        assert report["status"] == "READY" and report["candidate_score"] == 0


@pytest.mark.parametrize("root_cause", ["UNKNOWN", "FAIL", "flip", "known_error"])
def test_prerequisite_quarantine_propagates_without_touching_independent_fail(tmp_path, root_cause):
    data = document(tmp_path, failing=True, cases=["downstream", "dependent", "root"])
    root_votes = {"flip": ["PASS", "FAIL"], "known_error": ["PASS", "PASS"]}.get(root_cause, [root_cause] * 2)
    votes(tmp_path, data, {
        ("C1.a1", "case-1"): ["PASS"] * 2, ("C1.a1", "case-2"): ["PASS"] * 2,
        ("C1.a1", "case-3"): root_votes, "C1.a2": ["FAIL"] * 2})
    dependencies(tmp_path, data, {
        ("C1.a1", "case-1"): [("C1.a1", "case-2")],
        ("C1.a1", "case-2"): [("C1.a1", "case-3")]})
    if root_cause == "known_error":
        data["known_judgment_errors"] = [{"atom_id": "C1.a1", "case_id": "case-3", "type": "false_pass"}]
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY" and report["result_status"] == "COMPLETED"
    assert report["usable_signal"] is True and report["candidate_score"] == 0
    assert report["formal_ranking"] is True
    checkpoint = report["verified_checkpoints"][0]
    excluded = {(row["atom_id"], row["case_id"]): row for row in checkpoint["score_exclusions"]}
    for case in ("case-1", "case-2"):
        assert excluded["C1.a1", case]["score_verdict"] == "UNKNOWN"
        assert excluded["C1.a1", case]["reason"]["kind"] == "unmet_prerequisite"
    assert ("C1.a2", "default") not in excluded
    assert checkpoint["scoring_statuses"]["C1.a2"] == "FAIL"
    assert [(row["case_id"], row["verdict"]) for row in checkpoint["candidate"]["cases"][:2]] == [
        ("case-1", "PASS"), ("case-2", "PASS")]


def test_control_dependent_verdict_is_also_quarantined(tmp_path):
    data = archived_release(tmp_path, visual=True)
    control = data["artifacts"]["checkpoints"][0]["controls"]["positive_control"]
    # A known error cannot be ignored merely because this is a quality-only control.
    revised = copy.deepcopy(data)
    revised["artifacts"]["checkpoints"][0]["candidate"] = control
    votes(tmp_path, revised, {"C1.a1": ["FAIL", "FAIL"], "C1.a2": ["PASS", "PASS"]})
    dependencies(tmp_path, data, {("C1.a2", "default"): [("C1.a1", "default")]}, run=control)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY" and report["candidate_score"] == 1
    note = next(row for row in report["quality_notes"] if row.get("id") == control["id"])
    assert note["provider_statuses"]["C1.a2"] == "PASS" and note["observed"]["C1.a2"] == "UNKNOWN"
    assert note["score_exclusions"][0]["reason"]["kind"] == "unmet_prerequisite"


def test_rubric_findings_and_untested_branches_are_reported_without_blocking(tmp_path):
    data = document(tmp_path)
    findings = {"findings": [{"kind": "redundancy", "reason": "Two similar checks."}],
                "untested_branches": ["long-run"], "requirement_coverage": 0.7, "approved": False}
    path = tmp_path / "quality.json"
    path.write_text(json.dumps(findings))
    data["artifacts"]["checkpoints"][0]["rubric_review"] = {"path": path.name, "sha256": file_sha256(path)}
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY"
    assert report["quality_notes"][0]["report"] == findings


def test_embedded_semantic_issues_are_advisory_without_rewriting_frozen_spec(tmp_path):
    data = document(tmp_path)
    spec_path = tmp_path / "spec.json"
    spec = json.loads(spec_path.read_text())
    issue = {"kind": "MERGED_PROPERTIES", "atom_ids": ["C1.a1"], "source_quote": "creates one projectile",
             "explanation": "Review recommends a smaller requirement.",
             "counterexample": "Creation and count can differ."}
    spec["semantic_review"]["rubrics"][0]["issues"] = [issue]
    spec_path.write_text(json.dumps(spec))
    frozen = spec_path.read_bytes()
    data["artifacts"]["checkpoints"][0]["specification"]["sha256"] = file_sha256(spec_path)
    run = candidate_run(data)
    result = json.loads((tmp_path / run["directory"] / "result.json").read_text())
    for d in result["results"][0]["diagnostics"]:
        d["evidence_contract"]["spec_sha256"] = canonical_hash(spec)
    save_result(tmp_path, run, result)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["quality_notes"][0]["report"]["rubrics"][0]["issues"] == [issue]
    assert spec_path.read_bytes() == frozen and "review_mode" not in spec


def test_practical_formal_reader_does_not_impersonate_legacy_schema_migration(tmp_path):
    data = document(tmp_path)
    spec_path = tmp_path / "spec.json"
    spec = json.loads(spec_path.read_text())
    spec["module"] = "legacy-decomposition"
    spec_path.write_text(json.dumps(spec))
    data["artifacts"]["checkpoints"][0]["specification"]["sha256"] = file_sha256(spec_path)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED"
    assert any("Expected a rubric_decomposition artifact" in reason for reason in report["failed_reasons"])


def test_known_accepted_misjudgment_is_visible_and_cannot_publish_a_trusted_point_score(tmp_path):
    data = document(tmp_path)
    issue = {"atom_id": "C1.a2", "type": "false_pass", "reason": "Visible target moves while judge cites only static state."}
    data["known_judgment_errors"] = [issue]
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY"
    assert report["score_status"] == "INTERVAL" and report["candidate_score_valid"] is True
    assert report["candidate_score"] is None and report["formal_ranking"] is False
    assert report["evaluation_issues"][0]["report"] == issue
    checkpoint = report["verified_checkpoints"][0]
    assert checkpoint["candidate"]["statuses"]["C1.a2"] == "PASS"  # Provider records are never rewritten.
    assert checkpoint["scoring_statuses"]["C1.a2"] == "UNKNOWN"
    assert checkpoint["score_exclusions"][0]["reason"] == issue


def test_known_false_pass_already_quarantined_by_repeat_disagreement_does_not_block_parent_zero(tmp_path):
    data = document(tmp_path, failing=True)
    votes(tmp_path, data, {"C1.a1": ["FAIL", "FAIL"], "C1.a2": ["PASS", "UNKNOWN"]})
    data["known_judgment_errors"] = [{"atom_id": "C1.a2", "repeat": 1, "type": "false_pass",
                                     "reason": "Rendered world motion was missed."}]
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY" and report["candidate_score"] == 0
    assert report["evaluation_issues"] and report["repeatability"]["flipped_pairs"] == 1
    assert report["verified_checkpoints"][0]["score_exclusions"] == []


def test_known_control_misjudgment_does_not_relabel_correct_candidate_result(tmp_path):
    data = document(tmp_path)
    data["known_judgment_errors"] = [{"run_id": "ready-motion-negative", "atom_id": "C1.a2",
                                     "type": "false_pass", "reason": "A different source run exposed the bug."}]
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY" and report["candidate_score"] == 1
    assert report["evaluation_issues"]
    assert report["verified_checkpoints"][0]["score_exclusions"] == []


def test_available_control_disagreement_is_not_hidden_by_advisory_policy(tmp_path):
    data = archived_release(tmp_path)
    data["artifacts"]["checkpoints"][0]["controls"]["positive_control"]["expected"] = {"C1.a1": "FAIL"}
    report = evaluate(data, base_dir=tmp_path)
    assert report["evaluation_issues"][0]["kind"] == "control_disagreement"
    assert report["evaluation_issues"][0]["mismatches"]["C1.a1"] == {"expected": "FAIL", "observed": "PASS"}


@pytest.mark.parametrize("defect", ["pilot", "subset", "missing_checkpoint", "contradictory_inventory"])
def test_local_evidence_never_impersonates_complete_task_score(tmp_path, defect):
    data = document(tmp_path)
    if defect == "pilot":
        data["scope"]["kind"] = "pilot"
    elif defect == "subset":
        data["scope"]["atom_ids"] = ["C1.a1"]
    elif defect == "missing_checkpoint":
        data["final_checkpoint"] = 2
    else:
        path = tmp_path / "task-scope.json"
        inventory = json.loads(path.read_text())
        inventory["checkpoints"][0]["atom_ids"] = ["C1.a1"]
        path.write_text(json.dumps(inventory))
        data["artifacts"]["task_scope"] = {"path": path.name, "sha256": file_sha256(path)}
    report = evaluate(data, base_dir=tmp_path)
    assert report["scope_status"] == "READY", report["failed_reasons"]
    assert report["task_status"] == "REVIEW_REQUIRED" and report["formal_ranking"] is False
    if defect == "subset":
        assert report["candidate_score"] is None
        assert report["verified_checkpoints"][0]["parents"][0]["missing_atom_ids"] == ["C1.a2"]


def test_weighted_bounds_keep_unknown_weight_in_original_denominator():
    spec = {"input": {"rubrics": [{"id": "C1", "weight": 2}, {"id": "C2", "weight": 1}]},
            "detailed_rubrics": {"rubrics": [
        {"criterion_id": "C1", "weight": 2, "atoms": [{"id": "a"}]},
        {"criterion_id": "C2", "weight": 1, "atoms": [{"id": "b"}, {"id": "c"}]},
    ]}}
    result = _parent_scores(spec, {"statuses": {"a": "PASS", "b": "PASS", "c": "UNKNOWN"}}, {"a", "b", "c"})
    assert result["score"] is None
    assert result["score_lower"] == 2 / 3 and result["score_upper"] == 1


@pytest.mark.parametrize("scope", ["task", "pilot"])
def test_omitted_original_parent_keeps_its_weight_and_explicit_scoped_results(tmp_path, scope):
    data = document(tmp_path)
    data["scope"]["kind"] = scope
    path = tmp_path / "spec.json"
    spec = json.loads(path.read_text())
    spec["input"]["rubrics"].append({"id": "C2", "text": "Another original requirement.", "weight": 1})
    path.write_text(json.dumps(spec))
    data["artifacts"]["checkpoints"][0]["specification"]["sha256"] = file_sha256(path)
    run = candidate_run(data)
    result = json.loads((tmp_path / run["directory"] / "result.json").read_text())
    for row in result["results"][0]["diagnostics"]:
        row["evidence_contract"]["spec_sha256"] = canonical_hash(spec)
    save_result(tmp_path, run, result)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED" and report["scope_status"] == "READY"
    assert report["candidate_score"] is None and report["candidate_score_exact"] is False
    assert report["candidate_score_scope"] == "original_parent_rubrics"
    assert report["candidate_score_scope_complete"] is False
    assert report["candidate_score_lower"] == 3 / 4 and report["candidate_score_upper"] == 1
    assert report["formal_ranking"] is False
    parents = report["verified_checkpoints"][0]["parents"]
    assert [row["criterion_id"] for row in parents] == ["C1", "C2"]
    assert parents[1]["verdict"] == "UNKNOWN" and parents[1]["missing_decomposition"] is True
    assert parents[1]["judgments_completed"] is False
    assert [row["criterion_id"] for row in report["scoped_parent_scores"]] == ["C1"]
    assert report["scoped_parent_scores"][0]["verdict"] == "PASS"


def test_exact_final_checkpoint_does_not_hide_earlier_score_interval(monkeypatch):
    monkeypatch.setattr("app.services.release_artifacts.verify_release_artifacts", lambda *a, **k: {
        "ready": True, "full_task": True, "failed_reasons": [], "scope": {"kind": "task"},
        "checkpoints": [
            {"checkpoint": 1, "score_exact": False, "usable_signal": True, "candidate": {"cases": []}},
            {"checkpoint": 2, "score_exact": True, "score_valid": True, "score": 1,
             "score_lower": 1, "score_upper": 1, "usable_signal": True,
             "score_scope": "original_parent_rubrics", "score_scope_complete": True,
             "scoped_parent_scores": [], "candidate": {"cases": []}},
        ]})
    report = evaluate({"task": "T001", "final_checkpoint": 2})
    assert report["status"] == "READY"
    assert report["candidate_score"] == 1 and report["candidate_score_exact"] is True
    assert report["full_score_exact"] is False and report["formal_ranking"] is False


def test_unsupported_evidence_can_remain_completed_unknown(tmp_path):
    data = document(tmp_path, visual=False)
    votes(tmp_path, data, {"C1.a1": ["UNKNOWN", "UNKNOWN"]})
    spec = json.loads((tmp_path / "spec.json").read_text())
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["contract"]["evidence"] = [{"kind": "geometry", "requirement": "Exact geometry is not currently captured."}]
    (tmp_path / "spec.json").write_text(json.dumps(spec))
    data["artifacts"]["checkpoints"][0]["specification"]["sha256"] = file_sha256(tmp_path / "spec.json")
    run = candidate_run(data)
    result = json.loads((tmp_path / run["directory"] / "result.json").read_text())
    d = result["results"][0]["diagnostics"][0]
    d["evidence_contract"].update(spec_sha256=canonical_hash(spec), required_evidence=["geometry"])
    save_result(tmp_path, run, result)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "INCONCLUSIVE", report["failed_reasons"]
    assert report["result_status"] == "COMPLETED" and report["usable_signal"] is False
    assert report["candidate_score"] is None


def test_cli_defaults_practical_and_strict_is_explicit(tmp_path, capsys):
    data = document(tmp_path)
    path = tmp_path / "release-input.json"
    path.write_text(json.dumps(data))
    assert main([str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["policy"] == "practical"
    assert main([str(path), "--strict-certification"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["policy"] == "strict_certification" and report["status"] == "REVIEW_REQUIRED"

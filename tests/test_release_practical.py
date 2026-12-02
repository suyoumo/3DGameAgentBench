"""Practical release policy, using retained offline provider chains rather than summary booleans."""
import copy
import json
import shutil

import pytest

from app.services.evidence_contract import attach_evidence_contracts, canonical_hash, file_sha256
from app.services.release_artifacts import _ineligible_score_cases, _parent_scores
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


def unavailable(tmp_path, data, by_atom, *, unplannable=False):
    """Archive formal host diagnostics without fabricating unsupported judge calls."""
    run = candidate_run(data)
    work = tmp_path / run["directory"]
    spec_path = tmp_path / "spec.json"
    spec = json.loads(spec_path.read_text())
    for parent in spec["detailed_rubrics"]["rubrics"]:
        for atom in parent["atoms"]:
            if atom["id"] in by_atom:
                atom["contract"]["evidence"] = [
                    {"kind": by_atom[atom["id"]], "requirement": "Required uncaptured modality."}]
                if atom["dimension"] == "VISUAL" and by_atom[atom["id"]] != "video":
                    atom["contract"]["evidence"].append({"kind": "image", "requirement": "rendered projectile"})
    spec_path.write_text(json.dumps(spec))
    data["artifacts"]["checkpoints"][0]["specification"]["sha256"] = file_sha256(spec_path)
    kept = []
    for repeat, raw in zip(run["repeats"], _fixture_batches(tmp_path, run), strict=True):
        checks = raw["scenarios"][0]["checks"]
        assert len(checks) == 1  # The fixture uses independent single-case replies.
        if checks[0]["atom_id"] in by_atom:
            shutil.rmtree((work / repeat["judgment"]).parent)
        else:
            kept.append(repeat)
    run["repeats"] = kept
    if unplannable:
        plan = json.loads((work / "plan.json").read_text())
        plan["unplannable"] = []
        for scenario in plan["scenarios"]:
            remaining = []
            for check in scenario["atomic_checks"]:
                if check["atom_id"] in by_atom:
                    plan["unplannable"].append({"atom_id": check["atom_id"], "case_id": check["case_id"],
                                               "reason": "Capture does not support the frozen evidence modality."})
                else:
                    remaining.append(check)
            scenario["atomic_checks"] = remaining
        plan["scenarios"] = [row for row in plan["scenarios"] if row["atomic_checks"]]
        (work / "plan.json").write_text(json.dumps(plan))
        runtime = json.loads((work / "runtime.json").read_text())
        runtime = [row for row in runtime if row["id"] in {s["id"] for s in plan["scenarios"]}]
        (work / "runtime.json").write_text(json.dumps(runtime))
    result = json.loads((work / "result.json").read_text())
    for row in result["results"][0]["diagnostics"]:
        if row["atom_id"] in by_atom:
            row.update(status="UNKNOWN", judgment_completed=False,
                       unknown_reason="unplannable_adapter_route" if unplannable else "capability_unavailable",
                       evidence_refs=[], repeat_judgments=[])
            # Native unplannable diagnostics do not copy the atom's contract.
            row.pop("contract", None)
    result.update(attach_evidence_contracts(
        result["results"], work=work, harness_id="codex+gpt-test",
        spec_sha256=canonical_hash(spec), source_hashes=result["source_sha256"],
        plan_path=work / "plan.json", runtime_path=work / "runtime.json"))
    save_result(tmp_path, run, result)
    return run


def test_default_policy_needs_no_quality_packet_or_external_approval_hash(tmp_path):
    data = document(tmp_path)
    report = evaluate(data, base_dir=tmp_path)
    assert report["policy"] == "practical"
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["candidate_score"] == 1
    assert report["formal_ranking"] is True
    assert report["evaluator_certified"] is False
    assert {n["kind"] for n in report["quality_notes"]} == {"rubric_review", "validation", "controls"}


@pytest.mark.parametrize("controls", [
    "not-an-object", [], False,
    {"negative_controls": {"id": "not-a-list"}},
    {"positive_control": "not-an-object"},
    {"negative_controls": ["not-an-object"]},
    {"positive_control": {"expected": "not-an-object"}},
    {"positive_control": {"id": "bad-manifest", "directory": "candidate", "files": ["not-a-mapping"],
                          "expected": {"C1.a1": "PASS"}}},
])
def test_malformed_optional_controls_do_not_invalidate_real_candidate_judgments(tmp_path, controls):
    data = document(tmp_path)
    data["artifacts"]["checkpoints"][0]["controls"] = controls
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["result_status"] == "COMPLETED" and report["formal_ranking"] is True
    assert report["candidate_score"] == 1
    notes = [row for row in report["quality_notes"] if row["kind"] in {"control", "controls"}]
    assert len(notes) == 1 and notes[0]["status"] == "invalid"


@pytest.mark.parametrize("bad_collection", [True, False])
def test_malformed_optional_control_keeps_valid_control_siblings(tmp_path, bad_collection):
    data = archived_release(tmp_path, visual=True)
    controls = data["artifacts"]["checkpoints"][0]["controls"]
    good_id = controls["positive_control"]["id"]
    controls["negative_controls"] = {"id": "not-a-list"} if bad_collection else ["not-an-object"]
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY" and report["candidate_score"] == 1
    assert any(row.get("id") == good_id and row["status"] == "matched" for row in report["quality_notes"])
    assert any(row["status"] == "invalid" for row in report["quality_notes"])


def test_malformed_positive_control_does_not_skip_valid_negative_control(tmp_path):
    data = archived_release(tmp_path, visual=True)
    controls = data["artifacts"]["checkpoints"][0]["controls"]
    good_id = controls["negative_controls"][0]["id"]
    controls["positive_control"] = False
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY"
    assert any(row.get("id") == good_id and row["status"] == "matched" for row in report["quality_notes"])
    assert any(row["status"] == "invalid" for row in report["quality_notes"])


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
def test_completed_unknown_earns_zero_without_becoming_a_confirmed_failure(tmp_path, first):
    data = document(tmp_path)
    votes(tmp_path, data, {"C1.a1": [first, first], "C1.a2": ["UNKNOWN", "UNKNOWN"]})
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == ("READY" if first == "PASS" else "INCONCLUSIVE"), report["failed_reasons"]
    assert report["usable_signal"] is (first == "PASS")
    assert report["result_status"] == "COMPLETED"
    assert report["candidate_score"] == 0
    assert report["candidate_score_available"] is True
    assert report["candidate_score_exact"] is False
    assert report["grading_policy"] == "pass_only_unknown_zero"
    assert (report["candidate_score_lower"], report["candidate_score_upper"]) == (0, 1)
    assert report["score_status"] == "SCORED_WITH_UNKNOWN"
    # Enhanced Plan B: single-parent UNKNOWN has 0% decisive coverage (< 80% floor),
    # so formal_ranking is False even when status is READY.
    assert report["formal_ranking"] is False
    if first == "PASS":
        assert report["formal_ranking_reason"] == "below_formal_coverage_threshold"
    assert report["verified_checkpoints"][0]["parents"][0]["verdict"] == "UNKNOWN"
    assert report["final_scores"]["combined"]["failed"] == 0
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
    assert report["candidate_score"] == 0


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
        assert report["candidate_score"] == 0 and report["formal_ranking"] is False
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
    if root_cause == "flip":
        # Unarbitrated 2-slot repeat flip withholds formal_ranking until arbitrated (Plan 1).
        assert report["formal_ranking"] is False
        assert report["formal_ranking_reason"] == "repeatability_unverified"
    else:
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


def test_known_false_unknown_cannot_be_awarded_zero_as_a_valid_unknown(tmp_path):
    data = document(tmp_path)
    votes(tmp_path, data, {"C1.a1": ["UNKNOWN"] * 2, "C1.a2": ["PASS"] * 2})
    data["known_judgment_errors"] = [{"atom_id": "C1.a1", "type": "false_unknown"}]
    report = evaluate(data, base_dir=tmp_path)
    assert report["candidate_score"] is None and not report["candidate_score_available"]
    checkpoint = report["verified_checkpoints"][0]
    assert checkpoint["candidate"]["statuses"]["C1.a1"] == "UNKNOWN"
    assert checkpoint["score_exclusions"][0]["original_verdict"] == "UNKNOWN"


@pytest.mark.parametrize("unavailable", [False, True])
def test_unreliable_prerequisite_does_not_become_a_zero_in_another_parent(unavailable):
    cases = [
        {"atom_id": "a", "case_id": "default", "judgment_completed": not unavailable, "prerequisites": []},
        {"atom_id": "c", "case_id": "default", "judgment_completed": True, "prerequisites": []},
        {"atom_id": "b", "case_id": "default", "judgment_completed": True,
         "prerequisites": [{"atom_id": "a", "case_id": "default"}]},
    ]
    invalid = _ineligible_score_cases(cases, set() if unavailable else {("a", "default")})
    spec = {"input": {"rubrics": [{"id": "P1"}, {"id": "P2"}]},
            "detailed_rubrics": {"rubrics": [
                {"criterion_id": "P1", "atoms": [{"id": "a"}, {"id": "c"}]},
                {"criterion_id": "P2", "atoms": [{"id": "b"}]}]}}
    result = _parent_scores(spec, {
        "statuses": {"a": "UNKNOWN", "c": "FAIL", "b": "UNKNOWN"}, "cases": cases,
        "ineligible_score_atoms": [aid for aid, _ in invalid]}, {"a", "b", "c"})
    assert result["parents"][0]["verdict"] == "FAIL"  # The independent error still counts.
    assert result["parents"][1]["score_eligible"] is False
    assert result["score"] is None and not result["score_available"]


def test_known_false_pass_already_quarantined_by_repeat_disagreement_does_not_block_parent_zero(tmp_path):
    data = document(tmp_path, failing=True)
    votes(tmp_path, data, {"C1.a1": ["FAIL", "FAIL"], "C1.a2": ["PASS", "UNKNOWN"]})
    data["known_judgment_errors"] = [{"atom_id": "C1.a2", "repeat": 1, "type": "false_pass",
                                     "reason": "Rendered world motion was missed."}]
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY" and report["candidate_score"] == 0
    assert report["evaluation_issues"] and report["repeatability"]["flipped_pairs"] == 1
    exclusion, = report["verified_checkpoints"][0]["score_exclusions"]
    assert exclusion["atom_id"] == "C1.a2"
    assert exclusion["original_verdict"] == exclusion["score_verdict"] == "UNKNOWN"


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
    assert result["score_available"] is False  # No completed case records were supplied.
    assert result["score_lower"] == 2 / 3 and result["score_upper"] == 1


@pytest.mark.parametrize("sibling_status,expected_exact", [("PASS", False), ("FAIL", True)])
def test_parent_exactness_does_not_use_rounded_interval_equality(sibling_status, expected_exact):
    spec = {"input": {"rubrics": [{"id": "C1", "weight": 1}, {"id": "C2", "weight": 1e-18}]},
            "detailed_rubrics": {"rubrics": [
        {"criterion_id": "C1", "atoms": [{"id": "a"}]},
        {"criterion_id": "C2", "atoms": [{"id": "b"}, {"id": "c"}]},
    ]}}
    candidate = {"statuses": {"a": "PASS", "b": sibling_status, "c": "UNKNOWN"},
                 "cases": [{"atom_id": aid, "judgment_completed": True} for aid in ("a", "b", "c")]}
    result = _parent_scores(spec, candidate, {"a", "b", "c"})
    assert result["score_lower"] == result["score_upper"] == 1  # Tiny weight rounds away.
    assert result["parents"][1]["verdict"] == ("FAIL" if expected_exact else "UNKNOWN")
    assert result["score_exact"] is expected_exact
    assert result["score"] == 1
    assert result["score_available"] is True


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


def test_exact_final_checkpoint_keeps_earlier_unknown_and_its_zero_award(monkeypatch):
    from app.services.score_statistics import score_tracks

    def tracks(verdict):
        return score_tracks([{"criterion_id": "C1", "verdict": verdict, "weight": 1,
                              "processing_completed": True, "judgments_completed": True}])

    monkeypatch.setattr("app.services.release_artifacts.verify_release_artifacts", lambda *a, **k: {
        "ready": True, "full_task": True, "failed_reasons": [], "scope": {"kind": "task"},
        "checkpoints": [
            {"checkpoint": 1, "score_exact": False, "score_available": True,
             "usable_signal": True, "candidate": {"cases": []},
             "score_tracks": tracks("UNKNOWN")},
            {"checkpoint": 2, "score_exact": True, "score_valid": True, "score": 1,
             "score_lower": 1, "score_upper": 1, "usable_signal": True,
             "score_scope": "original_parent_rubrics", "score_scope_complete": True,
             "scoped_parent_scores": [], "candidate": {"cases": []}, "score_tracks": tracks("PASS")},
        ]})
    report = evaluate({"task": "T001", "final_checkpoint": 2})
    assert report["status"] == "READY"
    assert report["candidate_score"] == 1 and report["candidate_score_exact"] is True
    # Enhanced Plan B: cp1 has 0% decisive coverage (< 80% floor), so full-trajectory
    # formal_ranking is False even though final cp2 is exact.
    assert report["full_score_exact"] is False and report["formal_ranking"] is False
    assert report["formal_ranking_reason"] == "below_formal_coverage_threshold"
    assert report["final_scores"]["combined"]["score"] == 1
    assert report["trajectory_scores"]["combined"]["score"] == .5
    assert report["trajectory_scores"]["combined"]["score_exact"] is False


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
    assert report["candidate_score"] == 0
    assert report["judgment_completed"] is True and report["capability_unavailable_cases"] == 0
    assert report["repeatability"]["completed_pairs"] == report["repeatability"]["stable_unknown_pairs"] == 1
    case = report["verified_checkpoints"][0]["candidate"]["cases"][0]
    assert case["repeats"] == 2 and case["verdicts"] == ["UNKNOWN", "UNKNOWN"]


@pytest.mark.parametrize("kind", ["geometry", "video", "audio"])
@pytest.mark.parametrize("unplannable", [False, True])
def test_real_capability_gap_is_processed_without_calls_or_a_stability_vote(tmp_path, kind, unplannable):
    data = document(tmp_path, individual=True, failing=True)
    run = unavailable(tmp_path, data, {"C1.a2": kind}, unplannable=unplannable)
    frozen = (tmp_path / run["directory"] / "result.json").read_bytes()
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["result_status"] == "COMPLETED" and report["processing_completed"] is True
    assert report["judgment_completed"] is False and report["capability_unavailable_cases"] == 1
    assert report["candidate_score"] == report["candidate_score_lower"] == report["candidate_score_upper"] == 0
    assert report["formal_ranking"] is True
    checkpoint = report["verified_checkpoints"][0]
    parent = checkpoint["parents"][0]
    assert parent["processing_completed"] is True and parent["judgments_completed"] is False
    assert parent["weight"] == 3 and parent["verdict"] == "FAIL"
    candidate = checkpoint["candidate"]
    assert candidate["processing_completed"] is True and candidate["judgment_completed"] is False
    assert candidate["judge_models"] == ["gpt-test"] and candidate["judge_policies"]["C1.a2"] == {}
    case = candidate["cases"][1]
    assert case["processing_completed"] is True and case["judgment_completed"] is False
    assert case["verdict"] == "UNKNOWN" and case["repeats"] == 0 and case["verdicts"] == []
    assert case["stable"] is None and case["unknown_reason"] == "capability_unavailable"
    disposition = case["disposition"]
    assert disposition["unsupported_evidence"] == [kind]
    assert disposition["spec_sha256"] == canonical_hash(json.loads((tmp_path / "spec.json").read_text()))
    assert disposition["plan_sha256"] == run["files"]["plan.json"]
    assert disposition["runtime_sha256"] == run["files"]["runtime.json"]
    assert disposition["source_sha256"] == candidate["source_sha256"]
    assert all(len(disposition[key]) == 64 for key in ("route_sha256", "capability_sha256", "evaluator_code_sha256"))
    assert report["repeatability"] == {
        "completed_pairs": 1, "stable_pairs": 1, "stable_unknown_pairs": 0, "flipped_pairs": 0, "agreement": 1}
    assert (tmp_path / run["directory"] / "result.json").read_bytes() == frozen


def test_all_capability_gaps_are_completed_but_inconclusive(tmp_path):
    data = document(tmp_path, individual=True)
    run = unavailable(tmp_path, data, {"C1.a1": "audio", "C1.a2": "geometry"}, unplannable=True)
    assert run["repeats"] == []
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "INCONCLUSIVE", report["failed_reasons"]
    assert report["processing_completed"] is True and report["judgment_completed"] is False
    assert report["result_status"] == "COMPLETED" and report["usable_signal"] is False
    assert report["candidate_score"] is None and report["formal_ranking"] is False
    assert (report["candidate_score_lower"], report["candidate_score_upper"]) == (0, 1)
    assert report["repeatability"]["completed_pairs"] == report["repeatability"]["stable_unknown_pairs"] == 0
    assert report["repeatability"]["agreement"] is None and report["capability_unavailable_cases"] == 2
    candidate = report["verified_checkpoints"][0]["candidate"]
    assert candidate["repeats"] == 0 and candidate["judge_models"] == []
    assert candidate["judge_policies"] == {"C1.a1": {}, "C1.a2": {}}


def test_supported_pass_and_capability_gap_keep_original_unknown_weight(tmp_path):
    data = document(tmp_path, individual=True)
    unavailable(tmp_path, data, {"C1.a2": "geometry"})
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY"
    assert report["candidate_score"] is None and report["formal_ranking"] is False
    assert (report["candidate_score_lower"], report["candidate_score_upper"]) == (0, 1)
    assert report["verified_checkpoints"][0]["parents"][0]["weight"] == 3


@pytest.mark.parametrize("dependent", ["PASS", "FAIL"])
def test_supported_verdict_depending_on_unavailable_case_is_preserved_and_quarantined(tmp_path, dependent):
    data = document(tmp_path, individual=True, failing=dependent == "FAIL")
    unavailable(tmp_path, data, {"C1.a2": "audio"}, unplannable=True)
    dependencies(tmp_path, data, {("C1.a1", "default"): [("C1.a2", "default")]})
    report = evaluate(data, base_dir=tmp_path)
    checkpoint = report["verified_checkpoints"][0]
    assert checkpoint["candidate"]["statuses"]["C1.a1"] == dependent
    assert checkpoint["scoring_statuses"] == {"C1.a1": "UNKNOWN", "C1.a2": "UNKNOWN"}
    assert checkpoint["score_exclusions"][0]["reason"]["kind"] == "unmet_prerequisite"
    assert report["status"] == "INCONCLUSIVE" and report["candidate_score"] is None
    assert report["repeatability"]["completed_pairs"] == 1


@pytest.mark.parametrize("defect", ["missing_repeat", "supported_unplannable", "forced_route",
                                    "missing_diagnostic", "false_decisive", "pretend_completed",
                                    "stale_source", "stale_spec", "stale_plan", "stale_runtime", "stale_code"])
def test_capability_disposition_cannot_hide_supported_omissions_or_identity_errors(tmp_path, defect):
    from scripts.plan_evaluation import plan_specification

    data = document(tmp_path, individual=True, failing=True)
    run = unavailable(tmp_path, data, {"C1.a2": "audio"},
                      unplannable=defect == "supported_unplannable")
    work = tmp_path / run["directory"]
    result = json.loads((work / "result.json").read_text())
    row = result["results"][0]["diagnostics"][1]
    if defect == "missing_repeat":
        run["repeats"].pop()
    elif defect in {"supported_unplannable", "forced_route"}:
        path = tmp_path / "spec.json"
        spec = json.loads(path.read_text())
        spec["detailed_rubrics"]["rubrics"][0]["atoms"][1]["contract"]["evidence"] = [
            {"kind": "image", "requirement": "rendered projectile"}]
        path.write_text(json.dumps(spec))
        bundle = data["artifacts"]["checkpoints"][0]
        bundle["specification"]["sha256"] = file_sha256(path)
        for d in result["results"][0]["diagnostics"]:
            d["evidence_contract"]["spec_sha256"] = canonical_hash(spec)
        if defect == "forced_route":
            plan = plan_specification(spec, bundle["specification"]["sha256"])
            plan["atoms"][1].update(route="runtime_unsupported", override_reason="No time to judge",
                                    reviewed_by="fixture-reviewer")
            path = tmp_path / "evaluation-plan.json"
            path.write_text(json.dumps(plan))
            bundle["evaluation_plan"] = {"path": path.name, "sha256": file_sha256(path)}
    elif defect == "missing_diagnostic":
        result["results"][0]["diagnostics"].pop()
    elif defect == "false_decisive":
        row.update(status="FAIL")
        row["evidence_contract"].update(observed_verdict="FAIL", coverage=1)
    elif defect == "pretend_completed":
        row["judgment_completed"] = True
        row["evidence_contract"].update(admission_status="accepted", execution_status="completed",
                                        required_evidence=["audio", "image"])
    elif defect.startswith("stale_"):
        field = {"source": "source_sha256", "spec": "spec_sha256", "plan": "plan_sha256",
                 "runtime": "runtime_sha256", "code": "evaluator_code_sha256"}[defect.removeprefix("stale_")]
        row["evidence_contract"][field] = "a" * 64
    save_result(tmp_path, run, result)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED", report
    assert report["result_status"] == "INCOMPLETE" and report["formal_ranking"] is False
    expected_reason = {
        "missing_repeat": "at least two independent", "supported_unplannable": "plan does not bind",
        "forced_route": "evidence is not formally admitted", "missing_diagnostic": "result does not cover",
        "false_decisive": "invalid capability-unavailable diagnostic",
        "pretend_completed": "at least two independent",
    }.get(defect, f"{defect.removeprefix('stale_')}_sha256 differs from archived files")
    if defect == "stale_code":
        expected_reason = "evaluator_code_sha256 differs from archived files"
    assert any(expected_reason in reason for reason in report["failed_reasons"]), report["failed_reasons"]


def test_capability_disposition_does_not_discard_existing_raw_replies(tmp_path):
    data = document(tmp_path, individual=True)
    run = candidate_run(data)
    unsupported_replies = [copy.deepcopy(raw) for raw in _fixture_batches(tmp_path, run)
                           if raw["scenarios"][0]["checks"][0]["atom_id"] == "C1.a2"]
    unavailable(tmp_path, data, {"C1.a2": "audio"})
    for raw in unsupported_replies:
        raw["scenarios"][0]["checks"][0].update(
            status="UNKNOWN", unknown_reason="insufficient_evidence", evidence_refs=[])
    _replace_fixture_batches(tmp_path, run, _fixture_batches(tmp_path, run) + unsupported_replies)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED"
    assert any("cannot discard raw judge replies" in reason for reason in report["failed_reasons"])


def retained_attempt(tmp_path, run, *, status="UNKNOWN", atom_id="C1.a2", acceptance="accepted"):
    from unittest.mock import patch
    from app.services.deepseek_judge import invoke_deepseek_json
    from app.services.judge_provenance import InvocationResult, bind_accepted, record_host_validation, sha256
    from app.services.scoring import JudgeUnmeasurable
    from test_release_readiness import _archive_provider_reply

    work = tmp_path / run["directory"]
    history = work / "retained-attempt"
    if acceptance == "provider_failed":
        with patch.dict("os.environ", {"JUDGE_API_KEY": "offline-fixture", "JUDGE_USE_CURL": "0"}), \
                patch("urllib.request.urlopen", side_effect=TimeoutError("offline transport timeout")), \
                pytest.raises(JudgeUnmeasurable, match="transport failed"):
            invoke_deepseek_json(history, "Offline release fixture", "judgment", "gpt-test", 1, [])
    else:
        raw = {"valid": True, "issues": [], "scenario_id": "shot", "atom_id": atom_id,
               "case_id": "default", "status": status, "reasoning": "Retained original response.",
               "unknown_reason": "insufficient_evidence" if status == "UNKNOWN" else None,
               "evidence_refs": [] if status == "UNKNOWN" else [{"kind": "state", "event_index": 1}]}
        repeat = _archive_provider_reply(work, history.name, raw)
        process = json.loads((work / repeat["process"]).read_text())
        response = InvocationResult(raw, process["invocation"])
        diagnostic = {**raw, "judgment_completed": True,
                      "evidence_refs": [{"scenario_id": "shot", **ref} for ref in raw["evidence_refs"]]}
        if acceptance != "unvalidated":
            record_host_validation(history, response, acceptance == "accepted",
                                   normalized=diagnostic if acceptance == "accepted" else None,
                                   error=None if acceptance == "accepted" else "Invalid evidence; repair required.")
        if acceptance == "accepted":
            prompt = (history / process["invocation"] / "prompt.txt").read_bytes()
            (history / "prompt.txt").write_bytes(prompt)
            document = {"atomic_check": response, "diagnostic": diagnostic, "input_prompt_sha256": sha256(prompt)}
            accepted = bind_accepted(history, "judgment", response, document)
            (history / "accepted.json").write_text(json.dumps(accepted))
        # Simulate removing a listed reply while its archived files are retained.
        run["repeats"].append(repeat)
        run["repeats"].pop()
    _refresh_run_manifest(work, run)
    return history


@pytest.mark.parametrize("status", ["UNKNOWN", "FAIL", "PASS"])
@pytest.mark.parametrize("outer_receipt", [True, False])
def test_capability_disposition_cannot_hide_retained_accepted_reply_by_omitting_repeat(tmp_path, status, outer_receipt):
    data = document(tmp_path, individual=True, failing=True)
    run = unavailable(tmp_path, data, {"C1.a2": "audio"})
    history = retained_attempt(tmp_path, run, status=status)
    if not outer_receipt:
        (history / "accepted.json").unlink()  # The immutable invocation acceptance remains.
        _refresh_run_manifest(tmp_path / run["directory"], run)
    assert any(name.endswith("/accepted.json") for name in run["files"])
    assert all(not row["judgment"].startswith("retained-attempt/") for row in run["repeats"])
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED"
    assert any("retained accepted judgment" in reason for reason in report["failed_reasons"])


def test_capability_disposition_cannot_hide_on_disk_acceptance_by_omitting_manifest_entry(tmp_path):
    data = document(tmp_path, individual=True, failing=True)
    run = unavailable(tmp_path, data, {"C1.a2": "audio"})
    history = retained_attempt(tmp_path, run)
    work = tmp_path / run["directory"]
    retained = list(history.glob("invocations/*/accepted.json"))
    assert retained
    for path in retained:
        run["files"].pop(str(path.relative_to(work)))
    assert all(path.is_file() for path in retained)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED"
    assert any("retained acceptance not in manifest" in reason for reason in report["failed_reasons"])


@pytest.mark.parametrize("acceptance", ["provider_failed", "host_rejected", "unvalidated", "other_atom"])
def test_retained_unaccepted_attempts_and_other_atoms_do_not_become_repeats_or_block_capability_gap(tmp_path, acceptance):
    data = document(tmp_path, individual=True, failing=True)
    run = unavailable(tmp_path, data, {"C1.a2": "audio"})
    retained_attempt(tmp_path, run, status="FAIL", atom_id="C1.a1" if acceptance == "other_atom" else "C1.a2",
                     acceptance="accepted" if acceptance == "other_atom" else acceptance)
    log = tmp_path / run["directory"] / "unrelated-log.json"
    log.write_text(json.dumps({"atom_id": "C1.a2", "status": "FAIL", "note": "Untrusted arbitrary log."}))
    _refresh_run_manifest(tmp_path / run["directory"], run)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["candidate_score"] == 0 and report["capability_unavailable_cases"] == 1
    assert report["repeatability"]["completed_pairs"] == report["repeatability"]["stable_pairs"] == 1
    case = report["verified_checkpoints"][0]["candidate"]["cases"][1]
    assert case["repeats"] == 0 and case["verdicts"] == [] and case["judgment_completed"] is False


def test_strict_certification_does_not_accept_a_processing_only_disposition(tmp_path):
    from app.services.release_artifacts import ArtifactError, _verify_run
    from scripts.plan_evaluation import plan_specification, verified_plan_rows

    data = document(tmp_path, individual=True, failing=True)
    run = unavailable(tmp_path, data, {"C1.a2": "audio"})
    spec = json.loads((tmp_path / "spec.json").read_text())
    routes = verified_plan_rows(spec, plan_specification(spec, file_sha256(tmp_path / "spec.json")))
    with pytest.raises(ArtifactError, match="UNKNOWN, missing or inconsistent"):
        _verify_run(run, tmp_path, spec, set(routes), routes, strict_certification=True)


def test_cli_defaults_practical_and_strict_is_explicit(tmp_path, capsys):
    data = document(tmp_path)
    path = tmp_path / "release-input.json"
    path.write_text(json.dumps(data))
    assert main([str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["policy"] == "practical"
    assert main([str(path), "--strict-certification"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["policy"] == "strict_certification" and report["status"] == "REVIEW_REQUIRED"

import copy
import json

import pytest

from scripts.release_readiness import _evaluate_summary as evaluate, evaluate as evaluate_release, main


def ready_input():
    return {
        "task": "T001",
        "final_checkpoint": 10,
        "validation": {
            "channels": {
                "static": {"atoms": 4, "expected_judgments": 8,
                           "missing_judgments": 0, "stability": 0.90},
                "visual": {"atoms": 3, "expected_judgments": 6,
                           "missing_judgments": 0, "stability": 1.0},
                "runtime": {"atoms": 5, "expected_judgments": 10,
                            "missing_judgments": 0, "stability": 0.95},
            },
        },
        "rubric_review": {
            "approved": True,
            "open_issues": 0,
            "requirement_coverage": {"source": 1.0, "requirements": 1.0},
            "resolved_conflicts": [{"id": "conflict-1", "reviewed_by": "reviewer-b"}],
            "reviewed_by": "reviewer-a",
        },
        "candidate": {
            "model": "opus5.5",
            "checkpoint": 10,
            "score": 0.40,
            "score_lower": 0.35,
            "score_upper": 0.55,
            "coverage": 1.0,
            "admission_status": "accepted",
            "formal_ranking": True,
        },
        "controls": {
            "positive_control": {"id": "known-good", "known_achievable": True, "verdict": "PASS"},
            "negative_controls": [{"id": "known-bad", "verdict": "FAIL", "expected": "FAIL"}],
        },
    }


def test_all_gates_pass_and_preserve_evidence_identity():
    document = ready_input()
    original = copy.deepcopy(document)
    report = evaluate(document)
    assert document == original
    assert report["status"] == "READY"
    assert report["difficulty_status"] == "MET"
    assert all(report[name] for name in (
        "infrastructure_ready", "rubric_ready", "calibration_ready", "controls_ready",
        "candidate_score_valid", "difficulty_met",
    ))
    assert report["failed_reasons"] == []
    assert report["evidence_identity"] == {
        "task": "T001",
        "final_checkpoint": 10,
        "candidate": {"model": "opus5.5", "checkpoint": 10},
        "rubric_review": {"reviewed_by": "reviewer-a", "resolved_conflicts": ["conflict-1"]},
        "controls": {"positive_control": "known-good", "negative_controls": ["known-bad"]},
    }
    assert evaluate(document) == report


@pytest.mark.parametrize("channel", ["static", "visual", "runtime"])
def test_any_channel_judgment_gap_blocks_infrastructure(channel):
    document = ready_input()
    document["validation"]["channels"][channel]["missing_judgments"] = 1
    report = evaluate(document)
    assert report["infrastructure_ready"] is False
    assert report["status"] != "READY"
    assert f"infrastructure:{channel}_missing_judgments=1" in report["failed_reasons"]


@pytest.mark.parametrize("stability", [None, 0.8999])
def test_stability_must_be_present_and_reach_point_nine(stability):
    document = ready_input()
    document["validation"]["channels"]["visual"]["stability"] = stability
    report = evaluate(document)
    assert report["calibration_ready"] is False
    assert report["infrastructure_ready"] is True
    assert report["status"] != "READY"


def test_channel_without_atoms_does_not_invent_stability():
    document = ready_input()
    document["validation"]["channels"]["visual"] = {
        "atoms": 0, "expected_judgments": 0, "missing_judgments": 0, "stability": None,
    }
    report = evaluate(document)
    assert report["calibration_ready"] is True
    assert report["status"] == "READY"


def test_missing_channel_is_not_silently_ignored():
    document = ready_input()
    del document["validation"]["channels"]["runtime"]
    report = evaluate(document)
    assert report["infrastructure_ready"] is False
    assert report["calibration_ready"] is False
    assert "infrastructure:runtime_channel_missing" in report["failed_reasons"]


@pytest.mark.parametrize("field,value", [
    ("approved", False),
    ("open_issues", 1),
    ("reviewed_by", None),
])
def test_rubric_review_requires_approval_no_issues_and_reviewer(field, value):
    document = ready_input()
    document["rubric_review"][field] = value
    report = evaluate(document)
    assert report["rubric_ready"] is False
    assert report["status"] == "REVIEW_REQUIRED"


@pytest.mark.parametrize("kind", ["source", "requirements"])
def test_source_and_requirement_coverage_must_both_be_complete(kind):
    document = ready_input()
    document["rubric_review"]["requirement_coverage"][kind] = 0.99
    report = evaluate(document)
    assert report["rubric_ready"] is False
    assert f"rubric:{kind.rstrip('s')}_coverage=0.99_incomplete" in report["failed_reasons"]


def test_scalar_requirement_coverage_and_explicit_source_coverage_are_supported():
    document = ready_input()
    document["rubric_review"]["requirement_coverage"] = 1.0
    document["rubric_review"]["source_coverage"] = 1.0
    assert evaluate(document)["rubric_ready"] is True
    document["rubric_review"]["source_coverage"] = 0.5
    assert evaluate(document)["rubric_ready"] is False


def test_every_resolved_conflict_needs_its_own_review():
    document = ready_input()
    document["rubric_review"]["resolved_conflicts"].append({"id": "conflict-2"})
    report = evaluate(document)
    assert report["rubric_ready"] is False
    assert "rubric:resolved_conflict_1_missing_review" in report["failed_reasons"]
    assert report["evidence_identity"]["rubric_review"]["resolved_conflicts"] == [
        "conflict-1", "conflict-2",
    ]


@pytest.mark.parametrize("positive", [
    None,
    {"id": "known-good", "verdict": "FAIL"},
    {"id": "unproven", "known_achievable": False, "verdict": "PASS"},
])
def test_positive_control_must_be_known_achievable_and_pass(positive):
    document = ready_input()
    document["controls"]["positive_control"] = positive
    report = evaluate(document)
    assert report["controls_ready"] is False
    assert report["status"] != "READY"


@pytest.mark.parametrize("negative", [
    [],
    [{"id": "bad", "verdict": "PASS", "expected": "FAIL"}],
    [{"id": "not-negative", "verdict": "PASS", "expected": "PASS"}],
])
def test_negative_controls_must_exist_and_fail_as_expected(negative):
    document = ready_input()
    document["controls"]["negative_controls"] = negative
    report = evaluate(document)
    assert report["controls_ready"] is False
    assert report["status"] != "READY"


@pytest.mark.parametrize("field,value", [
    ("model", "other-model"),
    ("checkpoint", 9),
    ("admission_status", "diagnostic"),
])
def test_candidate_must_be_the_selected_sota_final_accepted_result(field, value):
    document = ready_input()
    document["candidate"][field] = value
    report = evaluate(document)
    assert report["candidate_score_valid"] is False
    assert report["quality_ready"] is False
    assert report["difficulty_met"] is True
    assert report["status"] == "REVIEW_REQUIRED"


def test_formal_ranking_defaults_to_false():
    document = ready_input()
    del document["candidate"]["formal_ranking"]
    report = evaluate(document)
    assert report["candidate_score_valid"] is False
    assert "candidate:formal_ranking_false_or_missing" in report["failed_reasons"]
    assert report["status"] != "READY"


def test_incomplete_coverage_cannot_turn_unknown_into_a_zero_score():
    document = ready_input()
    document["candidate"].update(score=0.0, score_lower=0.0, score_upper=0.5, coverage=0.5)
    report = evaluate(document)
    assert report["candidate_score_valid"] is False
    assert report["quality_ready"] is False
    assert report["difficulty_status"] == "MET"
    assert report["difficulty_met"] is True
    assert report["status"] == "REVIEW_REQUIRED"
    assert "candidate:coverage=0.5_incomplete_UNKNOWN_not_zero" in report["failed_reasons"]


@pytest.mark.parametrize("lower,upper,status,met,action", [
    (0.40, 0.649, "MET", True, "ACCEPT"),
    (0.40, 0.65, "REVIEW_REQUIRED", False, "REVIEW_REQUIRED"),
    (0.65, 0.80, "NEEDS_HARDENING", False, "HARDEN_TASK"),
])
def test_difficulty_is_independent_of_quality_readiness(lower, upper, status, met, action):
    document = ready_input()
    document["candidate"].update(score=lower, score_lower=lower, score_upper=upper)
    report = evaluate(document)
    assert report["quality_ready"] is True
    assert report["status"] == "READY"
    assert report["difficulty_status"] == status
    assert report["difficulty_met"] is met
    assert report["recommended_action"] == action
    if status == "NEEDS_HARDENING":
        assert "difficulty:task_or_rubric_needs_hardening_not_game_scoring_error" in report["failed_reasons"]


def test_missing_sota_review_or_controls_never_ready():
    for field in ("candidate", "rubric_review", "controls"):
        document = ready_input()
        del document[field]
        report = evaluate(document)
        assert report["quality_ready"] is False
        assert report["status"] != "READY"
        assert report["failed_reasons"]
        assert report["evidence_identity"]["task"] == "T001"


def test_custom_sota_model_is_explicit():
    document = ready_input()
    document["candidate"]["model"] = "gpt6"
    assert evaluate(document, "gpt6")["status"] == "READY"
    assert evaluate(document)["status"] == "REVIEW_REQUIRED"


def test_json_cli_rejects_unbacked_summaries(tmp_path, capsys):
    path = tmp_path / "readiness.json"
    path.write_text(json.dumps(ready_input()), encoding="utf-8")
    assert main([str(path)]) == 1
    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "REVIEW_REQUIRED"
    assert first["formal_ranking"] is False
    assert any("checkpoint_artifacts_missing" in reason for reason in first["failed_reasons"])
    assert main([str(path)]) == 1
    assert json.loads(capsys.readouterr().out) == first


@pytest.mark.parametrize("case,expected", [
    ("accept", "ACCEPT"),
    ("harden", "HARDEN_TASK"),
    ("rubric", "REVISE_RUBRIC"),
    ("evaluation", "RETRY_EVALUATION"),
    ("controls", "ADD_CONTROLS"),
    ("candidate", "RUN_FINAL_SOTA"),
    ("review", "REVIEW_REQUIRED"),
])
def test_recommended_action_uses_existing_gates(case, expected):
    document = ready_input()
    if case == "harden":
        document["candidate"].update(score=0.8, score_lower=0.8, score_upper=0.8)
    elif case == "rubric":
        document["rubric_review"]["approved"] = False
    elif case == "evaluation":
        document["validation"]["channels"]["static"]["missing_judgments"] = 1
    elif case == "controls":
        document["controls"]["negative_controls"] = []
    elif case == "candidate":
        document["candidate"]["checkpoint"] = 9
    elif case == "review":
        document["candidate"]["score_upper"] = 0.65
    report = evaluate(document)
    assert report["recommended_action"] == expected
    assert report["excluded_from_benchmark"] is False


def reviewed_drop():
    return {
        "decision": "drop",
        "core_requirements_unavailable": True,
        "repair_attempts": [{"id": "repair-1", "outcome": "core evidence still unavailable"}],
        "reason": "Core requirements cannot be observed with the supported evidence channels.",
        "reviewed_by": "human-reviewer",
    }


def test_complete_manual_drop_review_excludes_task():
    document = ready_input()
    document["feasibility"] = reviewed_drop()
    report = evaluate(document)
    assert report["recommended_action"] == "DROP_TASK"
    assert report["excluded_from_benchmark"] is True
    assert report["status"] == "REVIEW_REQUIRED"


@pytest.mark.parametrize("field,value", [
    ("decision", None),
    ("core_requirements_unavailable", False),
    ("repair_attempts", []),
    ("reason", ""),
    ("reviewed_by", None),
])
def test_incomplete_manual_drop_review_requires_review(field, value):
    document = ready_input()
    document["feasibility"] = reviewed_drop()
    if value is None:
        del document["feasibility"][field]
    else:
        document["feasibility"][field] = value
    report = evaluate(document)
    assert report["recommended_action"] == "REVIEW_REQUIRED"
    assert report["excluded_from_benchmark"] is False
    assert report["status"] == "REVIEW_REQUIRED"
    assert "feasibility:incomplete_manual_drop_review" in report["failed_reasons"]


def test_unknown_timeout_and_scores_never_automatically_drop_task():
    documents = []
    unknown = ready_input()
    unknown["candidate"].update(score=0.0, score_lower=0.0, score_upper=0.5, coverage=0.5)
    documents.append(unknown)
    timeout = ready_input()
    timeout["validation"]["channels"]["runtime"].update(missing_judgments=2, error="timeout")
    documents.append(timeout)
    for score in (0.1, 0.8):
        scored = ready_input()
        scored["candidate"].update(score=score, score_lower=score, score_upper=score)
        documents.append(scored)
    for document in documents:
        report = evaluate(document)
        assert report["recommended_action"] != "DROP_TASK"
        assert report["excluded_from_benchmark"] is False


def resign_review(review):
    from app.services.rubric_design.coverage_review import CoverageReview, fingerprint

    parsed = CoverageReview.model_validate(review)
    review["review_sha256"] = fingerprint(parsed.model_dump(mode="json", exclude={"review_sha256"}))


def full_review_and_spec():
    from app.services.rubric_design.coverage_review import fingerprint

    spec = {
        "input": {"checkpoint": 10, "task_prompt": "Reset scores.", "rubrics": [{"id": "P1"}]},
        "detailed_rubrics": {"checkpoint": 10, "rubrics": [
            {"criterion_id": "P1", "atoms": [{"id": "A1"}]},
        ]},
    }
    review = {
        "schema_version": "rubric-review/v1",
        "task_id": "T001",
        "checkpoint": 10,
        "specification_sha256": fingerprint(spec),
        "requirement_count": 1,
        "requirements": [{
            "requirement_id": "R1", "source_id": "prompt", "checkpoint": 10,
            "source_quote": "Reset scores.", "property": "score reset", "disposition": "covered",
            "rubric_ids": ["P1"], "atom_ids": ["A1"], "reason": "Explicitly mapped.",
        }],
        "findings": [],
        "untested_branches": [],
        "source_coverage": [{
            "source_id": "prompt", "kind": "current_prompt", "checkpoint": 10,
            "status": "reviewed", "sha256": "a" * 64,
        }],
        "reviewer": "human-reviewer",
        "reviewed_at": "2026-11-07",
        "review_sha256": "0" * 64,
    }
    resign_review(review)
    return review, spec


def test_full_rubric_contract_is_verified_instead_of_trusting_approved():
    document = ready_input()
    review, spec = full_review_and_spec()
    document["rubric_review"] = review
    document["specification"] = spec
    report = evaluate(document)
    assert "approved" not in review
    assert report["rubric_ready"] is True
    assert report["quality_ready"] is True
    assert report["status"] == "READY"
    assert report["evidence_identity"]["rubric_review"]["reviewed_by"] == "human-reviewer"


def test_full_rubric_contract_requires_specification():
    document = ready_input()
    review, _ = full_review_and_spec()
    document["rubric_review"] = review
    report = evaluate(document)
    assert report["rubric_ready"] is False
    assert report["quality_ready"] is False
    assert report["status"] == "REVIEW_REQUIRED"
    assert "rubric:specification_missing_for_verification" in report["failed_reasons"]


@pytest.mark.parametrize("defect,expected_reason", [
    ("specification", "rubric:verification_failed:"),
    ("mapping", "rubric:verification_failed:"),
    ("unresolved", "rubric:unresolved_requirements=R1"),
    ("source", "rubric:sources_not_reviewed=prompt"),
    ("review_sha256", "rubric:verification_failed:"),
])
def test_full_rubric_contract_verification_failures_block_quality(defect, expected_reason):
    document = ready_input()
    review, spec = full_review_and_spec()
    if defect == "specification":
        spec["input"]["task_prompt"] = "Changed after review."
    elif defect == "review_sha256":
        review["review_sha256"] = "0" * 64
    else:
        if defect == "mapping":
            review["requirements"][0]["atom_ids"] = ["unknown"]
        elif defect == "unresolved":
            review["requirements"][0]["disposition"] = "unresolved"
        elif defect == "source":
            review["source_coverage"][0].update(status="missing", reason="Source was not reviewed.")
        resign_review(review)
    document["rubric_review"] = review
    document["specification"] = spec
    report = evaluate(document)
    assert report["rubric_ready"] is False
    assert report["quality_ready"] is False
    assert report["recommended_action"] == "REVISE_RUBRIC"
    assert any(reason.startswith(expected_reason) for reason in report["failed_reasons"])


def test_specification_with_legacy_review_cannot_bypass_verifier(monkeypatch):
    document = ready_input()
    document["specification"] = {"input": {}, "detailed_rubrics": {}}
    calls = []

    def fail_verification(review, spec):
        calls.append((review, spec))
        raise ValueError("legacy review is not a verifiable contract")

    monkeypatch.setattr("scripts.release_readiness.verify", fail_verification)
    report = evaluate(document)
    assert calls == [(document["rubric_review"], document["specification"])]
    assert report["rubric_ready"] is False
    assert "rubric:verification_failed:ValueError:legacy review is not a verifiable contract" in report["failed_reasons"]


def archived_release(tmp_path):
    """Real files with host contracts and independent invocation records; no API calls."""
    from test_atomic_scene import candidate, specification, verdict, failure_evidence
    from test_evidence_contract import result
    from app.services.evidence_contract import attach_evidence_contracts, file_sha256
    from app.services.rubric_design.coverage_review import CoverageReview, fingerprint

    def save(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return {"path": str(path.relative_to(tmp_path)), "sha256": file_sha256(path)}

    spec = specification()
    spec_ref = save(tmp_path / "spec.json", spec)
    prompt = tmp_path / "prompt.md"
    prompt.write_text(spec["input"]["task_prompt"] + "\n" + spec["input"]["rubrics"][0]["text"])
    source_ref = {"path": "prompt.md", "sha256": file_sha256(prompt)}
    review = {"schema_version": "rubric-review/v1", "task_id": "T001", "checkpoint": 1,
              "specification_sha256": fingerprint(spec), "requirement_count": 1,
              "requirements": [{"requirement_id": "R1", "source_id": "prompt", "checkpoint": 1,
                                "source_quote": "creates one projectile", "property": "projectile count",
                                "disposition": "covered", "rubric_ids": ["C1"], "atom_ids": ["C1.a1"],
                                "reason": "Explicit requirement."}],
              "source_coverage": [{"source_id": "prompt", "kind": "current_prompt", "checkpoint": 1,
                                   "status": "reviewed", "sha256": source_ref["sha256"]}],
              "reviewer": "fixture-reviewer", "reviewed_at": "2026-11-07", "review_sha256": "0" * 64}
    review["review_sha256"] = fingerprint(CoverageReview.model_validate(review).model_dump(mode="json", exclude={"review_sha256"}))
    review_ref = save(tmp_path / "review.json", review)

    def run(name, status):
        work = tmp_path / name
        work.mkdir()
        (work / "source").mkdir()
        (work / "source/index.html").write_text("window.__arena_state={count:" + ("1" if status == "PASS" else "0") + "};")
        source_hashes = {"index.html": file_sha256(work / "source/index.html")}
        save(work / "plan.json", candidate(spec))
        save(work / "runtime.json", [{"id": "shot", "criterion_id": "C1", "errors": [], "events": [
            {"stage": "prepared", "t_ms": 0, "state": {"count": 0}},
            {"stage": "action", "t_ms": 100, "state": {"count": 1 if status == "PASS" else 0}}]}])
        save(work / "judgment-request.json", {"model": "gpt-test"})
        save(work / "judgment-process.json", {"reasoning_effort": "xhigh"})
        rows = [result(status)]
        meta = attach_evidence_contracts(rows, work=work, harness_id="codex+gpt-test", spec_sha256=fingerprint(spec),
                                         source_hashes=source_hashes, plan_path=work / "plan.json", runtime_path=work / "runtime.json")
        save(work / "result.json", {"results": rows, "source_sha256": source_hashes, **meta})
        repeats = []
        for index in (1, 2):
            raw = verdict(spec)
            raw["scenarios"][0]["checks"][0]["status"] = status
            if status == "FAIL":
                raw["scenarios"][0]["checks"][0]["failure_evidence"] = failure_evidence(spec)
            save(work / f"repeat-{index}/judgment.json", raw)
            # A real client call with an offline transport fixture retains the complete provider chain.
            from unittest.mock import patch
            from app.services.deepseek_judge import invoke_deepseek_json
            from io import BytesIO
            repeat_dir = work / f"repeat-{index}"
            provider = {"model": "gpt-test", "choices": [{"finish_reason": "stop",
                        "message": {"content": json.dumps(raw)}}]}
            with patch.dict("os.environ", {"JUDGE_API_KEY": "offline-fixture", "JUDGE_USE_CURL": "0"}), \
                    patch("urllib.request.urlopen", return_value=BytesIO(json.dumps(provider).encode())):
                invoke_deepseek_json(repeat_dir, "Offline release fixture", "judgment", "gpt-test", 1, [])
            save(repeat_dir / "process.json", json.loads((repeat_dir / "judgment-process.json").read_text()))
            repeats.append({"judgment": f"repeat-{index}/judgment.json", "process": f"repeat-{index}/process.json"})
        return {"id": name, "model": "opus5.5", "directory": name,
                "files": {str(path.relative_to(work)): file_sha256(path) for path in work.rglob("*") if path.is_file()},
                "repeats": repeats, "reviewed_by": "fixture-reviewer", "reason": "Known projectile-count implementation.",
                "expected": {"C1.a1": status}}

    validation = {"schema": "evaluation-validation/v1", "model": "opus5.5", "channels": {
        name: {"atoms": int(name == "runtime"), "expected_judgments": 2 if name == "runtime" else 0,
               "missing_judgments": 0, "stability": 1.0 if name == "runtime" else None}
        for name in ("static", "visual", "runtime")}}
    inventory = {"schema": "release-task-scope/v1", "task": "T001", "reviewed_by": "fixture-curator",
                 "checkpoints": [{"checkpoint": 1, "specification_sha256": spec_ref["sha256"],
                                  "input_sha256": fingerprint(spec["input"]), "parent_ids": ["C1"],
                                  "atom_ids": ["C1.a1"]}]}
    task_scope = save(tmp_path / "task-scope.json", inventory)
    (tmp_path / "trusted-task-scope.sha256").write_text(task_scope["sha256"])
    document = {"task": "T001", "final_checkpoint": 1, "scope": {"kind": "task"},
                "artifacts": {"task_scope": task_scope, "checkpoints": [{
        "checkpoint": 1, "specification": spec_ref, "rubric_review": review_ref,
        "source_documents": {"prompt": source_ref}, "validation": save(tmp_path / "validation.json", validation),
        "candidate": run("candidate", "PASS"),
        "controls": {"positive_control": run("positive", "PASS"), "negative_controls": [run("negative", "FAIL")]},
    }]}}
    return document


def test_public_gate_rejects_previous_boolean_only_ready_counterexample():
    report = evaluate_release(ready_input())
    assert report["status"] == report["scope_status"] == "REVIEW_REQUIRED"
    assert report["quality_ready"] is False
    assert report["formal_ranking"] is False


def test_archived_files_contracts_and_original_repeats_can_release(tmp_path):
    document = archived_release(tmp_path)
    report = evaluate_release(document, base_dir=tmp_path,
                              trusted_task_scope_sha256=(tmp_path / "trusted-task-scope.sha256").read_text())
    assert report["failed_reasons"] == []
    assert report["status"] == report["scope_status"] == "READY"
    assert report["candidate_score"] == 1.0
    assert report["difficulty_status"] == "NEEDS_HARDENING"
    assert report["quality_ready"] is True


def test_partial_checkpoint_pilot_never_claims_task_ready(tmp_path):
    document = archived_release(tmp_path)
    document["final_checkpoint"] = 9
    document["scope"] = {"checkpoints": [1], "atom_ids": ["C1.a1"]}
    report = evaluate_release(document, base_dir=tmp_path,
                              trusted_task_scope_sha256=(tmp_path / "trusted-task-scope.sha256").read_text())
    assert report["scope_status"] == "READY", report["failed_reasons"]
    assert report["task_status"] == report["status"] == "REVIEW_REQUIRED"
    assert report["formal_ranking"] is False
    assert report["recommended_action"] == "EXPAND_SCOPE"
    assert report["difficulty_status"] == "NOT_EVALUATED"


@pytest.mark.parametrize("defect", ["missing", "tamper", "wrong_spec", "flip", "no_evidence", "wrong_judge",
                                    "duplicate_repeat", "missing_control", "changed_source", "diagnostic", "validation_count",
                                    "bad_timestamps", "duplicate_plan_case", "prepared_only"])
def test_entity_identity_and_evidence_failures_block_release(tmp_path, defect):
    from app.services.evidence_contract import file_sha256
    document = archived_release(tmp_path)
    bundle = document["artifacts"]["checkpoints"][0]
    run = bundle["candidate"]
    work = tmp_path / run["directory"]

    def alter(name, change):
        path = work / name
        data = json.loads(path.read_text())
        change(data)
        path.write_text(json.dumps(data))
        run["files"][name] = file_sha256(path)

    if defect == "missing":
        (work / "runtime.json").unlink()
    elif defect == "tamper":
        (work / "runtime.json").write_text("[]")
    elif defect == "changed_source":
        (work / "source/unlisted.js").write_text("mutation")
    elif defect == "wrong_spec":
        alter("result.json", lambda data: data["results"][0]["diagnostics"][0]["evidence_contract"].update(spec_sha256="a" * 64))
    elif defect == "flip":
        alter("repeat-2/judgment.json", lambda data: data["scenarios"][0]["checks"][0].update(status="FAIL"))
    elif defect == "no_evidence":
        alter("repeat-2/judgment.json", lambda data: data["scenarios"][0]["checks"][0].update(evidence_refs=[]))
    elif defect == "bad_timestamps":
        alter("repeat-2/process.json", lambda data: data.update(started_at=123))
    elif defect == "duplicate_plan_case":
        alter("plan.json", lambda data: data["scenarios"][0]["atomic_checks"].append(copy.deepcopy(data["scenarios"][0]["atomic_checks"][0])))
    elif defect == "prepared_only":
        alter("runtime.json", lambda data: data[0]["events"][1].update(stage="prepared"))
        alter("result.json", lambda data: data["results"][0]["diagnostics"][0]["evidence_contract"].update(runtime_sha256=run["files"]["runtime.json"]))
    elif defect == "wrong_judge":
        alter("repeat-2/process.json", lambda data: data.update(actual_model="another-model"))
    elif defect == "duplicate_repeat":
        run["repeats"][1] = copy.deepcopy(run["repeats"][0])
    elif defect == "missing_control":
        bundle["controls"]["negative_controls"] = [{"verdict": "FAIL", "expected": "FAIL"}]
    elif defect == "diagnostic":
        alter("result.json", lambda data: data["results"][0]["diagnostics"][0]["evidence_contract"].update(admission_status="diagnostic"))
    elif defect == "validation_count":
        path = tmp_path / "validation.json"
        data = json.loads(path.read_text()); data["channels"]["runtime"]["atoms"] = 2
        path.write_text(json.dumps(data)); bundle["validation"]["sha256"] = file_sha256(path)
    report = evaluate_release(document, base_dir=tmp_path,
                              trusted_task_scope_sha256=(tmp_path / "trusted-task-scope.sha256").read_text())
    assert report["status"] == report["scope_status"] == "REVIEW_REQUIRED"
    assert report["quality_ready"] is False
    assert report["failed_reasons"]


def test_archived_cli_resolves_files_relative_to_input(tmp_path, capsys):
    document = archived_release(tmp_path)
    path = tmp_path / "release-input.json"
    path.write_text(json.dumps(document))
    assert main([str(path), "--trusted-task-scope-sha256",
                 (tmp_path / "trusted-task-scope.sha256").read_text()]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "READY"


@pytest.mark.parametrize("scope_kind,pin", [("pilot", True), ("task", False)])
def test_whole_task_requires_explicit_kind_and_out_of_band_inventory_pin(tmp_path, scope_kind, pin):
    document = archived_release(tmp_path)
    document["scope"]["kind"] = scope_kind
    report = evaluate_release(document, base_dir=tmp_path, trusted_task_scope_sha256=(
        (tmp_path / "trusted-task-scope.sha256").read_text() if pin else None))
    assert report["scope_status"] == "READY"
    assert report["task_status"] == "REVIEW_REQUIRED"
    assert report["formal_ranking"] is False


def test_forged_shortened_task_inventory_does_not_match_trusted_pin(tmp_path):
    from app.services.evidence_contract import file_sha256
    document = archived_release(tmp_path)
    path = tmp_path / "task-scope.json"
    inventory = json.loads(path.read_text())
    inventory["checkpoints"][0]["parent_ids"] = []
    path.write_text(json.dumps(inventory))
    document["artifacts"]["task_scope"]["sha256"] = file_sha256(path)
    report = evaluate_release(document, base_dir=tmp_path,
        trusted_task_scope_sha256=(tmp_path / "trusted-task-scope.sha256").read_text())
    assert report["scope_status"] == "READY"
    assert report["task_status"] == "REVIEW_REQUIRED"
    assert "scope:trusted_task_scope_sha256_required" in report["failed_reasons"]


def _replace_retained_provider(directory, run, transform):
    """Alter all retained provider artifacts consistently, leaving the accepted judgment untouched."""
    from app.services.evidence_contract import file_sha256
    from app.services.judge_provenance import object_sha256, sha256
    process_path = directory / "repeat-1/process.json"
    process = json.loads(process_path.read_text())
    invocation = process_path.parent / process["invocation"]
    provider = json.loads((invocation / "response-wire.bin").read_bytes())
    parsed = transform(json.loads(provider["choices"][0]["message"]["content"]))
    answer = json.dumps(parsed)
    provider["choices"][0]["message"]["content"] = answer
    wire = json.dumps(provider).encode()
    (invocation / "response-wire.bin").write_bytes(wire)
    (invocation / "api-response.json").write_text(json.dumps(provider))
    (invocation / "raw-response.txt").write_text(answer)
    (invocation / "parsed.json").write_text(json.dumps(parsed))
    process.update(response_sha256=sha256(wire), answer_sha256=sha256(answer.encode()),
                   parsed_sha256=object_sha256(parsed))
    (invocation / "process.json").write_text(json.dumps(process))
    process_path.write_text(json.dumps(process))
    (process_path.parent / "judgment-process.json").write_text(json.dumps(process))
    run["files"] = {str(path.relative_to(directory)): file_sha256(path)
                    for path in directory.rglob("*") if path.is_file()}


def test_formal_gate_rejects_provider_fail_despite_accepted_pass_and_consistent_manifest(tmp_path):
    document = archived_release(tmp_path)
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    def contradict(parsed):
        parsed["scenarios"][0]["checks"][0]["status"] = "FAIL"
        return parsed
    _replace_retained_provider(tmp_path / "candidate", run, contradict)
    report = evaluate_release(document, base_dir=tmp_path,
        trusted_task_scope_sha256=(tmp_path / "trusted-task-scope.sha256").read_text())
    assert report["status"] == "REVIEW_REQUIRED" and report["formal_ranking"] is False
    assert any("accepted judgment differs from provider response" in reason for reason in report["failed_reasons"])


def test_formal_gate_accepts_only_lossless_flat_provider_mapping(tmp_path):
    document = archived_release(tmp_path)
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    def flatten(parsed):
        scenario = parsed["scenarios"][0]
        return {"valid": parsed["valid"], "issues": parsed["issues"], "scenario_id": scenario["id"],
                **scenario["checks"][0]}
    _replace_retained_provider(tmp_path / "candidate", run, flatten)
    report = evaluate_release(document, base_dir=tmp_path,
        trusted_task_scope_sha256=(tmp_path / "trusted-task-scope.sha256").read_text())
    assert report["status"] == "READY", report["failed_reasons"]


def test_formal_gate_does_not_certify_legacy_completed_process_without_provider_chain(tmp_path):
    from app.services.evidence_contract import file_sha256
    document = archived_release(tmp_path)
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    process_path = tmp_path / "candidate/repeat-1/process.json"
    process = json.loads(process_path.read_text())
    process.pop("invocation")
    process_path.write_text(json.dumps(process))
    run["files"]["repeat-1/process.json"] = file_sha256(process_path)
    report = evaluate_release(document, base_dir=tmp_path,
        trusted_task_scope_sha256=(tmp_path / "trusted-task-scope.sha256").read_text())
    assert report["status"] == "REVIEW_REQUIRED" and report["formal_ranking"] is False
    assert any("raw provider invocation missing" in reason for reason in report["failed_reasons"])

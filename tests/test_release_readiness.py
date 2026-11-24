import copy
import json
from functools import partial

import pytest

from scripts.release_readiness import _evaluate_summary as evaluate, evaluate as _evaluate_release, main as _main

# These are the original certification regressions. Daily evaluation now defaults
# to practical policy, which is exercised separately in test_release_practical.py.
evaluate_release = partial(_evaluate_release, strict_certification=True)


def main(argv):
    return _main([*argv, "--strict-certification"])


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


def _archive_provider_reply(work, name, raw, model="gpt-test", *, attach_images=True):
    """Preserve an independent provider chain using an offline HTTP transport."""
    from io import BytesIO
    from unittest.mock import patch
    from uuid import uuid4
    from app.services.deepseek_judge import invoke_deepseek_json

    repeat_dir = work / name
    repeat_dir.mkdir(parents=True, exist_ok=True)
    (repeat_dir / "judgment.json").write_text(json.dumps(raw))
    provider = {"id": "chatcmpl-" + uuid4().hex, "model": model, "choices": [{"finish_reason": "stop",
                "message": {"content": json.dumps(raw)}}]}
    with patch.dict("os.environ", {"JUDGE_API_KEY": "offline-fixture", "JUDGE_USE_CURL": "0"}), \
            patch("urllib.request.urlopen", return_value=BytesIO(json.dumps(provider).encode())):
        images = sorted((work / "screenshots").glob("*.png")) if attach_images else []
        invoke_deepseek_json(repeat_dir, "Offline release fixture", "judgment", model, 1, images)
    (repeat_dir / "process.json").write_bytes((repeat_dir / "judgment-process.json").read_bytes())
    return {"judgment": f"{name}/judgment.json", "process": f"{name}/process.json"}


def _refresh_run_manifest(work, run):
    from app.services.evidence_contract import file_sha256

    run["files"] = {str(path.relative_to(work)): file_sha256(path)
                    for path in work.rglob("*") if path.is_file()}


def archived_release(tmp_path, *, visual=False, cases=None, individual=False, negative_expectations=None):
    """Real files with host contracts and independent invocation records; no API calls."""
    from test_atomic_scene import candidate, specification, verdict, failure_evidence
    from app.services.atomic_scene import atomic_cases
    from test_evidence_contract import result
    from app.services.evidence_contract import attach_evidence_contracts, file_sha256
    from app.services.rubric_design.coverage_review import CoverageReview, fingerprint

    def save(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return {"path": str(path.relative_to(tmp_path)), "sha256": file_sha256(path)}

    spec = specification(visual=visual, cases=cases)
    if visual:
        spec["detailed_rubrics"]["rubrics"][0]["atoms"][1]["contract"]["cases"] = []
    frozen_cases = atomic_cases(spec)
    atom_ids = {row["atom_id"] for row in frozen_cases}
    requirements = {row["id"]: row for row in spec["detailed_rubrics"]["rubrics"][0]["requirements"]}
    spec_ref = save(tmp_path / "spec.json", spec)
    prompt = tmp_path / "prompt.md"
    prompt.write_text(spec["input"]["task_prompt"] + "\n" + spec["input"]["rubrics"][0]["text"])
    source_ref = {"path": "prompt.md", "sha256": file_sha256(prompt)}
    review = {"schema_version": "rubric-review/v1", "task_id": "T001", "checkpoint": 1,
              "specification_sha256": fingerprint(spec), "requirement_count": len(atom_ids),
              "requirements": [{"requirement_id": atom["requirement_id"], "source_id": "prompt", "checkpoint": 1,
                                "source_quote": requirements[atom["requirement_id"]]["source_quote"],
                                "property": atom["template"]["observable"],
                                "disposition": "covered", "rubric_ids": ["C1"], "atom_ids": [atom["id"]],
                                "reason": "Explicit requirement."}
                               for atom in spec["detailed_rubrics"]["rubrics"][0]["atoms"]],
              "source_coverage": [{"source_id": "prompt", "kind": "current_prompt", "checkpoint": 1,
                                   "status": "reviewed", "sha256": source_ref["sha256"]}],
              "reviewer": "fixture-reviewer", "reviewed_at": "2026-11-07", "review_sha256": "0" * 64}
    review["review_sha256"] = fingerprint(CoverageReview.model_validate(review).model_dump(mode="json", exclude={"review_sha256"}))
    review_ref = save(tmp_path / "review.json", review)

    def run(name, status):
        work = tmp_path / name
        work.mkdir()
        (work / "source").mkdir()
        statuses = ({aid: status.get(aid, "PASS") for aid in atom_ids} if isinstance(status, dict)
                    else {aid: status for aid in atom_ids})
        count = int(statuses["C1.a1"] == "PASS")
        source = "window.__arena_state={count:" + str(count) + "};"
        if isinstance(status, dict):
            source += "\n// control " + json.dumps(status, sort_keys=True)
        (work / "source/index.html").write_text(source)
        source_hashes = {"index.html": file_sha256(work / "source/index.html")}
        save(work / "plan.json", candidate(spec))
        runtime = [{"id": "shot", "criterion_id": "C1", "errors": [], "events": [
            {"stage": "prepared", "t_ms": 0, "state": {"count": 0}},
            {"stage": "action", "t_ms": 100, "state": {"count": count}}]}]
        if visual:
            import base64
            (work / "screenshots").mkdir()
            (work / "screenshots/action.png").write_bytes(base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="))
            runtime[0]["events"][1]["screenshot"] = "screenshots/action.png"
        save(work / "runtime.json", runtime)
        rows = [result("FAIL" if "FAIL" in statuses.values() else "PASS")]
        rows[0]["diagnostics"] = []
        for case in frozen_cases:
            diagnostic = result(statuses[case["atom_id"]])["diagnostics"][0]
            diagnostic.update(id=f"{case['atom_id']}/{case['case_id']}", atom_id=case["atom_id"],
                              case_id=case["case_id"], dimension=case["atom"]["dimension"],
                              contract=case["atom"]["contract"],
                              evidence_refs=[{"kind": "image" if case["atom"]["dimension"] == "VISUAL" else "state",
                                              "event_index": 1}])
            rows[0]["diagnostics"].append(diagnostic)
        repeats = []
        for index in (1, 2):
            raw = verdict(spec)
            for position, check in enumerate(raw["scenarios"][0]["checks"]):
                check["status"] = statuses[check["atom_id"]]
                if check["status"] == "FAIL":
                    check["failure_evidence"] = failure_evidence(spec, position)
            if isinstance(status, dict):
                raw["scenarios"][0]["checks"] = [
                    check for check in raw["scenarios"][0]["checks"] if check["atom_id"] in status]
            if individual:
                for position, check in enumerate(raw["scenarios"][0]["checks"], 1):
                    single = {"valid": True, "issues": [], "scenarios": [{"id": "shot", "checks": [check]}]}
                    repeats.append(_archive_provider_reply(work, f"repeat-{index}-case-{position}", single))
            else:
                repeats.append(_archive_provider_reply(work, f"repeat-{index}", raw))
        by_case = {}
        for repeat in repeats:
            raw = json.loads((work / repeat["judgment"]).read_text())
            for check in raw["scenarios"][0]["checks"]:
                by_case.setdefault((check["atom_id"], check["case_id"]), []).append({
                    **repeat, "judgment_completed": True, "accepted_attempt": 1})
        for diagnostic in rows[0]["diagnostics"]:
            diagnostic["repeat_judgments"] = by_case.get((diagnostic["atom_id"], diagnostic["case_id"]), [])
        meta = attach_evidence_contracts(rows, work=work, harness_id="codex+gpt-test", spec_sha256=fingerprint(spec),
                                         source_hashes=source_hashes, plan_path=work / "plan.json", runtime_path=work / "runtime.json")
        save(work / "result.json", {"results": rows, "source_sha256": source_hashes, **meta})
        return {"id": name, "model": "opus5.5", "directory": name,
                "files": {str(path.relative_to(work)): file_sha256(path) for path in work.rglob("*") if path.is_file()},
                "repeats": repeats, "reviewed_by": "fixture-reviewer", "reason": "Known projectile-count implementation.",
                "expected": status if isinstance(status, dict) else statuses}

    validation = {"schema": "evaluation-validation/v1", "model": "opus5.5", "channels": {
        name: {"atoms": int(name == "runtime" or name == "visual" and visual),
               "expected_judgments": 2 * sum(
                   ("visual" if case["atom"]["dimension"] == "VISUAL" else "runtime") == name
                   for case in frozen_cases),
               "missing_judgments": 0, "stability": 1.0 if name == "runtime" or name == "visual" and visual else None}
        for name in ("static", "visual", "runtime")}}
    inventory = {"schema": "release-task-scope/v1", "task": "T001", "reviewed_by": "fixture-curator",
                 "checkpoints": [{"checkpoint": 1, "specification_sha256": spec_ref["sha256"],
                                  "input_sha256": fingerprint(spec["input"]), "parent_ids": ["C1"],
                                  "atom_ids": sorted(atom_ids)}]}
    task_scope = save(tmp_path / "task-scope.json", inventory)
    (tmp_path / "trusted-task-scope.sha256").write_text(task_scope["sha256"])
    document = {"task": "T001", "final_checkpoint": 1, "scope": {"kind": "task"},
                "artifacts": {"task_scope": task_scope, "checkpoints": [{
        "checkpoint": 1, "specification": spec_ref, "rubric_review": review_ref,
        "source_documents": {"prompt": source_ref}, "validation": save(tmp_path / "validation.json", validation),
        "candidate": run("candidate", "PASS"),
        "controls": {"positive_control": run("positive", "PASS"),
                     "negative_controls": ([run(f"negative-{index}", expected)
                                            for index, expected in enumerate(negative_expectations)]
                                           if negative_expectations is not None else [run("negative", "FAIL")])},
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


@pytest.mark.parametrize("individual,cases", [(True, None), (True, ["standing", "moving"]),
                                             (False, ["standing", "moving"])])
def test_release_counts_independent_repeats_per_case_for_single_or_batch_judgments(tmp_path, individual, cases):
    document = archived_release(tmp_path, visual=True, cases=cases, individual=individual)
    report = evaluate_release(document, base_dir=tmp_path,
                              trusted_task_scope_sha256=(tmp_path / "trusted-task-scope.sha256").read_text())
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["candidate_score"] == 1.0
    assert _verify_fixture_run(tmp_path, document)["repeats"] == 2


def _verify_fixture_run(tmp_path, document, *, negative=False):
    from app.services.release_artifacts import _verify_run
    from scripts.plan_evaluation import plan_specification, verified_plan_rows

    bundle = document["artifacts"]["checkpoints"][0]
    spec = json.loads((tmp_path / bundle["specification"]["path"]).read_text())
    routes = verified_plan_rows(spec, plan_specification(spec, bundle["specification"]["sha256"]))
    run = bundle["controls"]["negative_controls"][0] if negative else bundle["candidate"]
    return _verify_run(run, tmp_path, spec, set(routes), routes, strict_certification=True)


def test_strict_archive_requires_attachment_for_cited_screenshot(tmp_path):
    from app.services.release_artifacts import ArtifactError

    document = archived_release(tmp_path, visual=True)
    assert _verify_fixture_run(tmp_path, document)["repeats"] == 2
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    work = tmp_path / run["directory"]
    raw = _fixture_batches(tmp_path, run)[0]
    run["repeats"][0] = _archive_provider_reply(work, "no-attachment", raw, attach_images=False)
    _refresh_run_manifest(work, run)
    with pytest.raises(ArtifactError, match="screenshot differs from judge request attachment"):
        _verify_fixture_run(tmp_path, document)


def _fixture_batches(tmp_path, run):
    work = tmp_path / run["directory"]
    return [json.loads((work / row["judgment"]).read_text()) for row in run["repeats"]]


def _replace_fixture_batches(tmp_path, run, batches, *, wrong_model_at=None):
    work = tmp_path / run["directory"]
    run["repeats"] = [_archive_provider_reply(work, f"revised-{index}", raw,
                      "another-model" if index == wrong_model_at else "gpt-test")
                      for index, raw in enumerate(batches)]
    _refresh_run_manifest(work, run)


def test_mixed_subset_and_full_batch_replies_keep_two_votes_for_each_case(tmp_path):
    document = archived_release(tmp_path, visual=True, cases=["standing", "moving"], individual=True)
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    singles = _fixture_batches(tmp_path, run)[:3]
    pair = copy.deepcopy(singles[0])
    pair["scenarios"][0]["checks"].extend(singles[1]["scenarios"][0]["checks"])
    batch = copy.deepcopy(pair)
    batch["scenarios"][0]["checks"].extend(singles[2]["scenarios"][0]["checks"])
    _replace_fixture_batches(tmp_path, run, [pair, singles[2], batch])
    assert _verify_fixture_run(tmp_path, document)["repeats"] == 2


@pytest.mark.parametrize("defect", ["missing_atom", "missing_case", "one_vote",
                                    "unequal_counts", "flip", "wrong_model", "no_evidence"])
def test_independent_case_replies_cannot_hide_missing_unbalanced_or_invalid_votes(tmp_path, defect):
    from app.services.release_artifacts import ArtifactError
    from test_atomic_scene import failure_evidence

    document = archived_release(tmp_path, visual=True, cases=["standing", "moving"], individual=True)
    bundle = document["artifacts"]["checkpoints"][0]
    run = bundle["candidate"]
    batches = _fixture_batches(tmp_path, run)
    message = "at least two independent raw judgments"
    if defect == "missing_atom":
        batches = [raw for raw in batches if raw["scenarios"][0]["checks"][0]["atom_id"] != "C1.a2"]
    elif defect == "missing_case":
        batches = [raw for raw in batches if raw["scenarios"][0]["checks"][0]["case_id"] != "case-2"]
    elif defect == "one_vote":
        # The same number of provider calls cannot mask one under-covered case.
        batches.pop(0)
        batches.append(copy.deepcopy(batches[0]))
    elif defect == "unequal_counts":
        batches.append(copy.deepcopy(batches[0]))
        message = "equal repeat counts"
    elif defect == "flip":
        spec = json.loads((tmp_path / "spec.json").read_text())
        batches[-1]["scenarios"][0]["checks"][0].update(status="FAIL", failure_evidence=failure_evidence(spec, 2))
        message = "repeat flip"
    elif defect == "wrong_model":
        message = "judge model mismatch"
    elif defect == "no_evidence":
        batches[-1]["scenarios"][0]["checks"][0]["evidence_refs"] = []
        message = "raw judgment has no evidence"
    _replace_fixture_batches(tmp_path, run, batches, wrong_model_at=5 if defect == "wrong_model" else None)
    with pytest.raises(ArtifactError, match=message):
        _verify_fixture_run(tmp_path, document)


@pytest.mark.parametrize("kind", ["judgment", "process"])
def test_independent_repeats_reject_duplicate_paths_even_with_different_spelling(tmp_path, kind):
    from app.services.release_artifacts import ArtifactError

    document = archived_release(tmp_path, visual=True, individual=True)
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    original = run["repeats"][0][kind]
    folder, filename = original.split("/")
    alias = f"{folder}/../{folder}/{filename}"
    run["repeats"][1][kind] = alias
    run["files"][alias] = run["files"][original]
    with pytest.raises(ArtifactError, match="duplicate raw"):
        _verify_fixture_run(tmp_path, document)


def test_copying_provider_files_to_a_new_path_does_not_create_an_independent_repeat(tmp_path):
    import shutil
    from pathlib import Path
    from app.services.release_artifacts import ArtifactError

    document = archived_release(tmp_path, visual=True, individual=True)
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    work = tmp_path / run["directory"]
    original = run["repeats"][0]
    shutil.copytree((work / original["judgment"]).parent, work / "copied-provider")
    run["repeats"][2] = {key: "copied-provider/" + Path(path).name for key, path in original.items()}
    _refresh_run_manifest(work, run)
    with pytest.raises(ArtifactError, match="reused judge invocation"):
        _verify_fixture_run(tmp_path, document)


def _change_fixture_invocation(tmp_path, run, index, *, request_changes=None, process_changes=None,
                               provider_changes=None, prompt=None, images=None):
    """Change a retained invocation consistently so provenance hashes remain valid."""
    from app.services.judge_provenance import sha256

    work = tmp_path / run["directory"]
    process_path = work / run["repeats"][index]["process"]
    process = json.loads(process_path.read_text())
    invocation = process_path.parent / process["invocation"]
    request = json.loads((invocation / "request.json").read_text())
    request.update(request_changes or {})
    if prompt is not None:
        request["messages"][1]["content"][0]["text"] = prompt
        (invocation / "prompt.txt").write_text(prompt)
        process["prompt_sha256"] = sha256(prompt.encode())
    if images is not None:
        import base64
        request["messages"][1]["content"][1:] = [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(raw).decode()}}
            for raw in images]
        process["images"] = [{"mime": "image/png", "sha256": sha256(raw)} for raw in images]
    payload = json.dumps(request).encode()
    (invocation / "request.json").write_bytes(payload)
    from app.services.judge_request_parameters import generation_parameters
    process.update(request_sha256=sha256(payload), temperature=request.get("temperature"),
                   max_output_tokens=request.get("max_tokens"),
                   request_parameters=generation_parameters(request, source="api_request"),
                   reasoning_effort=("disabled" if request.get("thinking") == {"type": "disabled"}
                                     else request.get("reasoning_effort", "not_applicable")))
    process.update(process_changes or {})
    if provider_changes is not None:
        provider = json.loads((invocation / "api-response.json").read_text())
        provider.update(provider_changes)
        wire = json.dumps(provider).encode()
        (invocation / "response-wire.bin").write_bytes(wire)
        (invocation / "api-response.json").write_text(json.dumps(provider))
        process["response_sha256"] = sha256(wire)
    for path in (process_path, invocation / "process.json", process_path.parent / "judgment-process.json"):
        path.write_text(json.dumps(process))
    _refresh_run_manifest(work, run)


@pytest.mark.parametrize("request_changes,process_changes", [
    ({}, {"endpoint_sha256": "e" * 64}),
    ({}, {"transport": "different-provider-transport"}),
    ({"temperature": 0.7}, {}),
    ({"max_completion_tokens": 65536}, {}),
    ({"reasoning_effort": "high"}, {}),
    ({"thinking": {"type": "disabled"}}, {}),
    ({"response_format": {"type": "text"}}, {}),
    ({"top_p": 0.9}, {}),
    ({"seed": 123}, {}),
])
def test_independent_repeats_require_same_generation_policy(tmp_path, request_changes, process_changes):
    from app.services.release_artifacts import ArtifactError

    document = archived_release(tmp_path, visual=True, individual=True)
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    _change_fixture_invocation(tmp_path, run, 2, request_changes=request_changes, process_changes=process_changes)
    with pytest.raises(ArtifactError, match="judge policy differs"):
        _verify_fixture_run(tmp_path, document)


@pytest.mark.parametrize("invalid_budget", [True, 0, "65536"])
def test_release_rejects_invalid_archived_output_budget(tmp_path, invalid_budget):
    from app.services.release_artifacts import ArtifactError

    document = archived_release(tmp_path, visual=True, individual=True)
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    _change_fixture_invocation(tmp_path, run, 2, request_changes={"max_tokens": invalid_budget})
    with pytest.raises(ArtifactError, match="invalid output budget"):
        _verify_fixture_run(tmp_path, document)


def test_repeats_may_have_distinct_prompts_and_image_payloads(tmp_path):
    document = archived_release(tmp_path, visual=True, individual=True)
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    _change_fixture_invocation(tmp_path, run, 2, prompt="Different atom-scoped user content.",
                               images=[b"offline image bytes"])
    assert _verify_fixture_run(tmp_path, document)["repeats"] == 2


def test_distinct_invocations_cannot_reuse_the_same_provider_response_id(tmp_path):
    from app.services.release_artifacts import ArtifactError

    document = archived_release(tmp_path, visual=True, individual=True)
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    _change_fixture_invocation(tmp_path, run, 0, provider_changes={"id": "chatcmpl-replayed-provider-response"})
    _change_fixture_invocation(tmp_path, run, 2, provider_changes={"id": "chatcmpl-replayed-provider-response"})
    with pytest.raises(ArtifactError, match="reused provider response"):
        _verify_fixture_run(tmp_path, document)


@pytest.mark.parametrize("positive", [False, True])
@pytest.mark.parametrize("changed", ["max_tokens", "temperature"])
def test_control_generation_policy_must_match_except_output_budget(tmp_path, positive, changed):
    document = archived_release(tmp_path)
    controls = document["artifacts"]["checkpoints"][0]["controls"]
    run = controls["positive_control"] if positive else controls["negative_controls"][0]
    for index in range(len(run["repeats"])):
        _change_fixture_invocation(tmp_path, run, index,
                                   request_changes={changed: 65536 if changed == "max_tokens" else 0.7})
    report = evaluate_release(document, base_dir=tmp_path,
                              trusted_task_scope_sha256=(tmp_path / "trusted-task-scope.sha256").read_text())
    if changed == "max_tokens":
        assert report["status"] == "READY" and report["formal_ranking"]
    else:
        assert report["status"] == "REVIEW_REQUIRED"
        assert any("control judge policy differs" in reason for reason in report["failed_reasons"])


@pytest.mark.parametrize("identity", ["provider_response", "invocation"])
def test_positive_control_cannot_reuse_a_candidate_judgment(tmp_path, identity):
    document = archived_release(tmp_path)
    bundle = document["artifacts"]["checkpoints"][0]
    candidate, positive = bundle["candidate"], bundle["controls"]["positive_control"]
    if identity == "provider_response":
        for run in (candidate, positive):
            _change_fixture_invocation(tmp_path, run, 0, provider_changes={"id": "chatcmpl-reused-candidate-answer"})
        reason = "reused provider response"
    else:
        import shutil
        original = tmp_path / candidate["directory"] / "repeat-1"
        reused = tmp_path / positive["directory"] / "candidate-copy"
        shutil.copytree(original, reused)
        positive["repeats"][0] = {"judgment": "candidate-copy/judgment.json", "process": "candidate-copy/process.json"}
        _refresh_run_manifest(tmp_path / positive["directory"], positive)
        reason = "reused judge invocation"
    report = evaluate_release(document, base_dir=tmp_path,
                              trusted_task_scope_sha256=(tmp_path / "trusted-task-scope.sha256").read_text())
    assert report["status"] == "REVIEW_REQUIRED"
    assert any(reason in failure for failure in report["failed_reasons"])


def _set_fixture_binding(tmp_path, run, **changes):
    from app.services.evidence_contract import file_sha256

    work = tmp_path / run["directory"]
    plan_path = work / "plan.json"
    plan = json.loads(plan_path.read_text())
    plan["scenarios"][0]["atomic_checks"][-1].update(changes)
    plan_path.write_text(json.dumps(plan))
    result_path = work / "result.json"
    result = json.loads(result_path.read_text())
    for parent in result["results"]:
        for diagnostic in parent["diagnostics"]:
            diagnostic["evidence_contract"]["plan_sha256"] = file_sha256(plan_path)
    result_path.write_text(json.dumps(result))
    _refresh_run_manifest(work, run)


def test_independent_prerequisites_can_be_verified_after_the_dependent_reply(tmp_path):
    document = archived_release(tmp_path, visual=True, individual=True)
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    _set_fixture_binding(tmp_path, run, prerequisites=[{"atom_id": "C1.a1", "case_id": "default"}])
    run["repeats"].reverse()
    assert _verify_fixture_run(tmp_path, document)["repeats"] == 2


@pytest.mark.parametrize("missing", [False, True])
def test_published_prerequisite_status_cannot_replace_independent_stable_pass(tmp_path, missing):
    from app.services.release_artifacts import ArtifactError

    document = archived_release(tmp_path, visual=True, individual=True)
    bundle = document["artifacts"]["checkpoints"][0]
    run = bundle["candidate"] if missing else bundle["controls"]["negative_controls"][0]
    _set_fixture_binding(tmp_path, run, prerequisites=[{"atom_id": "C1.a1", "case_id": "default"}])
    if missing:
        run["repeats"] = [row for row, raw in zip(run["repeats"], _fixture_batches(tmp_path, run), strict=True)
                          if raw["scenarios"][0]["checks"][0]["atom_id"] == "C1.a2"]
    with pytest.raises(ArtifactError, match="independent raw judgments|necessary prerequisite"):
        _verify_fixture_run(tmp_path, document, negative=not missing)


def test_negative_control_can_fail_target_with_independently_passing_prerequisite(tmp_path):
    document = archived_release(tmp_path, visual=True, individual=True,
                                negative_expectations=[{"C1.a1": "FAIL"}, {"C1.a1": "PASS", "C1.a2": "FAIL"}])
    negatives = document["artifacts"]["checkpoints"][0]["controls"]["negative_controls"]
    _set_fixture_binding(tmp_path, negatives[1], prerequisites=[{"atom_id": "C1.a1", "case_id": "default"}])
    report = evaluate_release(document, base_dir=tmp_path,
                              trusted_task_scope_sha256=(tmp_path / "trusted-task-scope.sha256").read_text())
    assert report["status"] == "READY", report["failed_reasons"]


def test_passing_support_does_not_expand_negative_control_coverage(tmp_path):
    document = archived_release(tmp_path, visual=True, individual=True,
                                negative_expectations=[{"C1.a1": "PASS", "C1.a2": "FAIL"}])
    negative = document["artifacts"]["checkpoints"][0]["controls"]["negative_controls"][0]
    _set_fixture_binding(tmp_path, negative, prerequisites=[{"atom_id": "C1.a1", "case_id": "default"}])
    report = evaluate_release(document, base_dir=tmp_path,
                              trusted_task_scope_sha256=(tmp_path / "trusted-task-scope.sha256").read_text())
    assert report["status"] == "REVIEW_REQUIRED"
    assert any("negative controls do not cover every selected atom" in reason for reason in report["failed_reasons"])


@pytest.mark.parametrize("expected,reason", [
    ({"C1.a1": "PASS", "C1.a2": "PASS"}, "negative control requires at least one FAIL target"),
    ({"C1.a2": "FAIL"}, "selected scope omits a necessary prerequisite"),
    ({"C1.a1": "FAIL", "C1.a2": "FAIL"}, "necessary prerequisite did not pass consistently"),
])
def test_negative_control_still_requires_real_target_failure_and_passing_prerequisites(tmp_path, expected, reason):
    document = archived_release(tmp_path, visual=True, individual=True, negative_expectations=[expected])
    negative = document["artifacts"]["checkpoints"][0]["controls"]["negative_controls"][0]
    _set_fixture_binding(tmp_path, negative, prerequisites=[{"atom_id": "C1.a1", "case_id": "default"}])
    report = evaluate_release(document, base_dir=tmp_path,
                              trusted_task_scope_sha256=(tmp_path / "trusted-task-scope.sha256").read_text())
    assert report["status"] == "REVIEW_REQUIRED"
    assert any(reason in failure for failure in report["failed_reasons"])


def test_new_observation_window_cannot_bypass_complete_capture_receipts(tmp_path):
    from app.services.scene_harness import InvalidAttempt

    document = archived_release(tmp_path, visual=True, individual=True)
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    _set_fixture_binding(tmp_path, run, observe_before_action=0, required_phase="ready")
    # This older minimal fixture has no host capture receipts and cannot authorize a new window.
    with pytest.raises(InvalidAttempt, match="captured atom/case bindings changed|capture did not complete"):
        _verify_fixture_run(tmp_path, document)


def test_multi_case_validation_cannot_count_atoms_instead_of_required_case_judgments(tmp_path):
    from app.services.evidence_contract import file_sha256

    document = archived_release(tmp_path, visual=True, cases=["standing", "moving"], individual=True)
    validation = tmp_path / "validation.json"
    data = json.loads(validation.read_text())
    data["channels"]["runtime"]["expected_judgments"] = 2
    validation.write_text(json.dumps(data))
    document["artifacts"]["checkpoints"][0]["validation"]["sha256"] = file_sha256(validation)
    report = evaluate_release(document, base_dir=tmp_path,
                              trusted_task_scope_sha256=(tmp_path / "trusted-task-scope.sha256").read_text())
    assert report["status"] == "REVIEW_REQUIRED"
    assert any("validation runtime repeat count differs" in reason for reason in report["failed_reasons"])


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

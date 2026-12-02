"""Deterministic per-task release gating over previously published evidence."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from app.services.rubric_design.coverage_review import verify

SCHEMA = "release-readiness/v1"
CHANNELS = ("static", "visual", "runtime")
DEFAULT_SOTA_MODEL = "opus5.5"
MIN_STABILITY = 0.90
DIFFICULTY_THRESHOLD = 0.65


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _complete(value):
    return _number(value) and value == 1.0


def _identity(value):
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return bool(value) and all(_identity(item) for item in value)
    return False


def _first(mapping, names):
    for name in names:
        if name in mapping:
            return mapping[name]
    return None


def _review_coverage(review):
    coverage = review.get("requirement_coverage")
    if isinstance(coverage, dict):
        requirement = _first(coverage, ("requirements", "requirement", "requirement_coverage"))
        source = _first(coverage, ("source", "sources", "source_refs", "source_coverage"))
    else:
        requirement = coverage
        source = coverage
    if "source_coverage" in review:
        source = review["source_coverage"]
    return source, requirement


def _score_bounds(candidate):
    lower, upper = candidate.get("score_lower"), candidate.get("score_upper")
    if not (_number(lower) and _number(upper) and 0 <= lower <= upper <= 1):
        return None
    return lower, upper


def _evaluate_summary(document, sota_model=DEFAULT_SOTA_MODEL):
    """Return a release decision without re-scoring or treating UNKNOWN as zero."""
    reasons = []
    validation = document.get("validation")
    infrastructure_ready = calibration_ready = False
    if not isinstance(validation, dict) or not validation:
        reasons.append("infrastructure:validation_missing")
        reasons.append("calibration:validation_missing")
    else:
        channels = validation.get("channels")
        channels = channels if isinstance(channels, dict) else {}
        infrastructure_ready = calibration_ready = True
        for name in CHANNELS:
            row = channels.get(name)
            if not isinstance(row, dict):
                infrastructure_ready = calibration_ready = False
                reasons.append(f"infrastructure:{name}_channel_missing")
                reasons.append(f"calibration:{name}_channel_missing")
                continue
            missing = row.get("missing_judgments")
            if not (_number(missing) and missing == 0):
                infrastructure_ready = False
                reasons.append(f"infrastructure:{name}_missing_judgments={missing!r}")
            inactive = row.get("atoms") == 0 and not row.get("expected_judgments")
            stability = row.get("stability", row.get("stability_rate"))
            if not inactive and not (_number(stability) and stability >= MIN_STABILITY):
                calibration_ready = False
                reasons.append(f"calibration:{name}_stability={stability!r}_below_{MIN_STABILITY:.2f}")

    review = document.get("rubric_review")
    specification = document.get("specification")
    rubric_ready = False
    resolved_conflicts = []
    if not isinstance(review, dict) or not review:
        reasons.append("rubric:review_missing")
    else:
        full_review = review.get("schema_version") == "rubric-review/v1"
        rubric_ready = True
        if not full_review:
            if review.get("approved") is not True:
                rubric_ready = False
                reasons.append("rubric:not_approved")
            open_issues = review.get("open_issues")
            if not (_number(open_issues) and open_issues == 0):
                rubric_ready = False
                reasons.append(f"rubric:open_issues={open_issues!r}")
            source_coverage, requirement_coverage = _review_coverage(review)
            if not _complete(source_coverage):
                rubric_ready = False
                reasons.append(f"rubric:source_coverage={source_coverage!r}_incomplete")
            if not _complete(requirement_coverage):
                rubric_ready = False
                reasons.append(f"rubric:requirement_coverage={requirement_coverage!r}_incomplete")
            resolved_conflicts = review.get("resolved_conflicts")
            if not isinstance(resolved_conflicts, list):
                rubric_ready = False
                reasons.append("rubric:resolved_conflicts_missing")
                resolved_conflicts = []
            for index, conflict in enumerate(resolved_conflicts):
                if not isinstance(conflict, dict) or not _identity(conflict.get("reviewed_by")):
                    rubric_ready = False
                    reasons.append(f"rubric:resolved_conflict_{index}_missing_review")
            if not _identity(review.get("reviewed_by")):
                rubric_ready = False
                reasons.append("rubric:reviewed_by_missing")
        if full_review or specification is not None:
            if specification is None:
                rubric_ready = False
                reasons.append("rubric:specification_missing_for_verification")
            else:
                try:
                    verified = verify(review, specification)
                except (TypeError, ValueError) as error:
                    rubric_ready = False
                    reasons.append(f"rubric:verification_failed:{type(error).__name__}:{error}")
                else:
                    if full_review:
                        unresolved = [row.requirement_id for row in verified.requirements
                                      if row.disposition == "unresolved"]
                        if unresolved:
                            rubric_ready = False
                            reasons.append(f"rubric:unresolved_requirements={','.join(unresolved)}")
                        unreviewed = [row.source_id for row in verified.source_coverage
                                      if row.status != "reviewed"]
                        if unreviewed:
                            rubric_ready = False
                            reasons.append(f"rubric:sources_not_reviewed={','.join(unreviewed)}")

    controls = document.get("controls")
    controls = controls if isinstance(controls, dict) else {}
    positive = controls.get("positive_control")
    positive = positive if isinstance(positive, dict) else {}
    negative = controls.get("negative_controls")
    negative = negative if isinstance(negative, list) else []
    controls_ready = True
    if not positive:
        controls_ready = False
        reasons.append("controls:positive_control_missing")
    else:
        if positive.get("verdict") != "PASS":
            controls_ready = False
            reasons.append(f"controls:positive_control_verdict={positive.get('verdict')!r}")
        if "known_achievable" in positive and positive.get("known_achievable") is not True:
            controls_ready = False
            reasons.append("controls:positive_control_not_known_achievable")
    if not negative:
        controls_ready = False
        reasons.append("controls:negative_controls_missing")
    for index, control in enumerate(negative):
        if not isinstance(control, dict):
            controls_ready = False
            reasons.append(f"controls:negative_control_{index}_invalid")
            continue
        if control.get("expected") != "FAIL" or control.get("verdict") != "FAIL":
            controls_ready = False
            reasons.append(
                f"controls:negative_control_{index}_expected_FAIL_"
                f"got_expected={control.get('expected')!r}_verdict={control.get('verdict')!r}"
            )

    candidate = document.get("candidate")
    candidate = candidate if isinstance(candidate, dict) else {}
    candidate_score_valid = True
    if not _identity(document.get("task")):
        candidate_score_valid = False
        reasons.append("evidence:task_missing")
    final_checkpoint = document.get("final_checkpoint")
    if final_checkpoint is None:
        candidate_score_valid = False
        reasons.append("evidence:final_checkpoint_missing")
    if not candidate:
        candidate_score_valid = False
        reasons.append("candidate:sota_result_missing")
    else:
        if candidate.get("model") != sota_model:
            candidate_score_valid = False
            reasons.append(f"candidate:model={candidate.get('model')!r}_not_sota_{sota_model!r}")
        if candidate.get("checkpoint") != final_checkpoint or final_checkpoint is None:
            candidate_score_valid = False
            reasons.append(
                f"candidate:checkpoint={candidate.get('checkpoint')!r}_not_final_{final_checkpoint!r}"
            )
        if candidate.get("admission_status") != "accepted":
            candidate_score_valid = False
            reasons.append(f"candidate:admission_status={candidate.get('admission_status')!r}_not_accepted")
        if candidate.get("formal_ranking", False) is not True:
            candidate_score_valid = False
            reasons.append("candidate:formal_ranking_false_or_missing")
        coverage = candidate.get("coverage")
        if not _complete(coverage):
            candidate_score_valid = False
            reasons.append(f"candidate:coverage={coverage!r}_incomplete_UNKNOWN_not_zero")
        score = candidate.get("score")
        bounds = _score_bounds(candidate)
        if bounds is None:
            candidate_score_valid = False
            reasons.append("candidate:invalid_score_bounds")
        elif not (_number(score) and bounds[0] <= score <= bounds[1]):
            candidate_score_valid = False
            reasons.append("candidate:score_missing_or_outside_bounds")

    bounds = _score_bounds(candidate)
    if bounds is None:
        difficulty_status = "REVIEW_REQUIRED"
        reasons.append("difficulty:score_bounds_unavailable")
    elif bounds[1] < DIFFICULTY_THRESHOLD:
        difficulty_status = "MET"
    elif bounds[0] < DIFFICULTY_THRESHOLD <= bounds[1]:
        difficulty_status = "REVIEW_REQUIRED"
        reasons.append("difficulty:score_bounds_cross_0.65")
    else:
        difficulty_status = "NEEDS_HARDENING"
        reasons.append("difficulty:task_or_rubric_needs_hardening_not_game_scoring_error")
    difficulty_met = difficulty_status == "MET"
    quality_ready = all((infrastructure_ready, rubric_ready, calibration_ready, controls_ready,
                         candidate_score_valid))
    status = "READY" if quality_ready else "REVIEW_REQUIRED"

    feasibility_provided = "feasibility" in document
    feasibility = document.get("feasibility")
    feasibility = feasibility if isinstance(feasibility, dict) else {}
    drop_reviewed = (
        feasibility.get("decision") == "drop"
        and feasibility.get("core_requirements_unavailable") is True
        and isinstance(feasibility.get("repair_attempts"), list)
        and bool(feasibility.get("repair_attempts"))
        and _identity(feasibility.get("reason"))
        and _identity(feasibility.get("reviewed_by"))
    )
    if feasibility_provided:
        status = "REVIEW_REQUIRED"
        if not drop_reviewed:
            reasons.append("feasibility:incomplete_manual_drop_review")

    if drop_reviewed:
        recommended_action = "DROP_TASK"
    elif feasibility_provided:
        recommended_action = "REVIEW_REQUIRED"
    elif not rubric_ready:
        recommended_action = "REVISE_RUBRIC"
    elif not controls_ready:
        recommended_action = "ADD_CONTROLS"
    elif not infrastructure_ready or not calibration_ready:
        recommended_action = "RETRY_EVALUATION"
    elif not candidate_score_valid:
        recommended_action = "RUN_FINAL_SOTA"
    elif difficulty_status == "NEEDS_HARDENING":
        recommended_action = "HARDEN_TASK"
    elif difficulty_status == "REVIEW_REQUIRED":
        recommended_action = "REVIEW_REQUIRED"
    elif status == "READY":
        recommended_action = "ACCEPT"
    else:
        recommended_action = "REVIEW_REQUIRED"

    def control_id(row):
        return row.get("id", row.get("control_id")) if isinstance(row, dict) else None

    return {
        "schema": SCHEMA,
        "task": document.get("task"),
        "final_checkpoint": final_checkpoint,
        "sota_model": sota_model,
        "status": status,
        "quality_ready": quality_ready,
        "recommended_action": recommended_action,
        "excluded_from_benchmark": drop_reviewed,
        "infrastructure_ready": infrastructure_ready,
        "rubric_ready": rubric_ready,
        "calibration_ready": calibration_ready,
        "controls_ready": controls_ready,
        "candidate_score_valid": candidate_score_valid,
        "difficulty_met": difficulty_met,
        "difficulty_status": difficulty_status,
        "failed_reasons": reasons,
        "evidence_identity": {
            "task": document.get("task"),
            "final_checkpoint": final_checkpoint,
            "candidate": {"model": candidate.get("model"), "checkpoint": candidate.get("checkpoint")},
            "rubric_review": {
                "reviewed_by": (review.get("reviewed_by", review.get("reviewer"))
                                if isinstance(review, dict) else None),
                "resolved_conflicts": [control_id(row) for row in resolved_conflicts],
            },
            "controls": {
                "positive_control": control_id(positive),
                "negative_controls": [control_id(row) for row in negative],
            },
        },
    }



def _round_score_statistics(document, verified):
    from app.services.score_statistics import summarize_round_scores

    try:
        summary = summarize_round_scores([
            {"checkpoint": row["checkpoint"], "score_tracks": row["score_tracks"]}
            for row in verified["checkpoints"]], document.get("final_checkpoint"))
    except ValueError as error:
        return {"round_scores": [], "final_scores": None, "trajectory_scores": None,
                "score_statistics_error": str(error)}
    return {"round_scores": summary["rounds"], "final_scores": summary["final_scores"],
            "trajectory_scores": summary["trajectory_scores"],
            "missing_score_checkpoints": summary["missing_checkpoints"],
            "score_track_policy": "Original parent weights within each checkpoint; equal applicable checkpoint weights across rounds."}


def _evaluate_practical(document, sota_model, base_dir):
    from app.services.release_artifacts import verify_release_artifacts
    from app.services.score_statistics import FORMAL_RANKING_MIN_COVERAGE

    try:
        verified = verify_release_artifacts(document, base_dir or Path.cwd(), sota_model)
    except (OSError, ValueError, TypeError, KeyError) as error:
        verified = {"ready": False, "full_task": False, "failed_reasons": [f"artifacts:{error}"],
                    "checkpoints": [], "scope": document.get("scope") or {}}
    reasons = verified["failed_reasons"] + verified.get("task_scope_reasons", [])
    scope_ready = verified["ready"]
    usable_signal = any(row["usable_signal"] for row in verified["checkpoints"])
    task_ready = scope_ready and verified["full_task"] and usable_signal
    task_status = ("READY" if task_ready else "INCONCLUSIVE"
                   if scope_ready and verified["full_task"] and not usable_signal else "REVIEW_REQUIRED")
    final = next((row for row in verified["checkpoints"]
                  if row["checkpoint"] == document.get("final_checkpoint")), None)
    exact = bool(final and final["score_exact"])
    full_exact = task_ready and all(row["score_exact"] for row in verified["checkpoints"])
    available = bool(final and final.get("score_available", final["score_exact"]))
    full_available = task_ready and all(
        row.get("score_available", row["score_exact"]) for row in verified["checkpoints"])

    def _row_weight_coverage(row: dict) -> float:
        if row.get("score_exact"):
            return 1.0
        combined_track = (row.get("score_tracks") or {}).get("combined") or {}
        if "weight_coverage" in combined_track and combined_track["weight_coverage"] is not None:
            return max(0.0, min(1.0, float(combined_track["weight_coverage"])))
        lo, hi = row.get("score_lower"), row.get("score_upper")
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
            return max(0.0, min(1.0, 1.0 - max(0.0, float(hi) - float(lo))))
        return 0.0

    final_weight_cov = _row_weight_coverage(final) if final else 0.0
    final_unknown_ratio = max(0.0, min(1.0, 1.0 - final_weight_cov)) if final else None
    full_coverage_ok = bool(verified["checkpoints"]) and all(
        row["score_exact"] or _row_weight_coverage(row) + 1e-9 >= FORMAL_RANKING_MIN_COVERAGE
        for row in verified["checkpoints"]
    )
    def _case_repeatability_ok(case: dict) -> bool:
        if not case.get("judgment_completed"):
            return True
        if case.get("stable") is True:
            return True
        verdicts = case.get("verdicts") or []
        if len(verdicts) >= 3:
            for v in ("PASS", "FAIL", "UNKNOWN"):
                if verdicts.count(v) * 2 > len(verdicts):
                    return True
        return False

    full_repeatability_ok = bool(verified["checkpoints"]) and all(
        _case_repeatability_ok(case)
        for row in verified["checkpoints"]
        for case in (row.get("candidate") or {}).get("cases", [])
    )
    formal_ranking = bool(full_available and full_coverage_ok and full_repeatability_ok)
    lower, upper = (final["score_lower"], final["score_upper"]) if final else (None, None)
    difficulty = ("NOT_EVALUATED" if lower is None else "MET" if upper < DIFFICULTY_THRESHOLD
                  else "NEEDS_HARDENING" if lower >= DIFFICULTY_THRESHOLD else "UNCERTAIN")
    complete = bool(verified["checkpoints"]) and not any(
        reason.startswith("artifacts:") for reason in reasons)
    processed = [case for row in verified["checkpoints"] for case in row["candidate"]["cases"]]
    cases = [case for case in processed if case["judgment_completed"]]
    stable = sum(case["stable"] for case in cases)
    return {
        "schema": SCHEMA, "policy": "practical", "task": document.get("task"),
        "final_checkpoint": document.get("final_checkpoint"), "sota_model": sota_model,
        "status": task_status, "task_status": task_status, "usable_signal": usable_signal,
        "scope_status": "READY" if scope_ready else "REVIEW_REQUIRED",
        "result_status": "COMPLETED" if complete else "INCOMPLETE",
        "processing_completed": complete,
        "judgment_completed": complete and len(cases) == len(processed),
        "capability_unavailable_cases": len(processed) - len(cases),
        "grading_policy": "pass_only_unknown_zero",
        "formal_ranking_min_coverage": FORMAL_RANKING_MIN_COVERAGE,
        "candidate_weight_coverage": round(final_weight_cov, 6) if final else None,
        "candidate_unknown_weight_ratio": round(final_unknown_ratio, 6) if final_unknown_ratio is not None else None,
        "score_status": ("EXACT" if exact else "SCORED_WITH_UNKNOWN" if available
                         else "INTERVAL" if final else "INCOMPLETE"),
        "candidate_score": final["score"] if available else None,
        "candidate_score_lower": lower, "candidate_score_upper": upper,
        "candidate_score_available": available,
        "candidate_score_exact": exact, "candidate_score_valid": bool(final),
        "candidate_score_scope": final["score_scope"] if final else None,
        "candidate_score_scope_complete": bool(final and final["score_scope_complete"]),
        "scoped_parent_scores": final["scoped_parent_scores"] if final else [],
        "full_score_exact": full_exact, "formal_ranking": formal_ranking,
        "formal_ranking_reason": (
            None if formal_ranking else
            "below_formal_coverage_threshold" if (full_available and not full_coverage_ok) else
            "repeatability_unverified" if (full_available and full_coverage_ok and not full_repeatability_ok) else
            "not_ready_or_score_unavailable"
        ),
        "admission_status": "accepted" if task_ready else "diagnostic",
        "quality_ready": task_ready, "scope_quality_ready": scope_ready and usable_signal,
        "infrastructure_ready": complete,
        # Task usability is not a population evaluator certification or a quality score.
        "rubric_ready": None, "controls_ready": None, "calibration_ready": None,
        "evaluator_certified": False,
        "repeatability": {"completed_pairs": len(cases), "stable_pairs": stable,
                          "stable_unknown_pairs": sum(c["stable"] and c["verdict"] == "UNKNOWN" for c in cases),
                          "flipped_pairs": len(cases) - stable,
                          "agreement": stable / len(cases) if cases else None},
        "quality_notes": verified.get("quality_notes", []),
        "evaluation_issues": verified.get("evaluation_issues", []),
        "difficulty_status": difficulty, "difficulty_met": difficulty == "MET",
        "recommended_action": ("ACCEPT" if task_ready else "COLLECT_EVIDENCE"
                               if scope_ready and not usable_signal else "EXPAND_SCOPE"
                               if scope_ready else "REVIEW_REQUIRED"),
        "failed_reasons": reasons, "scope": verified["scope"],
        "verified_checkpoints": verified["checkpoints"],
        **_round_score_statistics(document, verified),
    }


def evaluate(document, sota_model=DEFAULT_SOTA_MODEL, *, base_dir=None, trusted_task_scope_sha256=None,
             strict_certification=False):
    """Evaluate practical task usability by default; strict certification is opt-in.

    Valid completed UNKNOWN judgments earn zero; evidence uncertainty stays visible.
    Task release is separate from population evaluator certification.
    Both policies require retained original responses, not self-declared summary scores.
    """
    from app.services.release_artifacts import verify_release_artifacts

    if not strict_certification:
        return _evaluate_practical(document, sota_model, base_dir)
    report = _evaluate_summary(document, sota_model)
    summary_reasons = list(report["failed_reasons"])
    try:
        verified = verify_release_artifacts(document, base_dir or Path.cwd(), sota_model,
                                            trusted_task_scope_sha256=trusted_task_scope_sha256,
                                            strict_certification=True)
    except (OSError, ValueError, TypeError, KeyError) as error:
        verified = {"ready": False, "full_task": False, "failed_reasons": [f"artifacts:{error}"],
                    "checkpoints": [], "scope": document.get("scope") or {}}
    scope_ready = verified["ready"] and not document.get("feasibility")
    task_ready = scope_ready and verified["full_task"]
    reasons = list(verified["failed_reasons"]) + verified.get("task_scope_reasons", [])
    if not verified["full_task"]:
        reasons.append("scope:partial_scope_cannot_release_whole_task")
    if document.get("feasibility"):
        reasons.extend(reason for reason in summary_reasons if reason.startswith("feasibility:"))
    for field in ("infrastructure_ready", "rubric_ready", "calibration_ready", "controls_ready", "candidate_score_valid"):
        report[field] = scope_ready
    final = next((row for row in verified["checkpoints"] if row["checkpoint"] == document.get("final_checkpoint")), None)
    score = final.get("score") if final else None
    difficulty = ("MET" if score < DIFFICULTY_THRESHOLD else "NEEDS_HARDENING") if task_ready and score is not None else "NOT_EVALUATED"
    action = ("ACCEPT" if difficulty == "MET" else "HARDEN_TASK") if task_ready else (
        "EXPAND_SCOPE" if scope_ready else "REVIEW_REQUIRED")
    if report.get("excluded_from_benchmark"):
        action = "DROP_TASK"
    report.update(policy="strict_certification", status="READY" if task_ready else "REVIEW_REQUIRED",
                  task_status="READY" if task_ready else "REVIEW_REQUIRED",
                  scope_status="READY" if scope_ready else "REVIEW_REQUIRED",
                  quality_ready=task_ready, scope_quality_ready=scope_ready,
                  difficulty_status=difficulty, difficulty_met=difficulty == "MET",
                  candidate_score=score, recommended_action=action,
                  failed_reasons=reasons, scope=verified["scope"],
                  verified_checkpoints=verified["checkpoints"],
                  summary_diagnostic_reasons=summary_reasons,
                  admission_status="accepted" if task_ready else "diagnostic",
                  formal_ranking=task_ready)
    report.update(_round_score_statistics(document, verified))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--sota-model", default=DEFAULT_SOTA_MODEL)
    parser.add_argument("--strict-certification", action="store_true",
                        help="Opt in to complete semantic review, per-atom controls and decisive stable judgments.")
    parser.add_argument("--trusted-task-scope-sha256", help="Strict certification only: out-of-band approved full task inventory digest")
    args = parser.parse_args(argv)
    document = json.loads(args.input.read_text(encoding="utf-8-sig"))
    report = evaluate(document, args.sota_model, base_dir=args.input.parent,
                      trusted_task_scope_sha256=args.trusted_task_scope_sha256,
                      strict_certification=args.strict_certification)
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0 if report["status"] == "READY" else 1


if __name__ == "__main__":
    raise SystemExit(main())

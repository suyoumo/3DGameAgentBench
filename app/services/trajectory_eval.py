"""Metrics for frozen, imported checkpoint trajectories (no generation)."""
import math

from probe_longhorizon.change_scoring import checkpoint_score, trajectory_score

RUBRIC_CP_PROTOCOL = "rubric_cp_v1"


def _criterion(criterion):
    """Copy only rubric fields; historical scores are never evaluation input."""
    text = criterion.get("description", criterion.get("text", ""))
    cid = criterion.get("id", "")
    if not isinstance(cid, str) or not cid.strip() or not isinstance(text, str) or not text.strip():
        raise ValueError("Each rubric needs a nonempty id and description/text")
    weight = criterion.get("weight")
    weight = 1 if weight is None else float(weight)
    if not math.isfinite(weight) or weight <= 0:
        raise ValueError("Rubric weights must be finite and positive")
    return {"id": cid, "description": text, "weight": weight,
            "check_type": criterion.get("check_type", criterion.get("evidence_channel", "interaction")),
            "verification_hint": criterion.get("verification_hint", "")}


def compile_rubric_rounds(manifest):
    """History explains a checkpoint but never adds criteria to its scoring table."""
    rounds, prior = [], []
    for number, item in enumerate(manifest["rounds"], 1):
        if item.get("checkpoint") != number:
            raise ValueError("rubric_cp_v1 checkpoints must be consecutive, starting at 1")
        criteria = [_criterion(c) for c in item["criteria"]]
        if not criteria or len({c["id"] for c in criteria}) != len(criteria):
            raise ValueError(f"cp{number}: criteria must be nonempty with unique IDs")
        prompt = item["prompt"]
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError(f"cp{number}: prompt must be nonempty")
        request = {"checkpoint": number, "task_prompt": prompt,
                   "rubrics": [{"id": c["id"], "text": c["description"], "weight": raw.get("weight")}
                               for c, raw in zip(criteria, item["criteria"])],
                   "history": item.get("history", list(prior))}
        rounds.append({"scoring_protocol": RUBRIC_CP_PROTOCOL, "round": number, "checkpoint": number,
                       "entry": item["entry"], "prompt": prompt, "criteria": criteria,
                       "decomposition_request": request,
                       **({"rubric_specification": item["rubric_specification"]}
                          if "rubric_specification" in item else {})})
        prior.append({key: request[key] for key in ("checkpoint", "task_prompt", "rubrics")})
    if not rounds:
        raise ValueError("rubric_cp_v1 requires at least one checkpoint")
    return rounds


def compile_rounds(manifest):
    if manifest.get("scoring_protocol") == RUBRIC_CP_PROTOCOL:
        return compile_rubric_rounds(manifest)
    if manifest.get("scoring_protocol") not in (None, "change_v1"):
        raise ValueError("Unknown scoring_protocol")
    active, seen, absence = {}, set(), {}
    rounds = []
    for number, change in enumerate(manifest["rounds"], 1):
        for cid in change.get("retire", []):
            if cid not in active:
                raise ValueError(f"cp{number}: cannot retire inactive {cid}")
            del active[cid]
        introduced = change["introduce"]
        new_ids = []
        for criterion in introduced:
            cid = criterion["id"]
            if cid in seen:
                raise ValueError(f"Use a new version ID for replaced criterion: {cid}")
            seen.add(cid)
            active[cid] = criterion
            new_ids.append(cid)
        for criterion in change.get("absence", []):
            cid = criterion["id"]
            if cid in seen or criterion.get("level") not in ("field", "behavior"):
                raise ValueError(f"Invalid absence criterion: {cid}")
            seen.add(cid)
            absence[cid] = criterion
        criteria = [dict(c, check_type=c.get("check_type", "interaction"),
                         verification_hint=c.get("verification_hint", manifest.get("verification_hint", "")))
                    for c in [*active.values(), *absence.values()]]
        if not criteria:
            raise ValueError("Each round needs active criteria")
        rounds.append({"round": number, "entry": change["entry"], "criteria": criteria,
                       "new_ids": new_ids, "regression_ids": [c for c in active if c not in new_ids],
                       "absence_ids": {cid: c["level"] for cid, c in absence.items()},
                       "touched_ids": change.get("touched_ids")})
    return rounds


def _count(rows, ids):
    measured = [rows[c] for c in ids if c in rows]
    passed = sum(r["passed"] is True for r in measured)
    return {"passed": passed, "evaluated": len(measured), "total": len(ids),
            "rate": passed / len(measured) if measured else None}


def summarize(rounds):
    """Explicit LLM FAIL remains FAIL. Missing/infra judgments remain unmeasured."""
    if any(r.get("scoring_protocol") == RUBRIC_CP_PROTOCOL for r in rounds):
        if not all(r.get("scoring_protocol") == RUBRIC_CP_PROTOCOL for r in rounds):
            raise ValueError("Cannot mix checkpoint scoring protocols")
        return summarize_rubric_rounds(rounds)
    report, history, events = [], [], []
    for item in rounds:
        run = item.get("run") or {}
        valid = item.get("task_status") == "completed" and run.get("status") == "completed" and run.get("score") is not None
        rows = {}
        if valid:
            for row in run.get("judge_results", []):
                if row.get("evidence_type") not in {"not_evaluated", "undiscover"}:
                    rows.setdefault(row["criterion_id"], row)
        groups = {"new": item["new_ids"], "reg": item["regression_ids"],
                  "rem": list(item["absence_ids"])}
        absences = [{"assertion_id": cid, "verdict": "PASS" if rows[cid]["passed"] else "FAIL"}
                    for cid in groups["rem"] if cid in rows]
        score = checkpoint_score(list(rows.values()), groups["new"], groups["reg"], absences)
        counts = {key: _count(rows, ids) for key, ids in groups.items()}
        counts.update({f"rem_{level}": _count(rows, [c for c, value in item["absence_ids"].items() if value == level])
                       for level in ("field", "behavior")})
        active_ids = set(groups["new"] + groups["reg"])
        if history:
            previous = history[-1]["rows"]
            for cid in groups["reg"]:
                if cid in rows and cid in previous and previous[cid]["passed"] and not rows[cid]["passed"]:
                    touched = item.get("touched_ids")
                    events.append({"round": item["round"], "criterion_id": cid,
                                   "touched": None if touched is None else cid in touched})
        history.append({"rows": rows, "active": active_ids})
        report.append({"round": item["round"], "entry": item["entry"], "task_id": item.get("task_id"),
                       "run_id": run.get("id"), "status": item.get("task_status", "queued"),
                       "run_status": run.get("status"), "recovery": item.get("recovery"), "counts": counts, **score})
    survival = []
    for k, item in enumerate(rounds):
        cohort = [c for c in item["new_ids"] if history[k]["rows"].get(c, {}).get("passed")]
        for n in range(k, len(rounds)):
            eligible = [c for c in cohort if c in history[n]["active"]]
            count = _count(history[n]["rows"], eligible)
            # Do not shrink the survival denominator around missing verdicts.
            if count["evaluated"] != count["total"]:
                count["rate"] = None
            survival.append({"introduced": k + 1, "round": n + 1, "cohort": len(cohort),
                             "retired": len(cohort) - len(eligible), **count})
    complete = bool(rounds) and all(r["status"] in ("completed", "failed", "cancelled", "unmeasurable") for r in report)
    return {"rounds": report, "survival": survival, "regression_events": events,
            "complete": complete, **trajectory_score(report), "tax": None, "pass_n": None}


def summarize_rubric_rounds(rounds):
    report = []
    for item in rounds:
        run = item.get("run") or {}
        valid = item.get("task_status") == "completed" and run.get("status") == "completed"
        rows = {}
        if valid:
            for row in run.get("judge_results", []):
                rows.setdefault(row["criterion_id"], row)
        outcomes = []
        for criterion in item["criteria"]:
            row = rows.get(criterion["id"], {})
            # [probe-2026-10-10 P0/P2] SPEC_UNAVAILABLE (no frozen spec) is a distinct
            # cause from evidence-side UNKNOWN; both stay out of the score denominator.
            spec_unavailable = row.get("evidence_type") == "spec_unavailable"
            unknown = row.get("evidence_type") in {"not_evaluated", "undiscover", "unknown"} or spec_unavailable
            verdict = "unknown" if unknown or type(row.get("passed")) is not bool else (
                "pass" if row["passed"] else "fail")
            outcomes.append({"criterion_id": criterion["id"], "status": verdict,
                             "cause": "spec_unavailable" if spec_unavailable else None,
                             "weight": _criterion(criterion)["weight"],
                             "reason": row.get("judge_reasoning") or row.get("evidence_text") or
                             ((run.get("error") or "Evaluation incomplete") if not valid else
                              ("No verdict returned" if not row else None))})
        measured = [r for r in outcomes if r["status"] != "unknown"]
        spec_missing = [r for r in outcomes if r.get("cause") == "spec_unavailable"]
        earned = sum(r["weight"] for r in measured if r["status"] == "pass")
        denominator = sum(r["weight"] for r in measured)
        total_weight = sum(r["weight"] for r in outcomes)
        spec_weight = total_weight - sum(r["weight"] for r in spec_missing)
        passed = sum(r["status"] == "pass" for r in measured)
        coverage = len(measured) / len(outcomes) if outcomes else 0
        report.append({"round": item["round"], "checkpoint": item["checkpoint"], "entry": item["entry"],
                       "task_id": item.get("task_id"), "run_id": run.get("id"),
                       "status": item.get("task_status", "queued"), "run_status": run.get("status"),
                       "score": earned / denominator if denominator else None, "coverage": coverage,
                       "weighted_coverage": denominator / total_weight if total_weight else 0,
                       # Layered coverage (weights, per golden20-pipeline-repair-plan P2).
                       "spec_coverage": spec_weight / total_weight if total_weight else 0,
                       "judged_coverage": denominator / spec_weight if spec_weight else None,
                       "end_to_end_coverage": denominator / total_weight if total_weight else 0,
                       "unknown_weight": spec_weight - denominator,
                       "spec_unavailable_weight": total_weight - spec_weight,
                       "counts": {"passed": passed, "failed": len(measured) - passed,
                                  "unknown": len(outcomes) - len(measured),
                                  "spec_unavailable": len(spec_missing),
                                  "evaluated": len(measured), "total": len(outcomes)}, "rubrics": outcomes})
    scores = [r["score"] for r in report]
    consecutive = [r["checkpoint"] for r in report] == list(range(1, len(report) + 1))
    complete = bool(report) and consecutive and all(score is not None for score in scores)
    finished = bool(report) and all(r["status"] in {"completed", "failed", "cancelled", "unmeasurable"}
                                    for r in report)
    def _avg(field):
        vals = [r[field] for r in report if r.get(field) is not None]
        return sum(vals) / len(vals) if vals else None
    return {"scoring_protocol": RUBRIC_CP_PROTOCOL, "rounds": report, "complete": complete,
            "finished": finished, "trajectory": sum(scores) / len(scores) if complete else None,
            "final": scores[-1] if scores else None, "per_checkpoint": scores,
            "coverage": sum(r["coverage"] for r in report) / len(report) if report else 0,
            "spec_coverage": _avg("spec_coverage"), "judged_coverage": _avg("judged_coverage"),
            "end_to_end_coverage": _avg("end_to_end_coverage"),
            "spec_unavailable_weight": sum(r["spec_unavailable_weight"] for r in report),
            "missing_checkpoints": [r["checkpoint"] for r in report if r["score"] is None]}

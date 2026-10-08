"""Metrics for frozen, imported checkpoint trajectories (no generation)."""
from probe_longhorizon.change_scoring import checkpoint_score, trajectory_score


def compile_rounds(manifest):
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

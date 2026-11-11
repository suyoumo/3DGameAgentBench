"""Parent-weighted public, hidden and combined statistics; never an evidence validator."""
from __future__ import annotations

import math

TRACKS = ("public", "hidden", "combined")
GRADING_POLICY = "pass_only_unknown_zero"


def criterion_tracks(criteria, specification=None):
    """Use explicit frozen metadata; untagged historical criteria default to public."""
    specification = specification or {}
    default = specification.get("rubric_track", "public")
    if default not in {"public", "hidden"}:
        raise ValueError("rubric_track must be public or hidden")
    declared = {row["id"] for row in criteria}
    if len(declared) != len(criteria):
        raise ValueError("duplicate declared parent IDs")
    mapping = specification.get("parent_tracks")
    if mapping is not None and (not isinstance(mapping, dict) or set(mapping) != declared):
        raise ValueError("parent_tracks must cover exactly the declared original parents")
    tracks = {}
    origins = {row["criterion_id"]: row["origin"]
               for row in (specification.get("detailed_rubrics") or {}).get("rubrics", [])
               if row.get("origin") in {"original", "hidden"}}
    for row in criteria:
        frozen = mapping[row["id"]] if mapping is not None else default
        if row["id"] in origins:
            legacy = "hidden" if origins[row["id"]] == "hidden" else "public"
            if (mapping is not None or "rubric_track" in specification) and legacy != frozen:
                raise ValueError("legacy origin differs from frozen track metadata")
            frozen = legacy
        value = row.get("rubric_track", frozen)
        if value not in {"public", "hidden"}:
            raise ValueError("rubric_track must be public or hidden")
        if ("rubric_track" in specification or mapping is not None or row["id"] in origins) and value != frozen:
            raise ValueError("criterion track differs from frozen specification")
        tracks[row["id"]] = value
    return tracks


def score_tracks(parents):
    """Score declared parent rows without dropping UNKNOWN or skipping siblings.

    Callers establish verdict provenance and processing/completion. A processed
    capability gap can coexist with a decisive sibling FAIL; absent judgments
    alone do not establish that processing is complete. Eligible, completed
    UNKNOWN judgments earn zero without changing verdicts or evidence bounds.
    """
    parents = list(parents)
    ids = [row["criterion_id"] for row in parents]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate scored parent IDs")
    for row in parents:
        if row.get("verdict") not in {"PASS", "FAIL", "UNKNOWN"}:
            raise ValueError("parent verdict must be PASS, FAIL or UNKNOWN")
        weight = row.get("weight", 1)
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not math.isfinite(weight) or weight <= 0:
            raise ValueError("parent weights must be finite and positive")
        if row.get("rubric_track", "public") not in {"public", "hidden"}:
            raise ValueError("rubric_track must be public or hidden")
    result = {}
    for name in TRACKS:
        selected = [row for row in parents if name == "combined" or row.get("rubric_track", "public") == name]
        total = math.fsum(row.get("weight", 1) for row in selected)
        earned = math.fsum(row.get("weight", 1) for row in selected if row["verdict"] == "PASS")
        undecided = [row for row in selected if row["verdict"] == "UNKNOWN"]
        unknown = math.fsum(row.get("weight", 1) for row in undecided)
        measured = math.fsum(row.get("weight", 1) for row in selected if row["verdict"] != "UNKNOWN")
        processed = bool(selected) and all(row.get("processing_completed") is True for row in selected)
        judged = bool(selected) and all(row.get("judgments_completed") is True for row in selected)
        exact = processed and not undecided
        available = processed and all(row.get("judgments_completed") is True
                                      and row.get("score_eligible", True) is True for row in undecided)
        lower, upper = (earned / total, (earned + unknown) / total) if total else (None, None)
        result[name] = {
            "applicable": bool(selected), "score": lower if available else None,
            "score_lower": lower, "score_upper": upper, "score_exact": exact,
            "score_available": available, "grading_policy": GRADING_POLICY,
            "score_bounds": {"lower": lower, "upper": upper},
            "measured_score": earned / measured if measured else None,
            "declared": len(selected), "passed": sum(row["verdict"] == "PASS" for row in selected),
            "failed": sum(row["verdict"] == "FAIL" for row in selected), "unknown": len(undecided),
            "judged": len(selected) - len(undecided),
            "coverage": (len(selected) - len(undecided)) / len(selected) if selected else 0,
            "not_evaluated": [row["criterion_id"] for row in undecided],
            "total_weight": total, "earned_weight": earned, "unknown_weight": unknown,
            "processing_completed": processed, "judgments_completed": judged,
            "criterion_ids": [row["criterion_id"] for row in selected],
        }
    return result


def summarize_round_scores(rounds, final_checkpoint):
    """Select the declared final round, and average applicable rounds separately.

    A missing final declaration never means 'the highest available result'.
    Empty hidden tables are N/A; missing rounds are gaps, not empty tables.
    """
    indexed = {}
    for row in rounds:
        cp = row["checkpoint"]
        if type(cp) is not int or cp < 1 or cp in indexed:
            raise ValueError("checkpoints must be distinct positive integers")
        if set(row["score_tracks"]) != set(TRACKS):
            raise ValueError("each checkpoint requires public, hidden and combined statistics")
        indexed[cp] = row
    if final_checkpoint is not None and (type(final_checkpoint) is not int or final_checkpoint < 1):
        raise ValueError("final_checkpoint must be a positive integer")
    if final_checkpoint is not None and any(cp > final_checkpoint for cp in indexed):
        raise ValueError("scored checkpoint exceeds declared final checkpoint")
    checkpoints = list(range(1, final_checkpoint + 1)) if final_checkpoint is not None else sorted(indexed)
    missing = [cp for cp in checkpoints if cp not in indexed]
    final = indexed.get(final_checkpoint)
    trajectories = {}
    for name in TRACKS:
        values = [indexed[cp]["score_tracks"][name] for cp in checkpoints if cp in indexed]
        applicable = [row for row in values if row["applicable"]]
        covered = final_checkpoint is not None and not missing
        exact = covered and bool(applicable) and all(row["score_exact"] for row in applicable)
        available = covered and bool(applicable) and all(
            row.get("score_available", row["score_exact"]) is True for row in applicable)
        trajectories[name] = {
            "applicable_rounds": len(applicable), "score_exact": exact,
            "score_available": available, "grading_policy": GRADING_POLICY,
            "score": math.fsum(row["score"] for row in applicable) / len(applicable) if available else None,
            "score_lower": math.fsum(row["score_lower"] for row in applicable) / len(applicable)
                           if covered and applicable else None,
            "score_upper": math.fsum(row["score_upper"] for row in applicable) / len(applicable)
                           if covered and applicable else None,
        }
    return {
        "rounds": [indexed.get(cp, {"checkpoint": cp, "score_tracks": None, "status": "MISSING"})
                   for cp in checkpoints],
        "final_checkpoint": final_checkpoint,
        "final_scores": final["score_tracks"] if final else None,
        "trajectory_scores": trajectories, "missing_checkpoints": missing,
        "final_checkpoint_declared": final_checkpoint is not None,
    }

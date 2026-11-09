"""Numerical replay of saved parent labels, without provider revalidation.

Run with ``python -m scripts.replay_archived_score_tracks --manifest ... --output ...``.
The manifest supplies cohorts with task, model, series, task_source,
specification_directory and results_directory. It may also supply saved_releases
with release_input and readiness paths. Relative paths resolve from the manifest.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from app.services import score_statistics
from app.services.rubric_specification import effective_weight


def _read(path):
    return json.loads(path.read_bytes())


def _reference(path):
    return {"path": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def declared_final_checkpoint(document):
    rounds = document.get("rounds", [])
    positions = [row.get("position") for row in rounds]
    if (not rounds or any(type(value) is not int for value in positions)
            or positions != list(range(len(rounds)))):
        raise ValueError("task source must declare consecutive zero-based round positions")
    return len(rounds)


def replay_parent_rows(specification, saved_parents, *, verdict_key="status"):
    detailed = specification.get("detailed_rubrics", {}).get("rubrics", [])
    originals = specification.get("input", {}).get("rubrics")
    scope = "original_parent_rubrics"
    if originals is None:
        if any(row.get("origin") not in {"original", "hidden"} for row in detailed):
            raise ValueError("historical parents require explicit original/hidden origin")
        originals = [{"id": row["criterion_id"], "weight": row.get("weight")} for row in detailed]
        scope = "archived_detailed_parents_only"
    if not originals:
        raise ValueError("no archived parent denominator")
    tracks = score_statistics.criterion_tracks(originals, specification)
    saved = {row["criterion_id"]: row for row in saved_parents}
    if len(saved) != len(saved_parents):
        raise ValueError("duplicate saved parent labels")
    if set(saved) - set(tracks):
        raise ValueError("saved labels contain undeclared parents")
    parents = []
    for original in originals:
        result = saved.get(original["id"])
        weight = effective_weight(original.get("weight"))
        if result is not None and effective_weight(result.get("weight")) != weight:
            raise ValueError("saved parent weight differs from archived specification")
        parents.append({
            "criterion_id": original["id"], "weight": weight,
            "rubric_track": tracks[original["id"]],
            "verdict": result[verdict_key] if result is not None else "UNKNOWN",
            "result_missing": result is None,
            "processing_completed": None, "judgments_completed": None,
        })
    return {
        "parents": parents, "score_scope": scope,
        "score_tracks": score_statistics.score_tracks(parents),
        "provenance_status": "legacy_unverified", "formal_ranking": False,
    }


def replay_cohort(config, base):
    task, model = config["task"], config["model"]
    task_path = (base / config["task_source"]).resolve()
    final = declared_final_checkpoint(_read(task_path))
    specification_directory = base / config["specification_directory"]
    results_directory = base / config["results_directory"]
    rounds = []
    for checkpoint in range(1, final + 1):
        specification_path = specification_directory / f"{task}-cp{checkpoint:02}.json"
        result_path = results_directory / f"cp{checkpoint:02}/result.json"
        specification = _read(specification_path)
        if (specification.get("input", {}).get("task") != task
                or specification.get("input", {}).get("checkpoint") != checkpoint):
            raise ValueError("archived specification task/checkpoint mismatch")
        result = _read(result_path) if result_path.exists() else None
        if result is not None and (result.get("task"), result.get("checkpoint"), result.get("model")) != (
                task, checkpoint, model):
            raise ValueError("saved result task/checkpoint/model mismatch")
        rounds.append({
            "checkpoint": checkpoint,
            "specification": _reference(specification_path),
            "saved_result": _reference(result_path) if result is not None else None,
            "status": "LEGACY_UNVERIFIED" if result is not None else "MISSING_RESULT",
            **replay_parent_rows(specification, (result or {}).get("parents", [])),
        })
    summary = score_statistics.summarize_round_scores(
        [row for row in rounds if row["saved_result"] is not None], final)
    summary["rounds"] = rounds
    return {
        "task": task, "model": model, "series": config["series"],
        "task_inventory_source": _reference(task_path),
        **summary,
    }


def replay_saved_release(config, base):
    input_path = (base / config["release_input"]).resolve()
    report_path = (base / config["readiness"]).resolve()
    document, report = _read(input_path), _read(report_path)
    final = document["final_checkpoint"]
    if report.get("final_checkpoint") != final or report.get("task") != document.get("task"):
        raise ValueError("saved readiness task/final checkpoint mismatch")
    bundles = document["artifacts"]["checkpoints"]
    checkpoints = {row["checkpoint"]: row for row in bundles}
    if len(checkpoints) != len(bundles):
        raise ValueError("duplicate release checkpoints")
    rounds = []
    for row in report["verified_checkpoints"]:
        bundle = checkpoints[row["checkpoint"]]
        reference = bundle["specification"]
        path = input_path.parent / reference["path"]
        if _reference(path)["sha256"] != reference["sha256"]:
            raise ValueError("saved release specification hash mismatch")
        specification = _read(path)
        if specification.get("input", {}).get("checkpoint") != row["checkpoint"]:
            raise ValueError("saved release specification checkpoint mismatch")
        rounds.append({
            "checkpoint": row["checkpoint"], "specification": _reference(path),
            **replay_parent_rows(specification, row["parents"], verdict_key="verdict"),
        })
    return {
        "task": document["task"],
        "release_input": _reference(input_path), "saved_readiness": _reference(report_path),
        "notice": "Saved report arithmetic only; provider evidence and completion were not revalidated.",
        **score_statistics.summarize_round_scores(rounds, final),
    }


def replay(manifest_path):
    manifest = _read(manifest_path)
    base = manifest_path.resolve().parent
    return {
        "schema": "archived-score-tracks-replay/v1",
        "manifest": _reference(manifest_path),
        "reader": _reference(Path(__file__)),
        "statistics_module": _reference(Path(score_statistics.__file__)),
        "remote_calls": 0, "formal_ranking": False, "admission_status": "diagnostic",
        "provenance_status": "legacy_unverified",
        "notice": (
            "Bounds are conditional on saved labels being valid. No semantic, provider, or "
            "completion certification is performed. Null completion inputs mean unverified; "
            "false aggregate completion does not establish that historical processing failed. "
            "Original source/specification/judge identities are not rebound to this reader."
        ),
        "cohorts": [replay_cohort(row, base) for row in manifest.get("cohorts", [])],
        "saved_releases": [replay_saved_release(row, base) for row in manifest.get("saved_releases", [])],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = replay(args.manifest)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({
        "output": str(args.output), "cohorts": len(report["cohorts"]),
        "rounds": sum(len(row["rounds"]) for row in report["cohorts"]),
        "saved_releases": len(report["saved_releases"]), "remote_calls": 0,
    }))


if __name__ == "__main__":
    main()

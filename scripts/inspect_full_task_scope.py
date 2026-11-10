"""List supported and skipped cases before capture or paid judging; never score."""
import argparse
from collections import Counter
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import run_full_task_evaluation as driver


def inspect_scope(manifest_path, checkpoints=None):
    manifest = driver.read(manifest_path)
    selected = [item for item in manifest["checkpoints"]
                if not checkpoints or item["checkpoint"] in checkpoints]
    if checkpoints and set(checkpoints) != {item["checkpoint"] for item in selected}:
        raise ValueError("Scope contains an undeclared checkpoint")
    rows, inputs = [], {}
    for item in selected:
        spec = driver.validate_rubric_specification(driver.read(item["specification"]))
        plan = driver.Plan.model_validate(driver.read(item["plan"]))
        criteria = [{"id": row["id"], "description": row["text"], "weight": row.get("weight", 1)}
                    for row in spec["input"]["rubrics"]]
        plan.check_coverage(criteria, spec)
        routes = driver.verified_plan_rows(
            spec, driver.plan_specification(spec, driver.file_sha256(item["specification"])))
        dispositions = {(row.atom_id, row.case_id): row.reason for row in plan.unplannable}
        planned = {(binding.atom_id, binding.case_id) for scene in plan.scenarios
                   for binding in scene.atomic_checks}
        inputs[str(item["checkpoint"])] = {
            "specification_sha256": driver.file_sha256(item["specification"]),
            "plan_sha256": driver.file_sha256(item["plan"]),
        }
        for case in driver.atomic_cases(spec):
            key = case["atom_id"], case["case_id"]
            route = routes[case["atom_id"]]
            unsupported = (route["route"] == "runtime_unsupported"
                           and bool(set(route["selected_evidence"]) & {"geometry", "audio", "video"}))
            if unsupported != (key in dispositions) or (not unsupported and key not in planned):
                raise ValueError(f"Case support differs from its frozen evidence route: {key}")
            rows.append({
                "checkpoint": item["checkpoint"], "parent_id": case["criterion_id"],
                "atom_id": case["atom_id"], "case_id": case["case_id"], "case_text": case["case_text"],
                "semantic_dimension": route["dimension"], "route": route["route"],
                "evidence": route["selected_evidence"],
                "status": "SKIPPED_UNSUPPORTED" if unsupported else "WILL_JUDGE",
                "planned_judge_calls": 0 if unsupported else 2,
                "reason": dispositions[key] if unsupported else route["rationale"],
                "source_refs": case["atom"]["source_refs"],
                "quality_advisory": (
                    "Contains both supported and unsupported evidence obligations; review whether the atom "
                    "should be split without weakening its requirement. This is not automatic approval."
                    if unsupported and set(route["selected_evidence"]) - {"geometry", "audio", "video"}
                    else None),
            })
    counts = dict(Counter(row["status"] for row in rows))
    return {
        "schema": "evaluation-scope-inventory/v1", "task": manifest["task"],
        "checkpoints": [item["checkpoint"] for item in selected],
        "inputs": inputs, "evaluator_code_sha256": driver.evaluator_fingerprint()[1],
        # Deliberately independent of the tested model and its eventual verdicts.
        "support_scope_sha256": driver.canonical_hash([
            {key: row[key] for key in ("checkpoint", "parent_id", "atom_id", "case_id",
                                      "case_text", "evidence", "status", "source_refs")} for row in rows]),
        "counts": counts, "planned_initial_judge_calls": sum(row["planned_judge_calls"] for row in rows),
        "judge_calls_made": 0, "rows": rows,
        "score_policy": "Unsupported cases receive no judge call. This inventory does not change scores "
                        "or denominators, invent a provider UNKNOWN, or classify missing capture as unsupported.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--checkpoint", type=int, action="append")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = inspect_scope(args.manifest, args.checkpoint)
    driver.write(args.output, report)
    print(report["counts"])

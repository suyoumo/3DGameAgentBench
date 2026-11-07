"""Aggregate per-atom evaluation plans into a per-task rubric readiness audit."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

SCHEMA = "evaluation-plan-audit/v1"


def audit_plans(plan_root, group):
    tasks = {}
    for path in sorted(Path(plan_root).glob("*.json")):
        plan = json.loads(path.read_text(encoding="utf-8-sig"))
        task = plan["task"]
        bucket = tasks.setdefault(task, {
            "rounds": 0, "ready_rounds": 0, "atoms": 0, "unsupported_atoms": 0,
            "route_counts": Counter(), "claim_type_counts": Counter(),
            "warnings": Counter(), "errors": Counter(), "risks": Counter(),
        })
        bucket["rounds"] += 1
        bucket["ready_rounds"] += bool(plan["ready_for_evaluation"]) and not any(atom["route"] == "runtime_unsupported" for atom in plan["atoms"])
        bucket["unsupported_atoms"] += sum(atom["route"] == "runtime_unsupported" for atom in plan["atoms"])
        bucket["atoms"] += plan["atom_count"]
        bucket["route_counts"].update(plan["route_counts"])
        for atom in plan["atoms"]:
            bucket["claim_type_counts"][atom.get("claim_type", "unspecified")] += 1
            bucket["warnings"].update(atom["warnings"])
            bucket["errors"].update(atom["errors"])
            bucket["risks"].update(atom["risks"])
    return {"schema": SCHEMA, "group": group, "formal_ranking": False,
            "rounds": sum(bucket["rounds"] for bucket in tasks.values()),
            "ready_rounds": sum(bucket["ready_rounds"] for bucket in tasks.values()),
            "route_counts": dict(Counter({route: sum(bucket["route_counts"][route] for bucket in tasks.values())
                                         for route in {route for bucket in tasks.values() for route in bucket["route_counts"]}})),
            "tasks": tasks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-root", type=Path, required=True)
    parser.add_argument("--group", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--validation", type=Path, help="Optional post-evaluation validation JSON to attach")
    args = parser.parse_args()
    report = audit_plans(args.plan_root, args.group)
    if args.validation:
        report["validation"] = json.loads(args.validation.read_text(encoding="utf-8-sig"))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=dict) + "\n", encoding="utf-8")
    print(json.dumps({"rounds": report["rounds"], "ready_rounds": report["ready_rounds"],
                      "route_counts": report["route_counts"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()

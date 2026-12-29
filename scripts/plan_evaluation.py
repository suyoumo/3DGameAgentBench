"""Create a reviewable per-atom evaluation plan before any scoring starts."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from app.services.plan_evaluation import (  # noqa: E402,F401
    SCHEMA,
    _plan_summary,
    atom_plan,
    classify_claim,
    plan_specification,
    preserve_reviewed_overrides,
    verified_plan_rows,
)
from app.services.plan_evaluation import __all__ as _LIB_ALL  # noqa: E402

__all__ = [*_LIB_ALL, "main"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--specification", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--spec-root", type=Path, help="Existing frozen specifications to batch-plan")
    parser.add_argument("--output-root", type=Path, help="Per-round plan output directory")
    parser.add_argument("--pattern", default="*.json", help="Specification filename pattern under --spec-root")
    args = parser.parse_args()
    if args.spec_root or args.output_root:
        if not (args.spec_root and args.output_root) or args.specification or args.output:
            parser.error("use either --specification/--output or --spec-root/--output-root")
        plans = []
        skipped = []
        outputs = set()
        for path in sorted(args.spec_root.rglob(args.pattern)):
            raw = path.read_bytes()
            spec = json.loads(raw.decode("utf-8-sig"))
            if "detailed_rubrics" not in spec:
                skipped.append(str(path))
                continue
            plan = plan_specification(spec, hashlib.sha256(raw).hexdigest())
            name = (f"{plan['task']}-cp{plan['checkpoint']:02d}"
                    if plan.get("task") and plan.get("checkpoint") else path.stem)
            if name in outputs:
                raise ValueError(f"multiple specifications map to the same plan name: {name}")
            outputs.add(name)
            output = args.output_root / f"{name}.plan.json"
            output.parent.mkdir(parents=True, exist_ok=True)
            preserve_reviewed_overrides(plan, output)
            plan["atoms"] = list(verified_plan_rows(spec, plan).values())
            plan.update(_plan_summary(spec["detailed_rubrics"]["rubrics"], plan["atoms"]))
            output.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            plans.append(plan)
        print(json.dumps({"plans": len(plans), "atoms": sum(plan["atom_count"] for plan in plans),
                          "ready": sum(plan["ready_for_evaluation"] for plan in plans),
                          "skipped_non_specifications": skipped}, ensure_ascii=False))
        return
    if not (args.specification and args.output):
        parser.error("--specification and --output are required")
    raw = args.specification.read_bytes()
    spec = json.loads(raw.decode("utf-8-sig"))
    plan = plan_specification(spec, hashlib.sha256(raw).hexdigest())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    preserve_reviewed_overrides(plan, args.output)
    plan["atoms"] = list(verified_plan_rows(spec, plan).values())
    plan.update(_plan_summary(spec["detailed_rubrics"]["rubrics"], plan["atoms"]))
    args.output.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: plan[key] for key in
                      ("atom_count", "route_counts", "ready_for_evaluation")}, ensure_ascii=False))


if __name__ == "__main__":
    main()

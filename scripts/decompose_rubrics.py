"""Normalize human rubrics with an LLM; no game input, gameplay or scoring."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.rubric_decomposition import decompose_rubrics
from app.services.rubric_decomposition.service import DEFAULT_HARNESS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="JSON containing checkpoint, task_prompt, rubrics, history")
    parser.add_argument("--output", type=Path, required=True, help="New directory; existing output is never overwritten")
    parser.add_argument("--harness", default=DEFAULT_HARNESS)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--max-attempts", type=int, default=2)
    parser.add_argument("--review-mode", choices=("strict", "advisory"), default="strict",
                        help="Keep or only record semantic findings; strict remains the default")
    parser.add_argument("--resume-specification", type=Path,
                        help="Continue a validated partial artifact with identical input/harness; keep frozen parents")
    parser.add_argument("--legacy-evidence", type=Path,
                        help="Historical result used only as diagnostic rubric-authoring hints, never as a current verdict")
    parser.add_argument("--design", type=Path,
                        help="Reviewed public/hidden design; verify exact export and measurement readiness")
    parser.add_argument("--parent-audit", type=Path,
                        help="Reviewed original-parent audit; require its exact corrected request")
    parser.add_argument("--allow-capability-gaps", action="store_true",
                        help="Explicit exploratory run retaining known measurement gaps; never implies formal readiness")
    parser.add_argument("--calibration-ids", nargs="+",
                        help="Explicit pilot subset of reviewed design IDs; archive excluded IDs, never a complete score")
    args = parser.parse_args()
    request = json.loads(args.input.read_text(encoding="utf-8-sig"))
    previous = (json.loads(args.resume_specification.read_text(encoding="utf-8-sig"))
                if args.resume_specification else None)
    try:
        from app.services.legacy_evidence import load_legacy_evidence
        legacy = load_legacy_evidence(args.legacy_evidence) if args.legacy_evidence else None
        if args.calibration_ids and not args.design:
            raise ValueError("--calibration-ids requires --design")
        if args.allow_capability_gaps and not (args.design or args.parent_audit):
            raise ValueError("--allow-capability-gaps requires --design or --parent-audit")
        if args.parent_audit:
            if args.design:
                raise ValueError("use the exact export of either --design or --parent-audit, not both")
            from app.services.rubric_design.parent_audit import verify_parent_audit
            verify_parent_audit(json.loads(args.parent_audit.read_text(encoding="utf-8-sig")),
                                request, allow_capability_gaps=args.allow_capability_gaps)
        if args.design:
            from app.services.rubric_design.service import calibration_request, validate_design_input
            design = json.loads(args.design.read_text(encoding="utf-8-sig"))
            if args.calibration_ids:
                request, manifest = calibration_request(design, request, args.calibration_ids,
                    allow_capability_gaps=args.allow_capability_gaps)
                manifest_file = args.output.with_name(args.output.name + "-calibration.json")
                manifest_file.parent.mkdir(parents=True, exist_ok=True)
                with manifest_file.open("x", encoding="utf-8") as stream:
                    json.dump({**manifest, "selected_request": request}, stream, ensure_ascii=False, indent=2)
            else:
                validate_design_input(design, request, allow_capability_gaps=args.allow_capability_gaps)
        artifact = asyncio.run(decompose_rubrics(request, args.output, harness_id=args.harness,
                                                timeout=args.timeout, max_attempts=args.max_attempts,
                                                resume_specification=previous, review_mode=args.review_mode,
                                                legacy_evidence=legacy))
    except Exception as error:
        print(f"No specification published: {error}", file=sys.stderr)
        return 1
    rows = artifact["detailed_rubrics"]["rubrics"]
    print(json.dumps({"file": str(args.output.resolve() / "detailed_rubrics.json"),
                      "rubrics": len(rows), "atoms": sum(len(r["atoms"]) for r in rows),
                      "unresolved": sum(len(r["unresolved"]) for r in rows)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())

"""Author public parents+atoms with bounded advisory audit; audit findings never veto publication."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_design.direct_authoring import author_atomic_rubrics
from scripts.plan_evaluation import plan_specification


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--input", type=Path, required=True, help="Original CP DecompositionRequest JSON")
    parser.add_argument("--output", type=Path, required=True, help="New directory; never overwrite old standards")
    parser.add_argument("--capabilities", type=Path, help="Explicit downstream Capabilities JSON")
    parser.add_argument('--workspace-context', type=Path,
                        help='JSON list of archived AGENTS.md references: package_root/member/sha256/quote; verified before use')
    parser.add_argument('--reuse-draft', type=Path,
                        help='Prior author/response.json with adjacent request.json; exact context match, fresh advisory audit')
    parser.add_argument('--revise-from', type=Path, help='Prior authoring.json; revise its actual draft and findings, then audit afresh')
    parser.add_argument('--revision-reason', help='Frozen, source-grounded revision instruction; requires --revise-from')
    parser.add_argument('--exclude-audio', action='store_true', help='Freeze audio outside the scoring scope, including historical audio')
    parser.add_argument('--scope-exclusions', type=Path,
                        help='Caller-reviewed JSON list: checkpoint/source_quote/reason/optional retained_quotes; requires --exclude-audio')
    parser.add_argument('--calibration-reports', type=Path, nargs='+',
                        help='Actual native reports for exactly the prior specification; requires --revise-from')
    parser.add_argument("--evidence", type=Path,
                        help="Anonymous EvidenceSample JSON list, verified/archived ONLY; never sent to public author/reviewer")
    parser.add_argument("--harness", default="codex+gpt-6-astra")
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--max-attempts", type=int, default=2,
                        help="At most this many draft+audit rounds; publish the last actually audited structural draft with open findings")
    args = parser.parse_args()
    if args.scope_exclusions and not args.exclude_audio:
        parser.error('--scope-exclusions requires --exclude-audio')
    def read(path):
        return json.loads(path.read_text(encoding="utf-8-sig")) if path else None
    result = asyncio.run(author_atomic_rubrics(read(args.input), args.output, task_id=args.task_id,
        capabilities=read(args.capabilities), evidence=read(args.evidence), harness_id=args.harness,
        timeout=args.timeout, max_attempts=args.max_attempts, reuse_draft=args.reuse_draft,
        revise_from=args.revise_from,
        calibration_reports=[read(path) for path in args.calibration_reports or []],
        workspace_context=read(args.workspace_context), revision_reason=args.revision_reason,
        evaluation_scope={'exclude_audio': True, 'exclusions': read(args.scope_exclusions)
                          if args.scope_exclusions else []}
                         if args.exclude_audio else None))
    specification_path = args.output / "detailed_rubrics.json"
    plan_path = None
    if specification_path.exists():
        raw = specification_path.read_bytes()
        plan = plan_specification(json.loads(raw.decode("utf-8-sig")), hashlib.sha256(raw).hexdigest())
        plan_path = args.output / "evaluation-plan.json"
        plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"authoring": str(args.output / "authoring.json"),
        "request": str(args.output / "request.json"),
        "specification": str(specification_path),
        "evaluation_plan": str(plan_path) if plan_path else None,
        "status": result["status"], "readiness": result["readiness"],
        "hidden_status": result["hidden_status"], "public_artifact_blind": result['public_artifact_blind']}, ensure_ascii=False))


if __name__ == "__main__":
    main()

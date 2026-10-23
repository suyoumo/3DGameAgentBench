"""Review an existing split independently, then compare it with a blind parent audit."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_design.parent_audit import audit_existing_split


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent-audit", type=Path, required=True)
    parser.add_argument("--specification", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--harness", default="codex+gpt-6.1-sol")
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args()
    result = asyncio.run(audit_existing_split(
        json.loads(args.parent_audit.read_text(encoding="utf-8-sig")),
        json.loads(args.specification.read_text(encoding="utf-8-sig")), args.output,
        harness_id=args.harness, timeout=args.timeout))
    print(json.dumps({"file": str(args.output / "split-audit.json"),
        "split_issue_on_kept_parents": [r["criterion_id"] for r in result["parents"]
                                       if r["split_issue_on_kept_parent"]]}, ensure_ascii=False))


if __name__ == "__main__":
    main()

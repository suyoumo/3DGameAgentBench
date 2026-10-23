"""Independently audit and minimally repair a CP's original parent rubrics."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_design.parent_audit import audit_parent_rubrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Existing CP decomposition request")
    parser.add_argument("--output", type=Path, required=True, help="New directory; never overwrite old standards")
    parser.add_argument("--capabilities", type=Path, help="Explicit downstream Capabilities JSON")
    parser.add_argument("--harness", default="codex+gpt-6-astra")
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--max-attempts", type=int, default=2)
    args = parser.parse_args()
    request = json.loads(args.input.read_text(encoding="utf-8-sig"))
    capabilities = (json.loads(args.capabilities.read_text(encoding="utf-8-sig"))
                    if args.capabilities else None)
    result = asyncio.run(audit_parent_rubrics(request, args.output, capabilities=capabilities,
        harness_id=args.harness, timeout=args.timeout, max_attempts=args.max_attempts))
    print(json.dumps({"file": str(args.output / "parent-audit.json"),
        "status": result["status"], "dispositions": result["dispositions"],
        "has_corrected_request": result["corrected_request_sha256"] is not None,
        "formal_ranking_ready": False}, ensure_ascii=False))


if __name__ == "__main__":
    main()

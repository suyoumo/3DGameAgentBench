"""Audit original points and author prompt-only public plus final-round hidden rubrics."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_design import design_rubrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--harness", default="codex+gpt-6.1-sol")
    parser.add_argument("--timeout", default=900, type=int)
    parser.add_argument("--max-attempts", default=2, type=int,
                        help="Bounded attempts per stage; public repairs do not consume hidden's budget")
    parser.add_argument("--reuse-public", type=Path,
                        help="Prior attempt's public directory; verify identical input and run a fresh review")
    args = parser.parse_args()
    request = json.loads(args.input.read_text(encoding="utf-8-sig"))
    result = asyncio.run(design_rubrics(request, args.output, harness_id=args.harness,
        timeout=args.timeout, max_attempts=args.max_attempts, reuse_public=args.reuse_public))
    print(json.dumps({"status": result["status"], "file": str(args.output / "design.json"),
        "public": len(result["public_rubrics"]), "hidden": len(result["hidden_rubrics"]),
        "original_audit": len(result["original_audit"]), "sha256": result["design_sha256"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()

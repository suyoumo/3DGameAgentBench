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
    args = parser.parse_args()
    request = json.loads(args.input.read_text(encoding="utf-8-sig"))
    try:
        artifact = asyncio.run(decompose_rubrics(request, args.output, harness_id=args.harness,
                                                timeout=args.timeout, max_attempts=args.max_attempts))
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

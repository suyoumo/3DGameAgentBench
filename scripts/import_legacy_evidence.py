"""Convert a historical result into diagnostic rubric-authoring evidence."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.legacy_evidence import load_legacy_evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path, help="New JSON file; existing files are never overwritten")
    args = parser.parse_args()
    try:
        bundle = load_legacy_evidence(args.input)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(bundle, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Legacy evidence import failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"output": str(args.output.resolve()), "source_protocol": bundle["source_protocol"],
                      "parents": len(bundle["parents"]), "provenance_gaps": bundle["provenance_gaps"],
                      "admission_status": bundle["admission_status"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

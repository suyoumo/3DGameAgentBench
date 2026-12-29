"""Report a frozen source audit; optionally re-export reviewed boundaries to a new directory."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_design.report import report_design


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--design-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reexport", action="store_true",
                        help="Mechanically regenerate downstream requests without changing reviewed rubrics or old artifacts")
    args = parser.parse_args()
    summary = report_design(args.design_dir, args.output, reexport=args.reexport)
    print(json.dumps({k: summary[k] for k in ["status", "design_sha256", "buckets", "formal_ranking_ready"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()

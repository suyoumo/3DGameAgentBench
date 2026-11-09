"""Summarize retained judge cost and link evidence, without making new model calls."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.evaluation_record import summarize_evaluation
from app.services.evaluation_record_report import render_evaluation_record, review_index
from app.services.judge_provenance import atomic_write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", type=Path, required=True,
                        help="Write a derived report; do not overwrite frozen experiment records")
    parser.add_argument("--verify", action="store_true", help="Verify retained request/response hashes and usage")
    parser.add_argument("--html", type=Path, help="Also write a static local HTML review page")
    parser.add_argument("--reviews", type=Path, help="Optional visual-review-index/v1 JSON; never changes scoring")
    parser.add_argument("--evidence-root", type=Path,
                        help="Root for review evidence paths; defaults to directory")
    args = parser.parse_args()
    if not args.directory.is_dir():
        parser.error("directory must exist")
    outputs = [args.output] + ([args.html] if args.html else [])
    if len({path.resolve() for path in outputs}) != len(outputs):
        parser.error("JSON and HTML outputs must be distinct")
    if any(path.exists() for path in outputs):
        parser.error("output already exists; choose new report paths")
    evidence_root = args.evidence_root or args.directory
    if not evidence_root.is_dir():
        parser.error("evidence-root must exist")
    reviews = None
    if args.reviews:
        try:
            reviews = review_index(json.loads(args.reviews.read_text()), evidence_root)
        except (OSError, ValueError, TypeError) as error:
            parser.error(f"cannot read reviews: {error}")
    report = summarize_evaluation(args.directory, verify=args.verify)
    report["source_directory"] = str(args.directory.resolve())
    if reviews is not None:
        report["reviews"] = reviews
    page = render_evaluation_record(report, args.directory, reviews=reviews) if args.html else None
    atomic_write_json(args.output, report, exclusive=True)
    if args.html:
        args.html.parent.mkdir(parents=True, exist_ok=True)
        with args.html.open("x", encoding="utf-8") as handle:
            handle.write(page)
    print(json.dumps({"output": str(args.output), "html": str(args.html) if args.html else None,
                      **report["all_recorded"],
                      "record_issues": report["record_issues"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

"""Summarize retained judge cost and link evidence, without making new model calls."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.evaluation_record import summarize_evaluation
from app.services.judge_provenance import atomic_write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", type=Path, required=True,
                        help="Write a derived report; do not overwrite frozen experiment records")
    parser.add_argument("--verify", action="store_true", help="Verify retained request/response hashes and usage")
    args = parser.parse_args()
    if not args.directory.is_dir():
        parser.error("directory must exist")
    if args.output.exists():
        parser.error("output already exists; choose a new report path")
    report = summarize_evaluation(args.directory, verify=args.verify)
    report["source_directory"] = str(args.directory.resolve())
    atomic_write_json(args.output, report, exclusive=True)
    print(json.dumps({"output": str(args.output), **report["all_recorded"],
                      "record_issues": report["record_issues"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

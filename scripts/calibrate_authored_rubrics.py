"""Calibrate authored atoms in related parent groups with isolated fallback."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.rubric_design.direct_calibration import calibrate_authored


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--specification', type=Path, required=True)
    parser.add_argument('--source', type=Path, required=True, help='Original game HTTP document root')
    parser.add_argument('--entry', default='index.html', help='Path relative to --source, including rounds/cpN/index.html when applicable')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--parent-ids', nargs='+', help='Explicit pilot selection; full denominator is retained')
    parser.add_argument('--feedback-from', type=Path,
                        help='Prior calibration directory for hash-bound diagnostic feedback; never reuses scores')
    parser.add_argument('--harness', default='codex+gpt-6-astra')
    parser.add_argument('--timeout', type=int, default=1500)
    parser.add_argument('--max-attempts', type=int, default=2)
    parser.add_argument('--group-size', type=int, choices=range(1, 5), default=3,
                        help='Batch parents with matching acquisition routes (default up to three); unresolved results fall back to isolated trials')
    parser.add_argument('--no-video', action='store_true',
                        help='Skip replay-only video to save disk; retain all judge images and runtime observations')
    args = parser.parse_args()
    report = asyncio.run(calibrate_authored(json.loads(args.specification.read_text(encoding='utf-8-sig')),
        source=args.source, entry=args.entry, destination=args.output, parent_ids=args.parent_ids,
        harness_id=args.harness, timeout=args.timeout, max_attempts=args.max_attempts,
        group_size=args.group_size, record_video=not args.no_video, feedback_from=args.feedback_from))
    print(json.dumps({k: report[k] for k in ['status', 'execution_status', 'infrastructure_blocker', 'execution_finished', 'native_result_parents',
        'all_selected_measured', 'formal_ranking_ready', 'scoring']}, ensure_ascii=False))
    if report['execution_status'] == 'blocked_infrastructure':
        raise SystemExit(3)
    if report['execution_status'] in {'no_native_result', 'changed_input'}:
        raise SystemExit(2)


if __name__ == '__main__':
    main()

"""Diagnose judgment repeatability on frozen native evidence, without recollection."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.judgment_repeatability import repeat_judgment


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--attempt', type=Path, required=True, help='Completed native evidence attempt')
    parser.add_argument('--output', type=Path, required=True, help='New independent experiment directory')
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--timeout', type=int, default=1500)
    parser.add_argument('--harness', default='codex+gpt-6.1-sol',
                        help='Judge for this new experiment; archived evidence retains its source harness')
    args = parser.parse_args()
    report = asyncio.run(repeat_judgment(args.attempt, args.output, repeats=args.repeats, timeout=args.timeout,
                                         harness_id=args.harness))
    print(json.dumps({k: report[k] for k in ('mode', 'planned_runs', 'completed_runs', 'run_status_counts', 'notice')}))


if __name__ == '__main__':
    main()

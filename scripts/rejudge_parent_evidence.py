"""Judge one published attempt's frozen evidence again under changed evaluation-policy settings.

Nothing is captured again and no score is written; the output is a per-atom before/after table.
"""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.scene_rejudge import rejudge


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--attempt', type=Path, required=True, help='Published attempt directory (has result.json)')
    parser.add_argument('--output', type=Path, required=True, help='New directory for this experiment')
    parser.add_argument('--set', action='append', required=True, metavar='SETTING=VALUE', dest='overrides',
                        help='Policy setting to replace, e.g. judging_clauses=parent_anchored. Repeatable.')
    parser.add_argument('--timeout', type=int, default=900)
    args = parser.parse_args()
    overrides = {}
    for item in args.overrides:
        name, separator, value = item.partition('=')
        if not separator or not name or name in overrides:
            parser.error(f'--set needs one SETTING=VALUE per setting: {item}')
        try:
            overrides[name] = json.loads(value)
        except ValueError:
            overrides[name] = value
    report = asyncio.run(rejudge(args.attempt, args.output, overrides=overrides, timeout=args.timeout))
    print(json.dumps({'change_counts': report['change_counts'], 'flipped': report['flipped'],
                      'parents': report['parents']}, ensure_ascii=False))


if __name__ == '__main__':
    main()

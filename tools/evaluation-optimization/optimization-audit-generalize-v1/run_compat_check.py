"""Operator-facing compatibility verification for audit_goal_progress_v2.py.

Runs v2 end-to-end (writing a sandboxed report, never touching the canonical
goal-progress.json) and compares it against both:
  1. the canonical ROOT/goal-progress.json (the report operators rely on), and
  2. a fresh v1 --prepare-only run on the current disk state (fair comparison
     when the live root has advanced past the canonical report).

Exit code 0 iff the required parity fields (completed_by_judge, status_counts,
judgment_pair_metrics) match the canonical report, and every shared summary
key matches the fresh v1 run.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLAN = json.loads((HERE / 'audit-layer-plan-hardbench37-v1.json').read_text())
ROOT = Path(os.environ.get('HARDBENCH_AUDIT_ROOT', PLAN['root'])).resolve()


def run(command):
    result = subprocess.run(command, capture_output=True, text=True, timeout=1800,
                            env={**os.environ, 'HARDBENCH_AUDIT_ROOT': str(ROOT)})
    if result.returncode != 0:
        raise SystemExit(f'command failed: {command}\n{result.stderr[-2000:]}')
    return json.loads(result.stdout)


def main():
    with tempfile.TemporaryDirectory(prefix='hardbench-audit-compat-') as tmp:
        sandbox = Path(tmp) / 'goal-progress-v2-run.json'
        summary = run([sys.executable, '-I', str(HERE / 'audit_goal_progress_v2.py'),
                       '--output', str(sandbox)])
        report = json.loads(sandbox.read_text())
    canonical = json.loads((ROOT / 'goal-progress.json').read_text())
    fresh_v1 = run([sys.executable, '-I', str(ROOT / 'audit_goal_progress.py'),
                    '--prepare-only'])

    failures = []
    for field in ('completed_by_judge', 'status_counts', 'judgment_pair_metrics'):
        status = 'IDENTICAL' if canonical[field] == report[field] else 'DIFF'
        print(f'[canonical] {field}: {status}')
        if status == 'DIFF':
            failures.append(field)

    old_rows = {(row['task'], row['parent_id']): row for row in canonical['parent_records']}
    new_rows = {(row['task'], row['parent_id']): row for row in report['parent_records']}
    parent_parity = old_rows == new_rows
    print(f'[canonical] parent_records ({len(old_rows)} vs {len(new_rows)}): '
          f'{"IDENTICAL" if parent_parity else "DIFF"}')

    diverged = [key for key in sorted(set(fresh_v1) & set(summary))
                if fresh_v1[key] != summary[key]
                and key not in {'output', 'prepare_only',
                                'new_immutable_snapshot_path',
                                'new_immutable_snapshot_sha256'}]
    print(f'[fresh-v1] shared summary keys: {len(set(fresh_v1) & set(summary))}, '
          f'diverging: {diverged or "none"}')
    if diverged:
        failures.append(f'fresh-v1 divergence: {diverged}')

    if not parent_parity:
        failures.append('parent_records differ from canonical (expected only when '
                        'new post-cutoff batches completed after the canonical report)')

    print('v2 sandbox report:', sandbox)
    print('VERDICT:', 'PASS' if not failures else f'FAIL {failures}')
    raise SystemExit(0 if not failures else 1)


if __name__ == '__main__':
    main()

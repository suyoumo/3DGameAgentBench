"""End-to-end acceptance: v2 reproduces v1 on the live 37-task dataset.

Runs both engines with --prepare-only (no goal-progress.json writes) and
compares the full CLI summary plus the plan-derived mapping constants. The
required parity fields are completed_by_judge / status_counts /
judgment_pair_metrics; the test additionally checks every shared summary key
and all 503 parent records via an in-process report comparison is available in
run_compat_check.py (which writes a sandboxed v2 report file).
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
PLAN = json.loads((HERE / 'audit-layer-plan-hardbench37-v1.json').read_text())
ROOT = Path(os.environ.get('HARDBENCH_AUDIT_ROOT', PLAN['root'])).resolve()
pytestmark = pytest.mark.skipif(not (ROOT / 'audit_goal_progress.py').is_file(),
                                reason='private historical audit corpus is not installed')


def _run(script, extra=()):
    result = subprocess.run(
        [sys.executable, '-I', str(HERE / script), '--prepare-only', *extra],
        capture_output=True, text=True, timeout=1200, cwd=str(ROOT))
    assert result.returncode == 0, f'{script} failed: {result.stderr[-2000:]}'
    return json.loads(result.stdout)


@pytest.mark.slow
def test_v2_summary_matches_v1_on_live_data():
    v1 = _run(ROOT / 'audit_goal_progress.py')
    v2 = _run('audit_goal_progress_v2.py')
    for field in ('completed_by_judge', 'status_counts',
                  'judgment_pair_count', 'judgment_pair_issues'):
        assert v1[field] == v2[field], f'parity broken for {field}'
    expected_v2_only = {
        'closure_main_ruling_terminal_state', 'eligible_new_batch_count',
        'unregistered_batch_count', 'deferred_validation_error_count',
    }
    for key in sorted(set(v1) & set(v2)):
        assert v1[key] == v2[key], f'summary divergence at {key}: {v1[key]!r} != {v2[key]!r}'
    assert expected_v2_only <= set(v2)
    assert v2['current_parent_records'] == 503
    assert v2['pending_parent_count'] == 0


def test_plan_built_constants_match_v1_literals():
    """Every plan/discovery-built mapping equals the v1 hardcoded mapping."""
    import audit_goal_progress as v1
    import audit_goal_progress_v2 as v2
    constants = [
        'STEP_OUTPUTS', 'STEP_ZERO_VOTE_PRIORITY_OUTPUTS', 'STEP_ZERO_VOTE_HISTORICAL_OUTPUTS',
        'MINIMAX_OUTPUTS', 'MINIMAX_RECOVERY_OUTPUTS', 'MINIMAX_RECOVERY_PRIORITY_OUTPUTS',
        'MINIMAX_PARTIAL_OUTPUTS', 'MINIMAX_JUDGMENT_PRIORITY_OUTPUTS',
        'MINIMAX_T097_V27_LINEAGE_OUTPUTS', 'MINIMAX_FRESH_OUTPUTS',
        'MINIMAX_FRESH_PRIORITY_OUTPUTS', 'MINIMAX_FAILED_V27_PRIORITY_OUTPUTS',
        'MINIMAX_INFRASTRUCTURE_V28_PRIORITY_OUTPUTS', 'MINIMAX_TARGETED_V29_PRIORITY_OUTPUTS',
        'MINIMAX_INFRASTRUCTURE_V30_PRIORITY_OUTPUTS',
        'MINIMAX_TARGETED_V33_PRIORITY_OUTPUTS', 'MINIMAX_TARGETED_V34_PRIORITY_OUTPUTS',
        'MINIMAX_TARGETED_V35_PRIORITY_OUTPUTS', 'MINIMAX_TARGETED_V36_PRIORITY_OUTPUTS',
        'MINIMAX_TARGETED_V37_PRIORITY_OUTPUTS', 'MINIMAX_TARGETED_V38_PRIORITY_OUTPUTS',
        'MINIMAX_TARGETED_V40_PRIORITY_OUTPUTS', 'MINIMAX_TARGETED_V45_PRIORITY_OUTPUTS',
        'CONTINUATION_OUTPUTS',
    ]
    for name in constants:
        left, right = getattr(v1, name), getattr(v2, name)
        assert dict(left) == dict(right), f'{name} binding mismatch'
        assert list(left) == list(right), f'{name} order mismatch'
    assert [(n, dict(m), sorted(p)) for n, m, p in v1.T095_PRIORITY_OUTPUTS] == \
           [(n, dict(m), sorted(p)) for n, m, p in v2.T095_PRIORITY_OUTPUTS]


@pytest.mark.slow
def test_v2_report_matches_canonical_goal_progress():
    """Write a sandboxed v2 report and diff it against the canonical file.

    Skipped when the evaluation root has advanced past the canonical report
    (new in-flight batches landing after it) -- the summary-level parity test
    above covers that case against a fresh v1 run instead.
    """
    sandbox = HERE / 'goal-progress-v2-run.json'
    if not sandbox.is_file():
        pytest.skip('run run_compat_check.py first to produce the sandbox report')
    canonical = json.loads((ROOT / 'goal-progress.json').read_text())
    report = json.loads(sandbox.read_text())
    for field in ('completed_by_judge', 'status_counts', 'judgment_pair_metrics'):
        assert canonical[field] == report[field], f'parity broken for {field}'
    old_rows = {(row['task'], row['parent_id']): row for row in canonical['parent_records']}
    new_rows = {(row['task'], row['parent_id']): row for row in report['parent_records']}
    assert old_rows.keys() == new_rows.keys()
    for key in old_rows:
        assert old_rows[key] == new_rows[key], f'parent record divergence at {key}'

"""pytest configuration: make the deliverable directory importable."""
import json
import os
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
PLAN = json.loads((HERE / 'audit-layer-plan-hardbench37-v1.json').read_text())
CORPUS = Path(os.environ.get('HARDBENCH_AUDIT_ROOT', PLAN['root'])).resolve()
HAS_CORPUS = (CORPUS / 'audit_goal_progress.py').is_file() and (CORPUS / 'goal-progress.json').is_file()
for entry in (str(HERE), str(CORPUS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)


def pytest_configure(config):
    if HAS_CORPUS:
        os.environ.setdefault('HARDBENCH_AUDIT_ROOT', str(CORPUS))


@pytest.fixture(scope='session')
def audit_module(tmp_path_factory):
    # The synthetic tests do not need the private historical corpus.
    from unittest.mock import patch

    if HAS_CORPUS:
        import audit_goal_progress_v2
        return audit_goal_progress_v2

    root = tmp_path_factory.mktemp('audit-plan')
    plan = {
        **PLAN, 'root': str(root), 'base_outputs': [],
        'layers': [{**layer, 'outputs': [], 'entries': []} for layer in PLAN['layers']],
        'extra_roots': [{**entry, 'root': str(root / entry['name'])} for entry in PLAN['extra_roots']],
    }
    plan_path = root / 'layer-plan.json'
    plan_path.write_text(json.dumps(plan))
    with patch.dict(os.environ, {'HARDBENCH_AUDIT_ROOT': str(root),
                                 'HARDBENCH_AUDIT_LAYER_PLAN': str(plan_path)}):
        import audit_goal_progress_v2
    return audit_goal_progress_v2

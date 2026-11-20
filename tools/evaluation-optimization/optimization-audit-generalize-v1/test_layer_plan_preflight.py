"""The layer-plan check must verify, but never execute, the pinned parser."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


@pytest.mark.parametrize('parser_state', ['pinned', 'missing', 'changed'])
def test_check_layer_plan_validates_parser_pin_without_running_audit(tmp_path, parser_state):
    plan = json.loads((HERE / 'audit-layer-plan-hardbench37-v1.json').read_text())
    parser_path = tmp_path / 'frozen/parser.py'
    parser_path.parent.mkdir()
    source = b"raise RuntimeError('preflight must not execute the pinned parser')\n"
    if parser_state != 'missing':
        parser_path.write_bytes(source if parser_state == 'pinned' else source + b'# changed\n')
    plan.update(root=str(tmp_path), base_outputs=[],
                layers=[{**layer, 'outputs': [], 'entries': []} for layer in plan['layers']],
                extra_roots=[{**item, 'root': str(tmp_path / item['name'])} for item in plan['extra_roots']],
                continuation_parser={'path': str(parser_path.relative_to(tmp_path)),
                                     'sha256': hashlib.sha256(source).hexdigest()})
    plan_path = tmp_path / 'layer-plan.json'
    plan_path.write_text(json.dumps(plan))
    official = tmp_path / 'goal-progress.json'
    official.write_bytes(b'previous report')
    files_before = set(tmp_path.rglob('*'))

    result = subprocess.run(
        [sys.executable, str(HERE / 'audit_goal_progress_v2.py'), '--check-layer-plan'],
        cwd=tmp_path, capture_output=True, text=True, timeout=10,
        env={**os.environ, 'HARDBENCH_AUDIT_ROOT': str(tmp_path),
             'HARDBENCH_AUDIT_LAYER_PLAN': str(plan_path)},
    )

    if parser_state == 'pinned':
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == {
            'status': 'LAYER_PLAN_READY', 'root': str(tmp_path), 'plan': str(plan_path)}
    else:
        assert result.returncode != 0
        assert 'LAYER_PLAN_READY' not in result.stdout
        assert str(parser_path) in result.stderr
        if parser_state == 'changed':
            assert 'frozen envelope parser changed' in result.stderr
    assert official.read_bytes() == b'previous report'
    assert set(tmp_path.rglob('*')) == files_before

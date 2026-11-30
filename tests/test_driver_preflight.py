import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_final_only_shards.py"


def test_driver_refuses_a_deepseek_harness_without_judge_base_url(tmp_path):
    env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(SCRIPT.parents[1])}
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(tmp_path), "--harness", "deepseek-api+glm-5.4"],
        capture_output=True, text=True, env=env, timeout=60)
    assert result.returncode != 0
    assert "JUDGE_BASE_URL is not set" in (result.stderr + result.stdout)

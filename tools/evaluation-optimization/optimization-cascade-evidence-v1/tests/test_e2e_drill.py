"""Pytest wrapper for the end-to-end offline drill (verification 3)."""
import json
import subprocess
import sys
from pathlib import Path

DELIV = Path(__file__).resolve().parent.parent
VENV_PY = DELIV.parent / "actor-evidence-v61" / ".venv" / "bin" / "python"


def test_e2e_drill_passes_and_writes_report(tmp_path):
    proc = subprocess.run(
        [str(VENV_PY), "-I", str(DELIV / "verification" / "run_e2e_drill.py")],
        capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "E2E" not in proc.stdout or "PASS" in proc.stdout
    report = json.loads((DELIV / "drills" / "e2e-drill-report.json").read_text())
    assert report["verdict"] == "E2E_DRILL_PASS"
    assert all(row["pass"] for row in report["checks"])
    # The behavior-PASS escalation record exists and forbids cross import.
    escalation_path = DELIV / report["rows"][1]["escalation_record"]
    escalation = json.loads(escalation_path.read_text())
    assert escalation["action"] == "escalate_level_2"
    assert escalation["lineage_policy"]["cross_package_import"].startswith("forbidden")
    # KB scale.
    assert report["kb_scale_note"]["behavior_quote_bytes"] <= 24576

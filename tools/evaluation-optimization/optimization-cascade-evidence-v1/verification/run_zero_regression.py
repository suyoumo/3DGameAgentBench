"""Zero-regression verification: the derived cascade actor runs the frozen
actor's full atomic test suite with identical counts (collect + execute).

Pattern: diagnostic-t009-recentevents-v91-jason regression chain.

Run:  python3 -I verification/run_zero_regression.py   (deliverable root)
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DELIV = HERE.parent
ROOT = DELIV.parent
BASE = ROOT / "actor-evidence-v61"
DERIVED = DELIV / "actor-hook" / "actor-cascade-v1"
VENV_PY = BASE / ".venv" / "bin" / "python"

ATOMIC_GLOBS = [
    "tests/test_atomic_scene.py",
    "tests/test_atomic_temporal_evidence.py",
    "tests/test_atomic_failure_evidence.py",
    "tests/test_atomic_source_evidence.py",
    "tests/test_atomic_plugin_api.py",
    "tests/test_atomic_plugin_policy.py",
    "tests/test_atomic_plugin_budget.py",
    "tests/test_atomic_plugin_runtime.py",
    "tests/test_atomic_plugin_failures.py",
    "tests/test_atomic_plugin_timeouts.py",
    "tests/test_atomic_plugin_fresh_evidence.py",
    "tests/test_atomic_start_assembly.py",
]


def run(actor: Path, *args: str, timeout: int = 900) -> subprocess.CompletedProcess:
    cmd = [str(VENV_PY), "-I", "-m", "pytest", "-c", "/dev/null", "--noconftest",
           "-p", "no:cacheprovider", *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def collect_count(actor: Path) -> int:
    targets = [str(actor / rel) for rel in ATOMIC_GLOBS]
    proc = run(actor, "--collect-only", "-q", *targets, timeout=300)
    if proc.returncode not in (0, 5):
        raise RuntimeError(f"collect failed for {actor}: {proc.stderr[-800:]}")
    matches = re.findall(r"^(\d+) tests collected", proc.stdout, re.M)
    if matches:
        return int(matches[-1])
    lines = [ln for ln in proc.stdout.splitlines() if "::" in ln]
    if lines:
        return len(lines)
    raise RuntimeError(f"cannot parse collect output for {actor}:\n{proc.stdout[-500:]}")


def _counts_only(summary: str) -> str:
    """Strip wall-time so only counts/outcomes are compared (11.69s vs 10.97s
    is not a regression)."""
    return re.sub(r"\s+in\s+[\d.]+s\s*$", "", summary.strip())


def execute_suite(actor: Path, basetemp: Path) -> dict:
    targets = [str(actor / rel) for rel in ATOMIC_GLOBS]
    proc = run(actor, "-q", "--tb=short", "--basetemp", str(basetemp), *targets)
    tail = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
    return {"returncode": proc.returncode, "summary": tail,
            "counts": _counts_only(tail),
            "stdout_tail": proc.stdout[-2000:], "stderr_tail": proc.stderr[-500:]}


def main() -> int:
    report = {
        "schema": "optimization-cascade-evidence-v1/zero-regression-report v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "suite": ATOMIC_GLOBS,
        "base_actor": str(BASE),
        "derived_actor": str(DERIVED),
        "interpreter": str(VENV_PY) + " (frozen actor venv, used read-only)",
        "stages": {},
    }

    base_collect = collect_count(BASE)
    derived_collect = collect_count(DERIVED)
    report["stages"]["collect"] = {
        "base": base_collect, "derived": derived_collect,
        "identical": base_collect == derived_collect,
    }

    base_run = execute_suite(BASE, HERE / "_zr-base-artifacts")
    derived_run = execute_suite(DERIVED, HERE / "_zr-derived-artifacts")
    report["stages"]["execute"] = {
        "base": {k: base_run[k] for k in ("returncode", "summary")},
        "derived": {k: derived_run[k] for k in ("returncode", "summary")},
        "identical": (base_run["returncode"] == derived_run["returncode"]
                      and base_run["counts"] == derived_run["counts"]),
        "derived_stdout_tail": derived_run["stdout_tail"],
    }

    ok = (report["stages"]["collect"]["identical"]
          and report["stages"]["execute"]["identical"]
          and derived_run["returncode"] == 0
          and base_run["returncode"] == 0)
    report["verdict"] = "ZERO_REGRESSION" if ok else "REGRESSION_DETECTED"
    target = HERE / "zero-regression-report.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"verdict": report["verdict"],
                      "collect": report["stages"]["collect"],
                      "execute": report["stages"]["execute"]}, ensure_ascii=False, indent=1))
    print(f"-> {target}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

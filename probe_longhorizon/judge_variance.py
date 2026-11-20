"""Phase 0 Task 0.1: Historical whole-run judge variance baseline.

Re-runs the full judge pipeline N times on frozen checkpoint artifacts
to measure per-criterion verdict stability.

Usage:
    .venv/bin/python probe_longhorizon/judge_variance.py --allow-legacy-judge [--runs 5] [--checkpoints cp1,cp4]
"""
import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings
from app.services.scoring import JudgeUnmeasurable
from app.services.suite_runner import get_suite, build_prompt_with_assets

OUT = Path(__file__).parent / "artifacts" / "variance_baseline"
OUT.mkdir(parents=True, exist_ok=True)

SUITE_ID = "racing_time_trial"
TASK_ID = "lh_probe_racing"
JUDGE_HARNESS = "qwencli+qwen3.7-plus"
ALL_CHECKPOINTS = ["cp1", "cp2", "cp3", "cp4"]


def get_frozen_url(cp: str) -> str:
    return f"http://127.0.0.1:{settings.server_port}/sandbox/{TASK_ID}/{judge_dir_name(cp)}/index.html"


def judge_dir_name(cp: str) -> str:
    return f"judge_{cp}"


def get_frozen_html_path(cp: str) -> Path:
    return settings.sandbox_dir / TASK_ID / judge_dir_name(cp) / "index.html"


def load_frozen_criteria(cp: str) -> list[dict]:
    p = settings.sandbox_dir / TASK_ID / judge_dir_name(cp) / "criteria.json"
    return json.loads(p.read_text())


def get_report_path(cp: str) -> Path:
    return OUT / f"variance_{cp}.json"


async def run_single_judgement(cp: str, run_idx: int, criteria: list[dict], prompt: str) -> dict:
    """Run judge once on a frozen checkpoint, return per-criterion verdicts."""
    url = get_frozen_url(cp)
    html_path = get_frozen_html_path(cp)
    screenshot_dir = OUT / f"run_{cp}_{run_idx}"
    screenshot_dir.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    try:
        from app.services.deprecated.judge import judge_run

        rows = await judge_run(
            html_url=url,
            criteria=criteria,
            prompt=prompt,
            model_id=f"var_{cp}_r{run_idx}",
            screenshot_dir=screenshot_dir,
            sandbox_html_path=html_path,
            judge_harness_id=JUDGE_HARNESS,
            timeout=settings.judge_timeout,
        )
        duration = time.time() - t0
        verdicts = {}
        for r in rows:
            verdicts[r["criterion_id"]] = {
                "verdict": "PASS" if r["passed"] else "FAIL",
                "confidence": r.get("confidence"),
                "failure_category": r.get("failure_category"),
                "evidence_type": r.get("evidence_type"),
            }
        return {"run": run_idx, "verdicts": verdicts, "duration_s": round(duration, 1), "error": None}
    except JudgeUnmeasurable as e:
        duration = time.time() - t0
        return {"run": run_idx, "verdicts": {}, "duration_s": round(duration, 1),
                "error": f"JudgeUnmeasurable: {e}"}
    except Exception as e:
        duration = time.time() - t0
        return {"run": run_idx, "verdicts": {}, "duration_s": round(duration, 1),
                "error": f"{type(e).__name__}: {e}"}


async def main(n_runs: int, checkpoints: list[str]):
    suite = get_suite(SUITE_ID)
    entry = suite["prompts"][0]
    prompt = build_prompt_with_assets(suite, entry)
    criteria = entry["criteria"]

    print(f"Variance baseline: {n_runs} runs × {len(checkpoints)} checkpoints × {len(criteria)} criteria")
    print(f"Judge harness: {JUDGE_HARNESS}")
    print(f"Output: {OUT}")
    print()

    for cp in checkpoints:
        report_path = get_report_path(cp)
        # Load existing progress (checkpoint resume)
        if report_path.exists():
            report = json.loads(report_path.read_text())
            completed_runs = {r["run"] for r in report.get("runs", [])}
        else:
            report = {"checkpoint": cp, "suite": SUITE_ID, "n_runs_target": n_runs, "runs": []}
            completed_runs = set()

        frozen_criteria = load_frozen_criteria(cp)
        # Use frozen criteria (they may differ slightly from suite.json after edits)
        # but for variance we want the SAME criteria each run — use suite criteria
        # since that's what the pipeline actually receives

        for run_idx in range(1, n_runs + 1):
            if run_idx in completed_runs:
                print(f"  [{cp}] run {run_idx}/{n_runs} — already done, skipping")
                continue

            print(f"  [{cp}] run {run_idx}/{n_runs} — starting...", flush=True)
            result = await run_single_judgement(cp, run_idx, criteria, prompt)
            report["runs"].append(result)

            # Save after each run (G9: checkpoint resume)
            report_path.write_text(json.dumps(report, indent=2, default=str))

            if result["error"]:
                print(f"    ERROR: {result['error']}")
            else:
                passed = sum(1 for v in result["verdicts"].values() if v["verdict"] == "PASS")
                total = len(result["verdicts"])
                print(f"    done in {result['duration_s']}s: {passed}/{total} PASS")

        print(f"  [{cp}] complete — {len(report['runs'])} runs saved")
        print()

    print("All checkpoints done. Run summary generation next.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Historical whole-run judge variance baseline.")
    ap.add_argument("--allow-legacy-judge", action="store_true", required=True,
                    help="Enable the deprecated judge for historical reproduction")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--checkpoints", default="cp1,cp4",
                    help="Comma-separated checkpoint names (default: cp1,cp4 for time budget)")
    a = ap.parse_args()
    cps = [c.strip() for c in a.checkpoints.split(",")]
    asyncio.run(main(a.runs, cps))

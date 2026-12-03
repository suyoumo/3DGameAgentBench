#!/usr/bin/env python3
"""Rejudge tasks recorded as scene_harness; skip legacy and ambiguous tasks.

Includes runs with status IN (completed, unmeasurable) that have a generated artifact.

Records before/after scores to /tmp/rejudge_score_changes.json and prints a comparison table.

Run from repo root:  .venv/bin/python scripts/rejudge_all.py
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.database import async_session  # noqa: E402
from app.models import ModelRun, EvalTask  # noqa: E402
from app.services.orchestrator import rejudge_scoring_mode, run_rejudge  # noqa: E402
from sqlalchemy import select  # noqa: E402

DEFAULT_RESULTS_DIR = Path.home() / "Desktop" / "3DGameAgentBench_Results" / "rejudge"
BASELINE = DEFAULT_RESULTS_DIR / "rejudge_baseline.json"
OUT = DEFAULT_RESULTS_DIR / "rejudge_score_changes.json"


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--concurrency", type=int, default=3,
                    help="max concurrent task re-judges (low to limit headless-Chrome GPU contention)")
    args = ap.parse_args()
    if args.concurrency < 1:
        ap.error("--concurrency must be at least 1")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    baseline = json.loads(BASELINE.read_text()) if BASELINE.exists() else {}

    # collect re-judgeable runs
    async with async_session() as db:
        runs = (await db.execute(
            select(ModelRun.id, ModelRun.task_id, ModelRun.score, EvalTask.suite_id)
            .join(EvalTask, EvalTask.id == ModelRun.task_id)
            .where(ModelRun.status.in_(["completed", "unmeasurable"]),
                   ModelRun.generated_html_path.isnot(None))
        )).all()
        runs_by_task = {}
        for row in runs:
            runs_by_task.setdefault(row.task_id, []).append(row)

        eligible = {}
        for task_id, rows in runs_by_task.items():
            siblings = (await db.execute(
                select(ModelRun).where(ModelRun.task_id == task_id)
            )).scalars().all()
            try:
                rejudge_scoring_mode(siblings)
            except ValueError as error:
                print(f"Skipping {task_id}: {error}", flush=True)
            else:
                eligible[task_id] = rows

    total = len(eligible)
    run_count = sum(len(rows) for rows in eligible.values())
    print(f"re-judging {total} tasks ({run_count} runs) with concurrency={args.concurrency}...", flush=True)

    changes = []
    lock = asyncio.Lock()
    sem = asyncio.Semaphore(args.concurrency)
    counter = {"n": 0}

    async def _one(task_id, rows):
        before = [
            (row.id, row.suite_id, baseline.get(row.id, {}).get("old_score", row.score))
            for row in rows
        ]
        async with sem:
            async with lock:
                counter["n"] += 1
                n = counter["n"]
                print(f"[{n}/{total}] {task_id} ({len(rows)} runs) ...", flush=True)
            try:
                await run_rejudge(task_id, async_session)
            except Exception as e:
                async with lock:
                    for rid, suite_id, old in before:
                        print(f"    ERROR ({suite_id}, {rid}): {e}", flush=True)
                        changes.append({"run_id": rid, "suite": suite_id, "old": old, "new": None, "error": str(e)[:120]})
                    OUT.write_text(json.dumps(changes, indent=1, ensure_ascii=False))
                return
            reports = []
            async with async_session() as db:
                for rid, suite_id, old in before:
                    run = await db.get(ModelRun, rid)
                    new_score = run.score if run else None
                    delta = None
                    if old is not None and new_score is not None:
                        delta = round(new_score - old, 4)
                    reports.append({"run_id": rid, "suite": suite_id, "old": old, "new": new_score, "delta": delta})
            async with lock:
                changes.extend(reports)
                for report in reports:
                    print(f"    {report['suite']} ({report['run_id']}): old={report['old']} "
                          f"new={report['new']} delta={report['delta']}", flush=True)
                OUT.write_text(json.dumps(changes, indent=1, ensure_ascii=False))

    await asyncio.gather(*(_one(task_id, rows) for task_id, rows in eligible.items()))

    # summary
    changed = [c for c in changes if c.get("delta") not in (None, 0.0)]
    print(f"\n── summary ──")
    print(f"total re-judged: {len(changes)}")
    print(f"score changed: {len(changed)}")
    biggest = sorted([c for c in changed if c.get('delta') is not None],
                     key=lambda c: abs(c['delta']), reverse=True)[:15]
    print("\nbiggest changes:")
    for c in biggest:
        label = c["suite"] or c["run_id"]
        print(f"  {label:28s} {c['old']} → {c['new']} (Δ{c['delta']})")
    OUT.write_text(json.dumps(changes, indent=1, ensure_ascii=False))
    print(f"\nfull table → {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

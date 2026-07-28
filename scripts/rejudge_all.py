#!/usr/bin/env python3
"""Task C: re-judge all historical runs with the NEW evidence pipeline (serial).

Re-judges every run with status IN (completed, unmeasurable) that has a generated artifact,
SERIALLY (one at a time) to avoid headless-Chrome GPU contention — FPS/draw-call are now
scoring metrics, so parallel browsers would measure wrong performance numbers.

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
from app.services.orchestrator import run_rejudge  # noqa: E402
from sqlalchemy import select  # noqa: E402

BASELINE = Path("/tmp/rejudge_baseline.json")
OUT = Path("/tmp/rejudge_score_changes.json")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--concurrency", type=int, default=3,
                    help="max concurrent re-judges (low to limit headless-Chrome GPU contention)")
    args = ap.parse_args()

    baseline = json.loads(BASELINE.read_text()) if BASELINE.exists() else {}

    # collect re-judgeable runs
    async with async_session() as db:
        runs = (await db.execute(
            select(ModelRun.id, ModelRun.task_id, ModelRun.score, EvalTask.suite_id)
            .join(EvalTask, EvalTask.id == ModelRun.task_id)
            .where(ModelRun.status.in_(["completed", "unmeasurable"]),
                   ModelRun.generated_html_path.isnot(None))
        )).all()

    total = len(runs)
    print(f"re-judging {total} runs with concurrency={args.concurrency}...", flush=True)

    changes = []
    lock = asyncio.Lock()
    sem = asyncio.Semaphore(args.concurrency)
    counter = {"n": 0}

    async def _one(row):
        rid, task_id, old_score, suite_id = row
        old = baseline.get(rid, {}).get("old_score", old_score)
        async with sem:
            async with lock:
                counter["n"] += 1
                n = counter["n"]
                print(f"[{n}/{total}] {suite_id} (old={old}) ...", flush=True)
            try:
                await run_rejudge(task_id, async_session)
            except Exception as e:
                async with lock:
                    print(f"    ERROR ({suite_id}): {e}", flush=True)
                    changes.append({"run_id": rid, "suite": suite_id, "old": old, "new": None, "error": str(e)[:120]})
                    OUT.write_text(json.dumps(changes, indent=1, ensure_ascii=False))
                return
            async with async_session() as db:
                run = await db.get(ModelRun, rid)
                new_score = run.score if run else None
            delta = None
            if old is not None and new_score is not None:
                delta = round(new_score - old, 4)
            async with lock:
                changes.append({"run_id": rid, "suite": suite_id, "old": old, "new": new_score, "delta": delta})
                print(f"    {suite_id}: new={new_score} delta={delta}", flush=True)
                OUT.write_text(json.dumps(changes, indent=1, ensure_ascii=False))

    await asyncio.gather(*[_one(row) for row in runs])

    # summary
    changed = [c for c in changes if c.get("delta") not in (None, 0.0)]
    print(f"\n── summary ──")
    print(f"total re-judged: {len(changes)}")
    print(f"score changed: {len(changed)}")
    biggest = sorted([c for c in changed if c.get('delta') is not None],
                     key=lambda c: abs(c['delta']), reverse=True)[:15]
    print("\nbiggest changes:")
    for c in biggest:
        print(f"  {c['suite']:28s} {c['old']} → {c['new']} (Δ{c['delta']})")
    OUT.write_text(json.dumps(changes, indent=1, ensure_ascii=False))
    print(f"\nfull table → {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

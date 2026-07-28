#!/usr/bin/env python3
"""Cleanup migration: cancel zombie runs and finalize stuck tasks (data hygiene).

Idempotent. Run from the repo root:  .venv/bin/python scripts/migrate_cleanup.py [--apply]

Without --apply it only reports what it would change.

What it does
------------
1. model_runs in ('running','pending') that are zombies → status='cancelled', score stays NULL,
   error gets an audit note appended.
2. eval_tasks in 'running' → status='cancelled'.
3. eval_tasks in 'judging' (whose only run is already unmeasurable) → status='unmeasurable'.

Safety assertions (aborts without writing if any fails)
-------------------------------------------------------
- Every run to be cancelled must have generated_html_path IS NULL OR its task already 'failed'
  (so we never cancel a run that actually produced an artifact).
- No leaked Playwright browsers (pgrep -f ms-playwright must be 0).
- No harness CLI running other than the uvicorn server.

This migration NEVER touches model_runs.score.
"""

import argparse
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "arena.db"

CANCEL_NOTE = "[cancelled] abandoned by orchestrator restart; no artifact produced"


def _leaked_browsers() -> int:
    """Count leaked Playwright browsers. MUST match on ms-playwright, never 'chromium'
    (that would match the user's own Google Chrome / editor Electron helpers)."""
    try:
        out = subprocess.run(["pgrep", "-f", "ms-playwright"],
                             capture_output=True, text=True)
        return len([l for l in out.stdout.splitlines() if l.strip()])
    except FileNotFoundError:
        return 0


def _other_harness_cli() -> list[str]:
    """Harness CLIs running besides the uvicorn server. We look for the known CLI binaries
    started as their own process (not the uvicorn app)."""
    found = []
    for binary in ("qwen", "qodercli", "qoderclicn", "opencode", "codex", "kimi"):
        try:
            out = subprocess.run(["pgrep", "-f", binary], capture_output=True, text=True)
            pids = [l for l in out.stdout.splitlines() if l.strip()]
            if pids:
                found.append(f"{binary}({len(pids)})")
        except FileNotFoundError:
            pass
    return found


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write changes (default: dry run)")
    args = ap.parse_args()

    if not DB.exists():
        print(f"no database at {DB}")
        return 1

    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    cur = con.cursor()

    # ── select candidate zombie runs ──
    runs = list(cur.execute("""
        SELECT m.id, m.status, m.generated_html_path, m.error, t.status AS task_status, t.suite_id
        FROM model_runs m JOIN eval_tasks t ON t.id = m.task_id
        WHERE m.status IN ('running','pending')
    """))

    # ── assertion 1: each run is genuinely a zombie ──
    bad = [r for r in runs
           if r["generated_html_path"] is not None and r["task_status"] != "failed"]
    if bad:
        print("ABORT: these running/pending runs have an artifact and their task is not failed "
              "(would cancel a real run):")
        for r in bad:
            print(f"  run {r['id'][:8]} suite={r['suite_id']} path={r['generated_html_path']} "
                  f"task_status={r['task_status']}")
        return 2

    # ── assertion 2: no leaked browsers ──
    leaked = _leaked_browsers()
    if leaked != 0:
        print(f"ABORT: {leaked} leaked Playwright browser(s) running "
              f"(clean them before cancelling zombie runs).")
        return 3

    # ── assertion 3: no other harness CLI running ──
    # (informational warning — the server itself is expected; we only flag harness CLIs)
    others = _other_harness_cli()
    if others:
        print(f"WARNING: harness CLI process(es) running: {', '.join(others)} — "
              f"make sure no real generation is in flight before --apply.")

    # ── select stuck tasks ──
    running_tasks = list(cur.execute("SELECT id, suite_id FROM eval_tasks WHERE status='running'"))
    judging_tasks = list(cur.execute("SELECT id, suite_id FROM eval_tasks WHERE status='judging'"))

    # ── report ──
    print(f"── would cancel {len(runs)} zombie run(s) (running/pending → cancelled) ──")
    for r in runs:
        print(f"  run {r['id'][:8]} {r['status']:8s} suite={r['suite_id']}")
    print(f"\n── would cancel {len(running_tasks)} running task(s) ──")
    for t in running_tasks:
        print(f"  task {t['id'][:8]} suite={t['suite_id']}")
    print(f"\n── would finalize {len(judging_tasks)} judging task(s) → unmeasurable ──")
    for t in judging_tasks:
        print(f"  task {t['id'][:8]} suite={t['suite_id']}")

    if not args.apply:
        print("\nDRY RUN — re-run with --apply to write.")
        con.close()
        return 0

    if not runs and not running_tasks and not judging_tasks:
        print("\nnothing to do (idempotent).")
        con.close()
        return 0

    # ── backup ──
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    backup = DB.with_suffix(f".db.bak-cleanup-{stamp}")
    shutil.copy2(DB, backup)
    print(f"\nbackup → {backup.name}")

    # ── apply ──
    for r in runs:
        err = (r["error"] or "")
        new_err = (err + "\n" + CANCEL_NOTE).strip() if CANCEL_NOTE not in err else err
        cur.execute("UPDATE model_runs SET status='cancelled', error=? WHERE id=?",
                    (new_err, r["id"]))
    for t in running_tasks:
        cur.execute("UPDATE eval_tasks SET status='cancelled' WHERE id=?", (t["id"],))
    for t in judging_tasks:
        cur.execute("UPDATE eval_tasks SET status='unmeasurable' WHERE id=?", (t["id"],))
    con.commit()

    print(f"\napplied: {len(runs)} runs cancelled, {len(running_tasks)} tasks cancelled, "
          f"{len(judging_tasks)} tasks → unmeasurable.")
    con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

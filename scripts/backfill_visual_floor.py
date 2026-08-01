#!/usr/bin/env python3
"""Backfill the visual-floor axis onto historical runs (no judge, Playwright only).

For every completed run with an artifact but no ``visual_floor`` in metrics_json, load the
page exactly the way probe_longhorizon/visual_probe.py does (same server, same pixel-stats
JS, same classifier) and merge the resulting tier + metrics into metrics_json.

Safety contract
---------------
- dry-run by default; ``--apply`` writes. Idempotent: runs that already carry a
  ``visual_floor`` key are skipped, so re-runs are safe.
- NEVER touches model_runs.score. Asserts the (count, sum) over scored rows is identical
  before and after; aborts with a loud error if not.
- Serial Chromium (GPU contention discipline). Refuses to start while leaked Playwright
  browsers exist (pgrep -f ms-playwright).
- Back up the DB first:  cp data/arena.db data/arena.db.bak-visualfloor-$(date +%Y%m%d-%H%M%S)

    .venv/bin/python scripts/backfill_visual_floor.py           # dry-run: list targets
    .venv/bin/python scripts/backfill_visual_floor.py --apply   # probe + write
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "arena.db"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.services.visual_floor import classify  # noqa: E402
from probe_longhorizon.visual_probe import probe, start_server  # noqa: E402


def _leaked_browsers() -> int:
    """Count leaked Playwright browsers (match ms-playwright, never bare 'chromium')."""
    out = subprocess.run(["pgrep", "-f", "ms-playwright"], capture_output=True, text=True)
    return len([l for l in out.stdout.splitlines() if l.strip()])


def _score_baseline(cur: sqlite3.Cursor) -> tuple[int, float]:
    return cur.execute(
        "SELECT count(*), round(sum(score),6) FROM model_runs WHERE score IS NOT NULL"
    ).fetchone()


def _targets(cur: sqlite3.Cursor) -> list[tuple[str, str]]:
    rows = cur.execute(
        "SELECT id, task_id, metrics_json FROM model_runs "
        "WHERE status='completed' AND generated_html_path IS NOT NULL"
    ).fetchall()
    out = []
    for run_id, task_id, metrics_json in rows:
        metrics = json.loads(metrics_json) if metrics_json else {}
        if "visual_floor" not in metrics:
            out.append((run_id, task_id))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write to the DB (default: dry-run)")
    ap.add_argument("--limit", type=int, default=0, help="probe at most N runs (smoke test)")
    args = ap.parse_args()

    con = sqlite3.connect(DB)
    cur = con.cursor()
    before = _score_baseline(cur)
    targets = _targets(cur)
    if args.limit:
        targets = targets[: args.limit]
    print(f"score baseline: {before[0]} rows, sum={before[1]}")
    print(f"targets: {len(targets)} completed runs missing visual_floor")
    if not args.apply:
        for run_id, task_id in targets:
            print(f"  would probe {task_id[:8]}/{run_id[:8]}")
        print("\ndry-run only — pass --apply to probe and write")
        return 0

    if not targets:
        print("nothing to do")
        return 0
    leaked = _leaked_browsers()
    if leaked:
        print(f"ABORT: {leaked} leaked Playwright browser(s) — kill them first")
        return 1

    from playwright.sync_api import sync_playwright

    port, srv = start_server()
    done = errors = 0
    t0 = time.time()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=[
            "--use-gl=angle", "--enable-unsafe-swiftshader",
            "--autoplay-policy=no-user-gesture-required"])
        ctx = browser.new_context(viewport={"width": 1600, "height": 900})
        for i, (run_id, task_id) in enumerate(targets, 1):
            html = ROOT / "sandbox" / task_id / run_id / "index.html"
            page = ctx.new_page()
            try:
                if not html.exists():
                    raise FileNotFoundError(f"missing {html.relative_to(ROOT)}")
                r = probe(page, f"http://127.0.0.1:{port}/sandbox/{task_id}/{run_id}/index.html",
                          settle_ms=7000)
                tier, notes = classify(r["assets"], r["img"])
                vf = {"tier": tier, "notes": notes, "assets": r["assets"], **r["img"]}
            except Exception as e:
                vf = {"error": f"backfill: {type(e).__name__}: {str(e)[:150]}"}
                errors += 1
            finally:
                page.close()

            cur.execute(
                "UPDATE model_runs SET metrics_json = "
                "json_insert(COALESCE(metrics_json, '{}'), '$.visual_floor', json(?)) "
                "WHERE id = ? AND json_extract(metrics_json, '$.visual_floor') IS NULL",
                (json.dumps(vf), run_id),
            )
            con.commit()  # per-row: a crash mid-run loses nothing already probed
            done += 1
            tag = vf.get("tier") or "ERROR"
            print(f"[{i:2d}/{len(targets)}] {task_id[:8]}/{run_id[:8]} → {tag}"
                  + (f"  ({vf['error'][:80]})" if "error" in vf else ""), flush=True)
        browser.close()
    srv.shutdown()

    after = _score_baseline(cur)
    if after != before:
        print(f"FATAL: score baseline moved {before} → {after} — this script must never "
              f"touch scores; restore the DB backup")
        return 2
    print(f"\nbackfilled {done} runs ({errors} errors) in {time.time()-t0:.0f}s; "
          f"score baseline unchanged: {after[0]} rows, sum={after[1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Judge-version migration: record judge provenance on every judgment.

Idempotent. Run from the repo root:

    .venv/bin/python scripts/migrate_judge_version.py [--db PATH] [--apply]

Without --apply it only reports what it would change. --db defaults to data/arena.db;
point it at a copy to rehearse the migration safely.

What it does
------------
Adds two nullable columns to `judge_results`:
  - judge_model        VARCHAR(100) — model identifier the judge CLI ran with
  - judge_prompt_hash  VARCHAR(40)  — sha1[:12] of the exact judge prompt text

Existing rows keep NULL (their provenance was never recorded); new judgments populate
both columns via app/services/deprecated/judge.py and the legacy orchestrator path. No score content
is touched. Schema-only change.
"""

import argparse
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DEFAULT_DB = ROOT / "data" / "arena.db"

COLUMNS = {
    "judge_model": "VARCHAR(100)",
    "judge_prompt_hash": "VARCHAR(40)",
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=DEFAULT_DB,
                    help=f"database path (default: {DEFAULT_DB.relative_to(ROOT)})")
    ap.add_argument("--apply", action="store_true", help="write changes (default: dry run)")
    args = ap.parse_args()

    db = args.db.resolve()
    if not db.exists():
        print(f"no database at {db}")
        return 1

    if args.apply and db == DEFAULT_DB.resolve():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup = db.with_suffix(f".db.bak-judgever-{stamp}")
        shutil.copy2(db, backup)
        print(f"backup → {backup.name}")

    con = sqlite3.connect(db)
    cur = con.cursor()

    rows_before = cur.execute("SELECT COUNT(*) FROM judge_results").fetchone()[0]

    # ── schema: judge provenance columns ──
    cols = {r[1] for r in cur.execute("PRAGMA table_info(judge_results)")}
    for name, decl in COLUMNS.items():
        if name not in cols:
            print(f"+ ALTER TABLE judge_results ADD COLUMN {name} {decl}")
            if args.apply:
                cur.execute(f"ALTER TABLE judge_results ADD COLUMN {name} {decl}")
        else:
            print(f"= judge_results.{name} already present")

    if args.apply:
        con.commit()

        # Read-back assertion: columns really there, row count untouched.
        cols_after = {r[1] for r in cur.execute("PRAGMA table_info(judge_results)")}
        missing = [n for n in COLUMNS if n not in cols_after]
        assert not missing, f"read-back failed: columns missing after apply: {missing}"
        rows_after = cur.execute("SELECT COUNT(*) FROM judge_results").fetchone()[0]
        assert rows_after == rows_before, \
            f"read-back failed: judge_results row count changed {rows_before} → {rows_after}"
        print(f"read-back ok: {sorted(COLUMNS)} present, {rows_after} rows intact")
    else:
        print(f"judge_results rows that would gain nullable provenance columns: {rows_before}")

    con.close()
    if not args.apply:
        print("\nDRY RUN — re-run with --apply to write.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

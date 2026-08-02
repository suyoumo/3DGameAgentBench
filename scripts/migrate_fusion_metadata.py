#!/usr/bin/env python3
"""Add judge_results.fusion_metadata_json (structured fusion evidence persistence).

Idempotent. Run from the repo root:  .venv/bin/python scripts/migrate_fusion_metadata.py [--apply]

Without --apply it only reports what it would change. With --apply it backs up
data/arena.db first. Additive schema change only: no score, no status, no row
content is touched — old rows simply read NULL until their run is re-judged.
"""

import argparse
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "arena.db"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write changes (default: dry run)")
    args = ap.parse_args()

    if not DB.exists():
        print(f"no database at {DB}")
        return 1

    con = sqlite3.connect(DB)
    cur = con.cursor()

    before = cur.execute(
        "SELECT COUNT(*), IFNULL(ROUND(SUM(score), 6), 0) FROM model_runs WHERE score IS NOT NULL"
    ).fetchone()

    cols = {r[1] for r in cur.execute("PRAGMA table_info(judge_results)")}
    if "fusion_metadata_json" in cols:
        print("= judge_results.fusion_metadata_json already present (nothing to do)")
        con.close()
        return 0

    print("+ ALTER TABLE judge_results ADD COLUMN fusion_metadata_json JSON")
    if not args.apply:
        print("dry run — pass --apply to write")
        con.close()
        return 0

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    backup = DB.with_suffix(f".db.bak-fusionmeta-{stamp}")
    shutil.copy2(DB, backup)
    print(f"backup → {backup.name}")

    cur.execute("ALTER TABLE judge_results ADD COLUMN fusion_metadata_json JSON")
    con.commit()

    after = cur.execute(
        "SELECT COUNT(*), IFNULL(ROUND(SUM(score), 6), 0) FROM model_runs WHERE score IS NOT NULL"
    ).fetchone()
    con.close()

    if before != after:
        print(f"FATAL: score fingerprint changed {before} -> {after}; restore from {backup.name}")
        return 1
    print(f"done; score fingerprint unchanged {before}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Export per-game, per-round trace archives from attempt logs.

Copies every attempt log (user prompt + arena_dsh_trace records + turn
summary) into sandbox/game-traces/<game_key>/round-NN-<attempt>.jsonl so
traces are browsable by game name and independent of the UUID-named lane
directories. Re-running the script is idempotent: files are only written
when missing, never overwritten.
"""

import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "arena.db"
OUT_ROOT = ROOT / "sandbox" / "game-traces"


def main() -> int:
    conn = sqlite3.connect(DB)
    rows = conn.execute("""
    SELECT s.game_key, a.round_position, a.attempt_ordinal, a.status, l.lane_set_id, l.ordinal, a.id
    FROM authoring_batch_targets t
    JOIN authoring_batch_sources s ON s.id = t.source_id
    JOIN authoring_lanes l ON l.id = t.lane_id
    JOIN authoring_round_attempts a ON a.lane_id = t.lane_id
    ORDER BY s.game_key, a.round_position, a.attempt_ordinal
    """).fetchall()
    exported = skipped = missing = 0
    for game_key, position, ordinal, status, lane_set, lane_ordinal, attempt_id in rows:
        source = ROOT / "sandbox" / "authoring-lanes" / str(lane_set) / f"lane-{lane_ordinal}" / "logs" / f"attempt-{attempt_id}.jsonl"
        if not source.is_file():
            missing += 1
            continue
        target = OUT_ROOT / game_key / f"round-{position:02d}-attempt-{ordinal}-{status}.jsonl"
        if target.exists():
            skipped += 1
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        exported += 1
    print(f"games: {len({r[0] for r in rows})}, exported: {exported}, already present: {skipped}, missing logs: {missing}")
    print(f"output root: {OUT_ROOT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

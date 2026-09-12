#!/bin/bash
# Long-run import supervisor for arena_authoring.cli (unattended multi-pair runs).
#
# Usage:
#   scripts/import_supervisor.sh ROOT --game GAME [--game GAME ...] \
#       --harness ADAPTER [--harness ADAPTER ...] [--concurrency N]
#
# Environment (all passed through to the import processes):
#   ARENA_DSH_WEB_PORT / ARENA_DSH_WEB_HOME   dsh service to adopt
#   DEEPSEEK_API_KEY etc.                     provider credentials
#   ARENA_STRIP_ROUND_HISTORY=1                archive model-created rounds/ copies
#   ARENA_DSH_NO_SPAWN=1                       adopt-only (watchdog owns the service)
#   ARENA_TURN_HARD_CAP_SECONDS                per-turn budget override
#
# The CLI imports one batch and exits; unattended runs need this loop. Three
# mechanisms are load-bearing (each fixed a real multi-hour incident):
#
# 1. GREEN-SKIP: every pass re-checks each (game, adapter) pair against ready
#    checkpoints and only imports non-green pairs. A fresh target only counts
#    checkpoints published after its own start, so re-importing a finished
#    pair re-runs the whole game and burns API spend.
#
# 2. FIRE-AND-FORGET: imports are launched without waiting. Waiting serialized
#    the loop behind the slowest lane (a 4h round blocked rescheduling of
#    failed pairs for hours). Busy pairs just error fast with
#    target_already_active each pass; free pairs start immediately.
#
# 3. ZOMBIE-BATCH CANCELLATION: a batch stuck status='running' with no live
#    import process blocks retries forever. Cancel those (ps must use -ww —
#    plain ps truncates long command lines and made an earlier version
#    cannibalize live batches; the adapter id must be rebuilt with the
#    "model-" prefix or the ps match never succeeds).
set -u
cd "$(dirname "$0")/.."

ROOT=""; GAMES=(); HARNESSES=(); CONCURRENCY=1
while [ $# -gt 0 ]; do
  case "$1" in
    --game) GAMES+=("$2"); shift 2 ;;
    --harness) HARNESSES+=("$2"); shift 2 ;;
    --concurrency) CONCURRENCY="$2"; shift 2 ;;
    *) ROOT="$1"; shift ;;
  esac
done
if [ -z "$ROOT" ] || [ ${#GAMES[@]} -eq 0 ] || [ ${#HARNESSES[@]} -eq 0 ]; then
  echo "usage: $0 ROOT --game GAME [...] --harness ADAPTER [...] [--concurrency N]" >&2
  exit 2
fi
LOG="${IMPORT_SUPERVISOR_LOG:-data/import-supervisor.log}"
PASS_LIMIT="${IMPORT_SUPERVISOR_PASS_LIMIT:-5000}"
export PYTHONPATH=authoring_module

remaining_count() {
  .venv/bin/python - "$*" <<'PYEOF'
import sqlite3, sys
pairs = []
args = sys.argv[1:]
games = [g for i, g in enumerate(args) if i % 2 == 0]
adapters = [a for i, a in enumerate(args) if i % 2 == 1]
for g in games:
    for a in adapters:
        pairs.append((g, a))
conn = sqlite3.connect('data/arena.db', timeout=60)
remaining = []
for game, adapter in pairs:
    rows = conn.execute(
        "SELECT t.lane_id, t.total_rounds FROM authoring_batch_targets t "
        "JOIN authoring_batch_sources s ON s.id=t.source_id "
        "WHERE t.adapter_id = ? AND s.game_key = ? "
        "AND t.batch_id IN (SELECT id FROM authoring_batches WHERE created_at > ?)",
        (adapter, game, "1970-01-01")).fetchall()
    green = False
    for lane_id, total_rounds in rows:
        if lane_id is None:
            continue
        cps = conn.execute(
            "SELECT count(*) FROM authoring_checkpoints WHERE publish_state='ready' AND lane_id=?",
            (lane_id,)).fetchone()[0]
        if cps >= total_rounds:
            green = True
    if not green:
        remaining.append(f"{game}@{adapter}")
print(len(remaining))
if remaining:
    print('unfinished: ' + ', '.join(remaining), file=sys.stderr)
PYEOF
}

cancel_zombie_batches() {
  .venv/bin/python - "${HARNESSES[@]}" <<'ZOMBIE'
import re, sqlite3, subprocess, sys
conn = sqlite3.connect('data/arena.db', timeout=60)
adapters = tuple(sys.argv[1:])
rows = conn.execute(
    "SELECT DISTINCT b.id FROM authoring_batches b "
    "JOIN authoring_batch_targets t ON t.batch_id=b.id "
    "WHERE b.status='running' AND t.status IN ('queued','preparing','running') "
    "AND t.adapter_id IN (%s)" % ','.join('?' * len(adapters)), adapters,
).fetchall()
if not rows:
    raise SystemExit
live = set()
for line in subprocess.run(['ps', '-Aww', '-o', 'command='], capture_output=True, text=True).stdout.splitlines():
    if 'arena_authoring.cli import' not in line:
        continue
    g = re.search(r'--game (\S+)', line)
    a = re.search(r'model-([a-f0-9]{16})', line)
    if g and a:
        live.add((g.group(1), 'deepseek-harness+model-' + a.group(1)))
nb = nt = na = 0
for (bid,) in rows:
    pairs = conn.execute(
        "SELECT DISTINCT s.game_key, t.adapter_id FROM authoring_batch_targets t "
        "JOIN authoring_batch_sources s ON s.id=t.source_id "
        "WHERE t.batch_id=? AND t.status IN ('queued','preparing','running')", (bid,)).fetchall()
    if any(p in live for p in pairs):
        continue
    # Double condition: require every in-flight attempt to be stale too — a
    # live driver keeps retrying, a dead one leaves rows untouched.
    fresh = conn.execute(
        "SELECT count(*) FROM authoring_round_attempts a WHERE a.lane_id IN "
        "(SELECT lane_id FROM authoring_batch_targets WHERE batch_id=?) "
        "AND a.status IN ('running','starting','publishing') "
        "AND a.started_at > datetime('now', '-20 minutes')", (bid,)).fetchone()[0]
    if fresh:
        continue
    nt += conn.execute("UPDATE authoring_batch_targets SET status='cancelled', error_code='batch_cancelled', finished_at=datetime('now') WHERE batch_id=? AND status IN ('queued','preparing','running')", (bid,)).rowcount
    na += conn.execute("UPDATE authoring_round_attempts SET status='interrupted', terminal_reason='interrupted', finished_at=datetime('now') WHERE status IN ('running','starting','publishing') AND lane_id IN (SELECT lane_id FROM authoring_batch_targets WHERE batch_id=?)", (bid,)).rowcount
    nb += conn.execute("UPDATE authoring_batches SET status='cancelled', finished_at=datetime('now') WHERE id=?", (bid,)).rowcount
conn.commit()
if nb:
    print(f'zombie-cancelled {nb} batches, {nt} targets, {na} attempts')
ZOMBIE
}

PAIR_ARGS=()
for g in "${GAMES[@]}"; do PAIR_ARGS+=("$g"); done
attempt=0
while true; do
  cancel_zombie_batches >> "$LOG" 2>&1
  remaining=$(remaining_count "${PAIR_ARGS[@]}" 2>>"$LOG")
  echo "$(date '+%F %T') check: $remaining/${#PAIR_ARGS[@]} pairs unfinished" >> "$LOG"
  if [ "$remaining" = "0" ]; then
    echo "$(date '+%F %T') ALL PAIRS GREEN" >> "$LOG"
    break
  fi
  if [ "$attempt" -ge "$PASS_LIMIT" ]; then
    echo "$(date '+%F %T') giving up; $remaining unfinished" >> "$LOG"
    break
  fi
  attempt=$((attempt + 1))
  # GREEN-SKIP: import only non-green pairs, in parallel, without waiting.
  TODO_FILE=$(mktemp)
  .venv/bin/python - "$TODO_FILE" "${HARNESSES[@]}" -- "${GAMES[@]}" <<'PYEOF'
import sqlite3, sys
out_path = sys.argv[1]
rest = sys.argv[2:]
sep = rest.index("--")
harnesses, games = rest[:sep], rest[sep + 1:]
conn = sqlite3.connect('data/arena.db', timeout=60)
lines = []
for adapter in harnesses:
    for game in games:
        rows = conn.execute(
            "SELECT t.lane_id, t.total_rounds FROM authoring_batch_targets t "
            "JOIN authoring_batch_sources s ON s.id=t.source_id "
            "WHERE t.adapter_id = ? AND s.game_key = ? "
            "AND t.batch_id IN (SELECT id FROM authoring_batches WHERE created_at > ?)",
            (adapter, game, "1970-01-01")).fetchall()
        green = False
        for lane_id, total_rounds in rows:
            if lane_id is None:
                continue
            cps = conn.execute(
                "SELECT count(*) FROM authoring_checkpoints WHERE publish_state='ready' AND lane_id=?",
                (lane_id,)).fetchone()[0]
            if cps >= total_rounds:
                green = True
        if not green:
            lines.append(f"{game}\t{adapter}")
open(out_path, "w").write("\n".join(lines))
PYEOF
  PIDS=()
  while IFS=$'\t' read -r game adapter; do
    [ -z "$game" ] && continue
    echo "$(date '+%F %T') pass $attempt: importing $game @ $adapter" >> "$LOG"
    .venv/bin/python -m arena_authoring.cli import "$ROOT" \
      --harness "$adapter" --game "$game" --concurrency "$CONCURRENCY" >> "$LOG" 2>&1 &
    PIDS+=($!)
  done < "$TODO_FILE"
  rm -f "$TODO_FILE"
  echo "$(date '+%F %T') pass $attempt: ${#PIDS[@]} import(s) launched" >> "$LOG"
  sleep 180
done

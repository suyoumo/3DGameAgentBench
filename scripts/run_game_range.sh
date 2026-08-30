#!/bin/bash
# Supervisor for a selected game range: loops the batch CLI until every listed
# game is green, sweeping leaked agent browsers along the way.
#   usage: run_game_range.sh <concurrency> <game_key>...
set -u
cd /Users/yuanhang.xiao/Desktop/deepseek_augument/threejs-arena
export DEEPSEEK_API_KEY=$(grep "^DEEPSEEK_API_KEY=" /tmp/arena-env.txt | cut -d= -f2-)
export PYTHONPATH=authoring_module
ROOT="/Users/yuanhang.xiao/Desktop/threejs_dataset/新题/累计要跑的文件夹"
ADAPTER="deepseek-harness+model-fb7b723fee7739ac"
CONCURRENCY="$1"; shift
GAMES=("$@")
LOG="data/run-range-${GAMES[0]}-${GAMES[${#GAMES[@]}-1]}.log"
echo "$(date '+%F %T') supervisor start: ${#GAMES[@]} games @ concurrency $CONCURRENCY" >> "$LOG"

remaining_count() {
  .venv/bin/python - "$ADAPTER" "${GAMES[@]}" <<'EOF'
import sqlite3, sys
adapter = sys.argv[1]
games = set(sys.argv[2:])
conn = sqlite3.connect("data/arena.db")
green = {r[0] for r in conn.execute("""
SELECT s.game_key FROM authoring_batch_sources s
JOIN authoring_batch_targets t ON t.source_id = s.id AND t.adapter_id = ?
WHERE t.status = 'completed'
  AND (SELECT count(*) FROM authoring_checkpoints c
       WHERE c.publish_state = 'ready' AND c.lane_id = t.lane_id) >= t.total_rounds
""", (adapter,))}
print(len([g for g in games if g not in green]))
EOF
}

pick_games() {
  .venv/bin/python - "$ADAPTER" "${GAMES[@]}" <<'EOF'
import sqlite3, sys
adapter = sys.argv[1]
games = sys.argv[2:]
conn = sqlite3.connect("data/arena.db")
green = {r[0] for r in conn.execute("""
SELECT s.game_key FROM authoring_batch_sources s
JOIN authoring_batch_targets t ON t.source_id = s.id AND t.adapter_id = ?
WHERE t.status = 'completed'
  AND (SELECT count(*) FROM authoring_checkpoints c
       WHERE c.publish_state = 'ready' AND c.lane_id = t.lane_id) >= t.total_rounds
""", (adapter,))}
active = {r[0] for r in conn.execute("""
SELECT s.game_key FROM authoring_batch_sources s
JOIN authoring_batch_targets t ON t.source_id = s.id AND t.adapter_id = ?
WHERE t.status IN ('queued', 'preparing', 'running')
""", (adapter,))}
for game in games:
    if game not in green and game not in active:
        print(game)
EOF
}

while true; do
  scripts/cleanup_agent_browsers.sh >> "$LOG" 2>&1
  sleep 300
done &
SWEEPER=$!

attempt=0
while true; do
  remaining=$(remaining_count)
  echo "$(date '+%F %T') check: $remaining/${#GAMES[@]} unfinished" >> "$LOG"
  if [ "$remaining" = "0" ]; then
    echo "$(date '+%F %T') ALL GAMES GREEN" >> "$LOG"
    break
  fi
  if [ "$attempt" -gt 120 ]; then
    echo "$(date '+%F %T') giving up; $remaining unfinished" >> "$LOG"
    break
  fi
  TODO=()
  while IFS= read -r line; do
    [ -n "$line" ] && TODO+=("$line")
  done < <(pick_games)
  if [ "${#TODO[@]}" -eq 0 ]; then
    sleep 120
    continue
  fi
  attempt=$((attempt + 1))
  GAME_ARGS=()
  for g in "${TODO[@]}"; do GAME_ARGS+=(--game "$g"); done
  echo "$(date '+%F %T') pass $attempt: ${#TODO[@]} games" >> "$LOG"
  .venv/bin/python -m arena_authoring.cli import "$ROOT" \
    --harness "$ADAPTER" "${GAME_ARGS[@]}" --concurrency "$CONCURRENCY" >> "$LOG" 2>&1
  echo "$(date '+%F %T') pass $attempt exited $?" >> "$LOG"
  scripts/cleanup_agent_browsers.sh >> "$LOG" 2>&1
  sleep 30
done
kill "$SWEEPER" 2>/dev/null

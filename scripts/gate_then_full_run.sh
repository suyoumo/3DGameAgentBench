#!/bin/bash
# Wait for the 5-game validation batch to complete correctly, then launch the
# full 155-game run at 20-way concurrency with the vision adapter.
set -u
cd /Users/yuanhang.xiao/Desktop/deepseek_augument/threejs-arena
export DEEPSEEK_API_KEY=$(grep "^DEEPSEEK_API_KEY=" /tmp/arena-env.txt | cut -d= -f2-)
ROOT="/Users/yuanhang.xiao/Desktop/threejs_dataset/新题/累计要跑的文件夹"
ADAPTER="deepseek-harness+model-fb7b723fee7739ac"
LOG=data/full-run-155.log

validation_ok() {
  .venv/bin/python - "$ADAPTER" <<'EOF'
import sqlite3, sys
adapter = sys.argv[1]
conn = sqlite3.connect("data/arena.db")
rows = conn.execute("""
SELECT s.game_key,
  (SELECT t.status FROM authoring_batch_targets t
    WHERE t.source_id = s.id AND t.adapter_id = ? AND t.status = 'completed'
    LIMIT 1) AS ok,
  (SELECT count(*) FROM authoring_checkpoints c
    WHERE c.publish_state = 'ready' AND c.lane_id = t.lane_id) AS cps,
  t.total_rounds
FROM authoring_batch_sources s
JOIN authoring_batch_targets t ON t.source_id = s.id AND t.adapter_id = ?
WHERE s.game_key LIKE '817\_%'
GROUP BY s.id
""", (adapter, adapter)).fetchall()
if not rows:
    print("NO"); raise SystemExit
for game, ok, cps, total in rows:
    print(f"  {game}: completed={bool(ok)} checkpoints={cps}/{total}", file=sys.stderr)
    if not ok or cps is None or cps < total:
        print("NO"); raise SystemExit
print("YES")
EOF
}

remaining_targets() {
  .venv/bin/python - "$ADAPTER" <<'EOF'
import sqlite3, sys
adapter = sys.argv[1]
conn = sqlite3.connect("data/arena.db")
row = conn.execute("""
SELECT count(*) FROM authoring_batch_sources s
WHERE NOT EXISTS (
  SELECT 1 FROM authoring_batch_targets t
  WHERE t.source_id = s.id AND t.adapter_id = ? AND t.status = 'completed'
)
""", (adapter,)).fetchone()
print(row[0])
EOF
}

# 1. Wait for the validation CLI (pid passed as $1) to exit.
while kill -0 "$1" 2>/dev/null; do sleep 60; done
echo "$(date '+%F %T') validation CLI exited" >> "$LOG"

# 2. Rerun the five validation games (resuming from checkpoints) until every
#    round is green; DeepSeek API transport blips fail individual turns, and a
#    rerun retries exactly the missing rounds.
validate_attempt=0
while true; do
  validate_attempt=$((validate_attempt + 1))
  ok=$(validation_ok 2>>"$LOG")
  echo "$(date '+%F %T') validation check #$validate_attempt ok=$ok" >> "$LOG"
  if [ "$ok" = "YES" ]; then break; fi
  if [ "$validate_attempt" -ge 30 ]; then
    echo "$(date '+%F %T') validation never went green; NOT launching full run" >> "$LOG"
    exit 1
  fi
  echo "$(date '+%F %T') validation rerun #$validate_attempt starting" >> "$LOG"
  .venv/bin/python -m app.authoring_batch_cli import "$ROOT" \
    --harness "$ADAPTER" \
    --game 817_1_3drpg_地下挽歌 --game 817_2_3D未来感枪战Game \
    --game 817_3_breakfast_table_dash_3d --game 817_4_cat_cafe_manager_3d \
    --game 817_5_cloud_carnival_kart_3d \
    --concurrency 3 >> "$LOG" 2>&1
  echo "$(date '+%F %T') validation rerun #$validate_attempt exited $?" >> "$LOG"
  sleep 30
done

# 3. Launch the full run at 20-way concurrency; rerun until nothing is left.
attempt=0
while true; do
  attempt=$((attempt + 1))
  echo "$(date '+%F %T') full run attempt $attempt starting" >> "$LOG"
  .venv/bin/python -m app.authoring_batch_cli import "$ROOT" \
    --harness "$ADAPTER" --concurrency 20 >> "$LOG" 2>&1
  code=$?
  remaining=$(remaining_targets)
  echo "$(date '+%F %T') attempt $attempt exited $code; unfinished games: $remaining" >> "$LOG"
  if [ "$remaining" = "0" ]; then
    echo "$(date '+%F %T') ALL GAMES COMPLETE" >> "$LOG"
    break
  fi
  if [ "$attempt" -ge 12 ]; then
    echo "$(date '+%F %T') giving up after $attempt attempts; $remaining games unfinished" >> "$LOG"
    break
  fi
  sleep 60
done

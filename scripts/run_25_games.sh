#!/bin/bash
# Supervisor for the 25-game run. A first 20-game pass starts immediately at
# 10-way concurrency alongside the already-running 5-game validation batch;
# later passes pick whatever is still unfinished and not locked by another
# active batch, until all 25 are green. No 155-game launch. Sweeps leaked
# agent browsers throughout.
set -u
cd /Users/yuanhang.xiao/Desktop/deepseek_augument/threejs-arena
export DEEPSEEK_API_KEY=$(grep "^DEEPSEEK_API_KEY=" /tmp/arena-env.txt | cut -d= -f2-)
ROOT="/Users/yuanhang.xiao/Desktop/threejs_dataset/新题/累计要跑的文件夹"
ADAPTER="deepseek-harness+model-fb7b723fee7739ac"
LOG=data/run-25.log
GAMES=(
  "817_1_3drpg_地下挽歌" "817_2_3D未来感枪战Game" "817_3_breakfast_table_dash_3d"
  "817_4_cat_cafe_manager_3d" "817_5_cloud_carnival_kart_3d"
  "817_6_ironvale_keep_defense_3d" "817_7_los_santos_drive" "817_8_museum_heist_3d"
  "817_9_stadium_football_3d" "818_10_alpine_shred_3d" "818_11_badminton_smash_3d"
  "818_12_broadside_age_of_sail" "818_13_emberwing_hunt_3d" "818_14_jade_blade_courtyard_3d"
  "818_15_kickflip_plaza" "818_16_pingpong_arena_3d" "818_17_road_rash_fury_3d"
  "818_18_steel_thunder_3d" "818_19_stormcaller_spire_3d" "818_20_tennis_open_3d"
  "818_21_volley_court_3v3" "821_22_canyon_swing_hero_3d" "821_23_chrono_echo_vault_3d"
  "821_24_glowwisp_grove_3d" "821_25_skylark_angler_3d"
)

# Print the games that are unfinished AND not locked by an active target.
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

# Periodic browser sweep while rounds run; stopped when this script exits.
while true; do
  scripts/cleanup_agent_browsers.sh >>"$LOG" 2>&1
  sleep 300
done &
SWEEPER=$!

attempt=0
while true; do
  remaining=$(remaining_count)
  echo "$(date '+%F %T') check: $remaining/25 games unfinished" >> "$LOG"
  if [ "$remaining" = "0" ]; then
    echo "$(date '+%F %T') ALL 25 GAMES GREEN" >> "$LOG"
    break
  fi
  if [ "$attempt" -gt 120 ]; then
    echo "$(date '+%F %T') giving up after $attempt passes; $remaining unfinished" >> "$LOG"
    break
  fi
  TODO=()
  while IFS= read -r line; do
    [ -n "$line" ] && TODO+=("$line")
  done < <(pick_games)
  if [ "${#TODO[@]}" -eq 0 ]; then
    # Everything unfinished is locked by another running batch; wait it out.
    sleep 120
    continue
  fi
  attempt=$((attempt + 1))
  GAME_ARGS=()
  for g in "${TODO[@]}"; do GAME_ARGS+=(--game "$g"); done
  echo "$(date '+%F %T') pass $attempt: ${#TODO[@]} games (${TODO[*]})" >> "$LOG"
  .venv/bin/python -m app.authoring_batch_cli import "$ROOT" \
    --harness "$ADAPTER" "${GAME_ARGS[@]}" --concurrency 10 >> "$LOG" 2>&1
  echo "$(date '+%F %T') pass $attempt exited $?" >> "$LOG"
  scripts/cleanup_agent_browsers.sh >> "$LOG" 2>&1
  sleep 30
done
kill "$SWEEPER" 2>/dev/null

#!/bin/bash
# Supervisor for the fresh 1-60 text-model run with stale-lock auto-healing.
set -u
cd /Users/yuanhang.xiao/Desktop/deepseek_augument/threejs-arena
export COMPASS_DEEPSEEK_API_KEY="${COMPASS_DEEPSEEK_API_KEY:?Set COMPASS_DEEPSEEK_API_KEY in your environment}"
export DEEPSEEK_API_KEY="${DEEPSEEK_API_KEY:?Set DEEPSEEK_API_KEY in your environment}"
export DEEPSEEK_BASE_URL=https://compass.llm.shopee.io/compass-api/v1
export DSH_SESSION_GENERATION=4
export PYTHONPATH=authoring_module
ROOT="/Users/yuanhang.xiao/Desktop/threejs_dataset/新题/累计要跑的文件夹"
ADAPTER="deepseek-harness+model-d3dd7c3e340bc533"
LOG=data/run-1-60-text.log
GAMES=(
  "817_1_3drpg_地下挽歌" "817_2_3D未来感枪战Game" "817_3_breakfast_table_dash_3d"
  "817_4_cat_cafe_manager_3d" "817_5_cloud_carnival_kart_3d" "817_6_ironvale_keep_defense_3d"
  "817_7_los_santos_drive" "817_8_museum_heist_3d" "817_9_stadium_football_3d"
  "818_10_alpine_shred_3d" "818_11_badminton_smash_3d" "818_12_broadside_age_of_sail"
  "818_13_emberwing_hunt_3d" "818_14_jade_blade_courtyard_3d" "818_15_kickflip_plaza"
  "818_16_pingpong_arena_3d" "818_17_road_rash_fury_3d" "818_18_steel_thunder_3d"
  "818_19_stormcaller_spire_3d" "818_20_tennis_open_3d" "818_21_volley_court_3v3"
  "821_22_canyon_swing_hero_3d" "821_23_chrono_echo_vault_3d" "821_24_glowwisp_grove_3d"
  "821_25_skylark_angler_3d" "821_26_starline_dispatch_3d" "821_27_terra_golem_3d"
  "821_28_tin_soldier_command_3d" "821_29_titan_wrecker_3d" "821_30_umbra_lantern_keep_3d"
  "821_31_墨沙拉力" "822_32_celestial_carillon_3d" "822_33_deeptide_voyager_3d"
  "822_34_elixir_foundry_3d" "822_35_ironspan_crossing_3d" "822_36_lodestone_halls_3d"
  "822_37_runeboard_gambit_3d" "822_38_spirit_shutter_3d" "822_39_starwell_pinball_3d"
  "823_40_clockwork_vigil_3d_k" "823_41_comet_lanes_bowl_3d" "823_42_dustpeak_fmx_3d"
  "823_43_emberway_caravan_3d" "823_44_fairway_open_3d" "823_45_frostflight_jump_3d"
  "823_46_glowputt_gardens_3d" "823_47_hidden_realm_roam_3d" "823_48_lumenward_deep_3d"
  "823_49_mirecaller_marsh_3d_k" "823_50_niulai_dream_3d_k" "823_51_rimefall_oath_3d_k"
  "823_52_shire_wander_3d" "823_53_skyfire_squadron_3d" "823_54_splashdown_gauntlet_3d"
  "823_55_summer_hollow_3d_k" "823_56_three_crown_eventing_3d" "823_57_verdant_chord_3d"
  "824_58_aurora_station_3d" "824_59_belt_city_brawl_3d" "824_60_bulls_and_bullseyes_3d"
)

FRESH_SINCE="2026-09-01 00:00"

heal_stale_locks() {
  .venv/bin/python - <<HEAL
import sqlite3
conn = sqlite3.connect('data/arena.db', timeout=60)
n = conn.execute(
    "UPDATE authoring_batch_targets SET status='cancelled', error_code='batch_cancelled', finished_at=datetime('now') "
    "WHERE status IN ('queued','preparing','running') AND batch_id IN "
    "(SELECT id FROM authoring_batches WHERE status IN ('cancelled','failed','partial','completed'))"
).rowcount
z = conn.execute(
    "UPDATE authoring_round_attempts SET status='interrupted', terminal_reason='interrupted', finished_at=datetime('now') "
    "WHERE status IN ('running','starting','publishing') AND lane_id NOT IN "
    "(SELECT lane_id FROM authoring_batch_targets WHERE status IN ('queued','preparing','running')) "
    "AND started_at < datetime('now', '-10 minutes')"
).rowcount
m = conn.execute(
    "UPDATE authoring_lane_executions SET status='interrupted', active_attempt_id=NULL, state_generation=state_generation+1 "
    "WHERE status IN ('running','starting') AND active_attempt_id NOT IN "
    "(SELECT id FROM authoring_round_attempts WHERE status IN ('running','starting','publishing'))"
).rowcount
conn.commit()
if n or z or m:
    print(f'healed: {n} orphan targets, {z} orphan attempts, {m} stuck executions')
HEAL
}

remaining_count() {
  .venv/bin/python - "$ADAPTER" "$FRESH_SINCE" "${GAMES[@]}" <<'PYEOF'
import sqlite3, sys
adapter = sys.argv[1]
since = sys.argv[2]
games = set(sys.argv[3:])
conn = sqlite3.connect('data/arena.db', timeout=60)
green = set()
for r in conn.execute(
    "SELECT s.game_key, t.lane_id, t.total_rounds FROM authoring_batch_targets t "
    "JOIN authoring_batch_sources s ON s.id=t.source_id "
    "WHERE t.adapter_id = ? AND t.batch_id IN (SELECT id FROM authoring_batches WHERE created_at > ?)",
    (adapter, since),
):
    cps = conn.execute(
        "SELECT count(*) FROM authoring_checkpoints WHERE publish_state='ready' AND lane_id=? AND published_at > ?",
        (r[1], since),
    ).fetchone()[0]
    if cps >= r[2]:
        green.add(r[0])
print(len([g for g in games if g not in green]))
PYEOF
}

while true; do
  scripts/cleanup_agent_browsers.sh >> "$LOG" 2>&1
  sleep 300
done &
SWEEPER=$!

attempt=0
while true; do
  heal_stale_locks
  remaining=$(remaining_count)
  echo "$(date '+%F %T') check: $remaining/60 unfinished" >> "$LOG"
  if [ "$remaining" = "0" ]; then
    echo "$(date '+%F %T') ALL 60 GAMES GREEN (text model)" >> "$LOG"
    break
  fi
  if [ "$attempt" -gt 300 ]; then
    echo "$(date '+%F %T') giving up; $remaining unfinished" >> "$LOG"
    break
  fi
  attempt=$((attempt + 1))
  GAME_ARGS=()
  for g in "${GAMES[@]}"; do GAME_ARGS+=(--game "$g"); done
  echo "$(date '+%F %T') pass $attempt" >> "$LOG"
  .venv/bin/python -m arena_authoring.cli import "$ROOT" \
    --harness "$ADAPTER" "${GAME_ARGS[@]}" --concurrency 20 >> "$LOG" 2>&1
  echo "$(date '+%F %T') pass $attempt exited $?" >> "$LOG"
  heal_stale_locks
  sleep 30
done
kill "$SWEEPER" 2>/dev/null

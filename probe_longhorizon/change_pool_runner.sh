#!/bin/bash
# Change-protocol pool runner: 16 categories, 4 concurrent slots
export PATH=/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:$HOME/.local/bin:$PATH
cd ~/Desktop/threejs-arena || exit 1

N=4
ALL=(fps_arena_3d neon_racer_3d ez_breakout_change dungeon_crawler_3d roguelike_tower_3d \
     lane_dodger_3d tower_siege_3d island_survival_3d museum_heist_3d space_docking_3d \
     duel_arena_3d puzzle_chamber_3d haunted_hall_3d rhythm_runner_3d deep_reef_3d cafe_tycoon_3d)
LOCKDIR=probe_longhorizon/artifacts/.change_pool_locks
mkdir -p "$LOCKDIR"

LOG(){ echo "[$(date '+%H:%M:%S')] $*"; }
is_done(){ grep -q "done ->" "probe_longhorizon/artifacts/exp_${1}_run.log" 2>/dev/null; }
pid_alive(){ [ -n "$1" ] && kill -0 "$1" 2>/dev/null; }
is_running(){ local lf="$LOCKDIR/$1"; [ -f "$lf" ] || return 1; pid_alive "$(cat "$lf" 2>/dev/null)"; }
count_running(){ local n=0 s; for s in "${ALL[@]}"; do is_running "$s" && n=$((n+1)); done; echo $n; }
clean_suite(){
  local s=$1; [ -z "$s" ] && return
  rm -rf "sandbox/lh_exp_${s}/ws" "probe_longhorizon/artifacts/exp_${s}/ws.git" \
         "probe_longhorizon/artifacts/exp_${s}/report.json" \
         probe_longhorizon/artifacts/exp_${s}/cp*_index.html \
         probe_longhorizon/artifacts/exp_${s}/cp*_prompt.md 2>/dev/null
}
start_suite(){
  local s=$1; clean_suite "$s"
  nohup .venv/bin/python probe_longhorizon/run_change_experiment.py --suite "$s" \
        --harness qoderclicn+default --gen-timeout 3600 --retries 2 \
        > "probe_longhorizon/artifacts/exp_${s}_run.log" 2>&1 &
  local pid=$!; echo "$pid" > "$LOCKDIR/$s"; disown
  LOG "启动 $s (PID $pid)"
  sleep 3
}

LOG "change_pool 启动，N=$N，共 ${#ALL[@]} 题"
while true; do
  nrun=$(count_running)
  for s in "${ALL[@]}"; do
    if is_done "$s"; then [ -f "$LOCKDIR/$s" ] && rm -f "$LOCKDIR/$s"; continue; fi
    is_running "$s" && continue
    if [ "$nrun" -lt "$N" ]; then start_suite "$s"; nrun=$((nrun+1)); fi
  done
  alldone=true; for s in "${ALL[@]}"; do is_done "$s" || alldone=false; done
  $alldone && { LOG "全部 ${#ALL[@]} 题完成"; break; }
  sleep 20
done
LOG "change_pool 退出"

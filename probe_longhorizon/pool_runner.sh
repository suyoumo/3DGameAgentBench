#!/bin/bash
# 池化并发 runner v2：PID lock 防竞态（v1 用 ps grep 长 suite 名被 macOS ps 截断，导致双启动+抹进度）。
# is_running 改为 lock 文件存 PID + kill -0 探活，不依赖进程名匹配。
# 用法：为当前在跑进程补 lock 后，杀旧 pool_runner，nohup 启动本脚本。
export PATH=/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:$HOME/.local/bin:$PATH
cd ~/Desktop/threejs-arena || exit 1

N=4
ALL=(mech_warfare space_flight_sim dungeon_roguelike tower_defense_3d vehicle_destruction \
     city_simulation boss_rush_arena grappling_platformer pinball_machine fishing_simulation \
     billiards_pool rope_bridge_builder)
LOCKDIR=probe_longhorizon/artifacts/.pool_locks
mkdir -p "$LOCKDIR"

LOG(){ echo "[$(date '+%H:%M:%S')] $*"; }
is_done(){ grep -q "done ->" "probe_longhorizon/artifacts/exp_${1}_run.log" 2>/dev/null; }
# 进程在 = lock 存在 且 其 PID 仍活（kill -0）。不依赖名字，免疫 ps 截断。
pid_alive(){ [ -n "$1" ] && kill -0 "$1" 2>/dev/null; }
is_running(){
  local lf="$LOCKDIR/$1"; [ -f "$lf" ] || return 1
  pid_alive "$(cat "$lf" 2>/dev/null)"
}
count_running(){
  local n=0 s; for s in "${ALL[@]}"; do is_running "$s" && n=$((n+1)); done; echo $n
}
clean_suite(){
  local s=$1; [ -z "$s" ] && return
  rm -rf "sandbox/lh_exp_${s}/ws" "probe_longhorizon/artifacts/exp_${s}/ws.git" \
         "probe_longhorizon/artifacts/exp_${s}/report.json" \
         probe_longhorizon/artifacts/exp_${s}/cp*_index.html \
         probe_longhorizon/artifacts/exp_${s}/cp*_prompt.md 2>/dev/null
}
start_suite(){
  local s=$1; clean_suite "$s"
  nohup .venv/bin/python probe_longhorizon/run_experiment.py --suite "$s" \
        --harness qoderclicn+default --gen-timeout 3600 --retries 2 \
        > "probe_longhorizon/artifacts/exp_${s}_run.log" 2>&1 &
  local pid=$!; echo "$pid" > "$LOCKDIR/$s"; disown
  LOG "启动 $s (PID $pid, lock 已写)"
  sleep 3
}

LOG "pool_runner v2 启动，N=$N，待管 ${#ALL[@]}"
while true; do
  nrun=$(count_running)
  for s in "${ALL[@]}"; do
    if is_done "$s"; then
      # 完成则清 lock，避免残留让 count_running 虚高
      [ -f "$LOCKDIR/$s" ] && { rm -f "$LOCKDIR/$s"; LOG "$s 完成，清 lock"; }
      continue
    fi
    is_running "$s" && continue
    if [ "$nrun" -lt "$N" ]; then start_suite "$s"; nrun=$((nrun+1)); fi
  done
  alldone=true; for s in "${ALL[@]}"; do is_done "$s" || alldone=false; done
  $alldone && { LOG "全部 ${#ALL[@]} 完成"; break; }
  sleep 20
done
LOG "pool_runner v2 退出"

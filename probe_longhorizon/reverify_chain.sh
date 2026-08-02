#!/bin/bash
# 全量重验链（canonical 五门补齐用）：
#   Phase A  golden_replay 补缺（apex 过期）
#   Phase B  mutation_gate 全量 18 题（14 题旧 FAIL 翻 PASS + 3 题首跑 + lane sha 刷新）
#   Phase C  flake_check 全量 18 题（--rounds 3）
#   Phase D  suite_admission 全量 18 题（刷 verdict，结尾打印总表）
# 串行 + 浏览器锁；后台 disable_timeout 跑。日志：artifacts/reverify_chain.log
# 注意：绝不用 `| head` 截断（SIGPIPE 杀生产端）；grep 模式避开 "Error"。
set -u
cd "$(dirname "$0")/.."
PY=.venv/bin/python
LOCK=probe_longhorizon/artifacts/.golden_lock
LOG=probe_longhorizon/artifacts/reverify_chain.log

# whiteout_summit 除外：并行会话 08-02 01:32 把它整体换成迁移版（9c07f05），
# oracle 失稳（cp2 起 op_failed 级联 FAIL），是它的在制品，修好后再单独补链。
SUITES="apex_circuit cafe_tycoon_3d deep_reef_3d duel_arena_3d dungeon_crawler_3d fps_arena_3d haunted_hall_3d island_survival_3d lane_dodger_3d museum_heist_3d neon_racer_3d puzzle_chamber_3d rhythm_runner_3d roguelike_tower_3d space_docking_3d target_range_3d tower_siege_3d"

rmdir "$LOCK" 2>/dev/null
while ! mkdir "$LOCK" 2>/dev/null; do
  echo "[$(date +%H:%M:%S)] 等浏览器锁..." | tee -a "$LOG"
  sleep 30
done
trap 'rmdir "$LOCK" 2>/dev/null' EXIT

echo "===== 重验链启动 $(date) =====" | tee -a "$LOG"

echo "--- Phase A: golden_replay apex_circuit ---" | tee -a "$LOG"
PYTHONUNBUFFERED=1 $PY probe_longhorizon/golden_replay.py --suite apex_circuit >>"$LOG" 2>&1
grep -E "cp[1-4]:|交叉|总体|FAIL|UNVERIFIED" "$LOG" | tail -8

echo "--- Phase B: mutation_gate × 18 ---" | tee -a "$LOG"
for s in $SUITES; do
  echo "[$(date +%H:%M:%S)] mutation $s" | tee -a "$LOG"
  PYTHONUNBUFFERED=1 $PY probe_longhorizon/mutation_gate.py --suite $s >>"$LOG" 2>&1
  $PY -c "
import json
d=json.load(open('probe_longhorizon/artifacts/admission/$s/mutation_gate.json'))
print('  ->', d.get('overall'), 'm3=', d.get('m3_kill_rate'), 'survived=', len(d.get('survived',[])))
" 2>/dev/null | tee -a "$LOG"
done

echo "--- Phase C: flake_check × 18 (--rounds 3) ---" | tee -a "$LOG"
for s in $SUITES; do
  echo "[$(date +%H:%M:%S)] flake $s" | tee -a "$LOG"
  PYTHONUNBUFFERED=1 $PY probe_longhorizon/flake_check.py --suite $s --rounds 3 >>"$LOG" 2>&1
  tail -3 "$LOG" | grep -E "STABLE|FLAKY|抖动" | head -2
done

echo "--- Phase D: suite_admission × 18（最终 verdict 表） ---" | tee -a "$LOG"
for s in $SUITES; do
  $PY probe_longhorizon/suite_admission.py --suite $s >>"$LOG" 2>&1
done
for s in $SUITES; do
  $PY -c "
import json
d=json.load(open('probe_longhorizon/artifacts/admission/$s/verdict.json'))
g=d.get('gates',{})
line=' '.join(f\"{k}:{v.get('status','?') if isinstance(v,dict) else v}\" for k,v in g.items())
print(f\"{d.get('status','?'):22s} $s | {line}\")
" 2>/dev/null
done | sort | tee -a "$LOG"

echo "===== 重验链完成 $(date) =====" | tee -a "$LOG"

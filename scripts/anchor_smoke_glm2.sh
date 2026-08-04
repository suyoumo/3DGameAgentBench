#!/bin/sh
# 难度锚定冒烟队列（第二棒）：3 道代表题 × opencode+glm-5.2，judge=qwencli+qwen3.7-plus。
# 与 anchor_smoke_glm.sh（并行会话：lane/target_range/cafe）同 harness 同 judge，
# 锚点表可直接横向比较。串行；每题开跑前等待其他 run_change_experiment 进程退出。
# 日志: probe_longhorizon/artifacts/anchor_smoke2_20260802.log（SMOKE- 前缀行是进度标记）
export PATH="$HOME/.local/bin:$HOME/.kimi-code/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
cd "$(dirname "$0")/.." || exit 1

SUITES="dungeon_crawler_3d fps_arena_3d museum_heist_3d"
HARNESS="opencode+glm-5.2"
JUDGE="qwencli+qwen3.7-plus"

for s in $SUITES; do
  while pgrep -f "run_change_experiment.py" >/dev/null 2>&1; do sleep 60; done
  echo "SMOKE-START $s harness=$HARNESS $(date '+%F %T')"
  if .venv/bin/python probe_longhorizon/run_change_experiment.py \
      --suite "$s" --harness "$HARNESS" --judge-harness "$JUDGE" --retries 2; then
    echo "SMOKE-DONE $s $(date '+%F %T')"
  else
    echo "SMOKE-FAIL $s exit=$? $(date '+%F %T')"
  fi
done
echo "SMOKE-QUEUE-COMPLETE $(date '+%F %T')"

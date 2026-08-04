#!/bin/sh
# 难度锚定冒烟队列：3 道代表题 × opencode+glm-5.2，judge=qwencli+qwen3.7-plus。
# 串行执行；每题开跑前等待其他 run_change_experiment 进程退出（不与并行会话抢跑）。
# 日志: probe_longhorizon/artifacts/anchor_smoke_20260802.log（SMOKE- 前缀行是进度标记）
export PATH="$HOME/.local/bin:$HOME/.kimi-code/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
cd "$(dirname "$0")/.." || exit 1

SUITES="lane_dodger_3d target_range_3d cafe_tycoon_3d"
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

#!/bin/sh
# 安全重启 8400 arena 服务器：有 change 实验或在途判分就中止（可反复重试，成功为止）。
# 用途：让新增的 admission API / fusion 字段端点生效（前端静态文件不需要重启，按请求读盘）。
export PATH=/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin
cd "$(dirname "$0")/.." || exit 1

pgrep -f "run_folder_trajectory.py|run_final_only_shards.py" >/dev/null && { echo "ABORT: 评测任务在跑，稍后再试"; exit 1; }
.venv/bin/python - <<'PY' || exit 1
import sqlite3
rows = sqlite3.connect("data/arena.db").execute(
    "select status, count(*) from eval_tasks where status in ('running','judging') group by 1").fetchall()
if rows:
    raise SystemExit(f"ABORT: DB 有在途任务 {rows}")
print("安全检查通过")
PY

kill $(pgrep -f 'uvicorn app.main:app') 2>/dev/null
sleep 2
LOG_DIR="${HOME}/Desktop/3DGameAgentBench_Results/logs"
mkdir -p "$LOG_DIR"
nohup .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8400 > "$LOG_DIR/arena-uvicorn.log" 2>&1 &
sleep 3
curl -s -o /dev/null -w "leaderboard        HTTP %{http_code}\n" "http://127.0.0.1:8400/api/leaderboard"
curl -s -o /dev/null -w "admission API      HTTP %{http_code}\n" "http://127.0.0.1:8400/api/suites/lane_dodger_3d/admission"
echo "重启完成"

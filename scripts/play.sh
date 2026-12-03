#!/usr/bin/env bash
# play.sh — 打开某道长程题的可玩产物。默认 apex_circuit。
#
# 为什么要这个脚本：每轮产物是**多文件**游戏（index.html + main.js + _shared/three/），
# 只能通过 arena 的 /lh-artifacts/<suite>/cp<K>/ 路由回放（它按 report.json 记的
# git_sha 从 ws.bundle 里 git show 出整棵树）。直接 open 本地 HTML 文件是黑屏：
# 平铺快照 cpK_index.html 只存了 index.html，同目录没有 main.js。
#
# 用法：
#   scripts/play.sh                    # apex_circuit 第 4 轮（模型产物）
#   scripts/play.sh apex_circuit 1     # 第 1 轮
#   scripts/play.sh apex_circuit 4 --golden   # 参考答案（人写的标准实现）
#   scripts/play.sh --ui               # 打开长程实验面板，四轮并排 + 判分证据
#   scripts/play.sh --list             # 有哪些题能玩
set -euo pipefail
export PATH=/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:$PATH

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${ARENA_PORT:-8400}"
BASE="http://127.0.0.1:$PORT"

ensure_server() {
  if curl -sf -o /dev/null --max-time 3 "$BASE/api/experiments"; then return 0; fi
  # safe_restart_arena.sh 把端口写死成 8400，所以只有默认端口才能替用户拉起来；
  # 自定义端口时谎报"正在启动"会让它重启到 8400 然后在这边一直等不到。
  if [[ "$PORT" != "8400" ]]; then
    echo "服务器没在 ${PORT}。手动跑：" >&2
    echo "  cd $ROOT && .venv/bin/uvicorn app.main:app --port $PORT" >&2
    return 1
  fi
  echo "服务器没在 ${PORT}，正在启动…"
  "$ROOT/scripts/safe_restart_arena.sh" >/dev/null 2>&1 || true
  for _ in $(seq 1 40); do
    curl -sf -o /dev/null --max-time 2 "$BASE/api/experiments" && { echo "已就绪。"; return 0; }
    sleep 0.5
  done
  echo "启动失败，看日志 ${HOME}/Desktop/3DGameAgentBench_Results/logs/arena-uvicorn.log。手动跑：" >&2
  echo "  cd $ROOT && .venv/bin/uvicorn app.main:app --port $PORT" >&2
  return 1
}

case "${1:-}" in
  --list)
    ensure_server
    curl -s "$BASE/api/experiments" | "$ROOT/.venv/bin/python" -c '
import json, sys
for e in json.load(sys.stdin):
    sc = " ".join(f"{s:.2f}" if isinstance(s, (int, float)) else "--" for s in e["per_checkpoint"])
    sid, st = e["suite_id"], e["status"]
    print("  %-24s %-10s 每轮得分 [%s]" % (sid, st, sc))
'
    exit 0 ;;
  --ui)
    ensure_server
    echo "打开长程实验面板：$BASE/  →  点顶栏「长程 Long-Horizon」→ 点题名"
    open "$BASE/" 2>/dev/null || echo "手动打开 $BASE/"
    exit 0 ;;
esac

SUITE="${1:-apex_circuit}"
CP="${2:-4}"
MODE="${3:-}"

ensure_server

if [[ "$MODE" == "--golden" ]]; then
  URL="$BASE/assets/$SUITE/golden/cp${CP}_index.html"
  WHAT="参考答案（人写的标准实现）"
else
  URL="$BASE/lh-artifacts/$SUITE/cp$CP/index.html"
  WHAT="模型第 $CP 轮产物"
fi

code=$(curl -s -o /dev/null -w '%{http_code}' "$URL")
if [[ "$code" != "200" ]]; then
  echo "拿不到 $URL （HTTP ${code}）" >&2
  [[ "$MODE" == "--golden" ]] && echo "这题可能没有 golden/cp${CP}_index.html。" >&2
  echo "看看有哪些能玩：scripts/play.sh --list" >&2
  exit 1
fi

echo "$WHAT — $SUITE cp$CP"
echo "  $URL"
echo
if [[ "$SUITE" == "apex_circuit" ]]; then
  cat <<'EOF'
操作：先点一下画面（键盘要焦点），然后
  按住 W  → 确认发车意图，五灯倒计时，绿灯后开跑
  A / D   → 转向        Space → 高速转向时漂移攒分
  R       → 把车救回赛道
EOF
fi
open "$URL" 2>/dev/null || echo "手动打开上面的 URL"

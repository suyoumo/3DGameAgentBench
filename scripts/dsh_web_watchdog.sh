#!/bin/bash
# Watchdog for an arena-owned dsh web service (single service owner).
#
# Usage:
#   DSH_PORT=3082 DSH_HOME_DIR=./data/dsh-web-home \
#   DEEPSEEK_API_KEY=... [DEEPSEEK_BASE_URL=...] \
#   nohup scripts/dsh_web_watchdog.sh > /dev/null 2>&1 &
#
# Behavior:
#   - probes session/list every DSH_WATCH_INTERVAL (default 60) seconds
#   - if dead or slow (> DSH_SLOW_SECONDS, default 10) it restarts the service
#     cleanly (sessions live on disk — lossless) and renews the recorded cookie
#   - archives session dirs untouched for 30+ minutes to keep the list cheap
#
# CRITICAL: the restart kill is PORT-SCOPED. An earlier version killed every
# "bin.js web" process and, whenever this watchdog entered a slow-probe restart
# loop, it murdered every OTHER arena dsh web service on the box roughly every
# two minutes. Only ever restart OUR port.
set -u
cd "$(dirname "$0")/.."

DSH_PORT="${DSH_PORT:-3082}"
DSH_HOME_DIR="${DSH_HOME_DIR:-./data/dsh-web-home}"
DSH_WATCH_INTERVAL="${DSH_WATCH_INTERVAL:-60}"
DSH_SLOW_SECONDS="${DSH_SLOW_SECONDS:-10}"
LOG="${DSH_WATCHDOG_LOG:-data/dsh-web-watchdog.log}"
DSH_BIN="${DSH_BIN:-$HOME/.local/bin/dsh}"

export PYTHONPATH=authoring_module
log() { echo "$(date '+%F %T') $1" >> "$LOG"; }

list_latency() {
  .venv/bin/python - <<'EOF'
import asyncio, os, time
from arena_authoring.services import dsh_web
async def main():
    try:
        client = await dsh_web.dsh_web_client(spawn=False)
        t0 = time.monotonic()
        await client.rpc("session", "list", {"_request": {}})
        print(f"{time.monotonic()-t0:.1f}")
    except Exception:
        print("DEAD")
asyncio.run(main())
EOF
}

restart_service() {
  log "restarting dsh web service on port $DSH_PORT"
  for p in $(pgrep -f "bin.js web --port $DSH_PORT"); do kill -9 "$p" 2>/dev/null; done
  sleep 3
  DSH_HOME="$PWD/$DSH_HOME_DIR" "$DSH_BIN" web --port "$DSH_PORT" --no-open \
    > /tmp/dsh-web-watchdog-stdout.$$.log 2>/tmp/dsh-web-watchdog-stderr.$$.log &
  sleep 16
  .venv/bin/python - <<EOF
import json, urllib.request, urllib.error
token = None
for line in open("/tmp/dsh-web-watchdog-stdout.$$.log"):
    if "token=" in line:
        token = line.strip().split("token=")[1].split()[0]; break
if not token:
    raise SystemExit("no token after restart")
class NR(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a): return None
try:
    with urllib.request.build_opener(NR()).open(f"http://127.0.0.1:$DSH_PORT/?token={token}", timeout=10) as r:
        sc = r.headers.get("set-cookie","")
except urllib.error.HTTPError as e:
    sc = e.headers.get("set-cookie","")
cookie = sc.split(";",1)[0]
if "=" not in cookie:
    raise SystemExit("cookie exchange failed")
import os
state_path = os.path.join("$DSH_HOME_DIR", ".arena-web-state.json")
json.dump({"port": $DSH_PORT, "cookie": cookie}, open(state_path, "w"))
print("state renewed")
EOF
  log "service restarted, state renewed"
}

archive_stale_sessions() {
  .venv/bin/python - <<EOF
import os, shutil, time
src = os.path.join("$DSH_HOME_DIR", "sessions")
dst = os.path.join("$DSH_HOME_DIR", "sessions-archive")
os.makedirs(src, exist_ok=True); os.makedirs(dst, exist_ok=True)
now = time.time(); moved = 0
for name in os.listdir(src):
    p = os.path.join(src, name)
    recent = False
    for root, _, files in os.walk(p):
        for f in files:
            try:
                if os.path.getmtime(os.path.join(root, f)) > now - 1800:
                    recent = True; break
            except OSError:
                continue
        if recent:
            break
    if not recent:
        d = os.path.join(dst, name)
        try:
            if os.path.exists(d):
                shutil.rmtree(p)
            else:
                os.rename(p, d)
            moved += 1
        except OSError:
            pass
if moved:
    print(f"archived {moved}")
EOF
}

log "watchdog started (pid $$) for port $DSH_PORT"
while true; do
  LAT=$(list_latency 2>/dev/null | tail -1)
  if [ "$LAT" = "DEAD" ] || [ -z "$LAT" ]; then
    log "probe: ${LAT:-no output} — restarting"
    restart_service
  else
    SLOW=$(echo "$LAT" | awk -v s="$DSH_SLOW_SECONDS" '{print ($1 > s) ? 1 : 0}')
    if [ "$SLOW" = "1" ]; then
      log "probe: list took ${LAT}s (>${DSH_SLOW_SECONDS}s) — restarting"
      restart_service
    fi
  fi
  ARCH=$(archive_stale_sessions 2>/dev/null | tail -1)
  [ -n "$ARCH" ] && log "$ARCH"
  sleep "$DSH_WATCH_INTERVAL"
done

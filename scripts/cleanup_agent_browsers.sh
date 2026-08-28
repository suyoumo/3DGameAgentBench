#!/bin/bash
# Close browser leftovers spawned by dsh authoring agents.
#
# Two leak classes observed:
#   1. playwright chrome-headless-shell / driver trees that never exit after
#      the agent screenshots a build;
#   2. Chrome tabs opened on workspace file:// URLs.
#
# Safety: browser processes are killed ONLY when their ancestry includes an
# arena dsh web service (`bin.js web`), so arena's own judge browsers, the
# user's Chrome windows, and unrelated playwright runs are never touched.

ARENA_SANDBOX_PREFIX="file:///Users/yuanhang.xiao/Desktop/deepseek_augument/threejs-arena/sandbox/"

kill_dsh_descendant_browsers() {
  local dsh_pids targets pid ancestor dead
  dsh_pids=$(pgrep -f "apps/cli/lib/bin.js web" 2>/dev/null)
  [ -z "$dsh_pids" ] && return 0
  targets=$(pgrep -f "chrome-headless-shell|ms-playwright/chromium|playwright/driver" 2>/dev/null)
  [ -z "$targets" ] && return 0
  for pid in $targets; do
    ancestor=$pid
    for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do
      ancestor=$(ps -o ppid= -p "$ancestor" 2>/dev/null | tr -d ' ')
      [ -z "$ancestor" ] || [ "$ancestor" = "0" ] || [ "$ancestor" = "1" ] && break
      for dead in $dsh_pids; do
        if [ "$ancestor" = "$dead" ]; then
          kill "$pid" 2>/dev/null
          break 2
        fi
      done
    done
  done
}

close_workspace_tabs() {
  osascript >/dev/null 2>&1 <<EOF
tell application "Google Chrome"
  repeat with w in windows
    set doomed to {}
    repeat with t in tabs of w
      if URL of t starts with "$ARENA_SANDBOX_PREFIX" then set end of doomed to t
    end repeat
    repeat with t in doomed
      try
        close t
      end try
    end repeat
  end repeat
end tell
EOF
}

kill_dsh_descendant_browsers
close_workspace_tabs

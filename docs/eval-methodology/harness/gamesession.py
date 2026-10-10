#!/usr/bin/env python3
"""Isolated browser sessions for judge agents playing an already-built game.

    gamesession.py start <session_dir> <serve_root> <entry_rel_path>
    gamesession.py stop  <session_dir>

`start` copies browser_tool.py + replay_recording.py into <session_dir> (its port file,
screenshots and replay log live next to the script, so each session is
independent), serves <serve_root> over HTTP on a free port and opens the entry
page headlessly at 1280x720.  Afterwards drive it with

    <python> <session_dir>/browser_tool.py <command> [args...]

(screenshot / press / hold / click / move / drag / wheel / state / eval /
wait / wait_until / keys / type / info / play_sequence / close).
"""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

# browser_tool.py / replay_recording.py ship next to this script in the harness
# bundle; fall back to the authoring repo layout (scripts/sota_eval/ → app/services).
HARNESS = Path(__file__).resolve().parent
SERVICES = HARNESS if (HARNESS / "browser_tool.py").exists() else Path(__file__).resolve().parents[2] / "app" / "services"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start(session_dir, serve_root, entry):
    session = Path(session_dir).resolve()
    # One live browser per agent: <KEY>_<L> (judge) / <KEY>_v_<L> (verify) siblings are the
    # same agent's earlier candidates, left running when it moved on without stopping them.
    group = session.name.rsplit("_", 1)[0]
    for sibling in session.parent.glob(f"{group}_*"):
        if sibling != session and sibling.name.rsplit("_", 1)[0] == group and (sibling / "session.json").exists():
            stop(sibling)
    if (session / "session.json").exists():
        stop(session_dir)
    session.mkdir(parents=True, exist_ok=True)
    for name in ("browser_tool.py", "replay_recording.py"):
        shutil.copyfile(SERVICES / name, session / name)
    port = free_port()
    log = open(session / "http.log", "w")
    http = subprocess.Popen([sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1",
                             "--directory", str(Path(serve_root).resolve())],
                            stdout=log, stderr=log, start_new_session=True)
    url = f"http://127.0.0.1:{port}/" + "/".join(urllib.request.quote(p) for p in Path(entry).parts)
    for _ in range(50):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1)
            break
        except Exception:
            time.sleep(0.1)
    env = dict(os.environ, ARENA_RECORD_VIDEO="0")
    blog = open(session / "browser.log", "w")
    browser = subprocess.Popen([sys.executable, str(session / "browser_tool.py"), "--server", url],
                               stdout=blog, stderr=blog, env=env, start_new_session=True, cwd=session)
    port_file = session / ".browser_port"
    for _ in range(600):
        if port_file.exists() or browser.poll() is not None:
            break
        time.sleep(0.1)
    (session / "session.json").write_text(json.dumps({"http_pid": http.pid, "browser_pid": browser.pid,
                                                      "url": url, "serve_root": str(serve_root)}))
    if not port_file.exists():
        stop(session_dir)
        return {"ok": False, "error": "browser failed to start",
                "log": (session / "browser.log").read_text()[-2000:]}
    return {"ok": True, "url": url, "client": f"{sys.executable} {session / 'browser_tool.py'}",
            "initial_screenshot": str(session / "screenshots" / "initial.png")}


def stop(session_dir):
    session = Path(session_dir).resolve()
    meta = session / "session.json"
    if not meta.exists():
        return {"ok": True, "note": "no session"}
    info = json.loads(meta.read_text())
    subprocess.run([sys.executable, str(session / "browser_tool.py"), "close"], capture_output=True, timeout=30)
    time.sleep(1)
    for key in ("browser_pid", "http_pid"):
        try:
            os.killpg(info[key], signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    meta.unlink()
    return {"ok": True}


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "start" and len(sys.argv) == 5:
        print(json.dumps(start(*sys.argv[2:5]), ensure_ascii=False))
    elif cmd == "stop" and len(sys.argv) == 3:
        print(json.dumps(stop(sys.argv[2])))
    else:
        print(__doc__)
        sys.exit(1)

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from app.services.replay import ReplaySession, load_recording
from app.services.evidence_groups import annotate_screenshots


GAME = """<!doctype html><canvas width="300" height="120"></canvas><script>
window.__arena_state = {x: 0, touchedByEval: false};
function draw() { let c=document.querySelector('canvas').getContext('2d'); c.clearRect(0,0,300,120); c.fillStyle='blue'; c.fillRect(window.__arena_state.x,10,15,15); }
document.addEventListener('keydown', e=>{if(e.code==='KeyD') {window.__arena_state.x+=10; draw();}});
document.addEventListener('mousedown', e=>{window.__arena_state.x+=1; draw();});
draw();
</script>"""


@pytest.fixture
def game_server(tmp_path):
    html = tmp_path / "index.html"
    html.write_text(GAME, encoding="utf-8")
    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(tmp_path)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield html, f"http://127.0.0.1:{server.server_port}/index.html"
    finally:
        server.shutdown()
        thread.join(5)
        server.server_close()


def test_capture_and_replay_real_browser_inputs_including_eval(game_server, tmp_path):
    """Real Chromium end-to-end; the original eval code must NOT execute during replay."""
    html, url = game_server
    workspace = tmp_path / "judge"
    workspace.mkdir()
    services = Path(__file__).resolve().parents[1] / "app" / "services"
    for name in ("browser_tool.py", "replay_recording.py"):
        shutil.copyfile(services / name, workspace / name)
    env = {**os.environ, "ARENA_REPLAY_HTML_SHA256": hashlib.sha256(html.read_bytes()).hexdigest(), "ARENA_PLAYWRIGHT_GPU": "0"}
    proc = subprocess.Popen([sys.executable, "-X", "utf8", str(workspace / "browser_tool.py"), "--server", url],
                            cwd=workspace, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    try:
        # readline waits for the normal browser-server ready message, not for a guessed sleep.
        ready = json.loads(proc.stdout.readline())
        with httpx.Client(base_url=f"http://127.0.0.1:{ready['port']}", timeout=20) as client:
            def command(cmd, args):
                response = client.post("/", json={"cmd": cmd, "args": args}).json()
                assert response.get("ok"), response
                return response
            command("mark", ["C1"])
            command("press", ["KeyD"])
            command("eval", ["() => { document.dispatchEvent(new KeyboardEvent('keydown',{code:'KeyD',key:'d'})); document.dispatchEvent(new KeyboardEvent('keyup',{code:'KeyD',key:'d'})); window.__arena_state.touchedByEval=true; }"])
            command("click", [50, 50, "left"])
            command("screenshot", ["result.png"])
            assert command("state", [])["state"] == {"x": 21, "touchedByEval": True}
    finally:
        if proc.poll() is None and (workspace / '.browser_port').exists():
            port = (workspace / '.browser_port').read_text().strip()
            httpx.post(f'http://127.0.0.1:{port}', json={"cmd": "close", "args": []}, timeout=10)
        proc.communicate(timeout=15)
    recording = load_recording(workspace / "replay.jsonl", html)
    assert recording["available"], recording
    assert any(not r["event"]["trusted"] for r in recording["inputs"])
    assert all(r["criteria"] == ["C1"] for r in recording["inputs"])
    assert [r["cmd"] for r in recording["commands"]] == ["mark", "press", "eval", "click", "screenshot", "state", "close"]
    assert any("JavaScript" in w for w in recording["warnings"])
    replay = ReplaySession(url, recording)
    asyncio.run(replay.run())
    assert replay.status == "completed", replay.error
    assert replay.frame and replay.frame[:2] == b"\xff\xd8"
    assert replay.final_state == {"x": 21, "touchedByEval": False}


def write_recording(tmp_path, events=None):
    html = tmp_path / "index.html"
    html.write_text(GAME, encoding="utf-8")
    rows = [{"kind": "meta", "version": 1, "viewport": {"width": 1280, "height": 720},
             "html_sha256": hashlib.sha256(html.read_bytes()).hexdigest()}]
    rows.extend(events or [{"kind": "input", "t_ms": 1, "event": {"type": "keydown", "code": "KeyD"}}])
    path = tmp_path / "replay.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    return path, html


@pytest.mark.parametrize("event", [
    {"kind": "input", "t_ms": -1, "event": {"type": "keydown", "code": "KeyD"}},
    {"kind": "input", "t_ms": float('nan'), "event": {"type": "keydown", "code": "KeyD"}},
    {"kind": "input", "t_ms": 1, "event": {"type": "eval", "code": "alert(1)"}},
    {"kind": "input", "t_ms": 1, "event": {"type": "keydown", "code": "not-a-key"}},
    {"kind": "navigation"}, {"kind": "truncated"},
])
def test_reject_incomplete_or_unsafe_recording(tmp_path, event):
    path, html = write_recording(tmp_path, [event])
    assert not load_recording(path, html)["available"]


def test_missing_or_changed_artifact_cannot_replay(tmp_path):
    path, html = write_recording(tmp_path)
    assert load_recording(path, html)["available"]
    html.write_text("changed", encoding="utf-8")
    assert not load_recording(path, html)["available"]
    assert "旧评测" in load_recording(tmp_path / "missing.jsonl", html)["reason"]


def test_nonfinite_diagnostic_values_are_json_serializable(tmp_path):
    path, html = write_recording(tmp_path, [
        {"kind": "command", "cmd": "eval", "t_ms": 1,
         "result": {"results": [{"gap": float('inf'), "values": [float('-inf'), float('nan')]}]}}
    ])
    original = path.read_bytes()
    recording = load_recording(path, html)
    json.dumps(recording, allow_nan=False)  # Same strict requirement as the evidence API.
    assert recording["commands"][0]["result"]["results"][0] == {
        "gap": "Infinity", "values": ["-Infinity", "NaN"]}
    assert path.read_bytes() == original


def test_navigation_disables_replay_but_preserves_readonly_commands(tmp_path):
    path, html = write_recording(tmp_path, [
        {"kind": "command", "cmd": "screenshot", "t_ms": 1, "criteria": ["c"], "result": {"path": "c_before.png"}},
        {"kind": "navigation", "t_ms": 2},
        {"kind": "input", "t_ms": 3, "event": {"type": "keydown", "code": "KeyD"}},
        {"kind": "command", "cmd": "screenshot", "t_ms": 4, "criteria": ["c"], "result": {"path": "c_after.png"}},
    ])
    recording = load_recording(path, html)
    assert recording["available"] is False
    assert "页面跳转" in recording["reason"]
    assert len(recording["commands"]) == 2


def test_replay_cancellation_releases_worker(game_server, tmp_path):
    html, url = game_server
    # A synthetic short session for lifecycle testing, not an evaluation result.
    recording = {"meta": {"viewport": {"width": 1280, "height": 720}}, "duration_ms": 5000, "inputs": []}
    session = ReplaySession(url, recording)
    async def cancel():
        task = asyncio.create_task(session.run())
        await asyncio.sleep(.2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert task.done()
    asyncio.run(cancel())
    assert session.status == "stopped"


def test_replay_dialog_links_action_screenshot_and_verdict():
    import base64
    from playwright.sync_api import sync_playwright, expect
    static = Path(__file__).resolve().parents[1] / "app" / "static"
    evidence = {"recording": {"available": True, "reason": "", "warnings": ["input replay"], "duration_ms": 2000,
                             "commands": [
                                 {"id": 1, "t_ms": 0, "cmd": "screenshot", "criteria": ["C1"], "result": {"path": "C:/shots/before.png"}},
                                 {"id": 2, "t_ms": 500, "cmd": "screenshot", "criteria": ["C1"], "result": {"path": "C:/shots/after.png"}},
                                 {"id": 3, "t_ms": 1500, "cmd": "screenshot", "criteria": ["C2"], "result": {"path": "C:/shots/collision.png"}}]},
                "criteria": [{"id": "C1", "description": "Player moved"}, {"id": "C2", "description": "Collision works"}, {"id": "C3", "description": "Missing visual evidence"}],
                "verdicts": [{"criterion_id": "C1", "passed": True, "confidence": .9, "judge_reasoning": "Observed x=21"},
                             {"criterion_id": "C2", "passed": False, "confidence": .9, "judge_reasoning": "No collision observed"}],
                "screenshots": [{"name": name, "url": f"/{name}"} for name in ("before.png", "after.png", "collision.png", "initial.png")]}
    evidence['screenshots'] = annotate_screenshots(evidence['screenshots'], evidence['recording']['commands'], evidence['criteria'])
    calls = []
    def route_handler(route):
        path = route.request.url.split("arena.test", 1)[1].split("?", 1)[0]
        if path.endswith("replay-evidence"):
            route.fulfill(json=evidence)
        elif path.endswith("/replay"):
            calls.append("start")
            route.fulfill(json={"id": "session"})
        elif path == "/api/replays/session":
            calls.append(route.request.method)
            route.fulfill(json={"status": "playing", "position_ms": 100, "duration_ms": 2000})
        elif path.startswith("/api/replays/session/frame"):
            route.fulfill(status=204)
        elif path.endswith('.png'):
            route.fulfill(content_type='image/png', body=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII='))
        elif path == "/":
            html = (static / "index.html").read_text(encoding="utf-8")
            html = html.replace('<main>', '<main><button class="btn-test-replay" data-task="task" data-run="run">回放测试</button>')
            route.fulfill(content_type="text/html", body=html)
        elif path == "/app.js":
            route.fulfill(content_type="application/javascript", body="const API = '';")
        elif path in ("/folder_eval.js", "/plugin_host.js"):
            route.fulfill(content_type="application/javascript", body="")
        elif path in ("/test_replay.js", "/style.css"):
            route.fulfill(content_type="text/css" if path.endswith("css") else "application/javascript", body=(static / path[1:]).read_text(encoding="utf-8"))
        else:
            route.abort()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.route("http://arena.test/**", route_handler)
            page.goto("http://arena.test/")
            page.get_by_role('button', name='回放测试', exact=True).click()
            expect(page.get_by_role('dialog')).to_be_visible()
            expect(page.locator('#replay-player')).to_be_hidden()  # playback is secondary
            expect(page.locator('#replay-overview')).to_contain_text('4 张截图')
            expect(page.locator('#replay-thumbnails button')).to_have_count(2)
            expect(page.locator('#replay-verdicts')).to_contain_text('Observed x=21')
            expect(page.locator('#replay-shot')).to_have_attribute('src', '/before.png')
            expect(page.locator('#replay-prev')).to_be_disabled()
            page.get_by_role('button', name='下一张截图').click()
            expect(page.locator('#replay-shot')).to_have_attribute('src', '/after.png')
            expect(page.locator('#replay-shot-position')).to_have_text('第 2 / 2 张')
            expect(page.locator('#replay-next')).to_be_disabled()
            expect(page.locator('#replay-command')).to_contain_text('after.png')
            page.get_by_role('button', name='上一张截图').click()
            expect(page.locator('#replay-shot')).to_have_attribute('src', '/before.png')
            page.get_by_role('button', name='查看截图 after.png').click()
            expect(page.locator('#replay-shot')).to_have_attribute('src', '/after.png')
            page.locator('#replay-rubrics button[data-group="criterion:C2"]').click()
            expect(page.locator('#replay-thumbnails button')).to_have_count(1)
            expect(page.locator('#replay-verdicts')).to_contain_text('No collision observed')
            page.locator('#replay-rubrics button[data-group="criterion:C3"]').click()
            expect(page.locator('#replay-empty')).to_be_visible()
            expect(page.locator('#replay-viewer')).to_be_hidden()
            page.get_by_role('button', name='查看公共 / 未归属截图', exact=True).click()
            expect(page.locator('#replay-thumbnails button')).to_have_count(1)
            expect(page.locator('#replay-shot')).to_have_attribute('src', '/initial.png')
            page.locator('#replay-rubrics button[data-group="all"]').click()
            expect(page.locator('#replay-thumbnails button')).to_have_count(4)
            page.locator('#replay-playback summary').first.click()
            page.get_by_role('button', name='从头实时回放').click()
            expect(page.locator('#replay-clock')).to_contain_text('回放中')
            expect(page.locator('#replay-player')).to_be_visible()
            expect(page.locator('#replay-timeline')).to_be_visible()
            page.locator('#replay-steps').select_option('2')
            expect(page.locator('#replay-shot')).to_have_attribute('src', '/collision.png')
            page.get_by_role('button', name='停止', exact=True).click()
            expect(page.locator('#replay-clock')).to_have_text('已停止')
            assert 'DELETE' in calls
            page.get_by_role('button', name='关闭测试回放').click()
            evidence['recording'] = {"available": False, "reason": "旧评测未记录动作", "commands": []}
            evidence['screenshots'] = annotate_screenshots(
                [{"name": s['name'], "url": s['url']} for s in evidence['screenshots']], [], evidence['criteria'])
            page.get_by_role('button', name='回放测试', exact=True).click()
            expect(page.locator('#replay-notice')).to_contain_text('旧评测未记录动作')
            expect(page.locator('#replay-start')).to_be_disabled()
            expect(page.locator('#replay-player')).to_be_hidden()
            expect(page.locator('#replay-timeline')).to_be_hidden()
            expect(page.locator('#replay-thumbnails button')).to_have_count(4)
            page.set_viewport_size({'width': 390, 'height': 844})
            assert page.locator('#test-replay').evaluate('(d) => d.scrollWidth <= d.clientWidth + 1')
            page.get_by_role('button', name='关闭测试回放').click()
            evidence['screenshots'] = []
            page.get_by_role('button', name='回放测试', exact=True).click()
            expect(page.locator('#replay-empty')).to_be_visible()
            expect(page.locator('#replay-viewer')).to_be_hidden()
            expect(page.locator('#replay-group-note')).to_be_hidden()
            page.get_by_role('button', name='关闭测试回放').click()
            evidence['screenshots'] = [{"name": "old-api.png", "url": "/old-api.png"}]
            page.get_by_role('button', name='回放测试', exact=True).click()
            expect(page.locator('#replay-notice')).to_contain_text('分组接口尚未更新')
            expect(page.locator('#replay-start')).to_be_disabled()
            assert errors == []
        finally:
            browser.close()

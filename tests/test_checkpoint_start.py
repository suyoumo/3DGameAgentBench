import asyncio
import inspect
import json
from collections import Counter

import httpx
import pytest

from app.services import checkpoint_start
from app.services.checkpoint_start import (
    ARRIVE_JS, HANDOVER_CHECK_JS, HANDOVER_JS, RESUME_TIMEOUT_MS, StartFailed, call, jump_hook,
    resume_check_hook,
)
from app.services.progress_contract import ProgressPlan
from app.services.progress_plugin import package_controls
from app.services.progress_validation import BOOT
from app.services.scene_start import progress_plan
from app.services.scoring import JudgeUnmeasurable
from test_progress_plugins import fixture  # noqa: F401

UNSATISFIED = {"ok": True, "satisfied": False, "value": False, "err": "wait timeout"}
DEFAULT = {
    "GET": {"status": "alive"},
    "wait_until": {"ok": True, "satisfied": True, "value": True},
    "arrival": {"ok": True, "result": {"ready": True, "state": {"phase": 5}}},
    "handover": {"ok": True, "result": None},
    "center": {"ok": True, "result": {"layer": True, "center_hit": True, "x": 640, "y": 360}},
    "resume": {"ok": True, "result": {"status": "resumed", "running": True, "error": None}},
}


def classify(cmd, args):
    if cmd != "eval":
        return cmd
    code = args[0]
    if "createElement('div')" in code:
        return "handover"
    if "Promise.race" in code:
        return "arrival"
    if "elementFromPoint" in code:
        return "center"
    if "__arenaCheckpointResume" in code:
        return "resume"
    raise AssertionError(f"unexpected eval: {code}")


def scripted(overrides=None, labels=None):
    overrides, labels, counts = overrides or {}, [] if labels is None else labels, Counter()

    def script(cmd, args):
        label = classify(cmd, args)
        counts[label] += 1
        key = f"{label}#{counts[label]}"
        labels.append(key)
        answer = overrides.get(key, overrides.get(label, DEFAULT[label]))
        return answer(cmd, args) if callable(answer) else answer
    return script


def fake_bt(script, log):
    async def handler(request):
        if request.method == "GET":
            log.append(("GET",))
            answer = script("GET", [])
        else:
            body = json.loads(request.content)
            log.append((body["cmd"], body["args"]))
            answer = script(body["cmd"], body["args"])
        if inspect.isawaitable(answer):
            answer = await answer
        if isinstance(answer, bytes):
            return httpx.Response(200, content=answer)
        return httpx.Response(200, json=answer)
    return httpx.MockTransport(handler)


def make_package(fixture):
    root, raw = fixture
    control = {**raw["controls"][0], "resume_js": "window.progress.resume && window.progress.resume()"}
    raw = {**raw, "controls": [control]}
    package = package_controls(root, "index.html", ProgressPlan.model_validate(raw), ["phase5"])
    return package, progress_plan(package)


def run_hook(package, judge_dir, script, log, record=None, **kwargs):
    record = {} if record is None else record
    hook = jump_hook(package, "phase5", record, transport=fake_bt(script, log), **kwargs)
    asyncio.run(hook({"judge_dir": judge_dir, "html_url": "http://127.0.0.1:1/index.html"}))
    return record


def run_resume_check(package, judge_dir, script, record=None):
    record = {} if record is None else record
    hook = resume_check_hook(package, "phase5", record, transport=fake_bt(script, []))
    asyncio.run(hook({"judge_dir": judge_dir, "html_url": "http://127.0.0.1:1/index.html"}))
    return record


def test_resume_check_accepts_running_checkpoint(fixture, judge_dir):
    package, _ = make_package(fixture)
    record = run_resume_check(package, judge_dir, scripted())
    assert record["resume"] == {"status": "resumed", "running": True, "error": None}


@pytest.mark.parametrize("state,stage", [
    ({"status": "failed", "running": False, "error": "Error: sync boom"}, "resume"),
    ({"status": "failed", "running": False, "error": "Error: async boom"}, "resume"),
    ({"status": "resumed", "running": False, "error": None}, "resume"),
    (None, "handover"),
])
def test_resume_check_rejects_failed_or_unconfirmed_handover(fixture, judge_dir, state, stage):
    package, _ = make_package(fixture)
    with pytest.raises(StartFailed) as raised:
        run_resume_check(package, judge_dir, scripted({"resume": {"ok": True, "result": state}}))
    assert raised.value.stage == stage


@pytest.fixture
def judge_dir(tmp_path):
    directory = tmp_path / "judge_g1-1"
    directory.mkdir()
    (directory / ".browser_port").write_text("1234")
    return directory


def test_jump_arrives_then_pauses_for_agent_click(fixture, judge_dir):
    package, plan = make_package(fixture)
    control = plan.controls[0]
    log = []
    record = run_hook(package, judge_dir, scripted(), log)
    assert log[0] == ("GET",)
    posts = log[1:]
    assert [cmd for cmd, _ in posts] == ["wait_until", "wait_until", "eval", "eval", "eval"]
    assert posts[0][1] == [call(BOOT, plan.native_boot_js), 30]
    assert posts[1][1] == [call(BOOT, control.boot_js), 30]
    assert ARRIVE_JS in posts[2][1][0]
    assert json.dumps(control.model_dump(), ensure_ascii=False) in posts[2][1][0]
    handover = {"resume_js": control.resume_js, "running_js": control.running_js,
                "timeout_ms": RESUME_TIMEOUT_MS}
    assert posts[3][1] == [call(HANDOVER_JS, handover)]
    assert posts[4][1] == [HANDOVER_CHECK_JS]
    assert record["arrival"] == {"ready": True, "state": {"phase": 5}}
    assert record["handover"]["center_hit"] is True
    assert [s["stage"] for s in record["steps"]] == ["native_boot", "control_boot", "arrival", "handover", "handover"]
    assert "click" not in record
    assert "inset:0" in HANDOVER_JS and "Promise.race([resumed,timeout])" in HANDOVER_JS
    assert "running_js" in HANDOVER_JS and "__arenaCheckpointResume" in HANDOVER_JS
    assert not any(path.name != ".browser_port" for path in judge_dir.iterdir())


@pytest.mark.parametrize("stage,key,answer", [
    ("native_boot", "wait_until#1", UNSATISFIED),
    ("control_boot", "wait_until#2", UNSATISFIED),
    ("arrival", "arrival#1", {"ok": True, "result": {"ready": False, "state": {"phase": 0}}}),
    ("arrival", "arrival#1", {"error": "Page.evaluate: boom"}),
    ("handover", "handover#1", {"error": "Page.evaluate: missing layer"}),
    ("handover", "center#1", {"ok": True, "result": None}),
    ("handover", "center#1", {"ok": True, "result": {"layer": True, "center_hit": False}}),
])
def test_jump_failures_are_start_failed(fixture, judge_dir, stage, key, answer):
    package, _ = make_package(fixture)
    labels, record = [], {}
    with pytest.raises(StartFailed) as raised:
        run_hook(package, judge_dir, scripted({key: answer}, labels), [], record)
    assert raised.value.stage == stage
    assert labels[-1] == key
    if key == "arrival#1" and "result" in answer:
        assert raised.value.arrival == answer["result"]
        assert record["arrival"] == answer["result"]


def test_jump_step_timeout_is_start_failed(fixture, judge_dir, monkeypatch):
    monkeypatch.setattr(checkpoint_start, "STEP_SECONDS", 0.05)
    monkeypatch.setattr(checkpoint_start, "HOST_GRACE_SECONDS", 0.05)
    package, _ = make_package(fixture)

    async def slow(cmd, args):
        await asyncio.sleep(1)
        return DEFAULT["arrival"]

    with pytest.raises(StartFailed) as raised:
        run_hook(package, judge_dir, scripted({"arrival": slow}), [])
    assert raised.value.stage == "arrival"
    assert "did not finish" in raised.value.detail


def test_server_failures_are_infrastructure(fixture, tmp_path, judge_dir):
    package, _ = make_package(fixture)
    missing = tmp_path / "missing"
    missing.mkdir()
    with pytest.raises(JudgeUnmeasurable) as raised:
        run_hook(package, missing, scripted(), [], port_wait=0.01)
    assert raised.value.kind == "page_load" and raised.value.retryable

    def refused(cmd, args):
        raise httpx.ConnectError("connection refused")

    for overrides in ({"wait_until": refused}, {"GET": {"status": "dead"}}, {"GET": refused},
                      {"wait_until": b"not json"}, {"wait_until": b"[1,2]"}):
        with pytest.raises(JudgeUnmeasurable) as raised:
            run_hook(package, judge_dir, scripted(overrides), [])
        assert raised.value.kind == "page_load"
        assert not isinstance(raised.value, StartFailed)


def test_nonstandard_json_and_unvalidated_control(fixture, judge_dir):
    package, plan = make_package(fixture)
    raw = b'{"ok":true,"result":{"ready":true,"state":{"x":NaN}}}'
    record = run_hook(package, judge_dir, scripted({"arrival": raw}), [])
    assert record["arrival"]["state"]["x"] == "NaN"
    with pytest.raises(ValueError):
        jump_hook(package, "missing", {})
    unvalidated = package_controls(fixture[0], "index.html", plan, [])
    with pytest.raises(ValueError):
        jump_hook(unvalidated, "phase5", {})


@pytest.mark.parametrize("resume_js,running_js,native_running,expected_error", [
    ("window.progress.resume()", "game.running", True, None),
    ("()=>{throw new Error('sync resume boom')}", "game.running", False, "sync resume boom"),
    ("Promise.reject(new Error('async resume boom'))", "game.running", False, "async resume boom"),
    ("window.progress.resume()", "false", True, "running_js"),
])
def test_real_chromium_jump_pauses_until_first_real_click(
        tmp_path, resume_js, running_js, native_running, expected_error):
    import os
    import shutil
    import sys
    import threading
    from functools import partial
    from http.server import ThreadingHTTPServer
    from pathlib import Path

    from app.services.folder_eval import snapshot, web_files
    from app.services.progress_plugin import install_plugin
    from app.services.scene_harness import QuietHandler

    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text(
        "<html><body><script>window.game={phase:0,running:false};window.clicks=[];"
        "addEventListener('click',e=>clicks.push({trusted:e.isTrusted,target:e.target.id}),true);"
        "/*bridge*/</script></body></html>", encoding="utf-8")
    raw = {"summary": "real jump", "native_boot_js": "!!window.game", "passive_observe_js": "({...game})",
           "insertions": [{"path": "index.html", "before": "/*bridge*/", "rationale": "lazy control",
                           "code": "window.progress={jump:()=>{game.phase=5},resume:()=>{game.running=true}};"}],
           "controls": [{"id": "phase5", "goal": "phase 5", "changes": ["phase"],
                         "source_evidence": ["index.html"], "boot_js": "!!window.progress",
                         "prepare_js": "window.progress.jump()", "ready_js": "game.phase===5",
                         "observe_js": "({...game})", "resume_js": resume_js,
                         "running_js": running_js, "stable_js": "game.phase===5",
                         "smoke_actions": [{"kind": "press", "key": "d"}],
                         "input_check_js": "(before,after)=>true"}]}
    package = package_controls(source, "index.html", ProgressPlan.model_validate(raw), ["phase5"])
    game = tmp_path / "game-plugin"
    snapshot(source, web_files(source), game)
    for name, data in install_plugin(source, package).items():
        (game / name).write_bytes(data)
    judge_dir = tmp_path / "judge"
    judge_dir.mkdir()
    for name in ("browser_tool.py", "replay_recording.py"):
        shutil.copyfile(Path(__file__).parents[1] / "app" / "services" / name, judge_dir / name)

    async def scenario():
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(game)))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/index.html"
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "browser_tool.py", "--server", url, cwd=judge_dir,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "ARENA_RECORD_VIDEO": "0"})
        try:
            ready = await asyncio.wait_for(proc.stdout.readline(), 30)
            assert json.loads(ready)["status"] == "server_started"
            record = {}
            await jump_hook(package, "phase5", record)({"judge_dir": judge_dir, "html_url": url})
            port = int((judge_dir / ".browser_port").read_text())
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=30) as client:
                async def evaluate(expression):
                    response = await client.post("/", json={"cmd": "eval", "args": [expression]})
                    return json.loads(response.content)["result"]

                before = await evaluate("() => ({running:game.running,clicks,layer:!!document.getElementById('arena-progress-handover')})")
                assert before == {"running": False, "clicks": [], "layer": True}
                await client.post("/", json={"cmd": "click", "args": [640, 360, "left"]})
                after = await evaluate("() => ({running:game.running,clicks,layer:!!document.getElementById('arena-progress-handover'),error:window.__arenaResumeError||null})")
                assert after["running"] is native_running
                assert after["layer"] is False
                assert after["clicks"] == [{"trusted": True, "target": "arena-progress-handover"}]
                check = resume_check_hook(package, "phase5", record)
                if expected_error is None:
                    await check({"judge_dir": judge_dir, "html_url": url})
                    assert record["resume"]["status"] == "resumed"
                else:
                    with pytest.raises(StartFailed, match=expected_error) as raised:
                        await check({"judge_dir": judge_dir, "html_url": url})
                    assert raised.value.stage == "resume"
                    assert record["resume"]["status"] == "failed"
                    assert expected_error in record["resume"]["error"]
        finally:
            try:
                if (judge_dir / ".browser_port").exists():
                    port = int((judge_dir / ".browser_port").read_text())
                    async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
                        await client.post(f"http://127.0.0.1:{port}", json={"cmd": "close", "args": []})
                await asyncio.wait_for(proc.communicate(), 30)
            except Exception:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
            await asyncio.to_thread(server.shutdown)
            server.server_close()
            thread.join(5)

    asyncio.run(scenario())

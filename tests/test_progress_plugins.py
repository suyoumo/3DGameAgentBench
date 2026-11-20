import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.services import progress_build as build, scene_progress
from app.services.progress_contract import ProgressPlan
from app.services.progress_plugin import install_plugin, package_controls
from app.services.progress_validation import validate_controls
from app.services.scene_harness import digest_files, write_json


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    root = tmp_path / "game"
    root.mkdir()
    (root / "index.html").write_text('''<html><body>counter<script>
window.game={phase:0,x:0};addEventListener('keydown',e=>{if(e.key==='d')game.x++});
/*bridge*/</script></body></html>''', encoding="utf-8")
    control = {"id": "phase5", "goal": "Go to phase 5", "changes": ["phase"], "source_evidence": ["index.html game.phase"],
        "boot_js": "!!window.progress", "prepare_js": "window.progress.jump()", "ready_js": "game.phase===5",
        "observe_js": "({...game})", "stable_js": "game.phase===5", "smoke_actions": [{"kind": "press", "key": "d"}],
        "input_check_js": "(before,after)=>after.x>before.x"}
    raw = {"summary": "native counter", "native_boot_js": "!!window.game", "passive_observe_js": "({...game})",
        "insertions": [{"path": "index.html", "before": "/*bridge*/", "code": "window.progress={jump:()=>{game.phase=5}};", "rationale": "lazy progress only"}],
        "controls": [control]}
    yield root, raw
    scene_progress.sessions.clear()


def make_job(root, **kwargs):
    return build.create_job(build.BuildRequest(root=str(root), targets=[{"id": "phase5", "description": "phase5"}], **kwargs))


def test_rubric_free_contract_and_v2_overlay(fixture):
    root, raw = fixture
    plan = ProgressPlan.model_validate(raw)
    plan.check_targets([{"id": "phase5"}])
    with pytest.raises(ValueError):
        plan.check_targets([{"id": "unknown"}])
    before = digest_files(root)
    package = package_controls(root, "index.html", plan, ["phase5"])
    first = install_plugin(root, package)
    assert first == install_plugin(root, package)
    assert first["index.html"].count(b"window.progress=") == 1
    assert digest_files(root) == before
    session = scene_progress.create_package_session(root, package, "phase5", "http://localhost")
    _, html = scene_progress.preview_file(session["id"], "index.html")
    assert '"resume": "null"' in html
    session = scene_progress.create_package_session(root, package, "phase5", "http://localhost", "uninstall")
    assert scene_progress.preview_file(session["id"], "index.html")[1] == (root / "index.html").read_bytes()
    with pytest.raises(ValueError):
        scene_progress.create_package_session(root, package, "bad", "http://localhost")


def test_browser_controls_lifecycle_input_and_failure_isolation(fixture):
    root, raw = fixture
    raw["controls"] += [{**raw["controls"][0], "id": "bad", "ready_js": "false"},
                        {**raw["controls"][0], "id": "second"}]
    job = make_job(root)
    work = build.job_path(job)
    before = digest_files(root)
    result = asyncio.run(validate_controls(work, ProgressPlan.model_validate(raw), "index.html"))
    assert [c["status"] for c in result] == ["validated", "failed", "validated"]
    assert build.read(work / "lifecycle.json")["validated"]
    assert digest_files(root) == before
    assert all((work / c["video"]).is_file() for c in result)
    assert result[0]["input_validated"] and result[0]["arrival"]["ready"]


@pytest.mark.parametrize("progress_harness", [
    "codex+gpt-5.6-sol", "codex+gpt-6.1-sol@xhigh", "deepseek-api+MiniMax-M3.1-Flash",
])
def test_standalone_build_api_no_scoring_and_tampering(fixture, progress_harness):
    root, raw = fixture
    calls = []
    async def model(work, prompt, name, harness, timeout):
        calls.append((name, harness))
        request = build.read(work / "request.json")
        assert "criteria" not in request and "judge_harness" not in request
        return raw if name == "build" else {"approved": True, "issues": []}
    async def validator(work, plan, entry):
        rows = [{"id": "phase5", "status": "validated", "errors": [], "events": [
            {"stage": "arrived", "state": {"phase": 5}, "screenshot": "screenshots/test.png"}]}]
        write_json(work / "runtime.json", rows)
        return rows
    job = make_job(root, progress_harness=progress_harness)
    asyncio.run(build.run_job(job, model_call=model, validator=validator))
    assert calls == [("build", progress_harness), ("review", progress_harness)]
    assert build.read(build.job_path(job) / "request.json")["progress_harness"] == progress_harness
    assert build.read(build.job_path(job) / "status.json")["state"] == "validated"
    client = TestClient(app)
    assert client.get(f"/api/progress-plugins/{job}").json()["state"] == "validated"
    catalog = client.get(f"/api/progress-plugins/{job}/catalog").json()
    assert catalog["attempts"][0]["independent"]
    assert client.post(f"/api/progress-plugins/{job}/session", json={"attempt": "attempt-1", "scenario_id": "phase5"}).status_code == 200
    assert client.get(f"/api/progress-plugins/{job}/evidence/attempt-1/source/index.html").status_code == 404
    work, package = build.artifact(job, "attempt-1")
    raw["summary"] = "tampered"
    write_json(work / "plan.json", raw)
    with pytest.raises(ValueError, match="审查记录"):
        build.artifact(job, "attempt-1")


def test_partial_success_kept_when_repair_fails(fixture):
    root, raw = fixture
    raw["controls"].append({**raw["controls"][0], "id": "bad"})
    job = build.create_job(build.BuildRequest(root=str(root), attempts=2, targets=[
        {"id": "phase5", "description": "phase5"}, {"id": "bad", "description": "bad"}]))
    async def model(work, prompt, name, harness, timeout):
        if work.name == "attempt-2":
            assert build.read(work / "request.json")["previous"]["controls"][1]["status"] == "failed"
            raise ValueError("model unavailable")
        return raw if name == "build" else {"approved": True}
    async def validator(work, plan, entry):
        return [{"id": "phase5", "status": "validated"}, {"id": "bad", "status": "failed"}]
    asyncio.run(build.run_job(job, model_call=model, validator=validator))
    assert build.read(build.job_path(job) / "status.json")["state"] == "partial"
    assert build.artifact(job, "attempt-1")[1]["validated_controls"] == ["phase5"]


def test_invalid_source_rejected(fixture):
    root, _ = fixture
    with pytest.raises(ValueError):
        make_job(root, entry="../outside.html")


@pytest.mark.parametrize("progress_harness", [
    "missing", "unknown+model", "codex+unknown-model", "codex+",
    "qwencli+qwen3.7-plus", "deepseek-api", "deepseek-api+", "deepseek-api+ \t",
])
def test_invalid_harness_rejected_before_snapshot(fixture, progress_harness):
    root, _ = fixture
    with pytest.raises(ValueError, match="harness"):
        make_job(root, progress_harness=progress_harness)
    assert not (settings.data_dir / "progress-plugins").exists()


def test_preview_iframe_handoff_uses_real_pointer_lock(fixture):
    from playwright.sync_api import sync_playwright
    from app.config import browser_launch_args
    root, raw = fixture
    (root / "index.html").write_text('''<html><body><canvas id="game-canvas"></canvas><script>
window.game={phase:0,x:0,mode:'menu'};
document.addEventListener('pointerlockchange',()=>game.mode=document.pointerLockElement?'playing':'paused');
addEventListener('keydown',e=>{if(e.key==='d'&&document.pointerLockElement)game.x++});
/*bridge*/</script></body></html>''', encoding="utf-8")
    control = raw["controls"][0]
    control.update(resume_js="document.querySelector('canvas').requestPointerLock()",
        running_js="game.mode==='playing'", pointer_lock_selector="#game-canvas")
    package = package_controls(root, "index.html", ProgressPlan.model_validate(raw), ["phase5"])
    session = scene_progress.create_package_session(root, package, "phase5", "http://localhost")
    _, child = scene_progress.preview_file(session["id"], "index.html")
    parent = '''<script>window.messages=[];addEventListener('message',e=>messages.push(e.data))</script>
    <iframe id="game" sandbox="allow-scripts allow-pointer-lock" src="http://127.0.0.1/game" style="width:800px;height:500px"></iframe>'''
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False, args=browser_launch_args())
        try:
            page = browser.new_page()
            page.route("http://localhost/**", lambda route: route.fulfill(body=parent, content_type="text/html"))
            page.route("http://127.0.0.1/**", lambda route: route.fulfill(body=child, content_type="text/html"))
            page.goto("http://localhost/")
            page.wait_for_function("messages.some(m=>m.status==='ready')")
            page.bring_to_front()
            page.locator("#game").focus()
            page.frames[1].evaluate("window.focus()")
            page.frame_locator("#game").locator("#arena-progress-resume").click()
            page.wait_for_function("messages.some(m=>['playing','handoff_error'].includes(m.status))", timeout=10000)
            error = page.evaluate("messages.find(m=>m.status==='handoff_error')?.error || null")
            assert error is None, error
            page.wait_for_function("messages.some(m=>m.status==='playing')")
            game = page.frames[1]
            assert game.evaluate("!!document.pointerLockElement")
            page.keyboard.press("d")
            assert game.evaluate("game.x") == 1
            game.evaluate("document.exitPointerLock()")
            game.wait_for_function("game.mode==='paused'")
        finally:
            browser.close()

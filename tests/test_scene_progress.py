import hashlib
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.database import get_db
from app.main import app, preview_app
from app.services import scene_progress as progress
from app.services.folder_eval import snapshot, web_files
from app.services.scene_harness import Plan, apply_insertions, digest_files, write_json


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "sandbox_dir", tmp_path)
    work = tmp_path / "task/judge_run/scene-attempts/attempt-1-12345678"
    source = work / "source"
    source.mkdir(parents=True)
    (source / "index.html").write_text('<html><script>let n=0;addEventListener("keydown",e=>{if(e.key==="d")n++});/*bridge*/</script></html>')
    raw = {"summary": "counter fixture", "insertions": [{"path": "index.html", "before": "/*bridge*/",
            "code": "window.__evalHarness={prepare:()=>{n=5},read:()=>({n})};", "rationale": "precondition"}],
           "scenarios": [{"id": "counter", "criterion_id": "C1", "goal": "Ready to move",
             "tests": "movement", "forbidden": ["set tested outcome"], "source_evidence": ["index.html"],
             "boot_js": "!!window.__evalHarness", "prepare_js": "window.__evalHarness.prepare()",
             "ready_js": "window.__evalHarness.read().n===5", "observe_js": "window.__evalHarness.read()",
             "actions": [{"kind": "press", "key": "d"}]}]}
    plan = Plan.model_validate(raw)
    request = {"entry": "index.html", "criteria": [{"id": "C1", "description": "Can move"}]}
    write_json(work / "request.json", request)
    write_json(work / "plan.json", plan.model_dump())
    write_json(work / "review.json", {"approved": True})
    write_json(work / "review-request.json", {"prompt": json.dumps({"request.json": request, "plan.json": plan.model_dump()})})
    snapshot(source, web_files(source), work / "game")
    write_json(work / "interventions.json", apply_insertions(work / "game", plan))
    write_json(work / "runtime.json", [{"id": "counter", "preparation": {"validated": True}, "errors": [],
              "events": [{"stage": "prepared", "state": {"n": 5}, "screenshot": "screenshots/ready.png"}]}])
    write_json(work / "invalid.json", {"error": "another scenario failed; no score"})
    run = SimpleNamespace(id="run", task_id="task", metrics_json={"scene_harness": True})
    yield work, run
    progress.sessions.clear()


def test_diagnostic_catalog_and_readonly_session(prepared):
    work, run = prepared
    initial = digest_files(work)
    catalog = progress.progress_catalog("task", run)
    assert len(catalog["attempts"]) == 1
    assert not catalog["attempts"][0]["accepted"]
    assert catalog["attempts"][0]["scenes"][0]["prepared_state"] == {"n": 5}
    session = progress.create_session("task", run, work.name, "counter", "http://localhost:8400")
    path, html = progress.preview_file(session["id"], "index.html")
    assert path == work / "source/index.html"
    assert session["token"] in html and 'const before = JSON.parse' in html
    assert digest_files(work) == initial
    assert run.metrics_json == {"scene_harness": True}
    with pytest.raises(ValueError):
        progress.preview_file(session["id"], "../../request.json")
    with pytest.raises(ValueError):
        progress.create_session("task", run, work.name, "unknown", "http://localhost")
    progress.sessions[session["id"]]["created"] -= progress.TTL + 1
    with pytest.raises(ValueError, match="过期"):
        progress.preview_file(session["id"], "index.html")


def test_rejected_or_tampered_plan_not_executable(prepared):
    work, run = prepared
    write_json(work / "review.json", {"approved": False})
    assert progress.progress_catalog("task", run) == {"attempts": []}
    write_json(work / "review.json", {"approved": True})
    plan = progress.read_json(work / "plan.json")
    plan["scenarios"][0]["prepare_js"] = "document.body.remove()"
    write_json(work / "plan.json", plan)
    assert progress.progress_catalog("task", run) == {"attempts": []}


def test_changed_game_refused(prepared):
    work, run = prepared
    (work / "game/index.html").write_text("changed")
    with pytest.raises(ValueError, match="已变更"):
        progress.create_session("task", run, work.name, "counter", "http://localhost")


def test_plugin_package_roundtrip_version_binding_and_no_disk_changes(prepared):
    from app.services.progress_plugin import install_plugin
    work, run = prepared
    original = digest_files(work)
    package = json.loads(json.dumps(progress.export_plugin("task", run, work.name)))
    assert package["format"] == "arena-progress-plugin/v1"
    assert package["validated_scenarios"] == ["counter"]
    first = install_plugin(work / "source", package)
    assert first == install_plugin(work / "source", package)
    assert first["index.html"].count(b"window.__evalHarness=") == 1
    assert first["index.html"] == (work / "game/index.html").read_bytes()
    assert digest_files(work) == original
    changed = {**package, "entry": "elsewhere.html"}
    with pytest.raises(ValueError, match="完整性"):
        install_plugin(work / "source", changed)
    (work / "source/index.html").write_text("new version")
    with pytest.raises(ValueError, match="版本"):
        install_plugin(work / "source", package)


def test_uninstall_serves_exact_original_and_reapply_is_repeatable(prepared):
    work, run = prepared
    original = digest_files(work)
    ids = []
    for mode in ["install", "jump", "uninstall", "install", "uninstall"]:
        session = progress.create_session("task", run, work.name, "counter", "http://localhost", mode)
        ids.append(session["plugin_id"])
        path, body = progress.preview_file(session["id"], "index.html")
        assert path == work / "source/index.html"
        if mode == "uninstall":
            assert body == path.read_bytes()
            assert b"__evalHarness" not in body and b"arena-progress-state" not in body
        else:
            assert body.count("window.__evalHarness=") == 1
            assert f'"auto_prepare": {str(mode == "jump").lower()}' in body
    assert len(set(ids)) == 1
    assert digest_files(work) == original


def test_preview_checks_external_module_and_applies_overlay(prepared):
    from app.services.progress_plugin import package_plugin, install_plugin
    work, run = prepared
    module = work / "source/game.js"
    module.write_text("let m=0;/*module*/")
    plan = Plan.model_validate(progress.read_json(work / "plan.json"))
    plan.insertions[0].path = "game.js"
    plan.insertions[0].before = "/*module*/"
    package = package_plugin(work / "source", "index.html", plan, ["counter"])
    progress.sessions["module-test"] = {"root": (work / "source").resolve(),
        "entry": (work / "source/index.html").resolve(), "created": progress.time.monotonic(),
        "source_sha256": package["source_sha256"], "overlay": install_plugin(work / "source", package),
        "mode": "install"}
    _, body = progress.preview_file("module-test", "game.js")
    assert b"__evalHarness" in body and "__evalHarness" not in module.read_text()
    module.write_text("changed module")
    with pytest.raises(ValueError, match="source changed"):
        progress.preview_file("module-test", "game.js")


def test_browser_install_is_passive_uninstall_resets_and_reapply_works(prepared):
    from playwright.sync_api import sync_playwright
    from app.config import browser_launch_args
    work, run = prepared
    original = digest_files(work)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=browser_launch_args())
        try:
            page = browser.new_page()
            page.add_init_script("window.notices=[]; addEventListener('message',e=>{if(e.data.type==='arena-progress-state')notices.push(e.data)})")
            for mode in ["install", "jump", "uninstall", "install", "jump", "uninstall"]:
                session = progress.create_session("task", run, work.name, "counter", "http://plugin.test", mode)
                _, body = progress.preview_file(session["id"], "index.html")
                page.route("http://plugin.test/**", lambda route: route.fulfill(body=body, content_type="text/html"))
                page.goto("http://plugin.test" + session["path"])
                if mode != "uninstall":
                    page.wait_for_function("window.notices.length>0")
                    assert page.evaluate("notices[0].status") == ("ready" if mode == "jump" else "installed")
                assert page.evaluate("n") == (5 if mode == "jump" else 0)
                assert page.evaluate("!!window.__evalHarness") == (mode != "uninstall")
                page.keyboard.press("d")
                assert page.evaluate("n") == (6 if mode == "jump" else 1)
                page.unroute("http://plugin.test/**")
        finally:
            browser.close()
    assert digest_files(work) == original


def test_accepted_legacy_audit_uses_exact_result_hashes(prepared):
    work, run = prepared
    run.metrics_json["scene_evidence"] = {"directory": work.name,
        "plan_sha256": hashlib.sha256((work / "plan.json").read_bytes()).hexdigest()}
    write_json(work / "result.json", {"source_sha256": digest_files(work / "source"),
                                     "game_sha256": digest_files(work / "game")})
    audit = progress.read_json(work / "interventions.json")
    audit[0]["before_sha256"] = "legacy newline-normalized hash"
    write_json(work / "interventions.json", audit)
    assert progress.create_session("task", run, work.name, "counter", "http://localhost")["id"]
    (work / "game/index.html").write_text("changed")
    with pytest.raises(ValueError, match="已变更"):
        progress.create_session("task", run, work.name, "counter", "http://localhost")


def test_routes_are_preview_only_and_never_update_db(prepared):
    work, run = prepared
    class DB:
        async def get(self, model, key):
            return run if key == "run" else None
    async def db():
        yield DB()
    app.dependency_overrides[get_db] = db
    try:
        client, preview = TestClient(app), TestClient(preview_app)
        url = "/api/eval/task/runs/run/scene-progress"
        assert len(client.get(url).json()["attempts"]) == 1
        assert client.post(url, json={"attempt": "../escape", "scenario_id": "counter"}).status_code == 422
        response = client.post(url, json={"attempt": work.name, "scenario_id": "counter"})
        assert response.status_code == 200
        session = response.json()
        assert client.get(session["path"]).status_code == 404
        html = preview.get(session["path"])
        assert html.status_code == 200 and html.headers["cache-control"] == "no-store"
        package = client.get(url + "/plugin/" + work.name)
        assert package.status_code == 200 and "attachment" in package.headers["content-disposition"]
        assert package.json()["plugin_id"] == session["plugin_id"]
        clean = client.post(url, json={"attempt": work.name, "scenario_id": "counter", "mode": "uninstall"})
        assert preview.get(clean.json()["path"]).content == (work / "source/index.html").read_bytes()
        assert client.post(url, json={"attempt": work.name, "scenario_id": "counter", "mode": "bad"}).status_code == 422
        assert client.delete("/api/scene-progress/" + session["id"]).status_code == 200
        assert preview.get(session["path"]).status_code == 404
    finally:
        app.dependency_overrides.pop(get_db, None)

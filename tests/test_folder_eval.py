"""Folder import tests never execute a paid model or touch the production DB."""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database import Base, get_db
from app.main import app, preview_app
from app.routers import folder_eval_router
from app.services import orchestrator
from app.services.deprecated import judge as legacy_judge
from app.services.folder_eval import entry_path, scan_folder, web_files


@pytest.fixture
def built(tmp_path):
    root = tmp_path / "built"
    entry = root / "游戏 #1" / "model" / "rounds" / "cp1" / "index.html"
    entry.parent.mkdir(parents=True)
    entry.write_text('<script src="../../../assets/game.js"></script>', encoding="utf-8")
    assets = root / "游戏 #1" / "assets"
    assets.mkdir()
    (assets / "game.js").write_text("window.loaded = true", encoding="utf-8")
    (entry.parent / "standalone.html").write_text("alternate", encoding="utf-8")
    (root / ".env").write_text("SECRET=must-not-copy", encoding="utf-8")
    (root / "archive.zip").write_bytes(b"not a web asset")
    return root, entry.relative_to(root).as_posix()


@pytest.fixture
def client(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async def setup():
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    asyncio.run(setup())
    async def db():
        async with factory() as session:
            yield session
    seen = []
    async def judge(**kwargs):
        seen.append(kwargs)
        return [{"criterion_id": c["id"], "passed": True, "evidence_type": "interaction",
                 "judge_reasoning": "Mocked runtime evidence"} for c in kwargs["criteria"]]
    async def background(task_id, *, allow_legacy=False):
        await orchestrator.run_rejudge(task_id, factory, allow_legacy=allow_legacy)
    monkeypatch.setattr(settings, "sandbox_dir", tmp_path / "sandbox")
    monkeypatch.setattr(legacy_judge, "judge_run", judge)
    async def no_generation(*args, **kwargs):
        pytest.fail("Folder evaluation must never generate games")
    monkeypatch.setattr(orchestrator, "execute_harness", no_generation)
    monkeypatch.setattr(folder_eval_router, "_rejudge_in_background", background)
    monkeypatch.setattr(folder_eval_router, "async_session", factory)
    monkeypatch.setattr("app.routers.eval_router._rejudge_in_background", background)
    app.dependency_overrides[get_db] = db
    try:
        with TestClient(preview_app) as preview:
            yield TestClient(app), preview, seen
    finally:
        app.dependency_overrides.pop(get_db, None)
        asyncio.run(engine.dispose())


def payload(built):
    root, entry = built
    return {"root": str(root), "entries": [entry],
            "criteria": [{"id": "C1", "description": "Player can move", "check_type": "interaction"}]}


@pytest.mark.parametrize("relative", [False, True])
def test_web_files_preserves_root_path_form_and_excludes_symlinks(tmp_path, monkeypatch, relative):
    root = tmp_path / "source"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text('<script src="assets/game.js"></script>')
    (root / "assets/game.js").write_text("window.loaded = true")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.js").write_text("outside source")
    (root / "linked.js").symlink_to(outside / "secret.js")
    (root / "linked-directory").symlink_to(outside, target_is_directory=True)
    (root / "linked-local.js").symlink_to(root / "assets/game.js")
    monkeypatch.chdir(tmp_path)
    if relative:
        root = Path("source")
    assert web_files(root) == [root / "index.html", root / "assets/game.js"]


@pytest.mark.parametrize("explicit", [False, True])
def test_decomposition_option_requires_prompt_and_freezes_before_judging(client, built, monkeypatch, explicit):
    from test_rubric_specification import specification, parent_criteria
    api, _, _ = client
    body = {**payload(built), "decompose_rubrics": True}
    judge_harness = "codex+gpt-6.1-sol" if explicit else "codex+gpt-6-astra"
    progress_harness = "codex+gpt-5.6-sol" if explicit else judge_harness
    if explicit:
        body.update(judge_harness=judge_harness, progress_harness=progress_harness)
    assert api.post("/api/folder-eval", json=body).status_code == 400
    artifact = specification()
    body.update(prompt=artifact["input"]["task_prompt"], criteria=parent_criteria(artifact),
                checkpoint=artifact["input"]["checkpoint"])
    observed = []
    async def decompose(request, destination, **kwargs):
        assert request["rubrics"] == artifact["input"]["rubrics"]
        assert kwargs["harness_id"] == judge_harness
        return artifact
    async def judge(task_id):
        async with folder_eval_router.async_session() as db:
            task = await db.get(folder_eval_router.EvalTask, task_id)
            observed.append(task.rubric_specification_json)
            assert task.judge_harness == judge_harness
            assert task.progress_harness == progress_harness
    monkeypatch.setattr(folder_eval_router, "decompose_rubrics", decompose)
    monkeypatch.setattr(folder_eval_router, "_rejudge_in_background", judge)
    assert api.post("/api/folder-eval", json=body).status_code == 200
    assert observed == [artifact]
    async def fail(*args, **kwargs):
        raise ValueError("semantic review rejected")
    monkeypatch.setattr(folder_eval_router, "decompose_rubrics", fail)
    response = api.post("/api/folder-eval", json=body)
    task = api.get(f"/api/eval/{response.json()['id']}").json()
    assert task["status"] == "failed"
    assert len(observed) == 1


@pytest.mark.parametrize("harness", ["codex+gpt-6.1-sol@xhigh", "codex+gpt-6.1-terra@xhigh"])
@pytest.mark.parametrize("explicit_progress", [False, True])
def test_scene_xhigh_selector_preserves_explicit_progress(client, built, explicit_progress, harness, monkeypatch):
    from test_rubric_specification import specification, parent_criteria

    api, _, _ = client
    monkeypatch.setattr(folder_eval_router, "_rejudge_in_background", AsyncMock())
    artifact = specification()
    body = {**payload(built), "scoring_mode": "scene_harness", "judge_harness": harness,
            "rubric_specification": artifact, "prompt": artifact["input"]["task_prompt"],
            "criteria": parent_criteria(artifact)}
    if explicit_progress:
        body["progress_harness"] = harness
    response = api.post("/api/folder-eval", json=body)
    assert response.status_code == 200, response.text
    saved = api.get(f"/api/eval/{response.json()['id']}").json()
    assert saved["judge_harness"] == harness
    assert saved["progress_harness"] == (harness if explicit_progress else harness.removesuffix("@xhigh"))


def test_scan_prefers_index_and_reports_invalid_root(client, built):
    api, _, _ = client
    root, entry = built
    result = api.post("/api/folder-eval/scan", json={"root": str(root)})
    assert result.status_code == 200
    assert result.json()["entries"] == [entry]
    assert api.post("/api/folder-eval/scan", json={"root": str(root / 'missing')}).status_code == 400
    assert api.post("/api/folder-eval/scan", json={"root": "."}).status_code == 400


def test_import_judges_snapshot_with_nested_assets_and_no_generation(client, built):
    api, preview, seen = client
    body = payload(built)
    body["scoring_mode"] = "legacy"
    body["criteria"][0]["assertions"] = [{"id": "assertion-preserved"}]
    response = api.post("/api/folder-eval", json=body)
    assert response.status_code == 200, response.text
    task_id = response.json()["id"]
    task = api.get(f"/api/eval/{task_id}").json()
    assert task["status"] == "completed"
    run = task["runs"][0]
    assert run["score"] == 1
    assert run["imported"] is True
    assert run["entry_path"] == built[1]
    assert len(seen) == 1
    assert task["record_video"] is True
    assert seen[0]["record_video"] is True
    assert seen[0]["criteria"][0]["assertions"] == [{"id": "assertion-preserved"}]
    assert seen[0]["html_url"].endswith(quote(built[1], safe="/"))
    prefix = f"/sandbox/{task_id}/{run['id']}/"
    assert preview.get(prefix + quote(built[1], safe="/")).status_code == 200
    asset = "游戏 #1/assets/game.js"
    assert preview.get(prefix + quote(asset, safe="/")).text == "window.loaded = true"
    snapshot = settings.sandbox_dir / task_id / run["id"]
    assert not (snapshot / ".env").exists()
    assert not (snapshot / "archive.zip").exists()
    (snapshot / asset).write_text("changed snapshot", encoding="utf-8")
    assert (built[0] / asset).read_text(encoding="utf-8") == "window.loaded = true"
    assert api.post(f"/api/eval/{task_id}/runs/{run['id']}/continue").status_code == 409


def test_video_can_be_disabled_and_is_passed_to_judge(client, built):
    api, _, seen = client
    task = api.post("/api/folder-eval", json={**payload(built), "record_video": False,
                                             "scoring_mode": "legacy"}).json()
    assert task["record_video"] is False
    assert seen[0]["record_video"] is False
    assert api.get(f"/api/eval/{task['id']}").json()["record_video"] is False


@pytest.mark.parametrize("entries", [["../index.html"], ["/index.html"], ["missing.html"], []])
def test_reject_invalid_selection(client, built, entries):
    api, _, seen = client
    body = {**payload(built), "entries": entries, "scoring_mode": "scene_harness"}
    assert api.post("/api/folder-eval", json=body).status_code in (400, 422)
    assert not seen


def test_criteria_required_unique_and_nonempty(client, built):
    api, _, _ = client
    body = {**payload(built), "scoring_mode": "scene_harness"}
    for criteria in ([], [body["criteria"][0]] * 2, [{"id": "C1", "description": " "}]):
        assert api.post("/api/folder-eval", json={**body, "criteria": criteria}).status_code in (400, 422)


def test_reject_source_that_contains_snapshot_directory(client, built, monkeypatch):
    api, _, _ = client
    monkeypatch.setattr(settings, "sandbox_dir", built[0] / "snapshots")
    response = api.post("/api/folder-eval", json={**payload(built), "scoring_mode": "scene_harness"})
    assert response.status_code == 400 and "sandbox" in response.json()["detail"]


def test_copy_failure_rolls_back_task(client, built, monkeypatch):
    api, _, _ = client
    def fail(*args):
        raise OSError("disk full")
    monkeypatch.setattr(folder_eval_router, "snapshot", fail)
    with pytest.raises(OSError, match="disk full"):
        api.post("/api/folder-eval", json={**payload(built), "scoring_mode": "scene_harness"})
    assert api.get("/api/eval").json() == []


def test_legacy_entry_path():
    assert entry_path("/another-machine/run/index.html", Path("sandbox/task/run")) == "index.html"


@pytest.mark.parametrize("progress_harness", [None, "codex+gpt-5.6-terra"])
def test_scene_invalid_rejudge_preserves_rows_score_status_and_evidence(client, built, monkeypatch, progress_harness):
    from app.services.scene_harness import InvalidAttempt
    api, _, _ = client
    async def valid(**kwargs):
        assert kwargs["progress_harness"] == progress_harness
        assert kwargs["harness_id"] == "codex+gpt-5.6-sol"
        return ([{"criterion_id": "C1", "passed": True, "evidence_type": "scene_harness",
                  "scene_status": "PASS", "diagnostics": [], "judge_reasoning": "Observed movement"}],
                {"directory": "accepted", "attempt": 1, "plan_sha256": "a" * 64})
    monkeypatch.setattr("app.services.scene_evaluation.evaluate_scenes", valid)
    created = api.post("/api/folder-eval", json={**payload(built), "scene_harness": True,
                                               "progress_harness": progress_harness,
                                               "judge_harness": "codex+gpt-5.6-sol"})
    assert created.status_code == 200
    task_id = created.json()["id"]
    before = api.get(f"/api/eval/{task_id}").json()
    assert created.json()["progress_harness"] == before["progress_harness"] == progress_harness
    assert before["status"] == "completed" and before["runs"][0]["score"] == 1
    monkeypatch.setattr("app.services.scene_evidence.scene_evidence",
                        lambda _task, run, *_: {"recording": {}, "metrics": run.metrics_json})
    evidence_url = f"/api/eval/{task_id}/runs/{before['runs'][0]['id']}/replay-evidence"
    previous_evidence = api.get(evidence_url).json()
    async def invalid(**kwargs):
        assert kwargs["progress_harness"] == progress_harness
        assert kwargs["harness_id"] == "codex+gpt-5.6-sol"
        raise InvalidAttempt("LLM setup code is wrong")
    monkeypatch.setattr("app.services.scene_evaluation.evaluate_scenes", invalid)
    assert api.post(f"/api/eval/{task_id}/rejudge").status_code == 200
    after = api.get(f"/api/eval/{task_id}").json()
    assert after == before
    assert api.get(evidence_url).json() == previous_evidence


def test_scene_mode_rejects_unsupported_judge(client, built):
    api, _, _ = client
    assert api.post("/api/folder-eval", json={**payload(built), "scene_harness": True,
        "judge_harness": "qwencli+qwen3.7-plus"}).status_code == 400


def frozen_payload(built):
    from test_rubric_specification import specification, parent_criteria
    spec = specification()
    return {**payload(built), "criteria": parent_criteria(spec), "prompt": spec["input"]["task_prompt"],
            "scene_harness": True, "judge_harness": "codex+gpt-6-astra",
            "progress_harness": "codex+gpt-6-astra", "rubric_specification": spec}


@pytest.mark.parametrize("problem", ["wrong_checkout", "unrestarted", "editable_dependency", "judge_override"])
def test_bound_arena_rejects_mismatch_before_creating_task(client, built, monkeypatch, problem):
    from app.services import trajectory_evaluator as identity

    api, _, _ = client
    loaded = identity.LOADED_EVALUATOR_SHA256
    body = {**frozen_payload(built), "scoring_mode": "scene_harness", "evaluator_sha256": loaded}
    if problem == "wrong_checkout":
        body["evaluator_sha256"] = "0" * 64
    elif problem == "unrestarted":
        monkeypatch.setattr(identity, "evaluator_sha256", lambda: "0" * 64)
    elif problem == "editable_dependency":
        from types import SimpleNamespace

        monkeypatch.setattr(identity, "find_spec", lambda _: SimpleNamespace(origin="/old/checkout/__init__.py"))
    else:
        monkeypatch.setenv("ARENA_JUDGE_TRANSPORT", "zcode-agent")
    assert api.get("/api/folder-eval/evaluator").status_code == (200 if problem == "wrong_checkout" else 409)
    response = api.post("/api/folder-eval/bound", json=body)
    assert response.status_code == 409, response.text
    assert api.get("/api/eval").json() == []


@pytest.mark.parametrize("drift_after_dispatch", [False, True])
def test_bound_arena_only_publishes_with_loaded_evaluator(client, built, monkeypatch, drift_after_dispatch):
    from app.services import trajectory_evaluator as identity

    api, _, _ = client
    loaded = identity.LOADED_EVALUATOR_SHA256
    body = {**frozen_payload(built), "scoring_mode": "scene_harness", "evaluator_sha256": loaded}
    for role in ("judge_harness", "progress_harness"):
        body.pop(role)

    async def evaluate(**kwargs):
        assert kwargs["harness_id"] == kwargs["progress_harness"] == "codex+gpt-6.1-terra@xhigh"
        if drift_after_dispatch:
            monkeypatch.setattr(identity, "evaluator_sha256", lambda: "0" * 64)
        return ([{"criterion_id": "r1", "passed": True, "evidence_type": "scene_harness",
                  "scene_status": "PASS", "diagnostics": [{"id": "r1.a1", "status": "PASS"}],
                  "judgments_completed": True, "judge_reasoning": "Observed"}], {"directory": "test"})

    monkeypatch.setattr("app.services.scene_evaluation.evaluate_scenes", evaluate)
    created = api.post("/api/folder-eval/bound", json=body)
    assert created.status_code == 200, created.text
    task = api.get(f"/api/eval/{created.json()['id']}").json()
    run = task["runs"][0]
    assert run["metrics"]["evaluator_sha256"] == loaded
    if drift_after_dispatch:
        assert task["status"] == "unmeasurable"
        assert run["score"] is None and run["judge_results"] == []
        assert "changed since startup" in run["error"]
    else:
        assert task["status"] == "completed"
        assert run["metrics"]["scoring"]["evaluator_sha256"] == loaded
        identity.require_task_evaluator(loaded, {"judge_harness": "codex+gpt-6.1-terra@xhigh"}, task)


def test_frozen_spec_reaches_scene_runner_and_rejudge_with_unknown_coverage(client, built, monkeypatch):
    from app.services.rubric_specification import specification_hash
    api, _, _ = client
    body = frozen_payload(built)
    calls = []
    async def evaluate(**kwargs):
        calls.append(kwargs["rubric_specification"])
        assert kwargs["harness_id"] == kwargs["progress_harness"] == "codex+gpt-6-astra"
        return ([{"criterion_id": "r1", "passed": False, "evidence_type": "undiscover",
                  "scene_status": "UNKNOWN", "diagnostics": [{"id": "r1.a1", "status": "UNKNOWN"}],
                  "judgments_completed": True,
                  "judge_reasoning": "Observation window is unresolved"}],
                {"directory": "accepted", "attempt": 1, "plan_sha256": "a" * 64,
                 "rubric_specification_sha256": specification_hash(kwargs["rubric_specification"])})
    monkeypatch.setattr("app.services.scene_evaluation.evaluate_scenes", evaluate)
    created = api.post("/api/folder-eval", json=body)
    assert created.status_code == 200, created.text
    task_id = created.json()["id"]
    task = api.get(f"/api/eval/{task_id}").json()
    assert task["status"] == "completed"
    assert task["rubric_specification_sha256"] == specification_hash(body["rubric_specification"])
    run = task["runs"][0]
    assert run["score"] == 0 and run["judge_results"][0]["status"] == "unknown"
    assert run["metrics"]["scoring"]["coverage"] == 0
    assert run["metrics"]["scoring"]["score_available"] is True
    assert run["metrics"]["scoring"]["score_exact"] is False
    assert run["metrics"]["scoring"]["score_upper"] == 1
    assert api.post(f"/api/eval/{task_id}/rejudge").status_code == 200
    assert calls == [body["rubric_specification"], body["rubric_specification"]]


def test_first_frozen_scene_failure_terminates_without_game_verdict(client, built, monkeypatch):
    from app.services.scene_harness import InvalidAttempt
    api, _, _ = client
    async def fail(**kwargs):
        raise InvalidAttempt("Adapter exhausted retries")
    monkeypatch.setattr("app.services.scene_evaluation.evaluate_scenes", fail)
    created = api.post("/api/folder-eval", json=frozen_payload(built))
    assert created.status_code == 200
    task = api.get(f"/api/eval/{created.json()['id']}").json()
    assert task["status"] == task["runs"][0]["status"] == "unmeasurable"
    assert task["runs"][0]["judge_results"] == [] and task["runs"][0]["score"] is None
    assert task["runs"][0]["metrics"]["evaluation_attempt"]["status"] == "failed"


@pytest.mark.parametrize("mutation", ["no_scene", "prompt", "weight", "description"])
def test_frozen_input_mismatch_rejected_before_task_creation(client, built, mutation):
    api, _, _ = client
    body = frozen_payload(built)
    if mutation == "no_scene":
        body["scene_harness"] = False
    elif mutation == "prompt":
        body["prompt"] = "different CP"
    else:
        body["criteria"][0][mutation] = 1 if mutation == "weight" else "changed"
    assert api.post("/api/folder-eval", json=body).status_code == 400
    assert api.get("/api/eval").json() == []


@pytest.mark.parametrize("scene_mode,progress_harness", [
    (True, "unknown"), (True, "qwencli+qwen3.7-plus"), (False, "codex+gpt-5.6-terra"),
])
def test_reject_invalid_progress_configuration(client, built, scene_mode, progress_harness):
    api, _, seen = client
    response = api.post("/api/folder-eval", json={**payload(built), "scene_harness": scene_mode,
                        "judge_harness": "codex+gpt-5.6-sol", "progress_harness": progress_harness})
    assert response.status_code == 400
    assert api.get("/api/eval").json() == []
    assert not seen


def test_replay_evidence_lists_legacy_screenshots_and_rejects_fake_replay(client, built):
    api, _, _ = client
    task = api.post("/api/folder-eval", json={**payload(built), "scoring_mode": "legacy"}).json()
    run_id = task["runs"][0]["id"]
    shots = settings.sandbox_dir / task["id"] / f"judge_{run_id}" / "screenshots"
    shots.mkdir(parents=True)
    for name in ("initial.png", "boss_transition.png", "victory.png"):
        (shots / name).write_bytes(b"fixture")
    path = f"/api/eval/{task['id']}/runs/{run_id}"
    response = api.get(path + "/replay-evidence")
    assert response.status_code == 200, response.text
    data = response.json()
    assert not data["recording"]["available"]
    assert len(data["screenshots"]) == 3
    assert all(s["criterion_ids"] == [] and s["association_source"] == "unassigned" for s in data["screenshots"])
    assert data["verdicts"][0]["passed"]
    assert data["video"]["status"] == "missing"
    assert api.post(path + "/replay").status_code == 409
    assert api.get(f"/api/eval/no-such-task/runs/{run_id}/replay-evidence").status_code == 404


def test_judge_environment_preserves_native_path(monkeypatch):
    from app.services.deprecated.judge import _judge_environment
    monkeypatch.setenv("PATH", "original-path")
    assert _judge_environment()["PATH"].split(os.pathsep)[-1] == "original-path"


def test_judge_browser_wrapper(tmp_path):
    from app.services.deprecated.judge import _write_browser_wrapper
    folder = tmp_path / "judge workspace"
    folder.mkdir()
    (folder / "browser_tool.py").write_text("import sys; print(sys.argv[1])", encoding="utf-8")
    command = _write_browser_wrapper(folder, sys.executable, windows=os.name == "nt")
    if os.name == "nt":
        result = subprocess.run(["cmd.exe", "/c", str(folder / "bt.cmd"), "state"],
                                cwd=folder, capture_output=True, text=True)
    else:
        result = subprocess.run([str(folder / command.removeprefix("./")), "state"],
                                cwd=folder, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "state"


def test_folder_frontend_scan_select_submit_and_invalidation():
    """Exercise the actual folder UI in Chromium, mocking only HTTP and navigation."""
    playwright = pytest.importorskip("playwright.sync_api")
    static = Path(__file__).resolve().parents[1] / "app" / "static"
    calls = []
    bootstrap = """
        const API = ''; let judgeLog = {}, modelOutput = {};
        const harnesses = [
            {id: 'codex+gpt-5.6-sol', display_name: 'Sol', binary: 'codex', available: true},
            {id: 'codex+gpt-5.6-terra', display_name: 'Terra', binary: 'codex', available: true},
            {id: 'unavailable', display_name: 'Unavailable', binary: 'codex', available: false},
            {id: 'qwen', display_name: 'Qwen', binary: 'qwen', available: true}
        ];
        function showResults(id) { window.shownTask = id; }
        function subscribeStream(id) { window.subscribedTask = id; }
        function loadTasks() {}
    """
    def respond(route):
        path = route.request.url.split("arena.test", 1)[1].split("?", 1)[0]
        if path == "/api/folder-eval/scan":
            route.fulfill(json={"root": "C:/Games", "entries": ["游戏/model/cp1/index.html", "游戏/model/cp2/index.html"], "resource_bytes": 1024})
        elif path == "/api/folder-eval":
            calls.append(route.request.post_data_json)
            route.fulfill(json={"id": "imported-task"})
        elif path == "/app.js":
            route.fulfill(content_type="application/javascript", body=bootstrap)
        elif path == "/plugin_host.js":
            route.fulfill(content_type="application/javascript", body="")
        elif path == "/":
            route.fulfill(content_type="text/html", body=(static / "index.html").read_text(encoding="utf-8"))
        elif path in ("/folder_eval.js", "/style.css"):
            route.fulfill(content_type="text/css" if path.endswith(".css") else "application/javascript",
                          body=(static / path[1:]).read_text(encoding="utf-8"))
        else:
            route.abort()
    with playwright.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except playwright.Error as error:
            if "Executable doesn't exist" in str(error):
                pytest.skip("Install Playwright Chromium for the folder UI smoke test")
            raise
        try:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("http://arena.test/**", respond)
            page.goto("http://arena.test/")
            page.locator("#folder-eval-panel summary").click()
            page.locator("#folder-root").fill("C:/Games")
            page.locator("#folder-scan").click()
            playwright.expect(page.locator("#folder-entries input")).to_have_count(2)
            playwright.expect(page.locator("#folder-start")).to_be_disabled()
            page.locator("#folder-entries input").first.check()
            page.locator("#folder-criteria").fill("玩家可以移动\n分数增加")
            playwright.expect(page.locator("#folder-record-video")).to_be_checked()
            page.locator("#folder-start").click()
            page.wait_for_function("window.shownTask === 'imported-task'")
            assert calls[0]["entries"] == ["游戏/model/cp1/index.html"]
            assert [c["description"] for c in calls[0]["criteria"]] == ["玩家可以移动", "分数增加"]
            assert "harness_pairs" not in calls[0]
            assert calls[0]["record_video"] is True
            assert calls[0]["progress_harness"] is None
            assert calls[0]["scoring_mode"] == "scene_harness"
            assert calls[0]["judge_harness"] == "codex+gpt-6-astra"
            playwright.expect(page.locator("#folder-progress-harness")).to_be_enabled()
            playwright.expect(page.locator("#folder-progress-harness option")).to_have_count(4)
            playwright.expect(page.locator('#folder-progress-harness option[value="unavailable"]')).to_be_disabled()
            assert page.locator("#folder-progress-harness").input_value() == ""
            page.locator("#folder-progress-harness").select_option("codex+gpt-5.6-terra")
            page.locator("#judge-harness").select_option("codex+gpt-5.6-sol")
            page.locator("#folder-record-video").uncheck()
            page.locator("#folder-start").click()
            page.wait_for_function("!document.querySelector('#folder-start').disabled")
            assert calls[-1]["record_video"] is False
            assert calls[-1]["progress_harness"] == "codex+gpt-5.6-terra"
            assert calls[-1]["judge_harness"] == "codex+gpt-5.6-sol"
            page.locator("#folder-legacy-mode").check()
            page.locator("#folder-start").click()
            page.wait_for_function("!document.querySelector('#folder-start').disabled")
            assert calls[-1]["progress_harness"] is None
            assert calls[-1]["scoring_mode"] == "legacy"
            assert page.evaluate("window.subscribedTask") == "imported-task"
            page.locator("#folder-decompose-rubrics").check()
            playwright.expect(page.locator("#folder-scene-harness")).to_be_disabled()
            page.locator("#folder-cp-prompt").fill("当前轮原始题目")
            page.locator("#folder-checkpoint").fill("3")
            page.locator("#folder-start").click()
            page.wait_for_function("!document.querySelector('#folder-start').disabled")
            assert calls[-1]["decompose_rubrics"] is True
            assert all(key not in calls[-1] for key in ('judge_harness', 'judge_model', 'progress_harness'))
            assert calls[-1]["prompt"] == "当前轮原始题目"
            assert calls[-1]["checkpoint"] == 3
            page.locator("#folder-decompose-rubrics").uncheck()
            playwright.expect(page.locator("#folder-rubric-inputs")).to_be_hidden()
            page.locator("#folder-root").fill("C:/Changed")
            playwright.expect(page.locator("#folder-entries input")).to_have_count(0)
            playwright.expect(page.locator("#folder-start")).to_be_disabled()
            assert errors == []
        finally:
            browser.close()


def test_checkpoint_mode_is_gone(client, built):
    api, _, _ = client
    response = api.post("/api/folder-eval", json={
        **payload(built), "scoring_mode": "checkpoint_judge",
        "checkpoint_bindings": {built[1]: {"job_id": "plugin-job", "attempt_id": "attempt-7"}},
    })
    assert response.status_code == 410
    assert "scene_harness" in response.json()["detail"]
    assert api.get("/api/eval").json() == []


@pytest.mark.parametrize("extra", [{}, {"scene_harness": False}])
def test_folder_eval_without_explicit_mode_fails_closed(client, built, extra):
    api, _, seen = client
    response = api.post("/api/folder-eval", json={**payload(built), **extra})
    assert response.status_code == 400
    assert "scoring_mode=legacy" in response.json()["detail"]
    assert not seen
    assert api.get("/api/eval").json() == []


def test_legacy_folder_rejudge_requires_fresh_opt_in(client, built):
    api, _, seen = client
    response = api.post("/api/folder-eval", json={**payload(built), "scoring_mode": "legacy"})
    assert response.status_code == 200
    assert response.json()["runs"][0]["metrics"]["scoring_mode"] == "legacy"
    assert len(seen) == 1
    task_url = f"/api/eval/{response.json()['id']}"
    before = api.get(task_url).json()
    refused = api.post(task_url + "/rejudge")
    assert refused.status_code == 409 and "scoring_mode=legacy" in refused.json()["detail"]
    assert api.get(task_url).json() == before
    assert len(seen) == 1
    assert api.post(task_url + "/rejudge?scoring_mode=legacy").status_code == 200
    assert len(seen) == 2


@pytest.mark.parametrize(("path", "source"), [
    ("/api/eval", {"prompt": "Build a game"}),
    ("/api/suites/run", {"suite_id": "fixture"}),
])
def test_generate_and_judge_routes_require_explicit_legacy(client, monkeypatch, path, source):
    api, _, _ = client
    body = {**source, "harness_pairs": [{"harness_id": "kimi+kimi-k3", "display_name": "Fixture"}]}
    monkeypatch.setattr("app.routers.suite_router.get_suite", lambda _: {
        "name": "Fixture", "prompts": [{"id": "p1"}],
    })
    monkeypatch.setattr("app.routers.suite_router.build_prompt_with_assets", lambda *_: "Build a game")
    scheduled = []

    async def record(*args, **kwargs):
        scheduled.append(kwargs["allow_legacy"])

    monkeypatch.setattr("app.routers.suite_router._run_suite_batch", record)
    monkeypatch.setattr("app.routers.eval_router._run_in_background", record)
    refused = api.post(path, json=body)
    assert refused.status_code == 400 and "scoring_mode=legacy" in refused.json()["detail"]
    assert api.get("/api/eval").json() == [] and not scheduled
    accepted = api.post(path, json={**body, "scoring_mode": "legacy"})
    assert accepted.status_code == 200, accepted.text
    task_id = accepted.json()["id"] if path == "/api/eval" else accepted.json()["task_ids"][0]
    assert api.get(f"/api/eval/{task_id}").json()["runs"][0]["metrics"]["scoring_mode"] == "legacy"
    assert scheduled == [True]


def test_combined_runner_refuses_without_opt_in_before_opening_database():
    def unexpected():
        pytest.fail("Must refuse before touching the database")

    with pytest.raises(ValueError, match="scoring_mode=legacy"):
        asyncio.run(orchestrator.run_evaluation("task", unexpected))


def test_normal_application_import_does_not_load_legacy_judge():
    subprocess.run([sys.executable, "-c", """
import sys
from app.main import app
from app.services import browser_tool, replay_recording, scoring, visual_floor
assert "app.services.deprecated.judge" not in sys.modules
"""], check=True, cwd=Path(__file__).resolve().parents[1])


def test_prompt_only_archive_runner_import_does_not_load_legacy_judge():
    subprocess.run([sys.executable, "-c", """
import sys
from scripts import run_archive_tasks
assert "app.services.deprecated.judge" not in sys.modules
"""], check=True, cwd=Path(__file__).resolve().parents[1])


@pytest.mark.parametrize(("script", "args"), [
    ("run_probe.py", []),
    ("run_experiment.py", ["--suite", "fixture"]),
    ("run_change_experiment.py", ["--suite", "fixture"]),
    ("judge_variance.py", []),
])
def test_historical_probe_cli_requires_legacy_opt_in(script, args):
    result = subprocess.run([sys.executable, f"probe_longhorizon/{script}", *args],
                            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
    assert result.returncode == 2
    assert "the following arguments are required: --allow-legacy-judge" in result.stderr


def test_explicit_scene_mode_does_not_require_legacy_boolean(client, built, monkeypatch):
    api, _, seen = client

    async def evaluate(**kwargs):
        return ([{"criterion_id": "C1", "passed": True, "evidence_type": "scene_harness",
                  "scene_status": "PASS", "diagnostics": [], "judge_reasoning": "Observed"}],
                {"directory": "accepted", "attempt": 1})

    monkeypatch.setattr("app.services.scene_evaluation.evaluate_scenes", evaluate)
    response = api.post("/api/folder-eval", json={**payload(built), "scoring_mode": "scene_harness"})
    assert response.status_code == 200, response.text
    assert response.json()["runs"][0]["metrics"]["scoring_mode"] == "scene_harness"
    assert api.post(f"/api/eval/{response.json()['id']}/rejudge?scoring_mode=legacy").status_code == 409
    assert not seen


@pytest.mark.parametrize("extra", [
    {"scoring_mode": "unknown"},
    {"scoring_mode": "scene_harness", "scene_harness": False},
    {"scoring_mode": "legacy", "scene_harness": True},
    {"scoring_mode": "checkpoint_judge", "scene_harness": True},
    {"checkpoint_bindings": {"other.html": {"job_id": "j", "attempt_id": "a"}}},
])
def test_invalid_scoring_mode_and_binding_combinations_fail_closed(client, built, extra):
    api, _, _ = client
    expected = 410 if extra.get("scoring_mode") == "checkpoint_judge" else 400
    assert api.post("/api/folder-eval", json={**payload(built), **extra}).status_code == expected
    assert api.get("/api/eval").json() == []


def test_checkpoint_mode_is_rejected_before_rubric_processing(client, built):
    api, _, _ = client
    for extra in ({"rubric_specification": {}}, {"decompose_rubrics": True, "prompt": "original prompt"}):
        assert api.post("/api/folder-eval", json={
            **payload(built), "scoring_mode": "checkpoint_judge", **extra,
        }).status_code == 410
    assert api.post("/api/folder-eval", json={
        **payload(built), "scoring_mode": "legacy",
        "checkpoint_bindings": {built[1]: {"job_id": "j", "attempt_id": "a"}},
    }).status_code == 400
    assert api.post("/api/folder-eval", json={
        **payload(built), "scoring_mode": "checkpoint_judge",
        "checkpoint_bindings": {built[1]: {"job_id": "j", "attempt_id": ""}},
    }).status_code == 422
    assert api.get("/api/eval").json() == []


def test_resume_checkpoint_route_is_gone(client, built):
    api, _, _ = client
    task = api.post("/api/folder-eval", json={**payload(built), "scoring_mode": "legacy"}).json()
    response = api.post(f"/api/eval/{task['id']}/resume-checkpoint-evaluation", json={
        "run_id": task["runs"][0]["id"],
    })
    assert response.status_code == 410
    assert "只能查看证据" in response.json()["detail"]


def test_checkpoint_rejudge_is_rejected():
    run = type("ArchivedRun", (), {"metrics_json": {"scoring_mode": "checkpoint_judge"}})()
    with pytest.raises(ValueError, match="cannot be rejudged"):
        orchestrator.run_scoring_mode(run)


def test_readonly_baselines_snapshot_into_hidden_directory_without_polluting_web_files(
        client, built, tmp_path, monkeypatch):
    from app.services.folder_eval import web_files

    api, _, _ = client
    cp04 = tmp_path / "cp04"
    cp04.mkdir()
    (cp04 / "index.html").write_text("<html><script>const TIME_LIMIT = 120;</script></html>", encoding="utf-8")
    observed = {}

    async def evaluate(**kwargs):
        source = Path(kwargs["source"])
        observed["web_files"] = [p.relative_to(source).as_posix() for p in web_files(source)]
        observed["baseline_html"] = (source / ".readonly_baseline/cp04/index.html").read_text(encoding="utf-8")
        observed["manifest"] = json.loads((source / ".readonly_baseline/manifest.json").read_text(encoding="utf-8"))
        return ([{"criterion_id": "r1", "passed": True, "evidence_type": "scene_harness",
                  "scene_status": "PASS", "diagnostics": [{"id": "r1.a1", "status": "PASS"}],
                  "judgments_completed": True, "judge_reasoning": "Observed"}], {"directory": "test"})

    monkeypatch.setattr("app.services.scene_evaluation.evaluate_scenes", evaluate)
    body = {
        **frozen_payload(built),
        "scoring_mode": "scene_harness",
        "readonly_baselines": {"cp04": {"root": str(cp04), "entry": "index.html"}},
    }
    response = api.post("/api/folder-eval", json=body)
    assert response.status_code == 200, response.text
    assert observed["baseline_html"] == "<html><script>const TIME_LIMIT = 120;</script></html>"
    assert observed["manifest"] == {
        "schema": "arena-readonly-baseline/v1",
        "baselines": {"cp04": {"entry": "index.html"}},
    }
    assert all(not name.startswith(".readonly_baseline") for name in observed["web_files"])

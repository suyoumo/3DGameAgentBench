"""Real video capture/playback and lifecycle checks. No paid Judge calls or production DB."""
import asyncio
import json
import math
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import BackgroundTasks
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import database
from app.config import settings
from app.database import Base
from app.main import app
from app.models import EvalTask
from app.routers.eval_router import create_eval
from app.routers.replay_router import video_evidence
from app.routers.suite_router import SuiteRunConfig
from app.schemas import CreateEvalRequest
from app.services import browser_tool
from app.services.deprecated import judge
from app.services.scoring import JudgeUnmeasurable
from test_replay import game_server  # noqa: F401 — shared real local game fixture


@pytest.mark.parametrize("enabled", [True, False])
def test_real_browser_video_is_finalized_and_playable(game_server, tmp_path, monkeypatch, enabled):
    from playwright.sync_api import sync_playwright, expect

    _, url = game_server
    workspace = tmp_path / "sandbox" / "task" / "judge_run"
    workspace.mkdir(parents=True)
    services = Path(browser_tool.__file__).parent
    for name in ("browser_tool.py", "replay_recording.py"):
        shutil.copyfile(services / name, workspace / name)

    async def capture():
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-X", "utf8", "browser_tool.py", "--server", url,
            cwd=workspace, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "ARENA_RECORD_VIDEO": "1" if enabled else "0", "ARENA_PLAYWRIGHT_GPU": "0"})
        try:
            line = await asyncio.wait_for(proc.stdout.readline(), 35)
            assert line, (await proc.stderr.read()).decode()
            ready = json.loads(line)
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{ready['port']}", trust_env=False) as client:
                for cmd, args in [("mark", ["C1"]), ("press", ["KeyD"]), ("wait", [0.4]), ("screenshot", ["C1_after.png"])]:
                    result = (await client.post("/", json={"cmd": cmd, "args": args})).json()
                    assert result.get("ok"), result
        finally:
            await judge._cleanup_browser(proc, workspace)
        assert proc.returncode == 0, (await proc.stderr.read()).decode()

    asyncio.run(capture())
    metadata = json.loads((workspace / "video.json").read_text(encoding="utf-8"))
    assert (workspace / "screenshots/C1_after.png").is_file()
    assert (workspace / "replay.jsonl").is_file()
    assert not (workspace / ".browser_port").exists()
    if not enabled:
        assert metadata["status"] == "disabled"
        assert not list(workspace.rglob("*.webm"))
        return

    assert metadata["status"] == "available", metadata
    video = workspace / metadata["path"]
    assert video.read_bytes()[:4] == bytes.fromhex("1a45dfa3")  # WebM/EBML
    result = video_evidence(workspace, "/judge-evidence/task/run/", False)
    assert result["status"] == "available" and result["audio"] is False
    monkeypatch.setattr(settings, "sandbox_dir", tmp_path / "sandbox")
    api = TestClient(app)  # No lifespan: never initialize the production DB or plugins.
    response = api.get(result["url"])
    assert response.status_code == 200 and response.headers["content-type"] == "video/webm"
    partial = api.get(result["url"], headers={"Range": "bytes=0-127"})
    assert partial.status_code == 206
    assert partial.content == video.read_bytes()[:128]
    assert partial.headers["content-range"].startswith("bytes 0-127/")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page()
            static = Path(__file__).resolve().parents[1] / "app/static"
            evidence = {"video": result, "recording": {"available": False, "commands": [], "reason": "test"},
                        "criteria": [{"id": "C1", "description": "移动测试"}],
                        "verdicts": [{"criterion_id": "C1", "passed": True, "judge_reasoning": "测试固定判词，不调用 Judge"}],
                        "screenshots": [{"name": "C1_after.png", "url": "/judge-evidence/task/run/screenshots/C1_after.png",
                                         "criterion_ids": ["C1"], "association_source": "judge_mark"}]}
            requests, errors = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            def respond(route):
                path = route.request.url.split("video.test", 1)[1].split("?", 1)[0]
                requests.append((route.request.method, path))
                if path.startswith('/judge-evidence/'):
                    headers = {"Range": route.request.headers["range"]} if "range" in route.request.headers else {}
                    chunk = api.get(path, headers=headers)
                    route.fulfill(status=chunk.status_code, headers=dict(chunk.headers), body=chunk.content)
                elif path.endswith('/replay-evidence'):
                    route.fulfill(json=evidence)
                elif path == '/':
                    markup = (static / 'index.html').read_text(encoding='utf-8').replace(
                        '<main>', '<main><button class="btn-test-replay" data-task="task" data-run="run">测试证据</button>')
                    route.fulfill(content_type='text/html', body=markup)
                elif path == '/app.js':
                    route.fulfill(content_type='application/javascript', body="const API = '';")
                elif path in ('/folder_eval.js', '/plugin_host.js'):
                    route.fulfill(content_type='application/javascript', body='')
                elif path in ('/test_replay.js', '/style.css'):
                    route.fulfill(content_type='text/css' if path.endswith('.css') else 'application/javascript',
                                  body=(static / path[1:]).read_text(encoding='utf-8'))
                else:
                    route.abort()
            page.route("http://video.test/**", respond)
            page.goto('http://video.test/')
            expect(page.locator('#record-video')).to_be_checked()
            expect(page.locator('#folder-record-video')).to_be_checked()
            page.get_by_role('button', name='测试证据', exact=True).click()
            expect(page.locator('#replay-video-section')).to_be_visible()
            expect(page.locator('#replay-overview')).to_contain_text('第 1 次 Judge 尝试')
            expect(page.locator('#replay-video-content')).to_be_hidden()
            expect(page.locator('#replay-verdicts')).to_contain_text('测试固定判词')
            expect(page.locator('#replay-thumbnails button')).to_have_count(1)
            page.get_by_role('button', name='查看录像', exact=True).click()
            page.wait_for_function("document.querySelector('#replay-video').readyState >= 2")
            dimensions = page.locator('#replay-video').evaluate("v => [v.videoWidth, v.videoHeight, v.duration]")
            assert dimensions[:2] == [1280, 720]
            assert math.isfinite(dimensions[2]) and dimensions[2] > 0
            assert page.locator('#replay-video').evaluate('v => v.paused')  # No autoplay.
            page.locator('#replay-video').evaluate("v => v.play()")
            page.wait_for_function("document.querySelector('#replay-video').currentTime > 0.1")
            page.locator('#replay-video').evaluate("v => {v.pause(); v.currentTime = v.duration / 2;}")
            page.wait_for_function("(() => {const v=document.querySelector('#replay-video'); return !v.seeking && v.paused && v.currentTime > 0;})()")
            page.set_viewport_size({'width': 390, 'height': 844})
            assert page.locator('#test-replay').evaluate('e => e.scrollWidth <= e.clientWidth + 1')
            page.locator('#replay-video').evaluate("v => v.dispatchEvent(new Event('error'))")
            expect(page.locator('#replay-video-error')).to_be_visible()
            expect(page.locator('#replay-video-link')).to_have_attribute('href', result['url'])
            page.get_by_role('button', name='关闭测试回放').click()
            assert page.locator('#replay-video').evaluate('v => v.paused')
            expect(page.locator('#replay-video-source[src]')).to_have_count(0)
            for status in ('disabled', 'recording', 'failed', 'missing'):
                evidence['video'] = {'status': status}
                evidence['attempt'] = 2
                page.get_by_role('button', name='测试证据', exact=True).click()
                expect(page.locator('#replay-overview')).to_contain_text('第 2 次 Judge 尝试')
                expect(page.locator('#replay-video-section')).to_have_attribute('data-status', status)
                expect(page.locator('#replay-video-toggle')).to_be_hidden()
                expect(page.locator('#replay-video-content')).to_be_hidden()
                expect(page.locator('#replay-video-source[src]')).to_have_count(0)
                expect(page.locator('#replay-verdicts')).to_contain_text('测试固定判词')
                page.get_by_role('button', name='关闭测试回放').click()
            assert not any(method != 'GET' for method, _ in requests)
            assert errors == []
        finally:
            browser.close()


@pytest.mark.parametrize("enabled", [True, False])
def test_regular_eval_persists_video_option(enabled):
    async def scenario():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        try:
            async with sessions() as session:
                request = CreateEvalRequest(prompt="test", harness_pairs=[], record_video=enabled,
                                            scoring_mode="legacy")
                response = await create_eval(request, BackgroundTasks(), session)
                task = await session.get(EvalTask, response.id)
                assert response.record_video is enabled and task.record_video is enabled
        finally:
            await engine.dispose()
    asyncio.run(scenario())
    assert CreateEvalRequest(prompt="test", harness_pairs=[]).record_video is True
    assert SuiteRunConfig(suite_id="test", harness_pairs=[]).record_video is True


def test_additive_migration_preserves_old_tasks_and_is_repeatable(monkeypatch):
    async def scenario():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        monkeypatch.setattr(database, "engine", engine)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
                await conn.execute(text("ALTER TABLE eval_tasks DROP COLUMN record_video"))
                await conn.execute(text("ALTER TABLE eval_tasks DROP COLUMN progress_harness"))
                await conn.execute(text("INSERT INTO eval_tasks (id,prompt,judge_model,judge_harness,status,created_at,updated_at) "
                                        "VALUES ('old','keep me','judge','harness','completed',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"))
            await database.init_db()
            await database.init_db()
            async with engine.connect() as conn:
                row = (await conn.execute(text("SELECT prompt,record_video,progress_harness FROM eval_tasks WHERE id='old'"))).one()
                assert tuple(row) == ("keep me", 1, None)
                columns = await conn.run_sync(lambda c: inspect(c).get_columns("eval_tasks"))
                assert sum(col["name"] == "record_video" for col in columns) == 1
                assert sum(col["name"] == "progress_harness" for col in columns) == 1
        finally:
            await engine.dispose()
    asyncio.run(scenario())


def test_video_metadata_handles_legacy_disabled_incomplete_and_unsafe_paths(tmp_path):
    assert video_evidence(tmp_path, "/evidence/", False)["status"] == "missing"
    path = tmp_path / "video.json"
    for data, running, expected in [
        ({"status": "disabled"}, False, "disabled"),
        ({"status": "recording"}, True, "recording"),
        ({"status": "available", "path": "videos/previous-retry.webm"}, True, "recording"),
        ({"status": "recording"}, False, "failed"),
        ({"status": "failed"}, False, "failed"),
        ({"status": "available", "path": "../outside.webm"}, False, "failed"),
        ({"status": "available", "path": "index.html"}, False, "failed"),
        (None, False, "failed"),
    ]:
        path.write_text(json.dumps(data), encoding="utf-8")
        assert video_evidence(tmp_path, "/evidence/", running)["status"] == expected
    path.write_text("{partial", encoding="utf-8")
    assert video_evidence(tmp_path, "/evidence/", False)["status"] == "failed"


def test_repeated_cancellation_waits_for_video_finalization(tmp_path, monkeypatch):
    port_file = tmp_path / '.browser_port'
    port_file.write_text('1234', encoding='utf-8')
    async def scenario():
        post_started, post_release, wait_started, wait_release = [asyncio.Event() for _ in range(4)]
        async def post(*args, **kwargs):
            post_started.set()
            await post_release.wait()
        async def wait():
            wait_started.set()
            await wait_release.wait()
            proc.returncode = 0
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=SimpleNamespace(post=post))
        client.__aexit__ = AsyncMock(return_value=False)
        monkeypatch.setattr(httpx, 'AsyncClient', MagicMock(return_value=client))
        proc = SimpleNamespace(returncode=None, wait=wait, kill=MagicMock())
        cleanup = asyncio.create_task(judge._cleanup_browser(proc, tmp_path))
        await post_started.wait()
        cleanup.cancel()
        post_release.set()
        await wait_started.wait()
        cleanup.cancel()
        wait_release.set()
        with pytest.raises(asyncio.CancelledError):
            await cleanup
        assert proc.returncode == 0 and not port_file.exists()
        proc.kill.assert_not_called()
    asyncio.run(scenario())


def test_video_start_failure_keeps_judge_browser_usable(tmp_path, monkeypatch):
    import playwright.sync_api

    runtime = MagicMock()
    browser = runtime.__enter__.return_value.chromium.launch.return_value
    recording_context, fallback_context = MagicMock(), MagicMock()
    recording_context.new_page.side_effect = RuntimeError("ffmpeg missing")
    browser.new_context.side_effect = [recording_context, fallback_context]
    monkeypatch.setattr(playwright.sync_api, "sync_playwright", lambda: runtime)
    monkeypatch.setattr(browser_tool, "SCRIPT_DIR", str(tmp_path))
    monkeypatch.setenv("ARENA_RECORD_VIDEO", "1")
    serve = MagicMock()
    monkeypatch.setattr(browser_tool, "_serve_commands", serve)
    browser_tool.run_server("http://local.test")
    serve.assert_called_once_with("http://local.test", 0, fallback_context.new_page.return_value)
    fallback_context.close.assert_called_once()
    assert json.loads((tmp_path / "video.json").read_text())["status"] == "failed"


@pytest.mark.parametrize("failure,kind", [(TimeoutError, "timeout"), (asyncio.CancelledError, "cancelled"), (FileNotFoundError, "binary_missing")])
def test_judge_always_finalizes_browser_on_agent_failure(tmp_path, monkeypatch, failure, kind):
    html = tmp_path / "index.html"
    html.write_text("<canvas></canvas>", encoding="utf-8")
    browser = SimpleNamespace(stdout=SimpleNamespace(readline=AsyncMock(return_value=b'{"port":1234}\n')),
                              stderr=SimpleNamespace(readline=AsyncMock(return_value=b"")))
    agent = SimpleNamespace(communicate=AsyncMock(side_effect=failure()), kill=MagicMock(),
                            wait=AsyncMock(), returncode=None)
    spawn = AsyncMock(side_effect=[browser, FileNotFoundError()] if failure is FileNotFoundError else [browser, agent])
    monkeypatch.setattr(judge.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(judge, "_collect_evidence", AsyncMock(return_value={}))
    monkeypatch.setattr(judge, "_run_deterministic_fusion", AsyncMock(return_value={}))
    cleanup = AsyncMock()
    monkeypatch.setattr(judge, "_cleanup_browser", cleanup)
    with pytest.raises(JudgeUnmeasurable) as error:
        asyncio.run(judge.judge_run("http://local.test", [], "test", "run", tmp_path / "screenshots", html,
                                   judge_harness_id="codex+gpt-5.6-sol", record_video=False))
    assert error.value.kind == kind
    cleanup.assert_awaited_once_with(browser, tmp_path / "judge_run")
    assert spawn.call_args_list[0].kwargs["env"]["ARENA_RECORD_VIDEO"] == "0"

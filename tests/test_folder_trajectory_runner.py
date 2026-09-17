import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

source = Path(__file__).resolve().parents[1] / "scripts/run_folder_trajectory.py"
spec = importlib.util.spec_from_file_location("trajectory_runner", source)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


@pytest.mark.parametrize("terminal", ["completed", "unmeasurable"])
def test_runner_only_imports_judges_and_retains_ids(tmp_path, monkeypatch, terminal):
    requested = []
    async def handle(request):
        requested.append((request.method, request.url.path))
        if request.method == "POST":
            body = json.loads(request.content)
            assert body["record_video"] is True
            assert body["entries"] == ["cp1/index.html"]
            return httpx.Response(200, json={"id": "task"})
        if request.url.path == "/api/eval/task":
            return httpx.Response(200, json={"status": terminal, "runs": [{"id": "run"}]})
        return httpx.Response(200, json={"complete": True})
    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(handle)))
    data = {"root": str(tmp_path), "source_hashes": {}, "judge_harness": "test", "judge_timeout": 60,
            "record_video": True, "rounds": [{"round": 1, "entry": "cp1/index.html", "criteria": []}]}
    path = tmp_path / "report.json"
    args = SimpleNamespace(api="http://test", id="test")
    asyncio.run(runner.execute(args, data, path))
    assert json.loads(path.read_text())["rounds"][0]["task_id"] == "task"
    assert [p for method, p in requested if method == "POST"] == ["/api/folder-eval"]
    requested.clear()
    asyncio.run(runner.execute(args, data, path))
    assert all(method == "GET" for method, _ in requested)


def test_uncertain_post_is_not_retried(tmp_path):
    args = SimpleNamespace(api="http://invalid.test", id="test")
    with pytest.raises(RuntimeError, match="Uncertain"):
        asyncio.run(runner.execute(args, {"rounds": [{"submitting": True}]}, tmp_path / "test.json"))

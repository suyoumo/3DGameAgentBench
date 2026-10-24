import asyncio
import json
from types import SimpleNamespace

import httpx

from scripts import run_folder_trajectory as runner
from test_folder_trajectory_runner import supported_api


def test_checkpoint_resume_posts_run_identity_and_reuses_attempt(tmp_path, monkeypatch):
    root = tmp_path / "games"
    root.mkdir()
    interruption = {"status": "interrupted", "directory": "attempt-1-deadbeef", "attempt": 1}
    data = {
        "scoring_mode": "checkpoint_judge", "checkpoint_bindings": {},
        "checkpoint_concurrency": 1, "judge_timeout": 3600, "record_video": True,
        "judge_harness": "codex+gpt-5.6-sol", "task_timeout": 60,
        "root": str(root), "source_hashes": {},
        "rounds": [{"round": 1, "entry": "index.html", "task_id": "task1", "prompt": "Play",
                    "criteria": [{"id": "r1", "description": "Player can move"}],
                    "new_ids": [], "regression_ids": [], "absence_ids": {}}],
    }
    calls = {"poll": 0, "resume": [], "create": []}

    async def handle(request):
        path = request.url.path
        if path == "/openapi.json":
            return httpx.Response(200, json={
                "components": {"schemas": {"FolderEvalRequest": {"properties": {
                    "scoring_mode": {}, "checkpoint_bindings": {},
                }}}},
                "paths": {"/api/eval/{task_id}/resume-checkpoint-evaluation": {"post": {}}},
            })
        if path == "/api/eval/task1/resume-checkpoint-evaluation":
            calls["resume"].append(json.loads(request.content))
            return httpx.Response(200, json={"status": "resuming"})
        if path == "/api/folder-eval":
            calls["create"].append(json.loads(request.content))
            return httpx.Response(200, json={"id": "task1"})
        if path == "/api/eval/task1":
            calls["poll"] += 1
            if calls["poll"] == 1:
                return httpx.Response(200, json={"status": "unmeasurable", "runs": [{
                    "id": "run1", "status": "unmeasurable", "score": None,
                    "metrics": {"evaluation_attempt": interruption},
                }]})
            return httpx.Response(200, json={"status": "completed", "runs": [{
                "id": "run1", "status": "completed", "score": 1,
                "metrics": {"evaluation_attempt": {**interruption, "status": "completed"}},
                "judge_results": [{"criterion_id": "r1", "passed": True, "evidence_type": "checkpoint_judge"}],
            }]})
        raise AssertionError(path)

    async def instant_sleep(_):
        pass

    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient",
                        lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle))))
    monkeypatch.setattr(runner.asyncio, "sleep", instant_sleep)
    path = tmp_path / "report.json"

    asyncio.run(runner.execute(SimpleNamespace(api="http://test", id="test"), data, path))

    assert calls["create"] == []
    assert calls["resume"] == [{"run_id": "run1", "continue_from": "attempt-1-deadbeef"}]
    assert data["rounds"][0]["task_status"] == "completed"
    assert data["rounds"][0]["checkpoint_resume"] == {
        "directory": "attempt-1-deadbeef", "attempt": 1,
    }
    saved = json.loads(path.read_text())
    assert saved["rounds"][0]["task_id"] == "task1"
    assert "checkpoint_resume_submitting" not in saved["rounds"][0]


def test_checkpoint_submission_preserves_mode_and_entry_binding():
    data = {
        "scoring_mode": "checkpoint_judge", "judge_harness": "codex+gpt-5.6-sol",
        "judge_timeout": 3600, "record_video": True, "root": "/games",
        "progress_harness": "codex+gpt-5.6-sol",
        "checkpoint_bindings": {"cp1/index.html": {"job_id": "job-1", "attempt_id": "attempt-2"}},
    }
    item = {"round": 1, "entry": "cp1/index.html", "criteria": [{"id": "r1", "description": "Move"}]}

    payload = runner.submission_payload(SimpleNamespace(id="batch"), data, item)

    assert payload["scoring_mode"] == "checkpoint_judge"
    assert payload["scene_harness"] is False
    assert payload["checkpoint_bindings"] == data["checkpoint_bindings"]
    assert payload["progress_harness"] == "codex+gpt-5.6-sol"

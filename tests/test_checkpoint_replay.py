import hashlib
import json
from types import SimpleNamespace

import pytest

from app.config import settings
from app.routers.replay_router import (
    _checkpoint_criteria_hash,
    _checkpoint_group_hash,
    checkpoint_evidence,
)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def checkpoint_fixture(tmp_path, monkeypatch):
    task_id, run_id = "task-1", "run-1"
    monkeypatch.setattr(settings, "sandbox_dir", tmp_path / "sandbox")
    work = settings.sandbox_dir / task_id / f"judge_{run_id}" / "checkpoint-attempts" / "attempt-1-deadbeef"
    judge_dir = work / "judge_g1-1"
    judge_dir.mkdir(parents=True)
    (work / "screenshots").mkdir()
    (work / "screenshots" / "g1-1_observed.png").write_bytes(b"png")
    criteria = [{"id": "C1", "description": "Player can move"}]
    group = {"key": "g1", "start": "boss", "items": ["C1"], "criteria": criteria}
    request = {
        "format": "checkpoint-judge-request/1", "evaluator": "checkpoint_judge",
        "entry": "index.html", "criteria": criteria, "task_prompt": "Play",
        "judge_harness": "codex+gpt-5.6-sol", "groups": [group], "start_binding": None,
    }
    checkpoint = {
        "format": "checkpoint-judge/1", "attempt": 1,
        "source_sha256": {"index.html": "source"}, "plugin_game_sha256": None,
    }
    write_json(work / "request.json", request)
    write_json(work / "checkpoint.json", checkpoint)
    checkpoint.update(
        request_sha256=digest(work / "request.json"),
        start_binding_sha256=None,
        plugin_sha256=None,
    )
    write_json(work / "checkpoint.json", checkpoint)
    record = {
        "format": "checkpoint-group/1", "key": "g1", "start": "boss", "items": ["C1"],
        "criteria_sha256": _checkpoint_criteria_hash(group),
        "judge_harness": "codex+gpt-5.6-sol", "status": "judged", "judge_dir": "judge_g1-1",
        "rows": [{"criterion_id": "C1", "passed": True, "judge_reasoning": "Observed"}],
        "provenance": {"judge_model": "judge-m", "judge_prompt_hash": "prompt-h"},
        "failures": [], "jump": {"arrival": {"ready": True}, "resume": {"status": "resumed", "running": True}},
        "committed_at": "2026-10-24T00:00:00+00:00",
    }
    record["content_sha256"] = _checkpoint_group_hash(record)
    write_json(work / "groups" / "g1.json", record)
    summary = [{
        "key": "g1", "start": "boss", "items": ["C1"], "status": "judged",
        "judge_dir": "judge_g1-1", "judge_model": "judge-m", "judge_prompt_hash": "prompt-h", "failure": None,
    }]
    result = {
        "format": "checkpoint-judge-result/1", "attempt": 1,
        "results": [{"criterion_id": "C1", "passed": True, "evidence_type": "checkpoint_judge",
                     "scene_status": "PASS", "judge_reasoning": "Observed", "diagnostics": []}],
        "groups": summary, "start_binding": None, "unknown_causes": {},
        "source_sha256": checkpoint["source_sha256"], "plugin_game_sha256": None,
    }
    write_json(work / "result.json", result)
    run = SimpleNamespace(id=run_id, metrics_json={
        "scoring_mode": "checkpoint_judge",
        "checkpoint_evidence": {
            "evaluator": "checkpoint_judge", "directory": work.name, "attempt": 1,
            "groups": summary, "start_binding": None, "unknown_causes": {},
        },
    })
    task = SimpleNamespace(criteria_json=criteria)
    return work, record, run, task


def test_checkpoint_evidence_uses_frozen_attempt_and_group_artifacts(tmp_path, monkeypatch):
    _, _, run, task = checkpoint_fixture(tmp_path, monkeypatch)

    payload = checkpoint_evidence("task-1", run, task, [])

    assert payload["scoring_mode"] == "checkpoint_judge"
    assert payload["checkpoint"]["groups"][0]["status"] == "judged"
    assert payload["checkpoint"]["groups"][0]["jump"]["resume"]["running"] is True
    assert payload["screenshots"][0]["url"].startswith(
        "/judge-evidence/task-1/run-1/checkpoint-attempts/attempt-1-deadbeef/")
    assert payload["recording"]["available"] is False
    assert payload["checkpoint"]["deprecated"] is True
    assert payload["checkpoint"]["resumable"] is False


def test_checkpoint_evidence_rejects_tampered_group_rows(tmp_path, monkeypatch):
    work, record, run, task = checkpoint_fixture(tmp_path, monkeypatch)
    record["rows"][0]["passed"] = False
    write_json(work / "groups" / "g1.json", record)

    with pytest.raises(ValueError, match="integrity"):
        checkpoint_evidence("task-1", run, task, [])


def test_checkpoint_evidence_rejects_legacy_attempt_directory(tmp_path, monkeypatch):
    work, _, run, task = checkpoint_fixture(tmp_path, monkeypatch)
    legacy = settings.sandbox_dir / "task-1" / "judge_run-1" / "scene-attempts" / "attempt-1-deadbeef"
    legacy.parent.mkdir(parents=True)
    work.rename(legacy)

    with pytest.raises(ValueError):
        checkpoint_evidence("task-1", run, task, [])

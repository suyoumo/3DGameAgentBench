"""Infrastructure failures in plugin mapping must stop later batch submissions."""
import asyncio

import pytest

from app.services import plugin_starts, scene_evaluation, start_mapping
from app.services.scoring import JudgeUnmeasurable
from scripts import run_acceptance as driver
from test_atomic_plugin_api import atomic_payload
from test_folder_eval import built, client  # noqa: F401
from test_progress_plugins import fixture  # noqa: F401
from test_start_mapping import plugin_job, sample_items


@pytest.mark.parametrize("kind", ["quota", "auth", "cancelled"])
def test_mapping_preserves_structured_infrastructure_cause(fixture, monkeypatch, kind):
    source, plan = fixture
    job = plugin_job(source, plan)
    calls = []

    async def unavailable(*args, **kwargs):
        calls.append("mapping")
        raise JudgeUnmeasurable(kind, "fixture infrastructure failure")

    monkeypatch.setattr(start_mapping, "invoke_json", unavailable)
    binding, record = asyncio.run(plugin_starts.acquire_plugin_starts(
        source=source, entry="index.html", items=sample_items(), harness="mock",
        job_id=job, attempt_id="attempt-1"))
    assert binding is None and record["status"] == "mapping_failed"
    assert record["error_kind"] == kind
    assert calls == ["mapping"]
    assert driver.stop_reason({"error": f"Explicit atomic plugin mapping failed: {record['error']}",
        "metrics": {"evaluation_attempt": {"status": "failed", "start": record}}}) == kind


@pytest.mark.parametrize("kind", ["quota", "auth", "cancelled"])
def test_folder_failure_propagates_stop_cause_without_invoking_judge(client, built, monkeypatch, kind):
    api, _, _ = client

    async def unavailable(**kwargs):
        return None, {"status": "mapping_failed", "error": f"JudgeUnmeasurable: {kind}: unavailable",
                      "error_kind": kind}

    async def forbidden(**kwargs):
        raise AssertionError("mapping infrastructure failure must not execute or judge")

    monkeypatch.setattr(scene_evaluation, "acquire_plugin_starts", unavailable)
    monkeypatch.setattr(scene_evaluation, "evaluate_scenes", forbidden)
    response = api.post("/api/folder-eval", json=atomic_payload(built))
    assert response.status_code == 200
    run = api.get(f"/api/eval/{response.json()['id']}").json()["runs"][0]
    assert run["metrics"]["evaluation_attempt"]["failure_kind"] == kind
    assert driver.stop_reason(run) == kind and run["score"] is None


def test_infrastructure_text_without_a_structured_stop_cause_is_not_misclassified():
    assert driver.stop_reason({"error": "infrastructure: quota mentioned in original source",
                              "metrics": {"evaluation_attempt": {"failure_kind": "source_mismatch"}}}) is None

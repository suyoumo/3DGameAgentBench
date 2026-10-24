import asyncio

import pytest

from app.services import plugin_starts, progress_build as build, start_mapping as sm
from app.services.scene_start import check_start_binding
from test_progress_plugins import fixture  # noqa: F401
from test_start_mapping import empty_job, mapper, plugin_job, sample_items


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(plugin_starts, "_locks", {})


def acquire(source, job, attempt, monkeypatch=None):
    return asyncio.run(plugin_starts.acquire_plugin_starts(
        source=source, entry="index.html", items=sample_items(), harness="mock",
        job_id=job, attempt_id=attempt))


def test_acquire_uses_only_explicit_attempt(fixture, monkeypatch):
    root, raw = fixture
    job = plugin_job(root, raw, failed=("next",), attempts=2, broken=("attempt-2",))
    calls = []
    monkeypatch.setattr(sm, "invoke_json", mapper(calls))
    start_binding, record = acquire(root, job, "attempt-1")
    assert record["status"] == "applied" and record["attempt"] == "attempt-1"
    assert record["built"] is False and calls == ["attempt-1"]
    assert check_start_binding(start_binding, sample_items(), source=root, entry="index.html") == {
        "r1": "start", "r2": "start"}
    again, second = acquire(root, job, "attempt-1")
    assert again == start_binding and second["reused_binding"] is True
    assert calls == ["attempt-1"]
    _, failed = acquire(root, job, "attempt-2")
    assert failed["status"] == "mapping_failed" and failed["attempt"] == "attempt-2"


def test_acquire_checks_source_and_supports_explicit_no_checkpoints(fixture, monkeypatch):
    root, raw = fixture
    job = plugin_job(root, raw)
    monkeypatch.setattr(sm, "invoke_json", mapper([]))
    (root / "index.html").write_text("changed", encoding="utf-8")
    start_binding, record = acquire(root, job, "attempt-1")
    assert start_binding is None and record["status"] == "mapping_failed"
    assert "different game source" in record["error"]

    empty = empty_job(root)
    start_binding, record = acquire(root, empty, None)
    assert record["status"] == "no_checkpoints" and record["attempt"] is None
    assert start_binding["package"] is None
    assert check_start_binding(start_binding, sample_items(), source=root, entry="index.html") == {
        "r1": None, "r2": None}


def test_empty_items_do_not_read_or_map_plugin(fixture):
    root, raw = fixture
    job = plugin_job(root, raw)
    start_binding, record = asyncio.run(plugin_starts.acquire_plugin_starts(
        source=root, entry="index.html", items=[], harness="mock", job_id=job, attempt_id="attempt-1"))
    assert start_binding is None
    assert record["status"] == "mapping_failed" and record["error"] == "No evaluation items to map"
    assert not (build.job_path(job) / "start-bindings").exists()

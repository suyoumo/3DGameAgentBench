"""A whole-task release cannot rank a public-only final table as the complete task."""
import asyncio

import pytest

from scripts import run_full_task_evaluation as driver
from test_full_task_resume import prepared_task, wire
from test_release_tracks import track_bundle


def finished_run(tmp_path, monkeypatch, *, change=None):
    manifest, output, spec = prepared_task(tmp_path)
    if change is not None:
        document = driver.read(manifest)
        change(document["checkpoints"][-1], spec)
        driver.write(manifest, document)
    calls, _ = wire(monkeypatch, spec, {})
    status = asyncio.run(driver.run(manifest, output))
    assert len(calls) == 4
    return status, driver.read(output / "release-input.json"), driver.read(output / "release-report.json")


def test_missing_final_hidden_table_is_not_ready_or_ranked(tmp_path, monkeypatch):
    status, document, report = finished_run(
        tmp_path, monkeypatch, change=lambda final, _: final.pop("hidden_empty_authoring"))
    assert report["status"] == "REVIEW_REQUIRED" and not report["formal_ranking"]
    assert set(document["artifacts"]["checkpoints"][0]["tracks"]) == {"public"}
    assert "scope:final_hidden_table_or_empty_authoring_missing" in report["failed_reasons"]
    assert report["final_scores"]["public"]["score"] is not None
    assert report["final_scores"]["hidden"]["missing_track"] is True
    assert report["final_scores"]["combined"]["score"] is None
    assert status["status"] == "NEEDS_REVIEW" and status["release_status"] == "REVIEW_REQUIRED"


def test_audited_empty_hidden_table_keeps_public_only_task_rankable(tmp_path, monkeypatch):
    status, document, report = finished_run(tmp_path, monkeypatch)
    assert set(document["artifacts"]["checkpoints"][0]["tracks"]) == {"public", "hidden"}
    assert report["status"] == "READY" and report["formal_ranking"], report["failed_reasons"]
    assert report["final_scores"]["hidden"]["applicable"] is False
    assert report["final_scores"]["combined"]["score"] == report["final_scores"]["public"]["score"]
    assert status["status"] == "COMPLETED"


def test_hidden_labels_cannot_replace_the_required_public_table(tmp_path, monkeypatch):
    def relabel(final, spec):
        final.pop("hidden_empty_authoring")
        spec["parent_tracks"] = {row["id"]: "hidden" for row in spec["input"]["rubrics"]}
        driver.write(final["specification"], spec)
        request = tmp_path / "output/cp1/request.json"
        driver.write(request, {**driver.read(request), "rubric_specification": spec})
        receipt = request.parent / "capture-completed.json"
        value = driver.read(receipt)
        value["files"][request.name] = driver.file_sha256(request)
        driver.write(receipt, value)

    status, document, report = finished_run(tmp_path, monkeypatch, change=relabel)
    assert report["status"] == "REVIEW_REQUIRED" and not report["formal_ranking"]
    assert any("public bundle contains another rubric track" in reason for reason in report["failed_reasons"])
    assert "tracks" in document["artifacts"]["checkpoints"][0] and status["status"] == "NEEDS_REVIEW"


@pytest.mark.parametrize("wrong_binding", [False, True])
def test_real_final_hidden_bundle_requires_verified_public_binding(tmp_path, monkeypatch, wrong_binding):
    def attach(final, spec):
        final.pop("hidden_empty_authoring")
        bundle, _ = track_bundle(tmp_path, "hidden", public_hashes={
            "1": "0" * 64 if wrong_binding else driver.canonical_hash(spec)}, failing=True, weight=3)
        final["hidden"] = bundle

    _, _, report = finished_run(tmp_path, monkeypatch, change=attach)
    if wrong_binding:
        assert not report["formal_ranking"]
        assert any("public specification bindings differ" in reason for reason in report["failed_reasons"])
    else:
        assert report["formal_ranking"], report["failed_reasons"]
        assert report["final_scores"]["hidden"]["score"] == 0
        assert report["final_scores"]["public"]["score"] == 1

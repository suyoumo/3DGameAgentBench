"""A whole-task release cannot rank a public-only final table as the complete task."""
import asyncio

from scripts import run_full_task_evaluation as driver
from test_full_task_resume import prepared_task, wire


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


def test_final_table_that_carries_hidden_parents_keeps_one_combined_bundle(tmp_path, monkeypatch):
    def combined(final, spec):
        final.pop("hidden_empty_authoring")
        spec["parent_tracks"] = {row["id"]: "hidden" for row in spec["input"]["rubrics"]}
        path = tmp_path / "combined-spec.json"
        driver.write(path, spec)
        final["specification"] = str(path)

    # The single-table reader already scores hidden-tagged parents in the combined track.
    _, document, report = finished_run(tmp_path, monkeypatch, change=combined)
    assert "tracks" not in document["artifacts"]["checkpoints"][0]
    assert not any("final hidden table" in reason or "final_hidden_table" in reason
                   for reason in report["failed_reasons"])

"""Whole-task capture applies the artifact entry's review gate and reviewed bridge."""
import asyncio

import pytest

from scripts import run_full_task_evaluation as driver
from test_full_task_resume import prepared_task


def frozen_input(tmp_path, manifest_path, field, value):
    path = tmp_path / f"frozen-{field}.json"
    driver.write(path, value)
    manifest = driver.read(manifest_path)
    manifest["checkpoints"][0][field] = str(path)
    driver.write(manifest_path, manifest)


def no_browser(monkeypatch):
    games = []

    async def capture(root, entry, plan, *args, **kwargs):
        games.append(((root / "index.html").read_text(), [scene.id for scene in plan.scenarios]))
        return []

    monkeypatch.setattr(driver, "execute_plan", capture)
    monkeypatch.setattr(driver, "validate_captured_runtime", lambda *args, **kwargs: None)
    return games


def test_rejected_review_stops_before_freezing_or_capture(tmp_path, monkeypatch):
    manifest, _, _ = prepared_task(tmp_path)
    frozen_input(tmp_path, manifest, "review", {"approved": False, "issues": ["bridge mutates score"]})
    games = no_browser(monkeypatch)
    output = tmp_path / "new-capture"
    with pytest.raises(ValueError, match="review rejected: \\['bridge mutates score'\\]"):
        asyncio.run(driver.run(manifest, output, capture_only=True))
    assert not games and not (output / "frozen-run.json").exists() and not (output / "cp1").exists()


def test_reviewed_insertions_reach_the_captured_game_and_its_frozen_identity(tmp_path, monkeypatch):
    manifest, original, _ = prepared_task(tmp_path)
    (original / "cp1/source/index.html").write_text("<html><body><canvas></canvas></body></html>")
    plan = driver.read(original / "cp1/plan.json")
    plan["insertions"] = [{"path": "index.html", "before": "</body>",
                           "code": "<script>window.__probe = 1;</script>", "rationale": "Expose state"}]
    frozen_input(tmp_path, manifest, "plan", plan)
    games = no_browser(monkeypatch)
    output = tmp_path / "new-capture"
    assert asyncio.run(driver.run(manifest, output, capture_only=True))["status"] == "CAPTURED"
    work = output / "cp1"
    assert games == [("<html><body><canvas></canvas><script>window.__probe = 1;</script>\n</body></html>",
                      ["shot"])]
    assert (work / "source/index.html").read_text() == "<html><body><canvas></canvas></body></html>"
    interventions = driver.read(work / "interventions.json")
    assert [row["path"] for row in interventions] == ["index.html"]
    frozen = driver.read(output / "frozen-run.json")
    assert frozen["games"]["1"] == driver.files(work / "game") != frozen["sources"]["1"]
    assert driver.read(work / "adapter-syntax.json") == driver.check_inserted_javascript(
        work / "source", work / "game", ["index.html"])
    # Resume reuses the bridged capture; it never recaptures or drops the bridge.
    assert asyncio.run(driver.run(manifest, output, capture_only=True))["status"] == "CAPTURED"
    assert len(games) == 1


def test_retained_unbridged_capture_is_not_reused_for_a_bridged_plan(tmp_path, monkeypatch):
    manifest, output, _ = prepared_task(tmp_path)
    plan = driver.read(output / "cp1/plan.json")
    plan["insertions"] = [{"path": "index.html", "before": "window.__arena_state",
                           "code": "window.__probe = 1;", "rationale": "Expose state"}]
    frozen_input(tmp_path, manifest, "plan", plan)
    no_browser(monkeypatch)
    with pytest.raises(ValueError, match="differs from the reviewed acquisition"):
        asyncio.run(driver.run(manifest, output, capture_only=True))


def test_advisory_adapter_finding_withholds_its_scene_as_evaluator_error(tmp_path, monkeypatch):
    manifest, _, spec = prepared_task(tmp_path)
    semantic = spec.pop("semantic_review")
    spec.update(assurance_mode="advisory_audit", semantic_audit=semantic,
                joint_audit={"checked_original_ids": ["C1"], "checked_parent_ids": ["C1"],
                             "issues": [], "semantic_audit": semantic})
    frozen_input(tmp_path, manifest, "specification", spec)
    frozen_input(tmp_path, manifest, "review", {
        "checked_scenario_ids": ["shot"], "bridge_safety": "inert", "bridge_reason": "No active bridge",
        "issues": [{"kind": "adapter", "scenario_ids": ["shot"], "reason": "Click target is not the weapon"}]})
    games = no_browser(monkeypatch)
    output = tmp_path / "new-capture"
    assert asyncio.run(driver.run(manifest, output, capture_only=True))["status"] == "CAPTURED"
    work = output / "cp1"
    assert driver.read(work / "plan.json")["scenarios"] == []
    assert driver.read(work / "candidate-plan.json")["scenarios"][0]["id"] == "shot"
    blocked = driver.advisory_blocked_cases(work)
    assert [(row["atom_id"], row["cause"]) for row in blocked] == [
        ("C1.a1", "evaluator_error"), ("C1.a2", "evaluator_error")]
    assert driver.read(work / "blocked-adapter.json")["cases"] == blocked
    assert [scenes for _, scenes in games] == [[]]  # The withheld scene is never executed.

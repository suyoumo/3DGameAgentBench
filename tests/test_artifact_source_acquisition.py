"""Artifact-driver source review and checkpoint continuation with synthetic provider replies."""
import asyncio
import json

import pytest

from app.services import scene_harness as harness
from app.services.scene_payload import restore_request_material
from app.services.scene_source_acquisition import SOURCE_ACQUISITION_RULES
from scripts import run_artifact_validation as driver
from test_artifact_validation import acquire, setup
from test_scene_source_acquisition import capture_fixture, forbid_browser


@pytest.mark.parametrize("mixed", [False, True])
def test_source_driver_reviews_full_contract_and_resumes_committed_scenes(
        setup, tmp_path, monkeypatch, mixed):
    fixture = tmp_path / "source-fixture"
    plan, original = capture_fixture(fixture, mixed=mixed)
    parent = original["detailed_rubrics"]["rubrics"][0]
    requirement = parent["requirements"][0]
    parent["requirements"] = []
    for index, atom in enumerate(parent["atoms"], 1):
        atom["requirement_id"] = f"C1.q{index}"
        parent["requirements"].append({**requirement, "id": atom["requirement_id"]})
    semantic = original.pop("semantic_review")
    original.update(assurance_mode="advisory_audit", semantic_audit=semantic,
                    joint_audit={"checked_original_ids": ["C1"], "checked_parent_ids": ["C1"],
                                 "issues": [], "semantic_audit": semantic})
    source, spec, candidate, review, _, calls, _ = setup
    spec.clear()
    spec.update(driver.project_parent(original, "C1", "a" * 64))
    candidate.clear()
    candidate.update(plan.model_dump(mode="json"))
    driver.copy_evaluation_file(fixture / "source/index.html", source / "index.html")
    review.clear()
    review.update(checked_scenario_ids=[s.id for s in plan.scenarios], bridge_safety="inert",
                  bridge_reason="Synthetic independent audit fixture", issues=[])
    monkeypatch.setattr(driver, "execute_plan", harness.execute_plan)
    monkeypatch.setattr(driver, "validate_captured_runtime", harness.validate_captured_runtime)
    if not mixed:
        forbid_browser(monkeypatch)
    commit = driver.SceneCheckpointStore.commit

    def interrupt_after_first_source(store, scene, row):
        commit(store, scene, row)
        raise asyncio.CancelledError("Controlled interruption after first source receipt")

    work = tmp_path / "run"
    with monkeypatch.context() as patch:
        patch.setattr(driver.SceneCheckpointStore, "commit", interrupt_after_first_source)
        with pytest.raises(asyncio.CancelledError):
            acquire(setup, work)
    assert len(calls) == 2
    receipts = list(work.glob("capture-runs/*/completed/*.json"))
    assert len(receipts) == 1
    first_bytes = receipts[0].read_bytes()
    assert not driver.read(receipts[0])["evidence"]

    identity = driver.read(work / "review-identity.json")
    assert identity["prompt"].count(SOURCE_ACQUISITION_RULES) == 1
    assert identity["inputs"]["plan.json"] == plan.model_dump(mode="json")
    prefix = identity["prompt"] + driver.MODEL_DATA_NOTE
    assert calls[1].startswith(prefix)
    material = restore_request_material(json.loads(calls[1][len(prefix):]))
    assert material["driver_contract"]["source_acquisition"] == SOURCE_ACQUISITION_RULES
    assert material["request.json"]["rubric_specification"] == spec

    assert acquire(setup, work) == work
    assert receipts[0].read_bytes() == first_bytes and len(calls) == 2
    runtime = driver.read(work / "runtime.json")
    assert [row["id"] for row in runtime] == [s.id for s in plan.scenarios]
    assert len(list(work.glob("capture-runs/*/completed/*.json"))) == len(plan.scenarios)
    source_rows = [row for row in runtime if row.get("acquisition_mode") == "source"]
    assert len(source_rows) == 2
    assert all(row["browser_executed"] is False and row["events"] == [] for row in source_rows)
    if mixed:
        assert runtime[1]["events"][-1]["state"]["count"] == 1
    else:
        assert not list(work.rglob("asset-serving.json"))
        assert not list(work.rglob("*.png")) and not list(work.rglob("*.webm"))
    assert acquire(setup, work) == work and len(calls) == 2

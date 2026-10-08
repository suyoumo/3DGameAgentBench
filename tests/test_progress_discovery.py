import asyncio
import copy

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import progress_build as build
from app.services.progress_discovery import CheckpointMap
from app.services.scene_harness import digest_files
from app.services.scene_harness import write_json
from test_progress_plugins import fixture


def checkpoint_map():
    evidence = [{"path": "index.html", "anchor": "window.game={phase:0,x:0}"}]
    return {"summary": "Fixture discovery", "checkpoints": [
        {"id": name, "description": name, "kind": "phase", "entry_condition": f"phase={i}", "evidence": evidence}
        for i, name in enumerate(["start", "next"])],
        "transitions": [{"from_id": "start", "to_id": "next", "trigger": "fixture", "evidence": evidence}],
        "exclusions": [], "coverage_notes": []}


def test_nonfinite_observations_are_unknown_not_broken_api(fixture):
    root, _ = fixture
    job = build.create_job(build.BuildRequest(root=str(root)))
    work = build.job_path(job)
    original = build.read(work / "status.json")
    # Older raw evidence may contain NaN/Infinity from Playwright's JS transport.
    original["observation"] = {"hud_ratio": float("nan"), "distance": float("inf"), "native_js": "NaN"}
    write_json(work / "status.json", original)
    response = TestClient(app).get(f"/api/progress-plugins/{job}")
    assert response.status_code == 200
    assert response.json()["observation"] == {"hud_ratio": None, "distance": None, "native_js": "NaN"}
    build.status(work, observation={"hud_ratio": float("nan"), "distance": float("-inf")})
    raw = (work / "status.json").read_text(encoding="utf-8")
    assert "NaN" not in raw and "Infinity" not in raw
    assert build.read(work / "status.json")["observation"] == {"hud_ratio": None, "distance": None}


def test_source_and_graph_validation(fixture):
    root, _ = fixture
    raw = checkpoint_map()
    CheckpointMap.model_validate(raw).check_source(root, "index.html")
    raw["transitions"][0]["to_id"] = "missing"
    with pytest.raises(ValueError, match="unknown checkpoint"):
        CheckpointMap.model_validate(raw)
    raw = checkpoint_map()
    raw["checkpoints"].append(raw["checkpoints"][0])
    with pytest.raises(ValueError, match="Duplicate"):
        CheckpointMap.model_validate(raw)
    raw = checkpoint_map()
    raw["checkpoints"][0]["evidence"][0]["anchor"] = "invented native state"
    with pytest.raises(ValueError, match="Unverified source"):
        CheckpointMap.model_validate(raw).check_source(root, "index.html")


def test_automatic_discovery_review_retry_and_full_build(fixture):
    root, plan = fixture
    before = digest_files(root)
    calls = []
    async def model(work, prompt, name, harness, timeout):
        calls.append(name)
        request = build.read(work / "request.json")
        assert "criteria" not in request
        if name == "discover":
            assert request["targets"] == []
            if work.name == "attempt-2":
                assert "coverage gap" in request["previous"]["error"]
            return checkpoint_map()
        if name == "discovery-review":
            return {"approved": work.name != "attempt-1", "issues": ["coverage gap"]}
        if name == "build":
            assert [t["id"] for t in request["targets"]] == ["start", "next"]
            assert (work / "discovery.json").is_file()
            result = copy.deepcopy(plan)
            result["controls"] = [{**plan["controls"][0], "id": t["id"]} for t in request["targets"]]
            return result
        return {"approved": True, "issues": []}
    async def validator(work, plan, entry):
        return [{"id": c.id, "status": "validated", "errors": [], "events": [
            {"stage": "arrived", "state": {}, "screenshot": "screenshots/test.png"}]} for c in plan.controls]
    job = build.create_job(build.BuildRequest(root=str(root)))
    asyncio.run(build.run_job(job, model_call=model, validator=validator))
    work = build.job_path(job)
    result = build.read(work / "status.json")
    assert result["state"] == "validated" and result["target_mode"] == "automatic"
    assert result["request"]["targets"] == []
    assert build.read(work / "request.json")["targets"] == []
    assert len(result["resolved_targets"]) == 2
    assert digest_files(root) == before
    assert calls == ["discover", "discovery-review", "discover", "discovery-review", "build", "review"]
    scenes = TestClient(app).get(f"/api/progress-plugins/{job}/catalog").json()["attempts"][0]["scenes"]
    assert [s["id"] for s in scenes] == ["start", "next"]


def test_all_bad_quotes_returned_together_for_automatic_repair(fixture):
    root, _ = fixture
    bad = checkpoint_map()
    bad["checkpoints"][0]["evidence"] = [{"path": "index.html", "anchor": "missing first quote"}]
    bad["checkpoints"][1]["evidence"] = [{"path": "index.html", "anchor": "missing second quote"}]
    async def model(work, prompt, name, harness, timeout):
        if name == "discovery-review":
            return {"approved": True, "issues": []}
        if work.name == "attempt-1":
            return bad
        previous = build.read(work / "request.json")["previous"]
        assert "missing first quote" in previous["error"] and "missing second quote" in previous["error"]
        assert previous["map"] == bad
        return checkpoint_map()
    job = build.create_job(build.BuildRequest(root=str(root), attempts=2))
    work = build.job_path(job)
    targets, result = asyncio.run(build.discover_targets(work, build.read(work / "request.json"), model))
    assert len(targets) == 2 and result == checkpoint_map()


@pytest.mark.parametrize("count", [0, 41])
def test_no_fabrication_or_silent_truncation(fixture, count):
    root, _ = fixture
    async def model(work, prompt, name, harness, timeout):
        if name == "discovery-review":
            return {"approved": True, "issues": []}
        assert name == "discover", "Must not build truncated or fabricated controls"
        result = checkpoint_map()
        result["transitions"] = []
        result["checkpoints"] = [{**result["checkpoints"][0], "id": f"cp{i}"} for i in range(count)]
        return result
    job = build.create_job(build.BuildRequest(root=str(root), attempts=1))
    if count:
        with pytest.raises(ValueError, match="40"):
            asyncio.run(build.run_job(job, model_call=model))
    else:
        asyncio.run(build.run_job(job, model_call=model))
    result = build.read(build.job_path(job) / "status.json")
    assert result["state"] == ("failed" if count else "no_checkpoints")
    assert len(result["resolved_targets"]) == count
    assert not result["attempts"]

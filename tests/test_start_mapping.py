import asyncio
import copy
import json

import pytest

from app.services import progress_build as build, start_mapping as sm
from app.services.progress_plugin import fingerprint
from app.services.scene_harness import write_json
from test_progress_discovery import checkpoint_map
from test_progress_plugins import fixture  # noqa: F401


def plugin_job(root, plan, failed=(), attempts=1, broken=()):
    async def model(work, prompt, name, harness, timeout):
        if name == "discover":
            return checkpoint_map()
        if name in {"review", "discovery-review"}:
            return {"approved": True, "issues": []}
        if name == "build":
            if work.name in broken:
                raise RuntimeError("model unavailable")
            result = copy.deepcopy(plan)
            ids = [t["id"] for t in build.read(work / "request.json")["targets"]]
            result["controls"] = [{**plan["controls"][0], "id": i} for i in ids]
            return result
        raise AssertionError(f"unexpected model call: {name}")

    async def validator(work, plan, entry):
        return [{"id": c.id, "status": "failed" if c.id in failed else "validated", "errors": [],
                 "events": [{"stage": "arrived", "state": {}, "screenshot": "screenshots/test.png"}]}
                for c in plan.controls]

    job = build.create_job(build.BuildRequest(root=str(root), attempts=attempts))
    asyncio.run(build.run_job(job, model_call=model, validator=validator))
    return job


def empty_job(root):
    async def model(work, prompt, name, harness, timeout):
        if name == "discover":
            return {**checkpoint_map(), "checkpoints": [], "transitions": []}
        if name == "discovery-review":
            return {"approved": True, "issues": []}
        raise AssertionError(name)

    job = build.create_job(build.BuildRequest(root=str(root), attempts=1))
    asyncio.run(build.run_job(job, model_call=model))
    return job


def sample_items():
    return [{"id": "r1", "kind": "rubric", "criterion_id": "r1", "text": "左键发射1颗子弹。"},
            {"id": "r2", "kind": "rubric", "criterion_id": "r2", "text": "Boss 出现后显示血条。"}]


def mapper(calls, respond=None):
    async def model(work, prompt, name, harness, timeout, *, data_only):
        assert data_only is True and name == "mapping" and prompt == sm.PROMPT
        calls.append(work.name)
        request = json.loads((work / "request.json").read_text(encoding="utf-8"))
        if respond:
            return respond(work, request)
        return {"assignments": [{"item_id": i["id"], "start": request["controls"][0]["id"],
                                 "reason": "stage satisfies precondition"} for i in request["items"]]}
    return model


def test_attempt_is_explicit_and_never_falls_back(fixture):
    root, raw = fixture
    job = plugin_job(root, raw, failed=("next",), attempts=2, broken=("attempt-2",))
    work, status, attempt_id, package = sm.select_plugin(job, "attempt-1")
    assert work == build.job_path(job) and status["state"] == "partial"
    assert attempt_id == "attempt-1" and package == build.artifact(job, "attempt-1")[1]
    with pytest.raises(ValueError, match="explicit plugin attempt"):
        sm.select_plugin(job, None)
    with pytest.raises((OSError, ValueError)):
        sm.select_plugin(job, "attempt-2")
    with pytest.raises(ValueError, match="Unknown plugin attempt"):
        sm.select_plugin(job, "attempt-3")


def test_select_plugin_preserves_review_approved_binding(fixture):
    root, raw = fixture
    job = plugin_job(root, raw)
    review = build.job_path(job) / "attempt-1" / "review.json"
    write_json(review, {"approved": False, "issues": ["unsafe"]})
    with pytest.raises(ValueError, match="审查记录"):
        sm.select_plugin(job, "attempt-1")
    review.unlink()
    with pytest.raises(OSError):
        sm.select_plugin(job, "attempt-1")


def test_mapping_binds_exact_attempt_and_reuses_frozen_file(fixture):
    root, raw = fixture
    job = plugin_job(root, raw, failed=("next",))
    calls = []
    path, binding, reused = asyncio.run(sm.map_starts(
        job, sample_items(), attempt_id="attempt-1", model_call=mapper(calls)))
    assert calls == ["attempt-1"] and reused is False
    assert binding["plugin_attempt"] == "attempt-1"
    assert binding["items"] == sample_items()
    assert binding["binding_id"] == fingerprint({k: v for k, v in binding.items() if k != "binding_id"})
    stored = path.read_bytes()
    again = asyncio.run(sm.map_starts(job, sample_items(), attempt_id="attempt-1", model_call=mapper(calls)))
    assert again == (path, binding, True)
    assert calls == ["attempt-1"] and path.read_bytes() == stored


def test_load_binding_checks_source_plugin_items_and_controls(fixture):
    root, raw = fixture
    job = plugin_job(root, raw, failed=("next",))
    work, status, attempt, package = sm.select_plugin(job, "attempt-1")
    items = sample_items()
    binding = sm.make_binding(status, package, attempt, items, harness="mock", prompt_sha256="0" * 64,
        assignments=[{"item_id": "r1", "start": "start", "reason": "fit"},
                     {"item_id": "r2", "start": None, "reason": "fresh"}])
    path = work / "binding.json"
    write_json(path, binding)
    assert sm.load_start_binding(path, source_dir=root, package=package, items=items) == binding

    forged = copy.deepcopy(binding)
    forged["assignments"][0]["reason"] = "edited"
    write_json(path, forged)
    with pytest.raises(ValueError, match="integrity"):
        sm.load_start_binding(path, source_dir=root, package=package, items=items)

    write_json(path, binding)
    with pytest.raises(ValueError, match="different item list"):
        sm.load_start_binding(path, source_dir=root, package=package, items=items[:1])
    with pytest.raises(ValueError, match="different plugin"):
        sm.load_start_binding(path, source_dir=root, package=None, items=items)
    (root / "index.html").write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="Game source differs"):
        sm.load_start_binding(path, source_dir=root, package=package, items=items)


def test_no_checkpoint_job_maps_fresh_without_model(fixture):
    root, _ = fixture
    job = empty_job(root)
    calls = []
    path, binding, reused = asyncio.run(sm.map_starts(
        job, sample_items(), attempt_id=None, model_call=mapper(calls)))
    assert calls == [] and reused is False
    assert binding["plugin_attempt"] is None and binding["plugin_id"] is None
    assert all(row["start"] is None for row in binding["assignments"])
    assert build.read(path.with_suffix("") / "report.json")["fresh_load"] == 2

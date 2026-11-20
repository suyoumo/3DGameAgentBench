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


def test_xhigh_mapping_does_not_reuse_medium_binding(fixture):
    root, raw = fixture
    job = plugin_job(root, raw, failed=("next",))
    calls = []
    kwargs = {"attempt_id": "attempt-1", "model_call": mapper(calls)}
    medium, _, _ = asyncio.run(sm.map_starts(job, sample_items(), **kwargs))
    harness = "codex+gpt-6.1-sol@xhigh"
    path, binding, reused = asyncio.run(sm.map_starts(
        job, sample_items(), harness_id=harness, **kwargs))
    assert path != medium and not reused
    assert binding["harness"] == harness
    assert asyncio.run(sm.map_starts(
        job, sample_items(), harness_id=harness, **kwargs)) == (path, binding, True)
    assert calls == ["attempt-1", "attempt-1"]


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


def selective_mapper(calls, respond=None):
    async def model(work, prompt, name, harness, timeout, *, data_only):
        assert data_only is True and name == "mapping"
        assert prompt == sm.PROMPT + sm.ALLOWED_START_RULES
        assert {p.name for p in work.iterdir()} == {"request.json", "schema.json"}
        request = build.read(work / "request.json")
        calls.append({"attempt": work.name, "request": request, "harness": harness, "prompt": prompt})
        if respond:
            return respond(work, request)
        return {"assignments": [{"item_id": i["id"], "start": request["allowed_starts"][i["id"]][0],
                                  "reason": "Allowed checkpoint removes unrelated setup"}
                                 for i in request["items"]]}
    return model


def test_selective_mapping_only_sends_candidates_and_assembles_full_order(fixture):
    root, raw = fixture
    job = plugin_job(root, raw)
    items = [*sample_items(), {"id": "r3", "kind": "rubric", "criterion_id": "r3",
                              "text": "Initial input is already sufficient."}]
    allowed = {"r1": [], "r2": ["start", "next"], "r3": ["start"]}
    original = copy.deepcopy(allowed)
    calls = []

    def respond(work, request):
        assert [i["id"] for i in request["items"]] == ["r2", "r3"]
        assert request["allowed_starts"] == {"r2": ["next", "start"], "r3": ["start"]}
        return {"assignments": [
            {"item_id": "r3", "start": None, "reason": "Short native setup is sufficient"},
            {"item_id": "r2", "start": "next", "reason": "Boss precondition, not its arrival trigger"}]}

    path, binding, reused = asyncio.run(sm.map_starts(
        job, items, attempt_id="attempt-1", allowed_starts=allowed,
        model_call=selective_mapper(calls, respond)))
    assert len(calls) == 1 and reused is False and allowed == original
    assert binding["items"] == items
    assert [row["item_id"] for row in binding["assignments"]] == ["r1", "r2", "r3"]
    assert [row["start"] for row in binding["assignments"]] == [None, "next", None]
    assert "Host policy" in binding["assignments"][0]["reason"]
    assert binding["allowed_starts_sha256"] == sm.specification_hash(
        {"r1": [], "r2": ["next", "start"], "r3": ["start"]})
    assert binding["binding_id"] == fingerprint({k: v for k, v in binding.items() if k != "binding_id"})
    assert build.read(path.with_suffix("") / "report.json")["fresh_load"] == 2


@pytest.mark.parametrize("has_package", [False, True])
def test_empty_allowed_starts_use_no_model_and_reuse_fresh_binding(fixture, has_package):
    root, raw = fixture
    job = plugin_job(root, raw) if has_package else empty_job(root)
    calls = []
    kwargs = {"attempt_id": "attempt-1" if has_package else None,
              "allowed_starts": {"r1": [], "r2": []}, "model_call": selective_mapper(calls)}
    first = asyncio.run(sm.map_starts(job, sample_items(), **kwargs))
    path, binding, reused = first
    assert calls == [] and reused is False
    assert [row["item_id"] for row in binding["assignments"]] == ["r1", "r2"]
    assert all(row["start"] is None for row in binding["assignments"])
    assert binding["harness"] is None and binding["prompt_sha256"] is None
    assert not list(path.with_suffix("").glob("attempt-*"))
    assert asyncio.run(sm.map_starts(job, sample_items(), **kwargs)) == (path, binding, True)
    assert calls == []


@pytest.mark.parametrize("allowed", [
    {"r1": []}, {"r1": [], "r2": [], "unknown": []}, {"r1": "start", "r2": []},
    {"r1": ["next"], "r2": []}, {"r1": ["invented"], "r2": []},
    {"r1": ["start", "start"], "r2": []}, {"r1": [""], "r2": []},
])
def test_invalid_allowed_starts_fail_before_mapping_or_cache_creation(fixture, allowed):
    root, raw = fixture
    job = plugin_job(root, raw, failed=("next",))
    calls = []
    with pytest.raises(ValueError, match="allowed_starts"):
        asyncio.run(sm.map_starts(job, sample_items(), attempt_id="attempt-1", allowed_starts=allowed,
                                 model_call=selective_mapper(calls)))
    assert calls == [] and not (build.job_path(job) / "start-bindings").exists()


def test_cross_case_permission_violation_is_archived_and_retried_with_feedback(fixture):
    root, raw = fixture
    job = plugin_job(root, raw)
    calls = []

    def respond(work, request):
        if work.name == "attempt-1":
            assert request["validation_feedback"] == []
            start = "next"  # Valid globally, but only the other item permits it.
        else:
            assert len(request["validation_feedback"]) == 1
            assert "outside the item's allowed_starts" in request["validation_feedback"][0]
            start = None
        return {"assignments": [
            {"item_id": "r1", "start": start, "reason": "Use fresh when no permitted shortcut helps"},
            {"item_id": "r2", "start": "next", "reason": "Allowed later-stage precondition"}]}

    path, binding, _ = asyncio.run(sm.map_starts(
        job, sample_items(), attempt_id="attempt-1", allowed_starts={"r1": ["start"], "r2": ["next"]},
        model_call=selective_mapper(calls, respond)))
    assert [row["attempt"] for row in calls] == ["attempt-1", "attempt-2"]
    assert [a["start"] for a in binding["assignments"]] == [None, "next"]
    first = path.with_suffix("") / "attempt-1"
    assert build.read(first / "response.json")["assignments"][0]["start"] == "next"
    assert "allowed_starts" in build.read(first / "invalid.json")["error"]


@pytest.mark.parametrize("include_fresh", [False, True])
def test_selective_mapping_exhaustion_retains_errors_without_binding(fixture, include_fresh):
    root, raw = fixture
    job = plugin_job(root, raw)
    calls = []

    def respond(work, request):
        return {"assignments": [{"item_id": "r2" if include_fresh else "r1", "start": "next",
                                  "reason": "Invalid: excluded item or unauthorized control"}]}

    with pytest.raises(sm.InvalidMapping, match="2 invalid attempts; no start binding written"):
        asyncio.run(sm.map_starts(
            job, sample_items(), attempt_id="attempt-1", allowed_starts={"r1": ["start"], "r2": []},
            max_attempts=2, model_call=selective_mapper(calls, respond)))
    assert len(calls) == 2
    directory = build.job_path(job) / "start-bindings"
    assert not list(directory.glob("*.json"))
    assert len(list(directory.glob("*/attempt-*/invalid.json"))) == 2
    assert [c["id"] for c in calls[0]["request"]["controls"]] == ["start"]


def test_selective_cache_isolates_permissions_harness_and_prompt_without_changing_legacy(fixture, monkeypatch):
    root, raw = fixture
    job = plugin_job(root, raw)
    items, calls = sample_items(), []
    legacy_calls = []
    old_path, legacy, _ = asyncio.run(sm.map_starts(
        job, items, attempt_id="attempt-1", model_call=mapper(legacy_calls)))
    package = build.artifact(job, "attempt-1")[1]
    expected = fingerprint({"plugin_id": package["plugin_id"], "items_sha256": sm.specification_hash(items)})[:16]
    assert old_path.name == f"{expected}.json" and "allowed_starts_sha256" not in legacy

    def run(allowed, harness="assembly-a"):
        return asyncio.run(sm.map_starts(job, items, attempt_id="attempt-1", allowed_starts=allowed,
                                        harness_id=harness, model_call=selective_mapper(calls)))

    allowed = {"r1": ["start", "next"], "r2": []}
    first = run(allowed)
    assert first[0] != old_path and first[1]["binding_id"] != legacy["binding_id"]
    reordered = {"r2": [], "r1": ["next", "start"]}
    assert run(reordered) == (*first[:2], True)
    second = run({"r1": ["next"], "r2": []})
    third = run(allowed, "assembly-b")
    monkeypatch.setattr(sm, "PROMPT", sm.PROMPT + "\nAdditional assembly instruction.\n")
    fourth = run(allowed)
    assert len({row[0] for row in (first, second, third, fourth)}) == 4
    assert len({row[1]["binding_id"] for row in (first, second, third, fourth)}) == 4
    assert len(calls) == 4
    assert asyncio.run(sm.map_starts(job, items, attempt_id="attempt-1", harness_id="changed",
                                    model_call=mapper(legacy_calls))) == (old_path, legacy, True)
    assert len(legacy_calls) == 1


@pytest.mark.parametrize("defect", ["permission", "policy_hash", "harness", "prompt"])
def test_selective_cache_revalidates_permissions_and_mapping_identity(fixture, defect):
    root, raw = fixture
    job = plugin_job(root, raw)
    calls = []
    allowed = {"r1": ["start"], "r2": []}
    kwargs = {"attempt_id": "attempt-1", "allowed_starts": allowed, "model_call": selective_mapper(calls)}
    path, binding, _ = asyncio.run(sm.map_starts(job, sample_items(), **kwargs))
    if defect == "permission":
        binding["assignments"][1]["start"] = "next"
    elif defect == "policy_hash":
        binding["allowed_starts_sha256"] = "0" * 64
    elif defect == "harness":
        binding["harness"] = "another-assembly-model"
    else:
        binding["prompt_sha256"] = "0" * 64
    binding["binding_id"] = fingerprint({k: v for k, v in binding.items() if k != "binding_id"})
    write_json(path, binding)
    with pytest.raises(ValueError, match="allowed_starts|different harness or prompt"):
        asyncio.run(sm.map_starts(job, sample_items(), **kwargs))
    assert len(calls) == 1

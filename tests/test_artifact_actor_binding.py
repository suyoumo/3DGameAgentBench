"""Catch actor configuration mistakes before a paid acquisition review."""
import asyncio
from copy import deepcopy

import pytest

from scripts import run_artifact_validation as driver
from test_artifact_safe_subplan import advisory_setup
from test_artifact_validation import setup


def adaptive(setup, actor):
    scenario = setup[2]["scenarios"][0]
    scenario.update(acquisition_mode="adaptive", adaptive_policy={"harness_id": actor}, actions=[])


@pytest.mark.parametrize("actor", [
    "deepseek-api+MiniMax-MiniFlash",
    "deepseek-api+MiniMax-M3.5-Flash",
    "codex+gpt-6.1-sol",
])
def test_builder_actor_typo_uses_host_executor_and_preserves_raw_answer(setup, tmp_path, actor):
    source, spec, raw, _, policy, calls, captures = setup
    adaptive(setup, actor)
    original = deepcopy(raw)
    work = tmp_path / "attempt"
    asyncio.run(driver._acquire_candidate(
        work, spec, source, "index.html", policy, driver.Pool(10)))
    assert len(calls) == 2 and len(captures) == 1
    assert driver.read(work / "candidate.json") == raw == original
    saved = driver.read(work / "plan.json")
    assert saved["scenarios"][0]["adaptive_policy"]["harness_id"] == policy["harness"]
    binding = driver.read(work / "actor-binding.json")
    assert binding["candidate_sha256"] == driver.canonical_hash(raw)
    assert binding["changes"] == [{
        "scenario_id": raw["scenarios"][0]["id"],
        "builder_harness": actor, "host_harness": policy["harness"],
    }]
    assert driver.read(work / "review-identity.json")["inputs"]["plan.json"] == saved
    schema = driver.read(work / "build-identity.json")["inputs"]["schema.json"]
    assert schema["$defs"]["AdaptivePolicy"]["properties"]["harness_id"]["const"] == policy["harness"]


def test_bound_capture_resumes_without_rebuilding_and_detects_changed_binding(setup, tmp_path, monkeypatch):
    source, spec, raw, _, policy, calls, captures = setup
    adaptive(setup, "typo-from-builder")
    origin, work = tmp_path / "original", tmp_path / "resumed"
    asyncio.run(driver._acquire_candidate(
        origin, spec, source, "index.html", policy, driver.Pool(10)))
    before = driver.files(origin)

    async def forbidden(*args, **kwargs):
        pytest.fail("Host actor binding must not repeat successful planning or capture")

    monkeypatch.setattr(driver, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    for destination, kwargs in [(origin, {}), (work, {"reuse_from": origin})]:
        asyncio.run(driver._acquire_candidate(
            destination, spec, source, "index.html", policy, driver.Pool(10), **kwargs))
        assert driver.read(destination / "actor-binding.json") == driver.read(origin / "actor-binding.json")
        assert driver.read(destination / "candidate.json") == raw
    assert len(calls) == 2 and len(captures) == 1 and driver.files(origin) == before
    binding = driver.read(work / "actor-binding.json")
    binding["changes"][0]["host_harness"] = "changed-host"
    driver.write(work / "actor-binding.json", binding)
    with pytest.raises(driver.IntegrityError, match="host actor binding changed"):
        asyncio.run(driver._acquire_candidate(
            work, spec, source, "index.html", policy, driver.Pool(10)))


def test_matching_actor_reaches_review_without_rewriting_candidate(setup, tmp_path):
    source, spec, raw, _, policy, calls, captures = setup
    adaptive(setup, policy["harness"])
    original = deepcopy(raw)
    work = tmp_path / "attempt"
    asyncio.run(driver._acquire_candidate(
        work, spec, source, "index.html", policy, driver.Pool(10)))
    assert len(calls) == 2 and len(captures) == 1
    assert driver.read(work / "candidate.json") == raw == original
    build = driver.read(work / "build-identity.json")
    review = driver.read(work / "review-identity.json")
    assert build["inputs"]["schema.json"] == review["inputs"]["schema.json"]


def test_legacy_completed_capture_keeps_original_schema_and_calls(setup, tmp_path, monkeypatch):
    source, spec, _, _, policy, calls, captures = setup
    adaptive(setup, policy["harness"])
    origin, work = tmp_path / "legacy", tmp_path / "resumed"
    with monkeypatch.context() as patch:
        patch.setattr(driver, "plan_schema_for_request", lambda request: driver.Plan.model_json_schema())
        asyncio.run(driver._acquire_candidate(
            origin, spec, source, "index.html", policy, driver.Pool(10)))
    legacy_schema = driver.read(origin / "build-identity.json")["inputs"]["schema.json"]
    assert "const" not in legacy_schema["$defs"]["AdaptivePolicy"]["properties"]["harness_id"]
    before = driver.files(origin)

    async def forbidden(*args, **kwargs):
        pytest.fail("An unchanged complete capture must not make new calls or execute")

    monkeypatch.setattr(driver, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    asyncio.run(driver._acquire_candidate(
        work, spec, source, "index.html", policy, driver.Pool(10), reuse_from=origin))
    assert len(calls) == 2 and len(captures) == 1
    assert driver.read(work / "build-identity.json")["inputs"]["schema.json"] == legacy_schema
    assert driver.files(origin) == before


def test_legacy_safe_capture_ignores_actor_of_already_withheld_scene(setup, tmp_path, monkeypatch):
    advisory_setup(setup)
    source, spec, raw, _, policy, calls, captures = setup
    raw["scenarios"][0].update(
        acquisition_mode="adaptive", adaptive_policy={"harness_id": "old-mistyped-actor"}, actions=[])
    origin = tmp_path / "legacy"
    # Reproduce the old runner: the independent audit withholds the faulty
    # first scene and captures its valid fixed-action sibling.
    with monkeypatch.context() as patch:
        patch.setattr(driver, "plan_schema_for_request", lambda request: driver.Plan.model_json_schema())
        patch.setattr(driver, "validate_plan_actor_binding", lambda *args: None)
        patch.setattr(driver, "bind_plan_actor", lambda *args: [])
        asyncio.run(driver._acquire_candidate(
            origin, spec, source, "index.html", policy, driver.Pool(10), retain_safe_subplan=True))
    assert [s["id"] for s in driver.read(origin / "plan.json")["scenarios"]] == ["shot"]
    before = driver.files(origin)

    async def forbidden(*args, **kwargs):
        pytest.fail("Retained safe siblings must not be rebuilt, reviewed or recaptured")

    monkeypatch.setattr(driver, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    for work, kwargs in [(origin, {}), (tmp_path / "resumed", {"reuse_from": origin})]:
        asyncio.run(driver._acquire_candidate(
            work, spec, source, "index.html", policy, driver.Pool(10),
            retain_safe_subplan=True, **kwargs))
        assert driver.read(work / "candidate.json") == raw
        assert [s["id"] for s in driver.read(work / "plan.json")["scenarios"]] == ["shot"]
    assert len(calls) == 2 and len(captures) == 1
    assert driver.files(origin) == before


def test_host_bound_actor_keeps_advisory_projection_verifiable(setup, tmp_path, monkeypatch):
    advisory_setup(setup)
    source, spec, raw, _, policy, calls, captures = setup
    adaptive(setup, "builder-typo")
    origin = tmp_path / "original"
    asyncio.run(driver._acquire_candidate(
        origin, spec, source, "index.html", policy, driver.Pool(10), retain_safe_subplan=True))
    before = driver.files(origin)
    assert driver.advisory_blocked_cases(origin)

    async def forbidden(*args, **kwargs):
        pytest.fail("Verified safe scene and planning must be reused")

    monkeypatch.setattr(driver, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    for work, kwargs in [(origin, {}), (tmp_path / "resumed", {"reuse_from": origin})]:
        asyncio.run(driver._acquire_candidate(
            work, spec, source, "index.html", policy, driver.Pool(10),
            retain_safe_subplan=True, **kwargs))
        assert driver.advisory_blocked_cases(work) == driver.advisory_blocked_cases(origin)
    assert len(calls) == 2 and len(captures) == 1 and driver.files(origin) == before

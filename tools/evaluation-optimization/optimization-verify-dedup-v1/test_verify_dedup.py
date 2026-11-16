"""Offline B1+B2 tests for the actor-vd-v1 judge-vote CPU dedup optimization.

Zero API, zero credentials, zero browser. Three groups:

(a) B2 material cache: a cached judgment transport is byte-identical to a fresh
    assembly (including with a different retry prompt and with check_scope
    ordering), the assembly itself runs once per frozen input identity (base
    shared across scopes) and once per scope, and any disk-input change
    (content or stat) invalidates the key.
(b) B1 verify cadence: evaluator fingerprinting runs full only at batch start
    and batch end, incremental checks still reject changed frozen bytes, and a
    stat-preserving rewrite is rejected by the batch-end full check.
(c) B1 resume sampling: cached completed slots are fully revalidated only on
    the deterministic sample (every fifth job plus the last); a sampled slot's
    tampered receipt is still rejected, and non-sampled resumes spend no calls.
"""
import asyncio
import json
from pathlib import Path
import sys

import pytest

HERE = Path(__file__).resolve().parent
ACTOR = HERE / "actor-vd-v1"
sys.path[:0] = [str(ACTOR), str(ACTOR / "runtime_module"), str(ACTOR / "tests")]

from app.services import scene_harness  # noqa: E402
from scripts import run_full_task_evaluation as driver  # noqa: E402
import test_full_task_evaluation as full_task  # noqa: E402


def judgment_targets(work):
    """One (scenario_id, atom_id, case_id) triple per planned slot job."""
    plan = driver.Plan.model_validate(driver.read(work / "plan.json"))
    return [(scenario.id, binding.atom_id, binding.case_id)
            for scenario in plan.scenarios for binding in scenario.atomic_checks]


def prepare(work, prompt, name, targets, index, cache=None):
    scenario_id, atom_id, case_id = targets[index]
    return asyncio.run(scene_harness.invoke_json(
        work, prompt, name, "deepseek-api+gpt-test", 1,
        scenario_ids=[scenario_id], atomic_scope=(atom_id, case_id),
        prepare_only=True, material_cache=cache))


def test_cached_transport_is_byte_identical_and_reuses_the_assembly(tmp_path, monkeypatch):
    work, spec, frozen, _ = full_task.checkpoint(tmp_path)
    targets = judgment_targets(work)
    builds = []
    original = scene_harness.source_bundle

    def counted(source_dir, entry):
        builds.append(entry)
        return original(source_dir, entry)

    monkeypatch.setattr(scene_harness, "source_bundle", counted)
    base_prompt = driver.JUDGE_PROMPT
    fresh_a = prepare(work, base_prompt, "judgment-0001-r1-a1", targets, 0)
    cache = {}
    cached_first = prepare(work, base_prompt, "judgment-0001-r1-a2", targets, 0, cache)
    cached_retry = prepare(work, base_prompt + "\nretry feedback\n", "judgment-0001-r1-a3",
                           targets, 0, cache)
    uncached_retry = prepare(work, base_prompt + "\nretry feedback\n", "judgment-0001-r1-a4",
                             targets, 0)
    # Same scope + same frozen inputs: the cached attempt retry reproduces the
    # uncached assembly byte for byte, prompt, images and budget alike.
    assert cached_retry["prompt"] == uncached_retry["prompt"]
    assert cached_retry["images"] == uncached_retry["images"]
    assert cached_retry["prompt_chars"] == uncached_retry["prompt_chars"]
    assert cached_retry["within_character_budget"] == uncached_retry["within_character_budget"]
    assert cached_first["prompt"] == fresh_a["prompt"]
    assert len(cache) == 2  # one shared base material + one scoped transport
    # Three assemblies so far: fresh_a (no cache), cached_first (cache fill) and
    # uncached_retry (no cache); the cached retry itself added none.
    assert builds == ["index.html"] * 3
    # A different slice of the same batch reuses the shared base assembly.
    cached_other = prepare(work, base_prompt, "judgment-0002-r1-a1", targets, 1, cache)
    uncached_other = prepare(work, base_prompt, "judgment-0002-r1-a2", targets, 1)
    assert cached_other["prompt"] == uncached_other["prompt"]
    assert len(builds) == 4 and len(cache) == 3


def test_material_cache_invalidates_on_input_change(tmp_path, monkeypatch):
    work, spec, frozen, _ = full_task.checkpoint(tmp_path)
    targets = judgment_targets(work)
    builds = []
    original = scene_harness.source_bundle

    def counted(source_dir, entry):
        builds.append(entry)
        return original(source_dir, entry)

    monkeypatch.setattr(scene_harness, "source_bundle", counted)
    cache = {}
    base_prompt = driver.JUDGE_PROMPT
    first = prepare(work, base_prompt, "judgment-0001-r1-a1", targets, 0, cache)
    runtime = driver.read(work / "runtime.json")
    runtime[0]["note"] = "changed frozen content"
    driver.write(work / "runtime.json", runtime)
    rebuilt = prepare(work, base_prompt, "judgment-0001-r1-a2", targets, 0, cache)
    assert len(builds) == 2  # runtime content change re-keys the cache
    assert rebuilt["prompt"] != first["prompt"]
    # A stat-only touch of an unchanged source file also re-keys (mtime_ns).
    source = next(path for path in (work / "source").rglob("*") if path.is_file())
    data = source.read_bytes()
    source.write_bytes(data)
    prepare(work, base_prompt, "judgment-0001-r1-a3", targets, 0, cache)
    assert len(builds) == 3


def test_check_scope_order_is_not_conflated_by_the_cache_key(tmp_path):
    work, spec, frozen, _ = full_task.checkpoint(tmp_path)
    targets = judgment_targets(work)
    assert len(targets) >= 2
    first, second = targets[0], targets[1]
    scenario_id = first[0]
    cache = {}
    base_prompt = driver.JUDGE_PROMPT

    def scoped(order):
        return asyncio.run(scene_harness.invoke_json(
            work, base_prompt, f"judgment-prepare-{len(order)}", "deepseek-api+gpt-test", 1,
            scenario_ids=[scenario_id], check_scope=order, prepare_only=True, material_cache=cache))

    forward = scoped([first, second])
    backward = scoped([second, first])
    fresh_backward = asyncio.run(scene_harness.invoke_json(
        work, base_prompt, "judgment-prepare-fresh", "deepseek-api+gpt-test", 1,
        scenario_ids=[scenario_id], check_scope=[second, first], prepare_only=True))
    assert backward["prompt"] == fresh_backward["prompt"]
    assert forward["prompt"] != backward["prompt"]


def test_verify_hashes_the_evaluator_only_at_batch_start_and_end(tmp_path, monkeypatch):
    work, spec, frozen, spec_path = full_task.checkpoint(tmp_path)
    calls = full_task.provider_replies(monkeypatch, spec)
    fingerprints = []
    original = driver.evaluator_fingerprint

    def counted():
        fingerprints.append(original())
        return fingerprints[-1]

    monkeypatch.setattr(driver, "evaluator_fingerprint", counted)
    slots = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert len(calls) == 4 and all(row["judgment_completed"] for row in slots)
    assert len(fingerprints) == 2  # batch start + batch end, nothing per attempt


@pytest.mark.parametrize("changed,error", [
    ("request.json", "Frozen input changed"),
    ("screenshots", "Frozen screenshots changed"),
    ("source/assets/nested.bin", "Frozen source changed"),
    ("evaluator", "Evaluator changed"),
])
def test_incremental_verify_still_rejects_changed_frozen_bytes(
        tmp_path, monkeypatch, changed, error):
    work, spec, frozen, _ = full_task.checkpoint(tmp_path)
    for directory in ("source", "game"):
        asset = work / directory / "assets/nested.bin"
        asset.parent.mkdir()
        asset.write_bytes(b"frozen non-rendered asset")
    frozen["sources"]["1"] = driver.files(work / "source")
    full_task.provider_replies(monkeypatch, spec)
    original, checks = driver.run_local_check, 0

    async def checked(function, *args, **kwargs):
        nonlocal checks
        if function.__name__ == "verify":
            checks += 1
            if checks == 2:  # first incremental check after the batch-start full pass
                if changed == "evaluator":
                    frozen["evaluator_code_sha256"] = "0" * 64
                else:
                    target = (next(path for path in (work / changed).rglob("*") if path.is_file())
                              if changed == "screenshots" else work / changed)
                    target.write_bytes(target.read_bytes() + b"\n")
        return await original(function, *args, **kwargs)

    monkeypatch.setattr(driver, "run_local_check", checked)
    with pytest.raises(ValueError, match=error):
        asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))


def test_batch_end_full_check_rejects_a_stat_preserving_rewrite(tmp_path, monkeypatch):
    work, spec, frozen, _ = full_task.checkpoint(tmp_path)
    full_task.provider_replies(monkeypatch, spec)
    original, checks, tampered = driver.run_local_check, 0, None

    async def checked(function, *args, **kwargs):
        nonlocal checks, tampered
        if function.__name__ == "verify":
            checks += 1
            if checks == 2:
                screenshot = next(path for path in (work / "screenshots").rglob("*") if path.is_file())
                status = screenshot.stat()
                tampered = screenshot.read_bytes()
                screenshot.write_bytes(tampered[:-1] + bytes([tampered[-1] ^ 1]))
                import os
                os.utime(screenshot, ns=(status.st_atime_ns, status.st_mtime_ns))
        return await original(function, *args, **kwargs)

    monkeypatch.setattr(driver, "run_local_check", checked)
    with pytest.raises(ValueError, match="Frozen screenshots changed"):
        asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert tampered is not None


def test_resume_revalidates_cached_slots_only_on_the_deterministic_sample(
        tmp_path, monkeypatch):
    work, spec, frozen, spec_path = full_task.checkpoint(tmp_path)
    calls = full_task.provider_replies(monkeypatch, spec)
    slots = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    original_single, single = driver.validate_single, []
    original_retained, retained = driver.retained_judgment, []

    def counted_single(*args, **kwargs):
        single.append(args)
        return original_single(*args, **kwargs)

    def counted_retained(*args, **kwargs):
        retained.append(args)
        return original_retained(*args, **kwargs)

    monkeypatch.setattr(driver, "validate_single", counted_single)
    monkeypatch.setattr(driver, "retained_judgment", counted_retained)
    again = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert again == slots and len(calls) == 4  # no new provider sends
    # Four jobs: ordinals 0 and 3 are sampled (every fifth plus the last); the
    # other cached slots skip the full retained receipt + host revalidation.
    assert len(retained) == 2 and len(single) == 2
    sampled_slots = {"0001-r1.json", "0002-r2.json"}
    assert {args[1] for args in retained} == {
        driver.read(work / "slots" / name)["process"].removesuffix("-process.json")
        for name in sampled_slots}


def test_resume_still_rejects_a_tampered_sampled_cached_slot(tmp_path, monkeypatch):
    work, spec, frozen, _ = full_task.checkpoint(tmp_path)
    calls = full_task.provider_replies(monkeypatch, spec)
    slots = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    (work / "slots/0001-r1.json").unlink()  # ordinal 0 stays in the sample
    parsed = driver.read(work / slots[0]["judgment"])
    parsed["scenarios"][0]["checks"][0]["status"] = "FAIL"
    driver.write(work / slots[0]["judgment"], parsed)
    original = driver.files(work / "invocations")
    with pytest.raises(ValueError, match="Cached original response changed"):
        asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert len(calls) == 4 and driver.files(work / "invocations") == original
    assert not (work / "slots/0001-r1.json").exists()

"""Regression tests for P10 solidity, accuracy, and efficiency fixes."""
from __future__ import annotations

import asyncio

from app.services import deepseek_judge, scene_harness, scene_repeat
from app.services.lean_assertion import dispatch as lean_dispatch


def test_deterministic_capture_failure_detects_terminal_phase_timeout():
    err = RuntimeError(
        'edge_consistency: action 9 (wait) acquisition timed out; '
        '{"action_index":9,"state":{"phase":"gameover","game_over_cause":"caught"}}; '
        'no game result may be inferred.'
    )
    assert scene_harness.deterministic_capture_failure(err) is True

    non_terminal = RuntimeError(
        'edge_consistency: action 9 (wait) acquisition timed out; '
        '{"action_index":9,"state":{"phase":"running"}}; '
        'no game result may be inferred.'
    )
    assert scene_harness.deterministic_capture_failure(non_terminal) is False


def test_browser_concurrency_slot_serializes_when_limit_one(monkeypatch):
    monkeypatch.setenv("ARENA_MAX_CONCURRENT_BROWSERS", "1")
    active = 0
    peak = 0

    async def worker():
        nonlocal active, peak
        async with scene_harness._browser_concurrency_slot():
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1

    async def run():
        await asyncio.gather(worker(), worker(), worker())

    asyncio.run(run())
    assert peak == 1


def test_scene_repeat_skips_isolated_slot_when_choosing_winner(monkeypatch):
    """If Slot 1 fails host validation (isolated to UNKNOWN) while Slots 2 & 3 are valid PASS,
    repeat fusion must not pick Slot 1's invalid check as winner."""
    from types import SimpleNamespace
    from app.services import atomic_scene

    verdict_slot1 = {
        "scenarios": [{
            "id": "s1",
            "checks": [
                {"atom_id": "a1", "case_id": "c1", "status": "PASS", "reasoning": "invalid slot1"},
            ],
        }]
    }
    verdict_slot2 = {
        "scenarios": [{
            "id": "s1",
            "checks": [
                {"atom_id": "a1", "case_id": "c1", "status": "PASS", "reasoning": "valid slot2"},
            ],
        }]
    }
    verdict_slot3 = {
        "scenarios": [{
            "id": "s1",
            "checks": [
                {"atom_id": "a1", "case_id": "c1", "status": "PASS", "reasoning": "valid slot3"},
            ],
        }]
    }

    def fake_aggregate_atomic(plan, verdict, criteria, specification, runtime, work, **kwargs):
        check = verdict["scenarios"][0]["checks"][0]
        if check["reasoning"] == "invalid slot1":
            return [{
                "criterion_id": "p1",
                "scene_status": "UNKNOWN",
                "diagnostics": [{
                    "id": "a1/c1", "scenario_id": "s1", "atom_id": "a1", "case_id": "c1",
                    "status": "UNKNOWN", "unknown_reason": "host_validation_rejected",
                    "reasoning": "Host validation rejected slot1.",
                }],
            }]
        return [{
            "criterion_id": "p1",
            "scene_status": "PASS",
            "diagnostics": [{
                "id": "a1/c1", "scenario_id": "s1", "atom_id": "a1", "case_id": "c1",
                "status": "PASS", "unknown_reason": None,
                "reasoning": check["reasoning"],
            }],
        }]

    monkeypatch.setattr(atomic_scene, "aggregate_atomic", fake_aggregate_atomic)
    plan = SimpleNamespace(scenarios=[SimpleNamespace(id="s1", atomic_checks=[])])
    results, merged, _repeat_meta = scene_repeat.fusion_repeat_judgments(
        plan,
        [verdict_slot1, verdict_slot2, verdict_slot3],
        criteria=[{"id": "p1"}],
        specification={"detailed_rubrics": {"rubrics": []}},
        runtime=[],
        work=None,
    )
    assert results[0]["diagnostics"][0]["status"] == "PASS"
    assert merged["scenarios"][0]["checks"][0]["reasoning"] == "valid slot2"


def test_transport_image_cache_reuses_encoded_bytes(tmp_path):
    from PIL import Image

    img_path = tmp_path / "shot.png"
    Image.new("RGB", (1280, 720), color=(30, 60, 90)).save(img_path)
    raw_bytes = img_path.read_bytes()
    deepseek_judge._TRANSPORT_IMAGE_CACHE.clear()

    raw1, mime1, meta1 = deepseek_judge._encode_image_for_transport(raw_bytes, img_path, 640)
    assert meta1["transport_resized"] is True
    assert meta1["transport_width"] == 640
    assert len(deepseek_judge._TRANSPORT_IMAGE_CACHE) == 1

    raw2, mime2, meta2 = deepseek_judge._encode_image_for_transport(raw_bytes, img_path, 640)
    assert raw2 == raw1
    assert mime2 == mime1
    assert meta2 == meta1


def test_dispatch_run_repeated_reaggregates_parent_row(monkeypatch):
    """Verify dispatch.run_plan re-aggregates parent passed/scene_status after repeat fusion."""
    from app.services.lean_assertion import recovery

    criteria = [{"id": "p1", "description": "Jump", "weight": 1.0}]
    seed_results = [{
        "criterion_id": "p1",
        "passed": False,
        "scene_status": "UNKNOWN",
        "diagnostics": [{
            "id": "a1/c1", "atom_id": "a1", "case_id": "c1", "status": "UNKNOWN",
            "dimension": "gameplay", "category": "core", "role": "requirement",
            "reasoning": "initial unknown",
            "unknown_reason": "unplannable_adapter_route",
            "judgment_completed": False,
        }],
    }]

    calls = 0

    async def fake_recover(*, results, **kwargs):
        nonlocal calls
        calls += 1
        # Repeat 1 says PASS, Repeat 2 says FAIL -> fusion must withdraw to UNKNOWN
        # and parent_row must be re-aggregated to passed=False / scene_status=UNKNOWN.
        verdict = "PASS" if calls == 1 else "FAIL"
        results[0]["diagnostics"][0]["status"] = verdict
        results[0]["diagnostics"][0]["judgment_completed"] = True
        results[0]["diagnostics"][0]["unknown_reason"] = None
        results[0]["passed"] = (verdict == "PASS")
        results[0]["scene_status"] = verdict
        return results, {"decided": 1}

    monkeypatch.setattr(recovery, "recover", fake_recover)
    plan = lean_dispatch.Plan(
        task="T001",
        buckets={"state": ["a1"]},
    )
    out, _report = asyncio.run(lean_dispatch.run_plan(
        plan=plan,
        results=seed_results,
        specification={"detailed_rubrics": {"rubrics": []}},
        criteria=criteria,
        source="/tmp",
        entry="index.html",
        task_prompt="demo",
        model_call=None,
        harness_id="deepseek-api+MiniMax-M3.1-Flash",
        repeats=2,
    ))
    assert out[0]["diagnostics"][0]["status"] == "UNKNOWN"
    assert out[0]["passed"] is False
    assert out[0]["scene_status"] == "UNKNOWN"


def test_effective_decision_timeout_s_respects_floor(monkeypatch):
    from app.services.scene_adaptive import AdaptivePolicy, effective_decision_timeout_s

    policy = AdaptivePolicy(harness_id="deepseek-api+MiniMax-M3.1-Flash", decision_timeout_s=30)
    monkeypatch.delenv("ARENA_ADAPTIVE_MIN_DECISION_TIMEOUT_S", raising=False)
    assert effective_decision_timeout_s(policy) == 30

    monkeypatch.setenv("ARENA_ADAPTIVE_MIN_DECISION_TIMEOUT_S", "90")
    assert effective_decision_timeout_s(policy) == 90

    longer_policy = AdaptivePolicy(harness_id="deepseek-api+MiniMax-M3.1-Flash", decision_timeout_s=120)
    assert effective_decision_timeout_s(longer_policy) == 120


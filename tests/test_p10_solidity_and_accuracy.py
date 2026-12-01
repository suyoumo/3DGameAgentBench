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


def test_truncation_stepdown_disabled_for_judgment_but_active_for_other_calls(tmp_path, monkeypatch):
    import json
    import pytest
    from app.services.scoring import JudgeUnmeasurable

    class _FakeResp:
        def __init__(self, body: dict):
            self._raw = json.dumps(body).encode("utf-8")
            self.status = 200
            self.headers = {"content-type": "application/json"}

        def read(self):
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setenv("JUDGE_API_KEY", "test-secret-key")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://api.stepfun.com/step_plan/v1")
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    monkeypatch.setenv("ARENA_TRUNCATION_EFFORT_STEPDOWN", "true")

    # (1) judgment and judgment-* must NOT step down reasoning_effort (preserves judge_identity across slots)
    for call_name in ("judgment", "judgment-001"):
        seen: list[dict] = []

        def fake_urlopen_trunc(req, timeout=None):
            seen.append(json.loads(req.data.decode("utf-8")))
            return _FakeResp({
                "model": "step-5-preview",
                "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
            })

        monkeypatch.setattr(deepseek_judge.urllib.request, "urlopen", fake_urlopen_trunc)
        with pytest.raises(JudgeUnmeasurable) as exc:
            deepseek_judge.invoke_deepseek_json(
                tmp_path / call_name, "judge scene", call_name, "step-5-preview", 30, [],
            )
        assert exc.value.kind == "truncated"
        assert len(seen) == 1
        assert seen[0]["reasoning_effort"] == "high"

    # (2) non-judgment calls (plan, review, lean-agent) still step down once on truncation
    for call_name in ("plan", "review", "lean-agent"):
        seen = []

        def fake_urlopen_stepdown(req, timeout=None):
            seen.append(json.loads(req.data.decode("utf-8")))
            if len(seen) == 1:
                return _FakeResp({
                    "model": "step-5-preview",
                    "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                })
            return _FakeResp({
                "model": "step-5-preview",
                "choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
            })

        monkeypatch.setattr(deepseek_judge.urllib.request, "urlopen", fake_urlopen_stepdown)
        res = deepseek_judge.invoke_deepseek_json(
            tmp_path / call_name, "do work", call_name, "step-5-preview", 30, [],
        )
        assert res == {"ok": True}
        assert len(seen) == 2
        assert seen[0]["reasoning_effort"] == "high"
        assert seen[1]["reasoning_effort"] == "medium"


def test_lean_browser_pool_new_context_respects_max_concurrent_browsers(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.services.lean_assertion.agent_loop import LeanBrowserPool

    monkeypatch.setenv("ARENA_MAX_CONCURRENT_LEAN_CONTEXTS", "1")
    monkeypatch.setenv("ARENA_MAX_CONCURRENT_BROWSERS", "1")
    entry = tmp_path / "index.html"
    entry.write_text("<html></html>")

    class _FakeCtx:
        async def close(self):
            pass

    class _FakeBrowser:
        def is_connected(self) -> bool:
            return True

        async def new_context(self, viewport=None):
            return _FakeCtx()

        async def close(self):
            pass

    class _FakeChromium:
        async def launch(self, headless=True, args=None):
            return _FakeBrowser()

    class _FakePW:
        async def __aenter__(self):
            return SimpleNamespace(chromium=_FakeChromium())

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _FakeServer:
        def shutdown(self):
            pass

        def server_close(self):
            pass

    active = 0
    peak = 0
    global_slot_acquired_while_context_open = False

    async def _run():
        nonlocal active, peak, global_slot_acquired_while_context_open
        async with LeanBrowserPool(
            entry,
            playwright_factory=lambda: _FakePW(),
            serve_fn=lambda _: (_FakeServer(), "http://127.0.0.1:45678/index.html"),
        ) as pool:
            async def _worker():
                nonlocal active, peak, global_slot_acquired_while_context_open
                async with pool.new_context() as (_ctx, _url):
                    active += 1
                    peak = max(peak, active)
                    # While a lean context is open (e.g. waiting on LLM turns), the global
                    # execute_plan browser slot must NOT be starved.
                    async with scene_harness._browser_concurrency_slot():
                        global_slot_acquired_while_context_open = True
                    await asyncio.sleep(0.02)
                    active -= 1

            await asyncio.gather(_worker(), _worker(), _worker())

    asyncio.run(_run())
    assert peak == 1
    assert global_slot_acquired_while_context_open is True


def test_scene_repeat_two_host_rejected_slots_stay_incomplete(monkeypatch):
    """PR #208 finding 3.7: two host_validation_rejected slots must NEVER be marked
    judgment_completed=True or all_state_agreement=True."""
    from types import SimpleNamespace
    from app.services import atomic_scene

    verdict1 = {"scenarios": [{"id": "s1", "checks": [
        {"atom_id": "a1", "case_id": "c1", "status": "PASS", "reasoning": "bad1"},
    ]}]}
    verdict2 = {"scenarios": [{"id": "s1", "checks": [
        {"atom_id": "a1", "case_id": "c1", "status": "PASS", "reasoning": "bad2"},
    ]}]}

    def fake_aggregate_atomic(plan, verdict, criteria, specification, runtime, work, **kwargs):
        check = verdict["scenarios"][0]["checks"][0]
        if check["reasoning"] in {"bad1", "bad2"}:
            return [{
                "criterion_id": "p1",
                "scene_status": "UNKNOWN",
                "diagnostics": [{
                    "id": "a1/c1", "scenario_id": "s1", "atom_id": "a1", "case_id": "c1",
                    "status": "UNKNOWN", "judgment_completed": False,
                    "unknown_reason": "host_validation_rejected",
                    "reasoning": "Host validation rejected this check.",
                }],
            }]
        return [{
            "criterion_id": "p1",
            "scene_status": "UNKNOWN",
            "diagnostics": [{
                "id": "a1/c1", "scenario_id": "s1", "atom_id": "a1", "case_id": "c1",
                "status": "UNKNOWN", "judgment_completed": False,
                "unknown_reason": check.get("unknown_reason"),
                "reasoning": check.get("reasoning", ""),
            }],
        }]

    monkeypatch.setattr(atomic_scene, "aggregate_atomic", fake_aggregate_atomic)
    plan = SimpleNamespace(scenarios=[SimpleNamespace(id="s1", atomic_checks=[])])
    results, _merged, _meta = scene_repeat.fusion_repeat_judgments(
        plan, [verdict1, verdict2],
        criteria=[{"id": "p1"}],
        specification={"detailed_rubrics": {"rubrics": []}},
        runtime=[], work=None,
    )
    diag = results[0]["diagnostics"][0]
    assert diag["status"] == "UNKNOWN"
    assert diag["judgment_completed"] is False
    assert diag["repeat_summary"]["judgments_completed"] is False
    assert diag["repeat_summary"]["completed_repeats"] == 0
    assert results[0]["judgments_completed"] is False


def test_scene_repeat_one_host_rejected_plus_one_unknown_stays_incomplete(monkeypatch):
    """PR #208 finding 3.7: one host_validation_rejected + one valid UNKNOWN must stay incomplete."""
    from types import SimpleNamespace
    from app.services import atomic_scene

    verdict1 = {"scenarios": [{"id": "s1", "checks": [
        {"atom_id": "a1", "case_id": "c1", "status": "PASS", "reasoning": "bad1"},
    ]}]}
    verdict2 = {"scenarios": [{"id": "s1", "checks": [
        {"atom_id": "a1", "case_id": "c1", "status": "UNKNOWN", "unknown_reason": "insufficient_evidence",
         "reasoning": "genuinely unclear"},
    ]}]}

    def fake_aggregate_atomic(plan, verdict, criteria, specification, runtime, work, **kwargs):
        check = verdict["scenarios"][0]["checks"][0]
        if check["reasoning"] == "bad1":
            return [{
                "criterion_id": "p1",
                "scene_status": "UNKNOWN",
                "diagnostics": [{
                    "id": "a1/c1", "scenario_id": "s1", "atom_id": "a1", "case_id": "c1",
                    "status": "UNKNOWN", "judgment_completed": False,
                    "unknown_reason": "host_validation_rejected",
                    "reasoning": "Host validation rejected this check.",
                }],
            }]
        return [{
            "criterion_id": "p1",
            "scene_status": "UNKNOWN",
            "diagnostics": [{
                "id": "a1/c1", "scenario_id": "s1", "atom_id": "a1", "case_id": "c1",
                "status": "UNKNOWN", "judgment_completed": True,
                "unknown_reason": check.get("unknown_reason"),
                "reasoning": check.get("reasoning", ""),
            }],
        }]

    monkeypatch.setattr(atomic_scene, "aggregate_atomic", fake_aggregate_atomic)
    plan = SimpleNamespace(scenarios=[SimpleNamespace(id="s1", atomic_checks=[])])
    results, _merged, _meta = scene_repeat.fusion_repeat_judgments(
        plan, [verdict1, verdict2],
        criteria=[{"id": "p1"}],
        specification={"detailed_rubrics": {"rubrics": []}},
        runtime=[], work=None,
    )
    diag = results[0]["diagnostics"][0]
    assert diag["status"] == "UNKNOWN"
    assert diag["judgment_completed"] is False
    assert diag["repeat_summary"]["judgments_completed"] is False
    assert diag["repeat_summary"]["completed_repeats"] == 1


def test_launch_eval_from_pack_defaults_to_strict_drift():
    from scripts import launch_eval_from_pack as launcher

    args = launcher.build_parser().parse_args([
        "--runs-dir", "/tmp/runs",
        "--pack-dir", "/tmp/pack",
        "--output-dir", "/tmp/out",
    ])
    assert args.allow_drift is False




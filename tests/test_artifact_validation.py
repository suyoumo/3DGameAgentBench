"""Offline acquisition/resume checks; provider and browser never leave fixtures."""
import asyncio
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta
from io import BytesIO
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import urllib.error

import pytest

from app.services.scene_harness import InvalidAttempt
from app.services.scoring import JudgeUnmeasurable
from scripts import run_artifact_validation as driver
from test_atomic_scene import candidate, specification


@pytest.fixture
def setup(tmp_path, monkeypatch):
    policy = {"concurrency": 10, "harness": "deepseek-api+gpt-test", "max_attempts": 1,
              "timeout_seconds": 1, "base_url": "https://offline.invalid/v1",
              "api_protocol": "openai", "transport": "offline", "reasoning_effort": "high",
              "max_output_tokens": 4096}
    for key, value in {
        "JUDGE_API_KEY": "offline-fixture", "JUDGE_USE_CURL": "0",
        "JUDGE_BASE_URL": policy["base_url"], "JUDGE_API_PROTOCOL": "openai",
        "JUDGE_TRANSPORT": "offline", "JUDGE_REASONING_EFFORT": "high",
        "JUDGE_MAX_OUTPUT_TOKENS": "4096", "JUDGE_DISABLE_THINKING": "0",
    }.items():
        monkeypatch.setenv(key, value)
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("<html><script>window.count=0;</script></html>")
    original = specification()
    # A same-checkpoint sibling is source context, not a second scored parent.
    original["input"]["rubrics"].append({"id": "C2", "text": "Click creates one projectile", "weight": 1})
    refs = original["detailed_rubrics"]["rubrics"][0]["atoms"][0]["source_refs"]
    refs.append({**refs[0], "criterion_id": "C2", "purpose": "definition"})
    spec = driver.project_parent(original, "C1", "a" * 64)
    plan = candidate(spec)
    plan["insertions"] = [{"path": "index.html", "before": "</script>",
                           "code": "window.__test_read=()=>window.count;",
                           "rationale": "Expose an inert read"}]
    review = {"approved": True, "issues": [], "reasoning": "Inert source bridge"}
    calls, captures = [], []

    def provider(request, **kwargs):
        body = json.loads(request.data)
        prompt = body["messages"][1]["content"][0]["text"]
        raw = plan if prompt.startswith(driver.BUILD_PROMPT) else review
        calls.append(prompt)
        return BytesIO(json.dumps({"model": "gpt-test", "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(raw)}}]}).encode())

    async def execute(game, entry, parsed, work, **kwargs):
        captures.append(work)
        return []

    monkeypatch.setattr("urllib.request.urlopen", provider)
    monkeypatch.setattr(driver, "execute_plan", execute)
    monkeypatch.setattr(driver, "validate_captured_runtime", lambda *args, **kwargs: None)
    monkeypatch.setattr(driver, "check_inserted_javascript", lambda *args: {"valid": True})
    return source, spec, plan, review, policy, calls, captures


def acquire(setup, work):
    source, spec, _, _, policy, _, _ = setup
    return asyncio.run(driver.acquire(work, spec, source, "index.html", policy, driver.Pool(10)))


def test_projection_keeps_cross_parent_source_and_all_children(setup):
    _, spec, _, _, _, _, _ = setup
    assert [r["id"] for r in spec["input"]["rubrics"]] == ["C1", "C2"]
    assert [r["criterion_id"] for r in spec["detailed_rubrics"]["rubrics"]] == ["C1"]
    assert spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["source_refs"][1]["criterion_id"] == "C2"


def test_resume_reuses_provider_receipts_and_reviewed_bridge(setup, tmp_path):
    work = tmp_path / "run"
    acquire(setup, work)
    assert len(setup[-2]) == 2 and len(setup[-1]) == 1
    request = driver.read(work / "request.json")
    assert [r["id"] for r in request["criteria"]] == ["C1"]
    assert driver.files(work / "game") != driver.files(work / "source")
    receipt = driver.read(work / "capture-completed.json")
    invocations = driver.files(work / "invocations")
    driver.write(work / "validation-status.json", {"status": "COMPLETED"})
    driver.write(work / "evaluation-record.json", {"mutable": True})
    acquire(setup, work)
    assert len(setup[-2]) == 2 and len(setup[-1]) == 1
    assert driver.read(work / "capture-completed.json") == receipt
    assert driver.files(work / "invocations") == invocations


def test_scheduling_policy_changes_reuse_capture_without_model_calls(setup, tmp_path, monkeypatch):
    origin, work = tmp_path / "original", tmp_path / "rescheduled"
    acquire(setup, origin)
    policy = {**setup[4], "concurrency": 40, "parent_concurrency": 20, "requests_per_minute": 120}
    before = driver.files(origin)

    async def forbidden(*args, **kwargs):
        pytest.fail("Verified evidence reuse must not dispatch or recapture")

    monkeypatch.setattr(driver, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    pool = driver.Pool(40, requests_per_minute=120)
    assert asyncio.run(driver.acquire(
        work, setup[1], setup[0], "index.html", policy, pool, reuse_from=origin)) == work
    assert pool.limiter.next_dispatch == 0
    assert driver.files(origin) == before
    assert driver.files(work / "game") == driver.files(origin / "game")


@pytest.mark.parametrize("changed", ["source", "request", "plan", "review", "game", "policy", "parameters"])
def test_resume_rejects_changed_inputs_without_new_calls(setup, tmp_path, monkeypatch, changed):
    work = tmp_path / "run"
    acquire(setup, work)
    if changed in {"source", "game"}:
        path = setup[0] / "index.html" if changed == "source" else work / "game" / "index.html"
        path.write_text(path.read_text() + "changed")
    elif changed == "policy":
        setup[4]["timeout_seconds"] = 2
    elif changed == "parameters":
        monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "5000")
    else:
        path = work / f"{changed}.json"
        value = driver.read(path)
        value["tampered"] = True
        driver.write(path, value)
    with pytest.raises((ValueError, InvalidAttempt)):
        acquire(setup, work)
    assert len(setup[-2]) == 2 and len(setup[-1]) == 1


def test_local_preflight_runs_once_and_preserves_original_cause(setup, tmp_path, monkeypatch):
    work = tmp_path / "run"
    source, spec, _, _, policy, calls, _ = setup
    count = []

    async def fail(*args, **kwargs):
        count.append(1)
        raise ValueError("Local payload failure before a transmission receipt")

    monkeypatch.setattr(driver, "invoke_json", fail)
    policy["max_attempts"] = 3
    for _ in range(2):
        with pytest.raises(driver.LocalPreflightError, match="Local payload failure"):
            acquire(setup, work)
    assert len(count) == 1 and not calls
    assert driver.read(work / "build-preflight-failure.json")["model_calls"] == 0
    assert len(list(work.glob("build-*-attempt.json"))) == 1
    assert not (work / "acquisition-attempts").exists()


@pytest.mark.parametrize("kind", ["measurement", "specification", "adapter"])
def test_advisory_findings_are_retained_and_safe_capture_proceeds(setup, tmp_path, kind):
    source, spec, plan, review, policy, _, captures = setup
    semantic = spec.pop("semantic_review")
    spec.update(assurance_mode="advisory_audit", semantic_audit=semantic,
                joint_audit={"checked_original_ids": ["C1", "C2"], "checked_parent_ids": ["C1"],
                             "issues": [], "semantic_audit": semantic})
    review.clear()
    review.update(checked_scenario_ids=["shot"], bridge_safety="inert",
                  bridge_reason="No active bridge effects", issues=[
                      {"kind": kind, "scenario_ids": ["shot"], "reason": "Retained independent finding"}])
    work = tmp_path / "run"
    if kind == "adapter":
        selected = acquire(setup, work)
        assert selected == work / "acquisition-attempts/003"
        assert driver.read(selected / "plan.json")["scenarios"] == []
        assert len(driver.advisory_blocked_cases(selected)) == 1
        assert not captures
    else:
        acquire(setup, work)
        acquire(setup, work)
        assert len(captures) == 1
    assert driver.read(work / "review.json") == review


def test_all_model_roles_share_ten_slots_and_browsers_are_limited_to_two(monkeypatch):
    active = {"api": 0, "browser": 0}
    peak = active.copy()

    async def remote(*args, **kwargs):
        active["api"] += 1
        peak["api"] = max(peak["api"], active["api"])
        await asyncio.sleep(0.002)
        active["api"] -= 1
        return {}

    monkeypatch.setattr(driver, "invoke_json", remote)

    async def run():
        pool = driver.Pool(10)

        async def capture():
            async with pool.browsers:
                active["browser"] += 1
                peak["browser"] = max(peak["browser"], active["browser"])
                await pool.call()  # Adaptive call inside browser occupancy.
                active["browser"] -= 1

        async def judge():
            async with pool.limiter:  # Same semaphore supplied to judge_checkpoint.
                await remote()

        await asyncio.gather(*(pool.call() for _ in range(12)),
                             *(capture() for _ in range(6)), *(judge() for _ in range(12)))

    asyncio.run(run())
    assert peak == {"api": 10, "browser": 2}


def test_api_pool_allows_150_inflight_and_queues_the_next(monkeypatch):
    async def exercise():
        pool = driver.Pool(150)
        full, release = asyncio.Event(), asyncio.Event()
        entered = []

        async def invoke(index):
            entered.append(index)
            if len(entered) == 150:
                full.set()
            await release.wait()
            return {}

        monkeypatch.setattr(driver, "invoke_json", invoke)
        calls = [asyncio.create_task(pool.call(index)) for index in range(151)]
        try:
            await asyncio.wait_for(full.wait(), 2)
            await asyncio.sleep(0)
            assert len(entered) == 150
        finally:
            release.set()
            await asyncio.gather(*calls)
        assert len(entered) == 151

    asyncio.run(exercise())


@pytest.mark.parametrize("invalid", [0, 151, True, False, 1.5])
def test_api_concurrency_rejects_values_outside_measured_range(invalid):
    with pytest.raises(ValueError, match="API concurrency"):
        driver.Pool(invalid)


def test_rate_limiter_smooths_shared_acquisition_and_direct_judge_dispatch(monkeypatch):
    async def exercise():
        pool = driver.Pool(10, requests_per_minute=6000)
        sent = []

        async def invoke(role):
            sent.append((role, time.monotonic()))
            return {}

        async def direct_judge():
            async with pool.limiter:
                await pool.limiter.before_dispatch()
                return await invoke("judge")

        monkeypatch.setattr(driver, "invoke_json", invoke)
        await asyncio.gather(*(pool.call("acquisition") if index % 2 else direct_judge()
                               for index in range(8)))
        assert len(sent) == 8 and {role for role, _ in sent} == {"judge", "acquisition"}
        assert all(later[1] - earlier[1] >= 0.009 for earlier, later in zip(sent, sent[1:]))

    asyncio.run(exercise())


def test_rate_wait_cancellation_and_stop_do_not_consume_attempts_or_leak_slots(tmp_path, monkeypatch):
    async def exercise():
        pool = driver.Pool(3, requests_per_minute=1)
        dispatched = []

        async def invoke(name):
            dispatched.append(name)
            return {}

        monkeypatch.setattr(driver, "invoke_json", invoke)
        await pool.call("first")
        cancelled = asyncio.create_task(pool.call(
            "cancelled", _attempt_path=tmp_path / "cancelled.json", _attempt_record={}))
        stopped = asyncio.create_task(pool.call(
            "stopped", _attempt_path=tmp_path / "stopped.json", _attempt_record={}))
        await asyncio.sleep(0)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        pool.stopped = "Infrastructure unavailable"
        with pytest.raises(driver.EvaluationInterrupted):
            await asyncio.wait_for(stopped, 1)
        assert pool.limiter._value == 3
        assert not pool.limiter.dispatch_lock.locked()
        assert dispatched == ["first"]
        assert not list(tmp_path.glob("*.json"))

    asyncio.run(exercise())


@pytest.mark.parametrize("requests_per_minute", [None, 120])
def test_rate_limit_cooldown_extends_waiting_dispatch_without_real_sleep(monkeypatch, requests_per_minute):
    clock, sent, delays = [100.0], [], []
    monkeypatch.setattr(driver, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    original_sleep = asyncio.sleep

    async def exercise():
        pool = driver.Pool(3, requests_per_minute=requests_per_minute)

        async def invoke():
            sent.append(clock[0])
            if len(sent) == 1:
                raise JudgeUnmeasurable("rate_limit", "Provider window exceeded")
            return {}

        async def advance(delay):
            delays.append(delay)
            clock[0] += delay
            if len(delays) == 1:
                pool.limiter.on_rate_limit()  # A second in-flight response extends the shared deadline.
            await original_sleep(0)

        monkeypatch.setattr(driver, "invoke_json", invoke)
        monkeypatch.setattr(driver.asyncio, "sleep", advance)
        with pytest.raises(JudgeUnmeasurable, match="rate_limit"):
            await pool.call()
        assert pool.limiter.next_dispatch == 160
        await pool.call()
        assert sent == [100, 160.25]
        assert delays and max(delays) <= 0.25
        assert pool.stopped is None

    asyncio.run(exercise())


@pytest.mark.parametrize("invalid", [0, -1, True, 1.5])
def test_requests_per_minute_requires_positive_integer(invalid):
    with pytest.raises(ValueError, match="Requests per minute"):
        driver.Pool(10, requests_per_minute=invalid)


def test_prepare_only_requires_no_credentials_or_remote_calls(setup, tmp_path, monkeypatch):
    source, spec, _, _, policy, calls, _ = setup
    path = tmp_path / "spec.json"
    driver.write(path, spec)
    manifest = tmp_path / "manifest.json"
    driver.write(manifest, {"scope": "offline", "policy": policy,
        "tasks": [{"id": "T1", "source": str(source), "entry": "index.html",
                   "specification": str(path), "parent_ids": ["C1"]}]})
    monkeypatch.delenv("JUDGE_API_KEY")
    monkeypatch.setattr(driver.getpass, "getpass", lambda *_: pytest.fail("Unexpected credential request"))
    asyncio.run(driver.run(manifest, tmp_path / "output", prepare_only=True))
    assert driver.read(tmp_path / "output" / "preflight.json")["model_calls"] == 0
    assert not calls


def test_parent_scopes_report_and_isolates_local_rejection(setup, tmp_path, monkeypatch):
    source, spec, _, review, policy, _, _ = setup
    path = tmp_path / "spec.json"
    driver.write(path, spec)
    task = {"id": "T1", "source": str(source), "entry": "index.html",
            "specification": str(path), "parent_ids": ["C1"]}
    identity = {"specifications": {"T1": driver.file_sha256(path)},
                "sources": {"T1": driver.digest_files(source)},
                "evaluator_code_sha256": driver.evaluator_fingerprint()[1]}
    pool = driver.Pool(10)

    async def judge(work, frozen, limiter):
        assert limiter is pool.limiter
        assert frozen["games"]["1"] == driver.files(work / "game")
        driver.write(work / "result.json", {"results": [
            {"criterion_id": "C1", "diagnostics": []}, {"criterion_id": "C2", "diagnostics": []}]})
        return [{"judgment_completed": True}, {"judgment_completed": True}]

    monkeypatch.setattr(driver, "judge_checkpoint", judge)
    result = asyncio.run(driver.run_parent(task, "C1", tmp_path / "pass", policy, pool, identity))
    assert result["status"] == "COMPLETED", result
    report = driver.read(tmp_path / "pass" / "T1" / "C1" / "result.json")
    assert [r["criterion_id"] for r in report["results"]] == ["C1"]
    review["approved"] = False
    result = asyncio.run(driver.run_parent(task, "C1", tmp_path / "fail", policy, pool, identity))
    assert result["status"] == "ERROR" and pool.stopped is None


@pytest.mark.parametrize("kind", ["service", "rate_limit", "auth", "quota"])
def test_parent_judge_outage_isolates_transient_failure_but_stops_shared_credentials(
        setup, tmp_path, monkeypatch, kind):
    source, spec, _, _, policy, _, _ = setup
    path = tmp_path / "spec.json"
    driver.write(path, spec)
    task = {"id": "T1", "source": str(source), "entry": "index.html",
            "specification": str(path), "parent_ids": ["C1"]}
    identity = {"specifications": {"T1": driver.file_sha256(path)},
                "sources": {"T1": driver.digest_files(source)},
                "evaluator_code_sha256": driver.evaluator_fingerprint()[1]}
    pool = driver.Pool(10)

    async def unavailable(*args, **kwargs):
        raise driver.JudgeInfrastructureInterrupted({"kind": kind, "slot": "0001-r1.json"})

    monkeypatch.setattr(driver, "judge_checkpoint", unavailable)
    result = asyncio.run(driver.run_parent(
        task, "C1", tmp_path / "output", policy, pool, identity))
    if kind in {"service", "rate_limit"}:
        assert result["status"] == "NEEDS_RETRY"
        assert pool.stopped is None
        pool.check_stopped()
    else:
        assert result["status"] == "PAUSED"
        assert pool.stopped
    assert (tmp_path / "output/T1/C1/capture-completed.json").exists()


def budget_fixture(setup, monkeypatch, replies, *, protocol="anthropic"):
    policy = setup[4]
    policy.update(max_attempts=3, max_output_tokens=32768, max_output_tokens_ceiling=65536,
                  api_protocol=protocol)
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "32768")
    monkeypatch.setenv("JUDGE_API_PROTOCOL", protocol)
    calls = []

    def provider(request, **kwargs):
        body = json.loads(request.data)
        prompt = body["messages"][0 if protocol == "anthropic" else 1]["content"][0]["text"]
        stage = "build" if prompt.startswith(driver.BUILD_PROMPT) else "review"
        mode = replies[len(calls)] if len(calls) < len(replies) else "success"
        calls.append((stage, body["max_tokens"]))
        if mode in {"network", "rate_limit"}:
            raise urllib.error.HTTPError(request.full_url, 429 if mode == "rate_limit" else 503,
                                         "unavailable", {}, BytesIO(b"unavailable"))
        if mode == "dns":
            raise urllib.error.URLError("Temporary failure in name resolution")
        raw = setup[2] if stage == "build" else setup[3]
        if protocol == "anthropic":
            document = {"type": "message", "role": "assistant", "model": "gpt-test",
                        "stop_reason": "max_tokens" if mode == "truncated" else "end_turn",
                        "content": ([{"type": "thinking", "thinking": "only retained provider thinking"}]
                                    if mode == "truncated" else [{"type": "text", "text":
                                        "invalid structured output" if mode == "invalid" else json.dumps(raw)}])}
        else:
            document = {"model": "gpt-test", "choices": [{"finish_reason":
                "length" if mode == "truncated" else "stop",
                "message": {"content": ("{" if mode == "truncated" else
                    "invalid structured output" if mode == "invalid" else json.dumps(raw))}}]}
        return BytesIO(json.dumps(document).encode())

    monkeypatch.setattr("urllib.request.urlopen", provider)
    return calls


@pytest.mark.parametrize("protocol", ["anthropic", "openai"])
def test_verified_truncation_escalates_once_and_resume_reuses_64k_success(setup, tmp_path, monkeypatch, protocol):
    calls = budget_fixture(setup, monkeypatch, ["truncated", "success", "success"], protocol=protocol)
    work = tmp_path / "run"
    acquire(setup, work)
    assert calls == [("build", 32768), ("build", 65536), ("review", 32768)]
    assert not (work / "build-1-parsed.json").exists()
    acquire(setup, work)
    assert len(calls) == 3
    assert driver.read(work / "build-2-process.json")["request_parameters"]["sent"]["max_tokens"] == 65536


def test_ceiling_truncation_is_terminal_across_resume(setup, tmp_path, monkeypatch):
    calls = budget_fixture(setup, monkeypatch, ["truncated", "truncated"])
    work = tmp_path / "run"
    for _ in range(2):
        with pytest.raises(JudgeUnmeasurable, match="truncat"):
            acquire(setup, work)
    assert calls == [("build", 32768), ("build", 65536)]
    assert not setup[-1]


def test_three_total_transmissions_and_no_budget_refill(setup, tmp_path, monkeypatch):
    calls = budget_fixture(setup, monkeypatch, ["truncated", "network", "network"])

    async def no_backoff(*args):
        pass

    monkeypatch.setattr(driver.asyncio, "sleep", no_backoff)
    for _ in range(2):
        with pytest.raises(InvalidAttempt, match="budget exhausted"):
            acquire(setup, tmp_path / "run")
    assert calls == [("build", 32768), ("build", 65536), ("build", 65536)]


def test_pacing_counts_all_transmission_retries_but_not_cached_stages(setup, tmp_path, monkeypatch):
    calls = budget_fixture(setup, monkeypatch, ["network", "network", "success", "success"])
    original_sleep = asyncio.sleep

    async def short_backoff(delay):
        await original_sleep(0 if delay >= 1 else delay)

    monkeypatch.setattr(driver.asyncio, "sleep", short_backoff)

    async def exercise():
        pool = driver.Pool(10, requests_per_minute=6000)
        before_dispatch = pool.limiter.before_dispatch
        dispatches = []

        async def paced():
            await before_dispatch()
            dispatches.append(time.monotonic())

        monkeypatch.setattr(pool.limiter, "before_dispatch", paced)
        for _ in range(2):
            await driver.acquire(tmp_path / "run", setup[1], setup[0], "index.html", setup[4], pool)
        assert len(calls) == len(dispatches) == 4

    asyncio.run(exercise())


@pytest.mark.parametrize("stage", ["build", "review"])
@pytest.mark.parametrize("failure", ["network", "dns", "rate_limit"])
def test_exhausted_infrastructure_stage_keeps_pool_available_without_refill(setup, tmp_path, monkeypatch, stage, failure):
    replies = (["success"] if stage == "review" else []) + [failure] * 3
    calls = budget_fixture(setup, monkeypatch, replies)
    clock = [0.0]
    monkeypatch.setattr(driver, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def no_backoff(delay):
        clock[0] += delay

    monkeypatch.setattr(driver.asyncio, "sleep", no_backoff)
    work = tmp_path / "run"
    for _ in range(2):
        pool = driver.Pool(10)
        with pytest.raises(InvalidAttempt, match="transmission budget"):
            asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", setup[4], pool))
        assert pool.stopped is None
        pool.check_stopped()
    assert len(calls) == len(replies)
    assert not setup[-1]


def test_last_structured_response_failure_does_not_pause_pool(setup, tmp_path, monkeypatch):
    calls = budget_fixture(setup, monkeypatch, ["network", "network", "invalid"])

    async def no_backoff(*args):
        pass

    monkeypatch.setattr(driver.asyncio, "sleep", no_backoff)
    for _ in range(2):
        pool = driver.Pool(10)
        with pytest.raises(InvalidAttempt, match="transmission budget"):
            asyncio.run(driver.acquire(tmp_path / "run", setup[1], setup[0], "index.html", setup[4], pool))
        assert pool.stopped is None
    assert len(calls) == 3


def test_stage_timeout_exhaustion_preserves_inflight_and_runs_queued_work(
        setup, tmp_path, monkeypatch):
    policy = setup[4]
    policy["max_attempts"] = 3

    async def exercise():
        pool = driver.Pool(2)
        blocker_started, release_blocker = asyncio.Event(), asyncio.Event()
        last_failure, release_failure = asyncio.Event(), asyncio.Event()
        dispatched, finished = [], []
        original_sleep = asyncio.sleep

        async def no_backoff(*args):
            await original_sleep(0)

        async def invoke(work, prompt=None, name=None, *args):
            dispatched.append(name or work)
            if work == "draining":
                blocker_started.set()
                await release_blocker.wait()
                finished.append(work)
                return {"done": True}
            if name is None:
                return {"done": work}
            if name == "build-3":
                last_failure.set()
                await release_failure.wait()
            raise TimeoutError("Provider timed out")

        monkeypatch.setattr(driver, "invoke_json", invoke)
        monkeypatch.setattr(driver.asyncio, "sleep", no_backoff)
        blocking = asyncio.create_task(pool.call("draining"))
        await blocker_started.wait()
        failing = asyncio.create_task(driver.acquire(
            tmp_path / "failed", setup[1], setup[0], "index.html", policy, pool))
        await last_failure.wait()
        queued = [asyncio.create_task(pool.call(
            f"queued-{index}", _attempt_path=tmp_path / f"queued-{index}.json",
            _attempt_record={"attempt": 1})) for index in range(8)]
        await original_sleep(0)
        release_failure.set()
        with pytest.raises(InvalidAttempt, match="transmission budget"):
            await failing
        assert pool.stopped is None
        assert not blocking.done()
        assert await asyncio.gather(*queued) == [
            {"done": f"queued-{index}"} for index in range(8)]
        release_blocker.set()
        assert await blocking == {"done": True}
        assert dispatched == ["draining", "build-1", "build-2", "build-3"] + [
            f"queued-{index}" for index in range(8)]
        assert finished == ["draining"]
        assert len(list(tmp_path.glob("queued-*.json"))) == 8

    asyncio.run(exercise())


@pytest.mark.parametrize("kind", ["auth", "quota", "access_denied", "model_mismatch"])
def test_shared_credential_failure_still_stops_queued_work(tmp_path, monkeypatch, kind):
    sent = []

    async def invoke(*args, **kwargs):
        sent.append(1)
        raise JudgeUnmeasurable(kind, "Shared credential unavailable")

    monkeypatch.setattr(driver, "invoke_json", invoke)

    async def exercise():
        pool = driver.Pool(2)
        with pytest.raises(JudgeUnmeasurable):
            await pool.call("first")
        assert pool.stopped == kind
        with pytest.raises(driver.EvaluationInterrupted):
            await pool.call("queued", _attempt_path=tmp_path / "queued.json",
                            _attempt_record={"attempt": 1})
        assert sent == [1]
        assert not (tmp_path / "queued.json").exists()

    asyncio.run(exercise())


def test_named_infrastructure_recovery_reuses_build_and_preserves_old_receipts(
        setup, tmp_path, monkeypatch):
    calls = budget_fixture(setup, monkeypatch, ["success", "dns", "dns", "dns", "success"])

    async def no_backoff(*args):
        pass

    monkeypatch.setattr(driver.asyncio, "sleep", no_backoff)
    origin, work = tmp_path / "old", tmp_path / "recovered"
    with pytest.raises(InvalidAttempt, match="transmission budget"):
        acquire(setup, origin)
    before = driver.files(origin)
    for _ in range(2):
        pool = driver.Pool(10, retry_infrastructure="network-recovered")
        assert asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", setup[4],
                                          pool, reuse_from=origin)) == work
        assert pool.stopped is None
    assert calls == [("build", 32768)] + [("review", 32768)] * 4
    assert driver.files(origin) == before
    assert not list(work.glob("build-*-process.json"))
    assert not (work / "stage-retry-budgets" / "build-network-recovered.json").exists()
    receipt = driver.read(work / "stage-retry-budgets" / "review-network-recovered.json")
    assert receipt["previous_allowance"] == 3 and receipt["allowance"] == 6
    assert receipt["failed_process"]["name"] == "review-3"
    assert driver.read(work / "review-4-process.json")["status"] == "completed"


def test_failed_named_infrastructure_recovery_migrates_without_refilling(setup, tmp_path, monkeypatch):
    calls = budget_fixture(setup, monkeypatch, ["dns"] * 6)

    async def no_backoff(*args):
        pass

    monkeypatch.setattr(driver.asyncio, "sleep", no_backoff)
    origin, recovered, migrated = (tmp_path / name for name in ("old", "recovered", "migrated"))
    with pytest.raises(InvalidAttempt, match="transmission budget"):
        acquire(setup, origin)
    for work, previous in ((recovered, origin), (recovered, origin),
                           (migrated, recovered), (migrated, recovered)):
        pool = driver.Pool(10, retry_infrastructure="network-recovered")
        with pytest.raises(InvalidAttempt, match="transmission budget"):
            asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", setup[4],
                                       pool, reuse_from=previous))
        assert pool.stopped is None
    assert len(calls) == 6
    budget_path = "stage-retry-budgets/build-network-recovered.json"
    receipt = driver.read(migrated / "build-reuse.json")
    assert receipt["receipt_files"][budget_path] == driver.file_sha256(recovered / budget_path)
    assert driver.file_sha256(migrated / budget_path) == driver.file_sha256(recovered / budget_path)


def test_truncation_label_without_provider_receipt_cannot_escalate(setup, tmp_path, monkeypatch):
    budget_fixture(setup, monkeypatch, [])
    calls = []

    async def fake_truncation(*args, **kwargs):
        calls.append(driver.generation_request_parameters("gpt-test")["max_tokens"])
        raise JudgeUnmeasurable("truncated", "no original wire envelope")

    monkeypatch.setattr(driver, "invoke_json", fake_truncation)
    with pytest.raises(JudgeUnmeasurable):
        acquire(setup, tmp_path / "run")
    assert calls == [32768]


def test_escalated_success_requires_original_truncation_proof(setup, tmp_path, monkeypatch):
    budget_fixture(setup, monkeypatch, ["truncated", "success", "success"])
    work = tmp_path / "run"
    acquire(setup, work)
    identity = driver.read(work / "build-identity.json")
    (work / "build-1-process.json").unlink()
    with pytest.raises(ValueError, match="earlier verified"):
        driver.retained_stage(work, "build-2", identity)


def test_output_budget_scope_does_not_leak_to_another_coroutine(setup, tmp_path, monkeypatch):
    budget_fixture(setup, monkeypatch, [])
    observed = []

    async def remote(work, *args, **kwargs):
        await asyncio.sleep(0)
        observed.append((work, driver.generation_request_parameters("gpt-test")["max_tokens"]))
        return {}

    monkeypatch.setattr(driver, "invoke_json", remote)

    async def run():
        pool = driver.Pool(10)

        async def call(name, budget):
            with driver.output_token_budget(budget):
                await pool.call(name)

        await asyncio.gather(call("escalated", 65536), call("initial", 32768))

    asyncio.run(run())
    assert sorted(observed) == [("escalated", 65536), ("initial", 32768)]
    assert driver.generation_request_parameters("gpt-test")["max_tokens"] == 32768


def test_stop_file_drains_inflight_and_does_not_spend_queued_attempt(tmp_path, monkeypatch):
    stop = tmp_path / "stop"
    called = []

    async def run():
        started, finish = asyncio.Event(), asyncio.Event()
        pool = driver.Pool(1, stop)

        async def remote(name):
            called.append(name)
            started.set()
            await finish.wait()
            return {"done": True}

        monkeypatch.setattr(driver, "invoke_json", remote)
        first = asyncio.create_task(pool.call("first"))
        await started.wait()
        second = asyncio.create_task(pool.call("queued", _attempt_path=tmp_path / "attempt.json",
                                               _attempt_record={"attempt": 1}))
        await asyncio.sleep(0)
        stop.touch()
        finish.set()
        assert await first == {"done": True}
        with pytest.raises(driver.EvaluationInterrupted, match="Stop file"):
            await second
        with pytest.raises(driver.EvaluationInterrupted):
            async with pool.limiter:
                pytest.fail("Direct judge dispatch must also stop")

    asyncio.run(run())
    assert called == ["first"] and not (tmp_path / "attempt.json").exists()


def test_completed_max_acquisition_and_capture_reused_under_high_without_calls(setup, tmp_path, monkeypatch):
    budget_fixture(setup, monkeypatch, [])
    setup[4].pop("max_output_tokens_ceiling")
    setup[4]["reasoning_effort"] = "max"
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "max")
    old = tmp_path / "old"
    acquire(setup, old)
    driver.write(old / "resume-identity.json", {"old": True})
    driver.write(old / "slots" / "cancelled.json", {"judgment_completed": False})
    before = driver.files(old)
    policy = {**setup[4], "reasoning_effort": "high", "max_output_tokens_ceiling": 65536,
              "timeout_seconds": 2}
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: pytest.fail("No repeated model calls"))
    work = tmp_path / "new"
    for _ in range(2):
        asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", policy,
                                   driver.Pool(10), reuse_from=old))
    assert len(setup[-1]) == 1
    assert driver.files(old) == before
    assert not (work / "slots").exists() and not (work / "resume-identity.json").exists()
    assert not (work / "invocations").exists()
    assert driver.read(work / "build-reuse.json")["reasoning_condition_changed"] is True
    assert driver.read(work / "capture-reuse.json")["original_receipt_sha256"] == driver.file_sha256(old / "capture-completed.json")
    assert driver.files(work / "game") == driver.files(old / "game")


@pytest.mark.parametrize("change", ["source", "endpoint", "model", "prompt"])
def test_reuse_rejects_changed_frozen_material(setup, tmp_path, monkeypatch, change):
    budget_fixture(setup, monkeypatch, [])
    setup[4]["reasoning_effort"] = "max"
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "max")
    old = tmp_path / "old"
    acquire(setup, old)
    policy = {**setup[4], "reasoning_effort": "high"}
    spec = deepcopy(setup[1])
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    if change == "source":
        (old / "source" / "index.html").write_text("changed")
    elif change == "endpoint":
        policy["base_url"] = "https://other.invalid"
    elif change == "model":
        policy["harness"] = "deepseek-api+another-model"
    else:
        spec["input"]["task_prompt"] += "changed"
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: pytest.fail("No changed-identity dispatch"))
    with pytest.raises(ValueError, match="reuse"):
        asyncio.run(driver.acquire(tmp_path / "new", spec, setup[0], "index.html", policy,
                                   driver.Pool(10), reuse_from=old))


def test_failed_max_truncation_is_not_imported_into_high_budget(setup, tmp_path, monkeypatch):
    calls = budget_fixture(setup, monkeypatch, ["truncated"])
    setup[4].pop("max_output_tokens_ceiling")
    setup[4]["reasoning_effort"] = "max"
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "max")
    old = tmp_path / "old"
    with pytest.raises(JudgeUnmeasurable):
        acquire(setup, old)
    before = driver.files(old)
    policy = {**setup[4], "reasoning_effort": "high", "max_output_tokens_ceiling": 65536}
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    work = tmp_path / "new"
    asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", policy,
                               driver.Pool(10), reuse_from=old))
    assert calls == [("build", 32768), ("build", 32768), ("review", 32768)]
    assert not (work / "build-reuse.json").exists()
    assert driver.files(old) == before


def test_schema_repair_is_bounded_reviewed_and_reused(setup, tmp_path, monkeypatch):
    source, spec, plan, review, policy, calls, captures = setup
    original_provider = __import__("urllib.request", fromlist=["urlopen"]).urlopen
    first = True

    def provider(request, **kwargs):
        nonlocal first
        body = json.loads(request.data)
        prompt = body["messages"][1]["content"][0]["text"]
        if first:
            first = False
            invalid = deepcopy(plan)
            invalid["scenarios"][0]["prepare_js"] = None
            calls.append(prompt)
            return BytesIO(json.dumps({"model": "gpt-test", "choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(invalid)}}]}).encode())
        return original_provider(request, **kwargs)

    monkeypatch.setattr("urllib.request.urlopen", provider)
    work = tmp_path / "run"
    selected = acquire(setup, work)
    assert selected == work / "acquisition-attempts" / "002"
    assert len(calls) == 3 and captures == [selected]
    assert driver.read(work / "candidate.json")["scenarios"][0]["prepare_js"] is None
    repaired_request = driver.read(selected / "request.json")
    assert repaired_request["repair_feedback"]["phase"] == "schema_or_coverage"
    assert "prepare_js" in repaired_request["repair_feedback"]["error"]
    assert repaired_request["rubric_specification"] == driver.read(work / "request.json")["rubric_specification"]
    assert driver.read(selected / "review-1-process.json")["status"] == "completed"
    assert acquire(setup, work) == selected
    assert len(calls) == 3 and captures == [selected]
    assert driver.read(work / "acquisition-attempts.json")["selected_attempt"] == "acquisition-attempts/002"


def test_capture_error_repairs_in_new_directory_without_judge_feedback(setup, tmp_path, monkeypatch):
    calls, captured = setup[-2:]
    old_files = {}

    async def execute(game, entry, parsed, work, **kwargs):
        captured.append(work)
        if len(captured) == 1:
            (work / "screenshots").mkdir()
            (work / "screenshots" / "partial.png").write_bytes(b"retained failed capture")
            driver.write(work / "result.json", {"secret_judge_verdict": "DO_NOT_TRAIN_PLAN_FROM_THIS_PASS"})
            old_files.update(driver.files(work / "game"))
            from playwright.async_api import Error
            raise Error("Page.evaluate: Cannot read properties of undefined (reading 'textContent')")
        return []

    monkeypatch.setattr(driver, "execute_plan", execute)
    work = tmp_path / "run"
    selected = acquire(setup, work)
    assert selected != work and len(calls) == 4
    assert driver.files(work / "game") == old_files
    assert (work / "screenshots" / "partial.png").read_bytes() == b"retained failed capture"
    feedback = driver.read(selected / "request.json")["repair_feedback"]
    assert feedback["phase"] == "capture" and "textContent" in feedback["error"]
    assert all("DO_NOT_TRAIN_PLAN_FROM_THIS_PASS" not in prompt for prompt in calls)
    assert feedback["independent_review"] == setup[3]
    before = len(calls), len(captured)
    acquire(setup, work)
    assert (len(calls), len(captured)) == before


def test_rejected_candidates_never_get_more_than_two_repairs(setup, tmp_path):
    setup[3].update(approved=False, issues=["Missing required original-page evidence"])
    work = tmp_path / "run"
    for _ in range(2):
        with pytest.raises(InvalidAttempt, match="3 candidates"):
            acquire(setup, work)
    assert len(setup[-2]) == 6 and not setup[-1]
    history = driver.read(work / "acquisition-attempts.json")
    assert len(history["attempts"]) == 3
    for index in range(1, 4):
        directory = driver.attempt_directory(work, index)
        assert driver.read(directory / "review.json")["approved"] is False
        assert (directory / "candidate-failure.json").exists()


def test_same_high_recursive_max_reuse_needs_no_new_calls(setup, tmp_path, monkeypatch):
    setup[4]["reasoning_effort"] = "max"
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "max")
    current_identity = driver.stage_identity

    def legacy_identity(*args, **kwargs):
        identity = current_identity(*args, **kwargs)
        identity.pop("configured_parameters")
        return identity

    monkeypatch.setattr(driver, "stage_identity", legacy_identity)
    old = tmp_path / "max"
    acquire(setup, old)
    original_max = driver.files(old)
    monkeypatch.setattr(driver, "stage_identity", current_identity)
    policy = {**setup[4], "reasoning_effort": "high"}
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    high = tmp_path / "high"
    asyncio.run(driver.acquire(high, setup[1], setup[0], "index.html", policy, driver.Pool(10), reuse_from=old))
    original_high = driver.files(high)
    assert not list(high.glob("build-*-process.json"))
    monkeypatch.setattr(driver, "invoke_json", lambda *args, **kwargs: pytest.fail("No new model calls"))
    monkeypatch.setattr(driver, "execute_plan", lambda *args, **kwargs: pytest.fail("No recapture"))
    work = tmp_path / "migrated-high"
    for _ in range(2):
        assert asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", policy,
                                         driver.Pool(10), reuse_from=high)) == work
    receipt = driver.read(work / "build-reuse.json")
    assert receipt["reasoning_condition_changed"] is False and len(receipt["chain"]) == 2
    assert driver.files(old) == original_max and driver.files(high) == original_high
    altered_parameters = driver.read(old / "build-identity.json")
    assert "configured_parameters" not in altered_parameters
    altered_parameters["parameters"]["reasoning_effort"] = "low"
    with pytest.raises(driver.IntegrityError, match="parameters"):
        driver.retained_stage(old, "build-1", altered_parameters)


def test_same_high_failed_transmissions_are_imported_without_refund(setup, tmp_path, monkeypatch):
    calls = budget_fixture(setup, monkeypatch, ["network", "network", "network"])

    async def no_backoff(*args):
        pass

    monkeypatch.setattr(driver.asyncio, "sleep", no_backoff)
    old = tmp_path / "old"
    with pytest.raises(InvalidAttempt, match="transmission budget"):
        acquire(setup, old)
    before = driver.files(old)
    work = tmp_path / "new"
    for _ in range(2):
        with pytest.raises(InvalidAttempt, match="transmission budget"):
            asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", setup[4],
                                       driver.Pool(10), reuse_from=old))
    assert len(calls) == 3 and driver.files(old) == before
    assert len(list(work.glob("build-*-process.json"))) == 3
    assert not (work / "acquisition-attempts").exists()


def reused_generations(setup, tmp_path, monkeypatch):
    roots = [tmp_path / "generation-0"]
    acquire(setup, roots[0])
    monkeypatch.setattr(driver, "invoke_json", lambda *args, **kwargs: pytest.fail("No new model calls"))
    monkeypatch.setattr(driver, "execute_plan", lambda *args, **kwargs: pytest.fail("No recapture"))
    for generation in range(1, 6):
        origin, work = roots[-1], tmp_path / f"generation-{generation}"
        before = driver.files(origin)
        for _ in range(2):
            assert asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", setup[4],
                                             driver.Pool(10), reuse_from=origin)) == work
        assert driver.files(origin) == before
        assert not (work / "invocations").exists()
        roots.append(work)
    return roots


def test_reuse_beyond_four_generations_revalidates_both_stages_without_new_calls(
        setup, tmp_path, monkeypatch):
    roots = reused_generations(setup, tmp_path, monkeypatch)
    assert len(setup[-2]) == 2 and len(setup[-1]) == 1
    for stage in ("build", "review"):
        original = driver.stage_history(roots[0], stage)
        restored = driver.stage_history(roots[-1], stage)
        assert restored[1:3] == original[1:3]
        assert [row["origin"] for row in restored[3]] == [str(p) for p in reversed(roots)]
        assert restored[0]["policy"]["max_attempts"] == original[0]["policy"]["max_attempts"]


@pytest.mark.parametrize("stage,changed", [
    ("build", "source"), ("build", "request"), ("build", "link"),
    ("build", "native_receipt"), ("review", "plan"), ("review", "native_receipt"),
])
def test_deep_reuse_rejects_changed_ancestor_material(
        setup, tmp_path, monkeypatch, stage, changed):
    roots = reused_generations(setup, tmp_path, monkeypatch)
    ancestor = roots[2]
    if changed == "source":
        path = ancestor / "source/index.html"
    elif changed == "link":
        path = ancestor / f"{stage}-reuse.json"
    elif changed == "native_receipt":
        process = driver.read(roots[0] / f"{stage}-1-process.json")
        path = roots[0] / process["invocation"] / "parsed.json"
    else:
        path = ancestor / f"{changed}.json"
    if changed in {"request", "plan"}:
        value = driver.read(path)
        value["tampered"] = True
        driver.write(path, value)
    else:
        path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(driver.IntegrityError, match="changed|invalid"):
        driver.stage_history(roots[-1], stage)
    assert len(setup[-2]) == 2 and len(setup[-1]) == 1


@pytest.mark.parametrize("stage", ["build", "review"])
def test_reuse_chain_still_rejects_cycles_and_excessive_depth(setup, tmp_path, stage):
    work = tmp_path / "original"
    acquire(setup, work)
    seen = tuple(tmp_path / f"ancestor-{i}" for i in range(31))
    assert driver.stage_history(work, stage, seen=seen)[1] is not None
    with pytest.raises(driver.IntegrityError, match="too deep"):
        driver.stage_history(work, stage, seen=(*seen, tmp_path / "ancestor-31"))
    # A self-link with genuine original receipts must still be rejected.
    driver.stage_reuse(work, work, stage, driver.read(work / f"{stage}-identity.json"))
    with pytest.raises(driver.IntegrityError, match="cyclic"):
        driver.stage_history(work, stage)


def test_deep_failed_reuse_never_refunds_consumed_attempts(setup, tmp_path, monkeypatch):
    calls = budget_fixture(setup, monkeypatch, ["network", "network", "network"])

    async def no_backoff(*args):
        pass

    monkeypatch.setattr(driver.asyncio, "sleep", no_backoff)
    origin = tmp_path / "failed-0"
    with pytest.raises(InvalidAttempt, match="transmission budget"):
        acquire(setup, origin)
    for generation in range(1, 6):
        work = tmp_path / f"failed-{generation}"
        before = driver.files(origin)
        for _ in range(2):
            with pytest.raises(InvalidAttempt, match="transmission budget"):
                asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", setup[4],
                                           driver.Pool(10), reuse_from=origin))
        assert len(calls) == 3 and driver.files(origin) == before
        assert len(list(work.glob("build-*-process.json"))) == 3
        origin = work


def test_explicit_pool_stop_drains_cancelled_writer_and_stops_queued_requests(tmp_path, monkeypatch):
    async def run():
        started, finish = asyncio.Event(), asyncio.Event()
        pool = driver.Pool(1)

        async def invoke():
            started.set()
            await finish.wait()
            (tmp_path / "retained.txt").write_text("answer retained")
            return {}

        monkeypatch.setattr(driver, "invoke_json", invoke)
        call = asyncio.create_task(pool.call())
        await started.wait()
        # The batch owner distinguishes external shutdown from a single
        # scenario's watchdog cancellation.
        pool.stopped = "External batch cancellation"
        call.cancel()
        await asyncio.sleep(0)
        assert not call.done()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await call
        with pytest.raises(driver.EvaluationInterrupted):
            await pool.call()
        assert (tmp_path / "retained.txt").read_text() == "answer retained"

    asyncio.run(run())


def manifest_fixture(setup, tmp_path, ids=("T1", "T2"), parent_ids=("C1",)):
    specification_path = tmp_path / "specification.json"
    spec = setup[1]
    if parent_ids != ("C1",):
        spec = specification()
        for parent_id in parent_ids[1:]:
            sibling = json.loads(json.dumps(specification()).replace("C1", parent_id))
            spec["input"]["rubrics"].extend(sibling["input"]["rubrics"])
            spec["detailed_rubrics"]["rubrics"].extend(sibling["detailed_rubrics"]["rubrics"])
            spec["semantic_review"]["rubrics"].extend(sibling["semantic_review"]["rubrics"])
    driver.write(specification_path, spec)
    tasks = [{"id": name, "source": str(setup[0]), "entry": "index.html",
              "specification": str(specification_path), "parent_ids": list(parent_ids)} for name in ids]
    manifest = tmp_path / "manifest.json"
    driver.write(manifest, {"scope": "offline", "policy": setup[4], "tasks": tasks})
    return manifest, tasks


@pytest.mark.parametrize("outcome", ["normal", "prepare_only", "cleanup_error"])
def test_batch_timing_covers_preflight_cleanup_and_each_resume(
        setup, tmp_path, monkeypatch, outcome):
    manifest, _ = manifest_fixture(setup, tmp_path, ids=("T1",))
    output, clock = tmp_path / "output", [100.0]
    fingerprint = driver.evaluator_fingerprint
    monkeypatch.setattr(driver, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def preflight():
        clock[0] += 2
        return fingerprint()

    @contextmanager
    def executor(*args, **kwargs):
        try:
            yield
        finally:
            clock[0] += 3
            if outcome == "cleanup_error":
                raise RuntimeError("Executor cleanup failed")

    async def parent(task, parent_id, *args, **kwargs):
        progress = driver.read(output / "progress.json")
        assert progress["finished_at"] is None
        assert progress["wall_seconds_this_run"] is None
        clock[0] += 5
        return {"status": "COMPLETED", "parent_id": parent_id}

    monkeypatch.setattr(driver, "evaluator_fingerprint", preflight)
    monkeypatch.setattr(driver, "judge_api_executor", executor)
    monkeypatch.setattr(driver, "run_parent", parent)
    previous = None
    for _ in range(2):
        clock[0] += 1000  # Idle time and the previous invocation are not accumulated.
        if outcome == "cleanup_error":
            with pytest.raises(RuntimeError, match="Executor cleanup failed"):
                asyncio.run(driver.run(manifest, output))
        else:
            asyncio.run(driver.run(manifest, output, prepare_only=outcome == "prepare_only"))
        progress = driver.read(output / "progress.json")
        assert progress["status"] == {"normal": "FINISHED", "prepare_only": "PREPARED",
                                      "cleanup_error": "ERROR"}[outcome]
        assert progress["wall_seconds_this_run"] == (2 if outcome == "prepare_only" else 10)
        started, finished = (datetime.fromisoformat(progress[k]) for k in ("started_at", "finished_at"))
        assert started.utcoffset() == finished.utcoffset() == timedelta(0)
        assert finished >= started
        if previous:
            assert started >= datetime.fromisoformat(previous["finished_at"])
        previous = progress
    assert not setup[-2]


@pytest.mark.parametrize("parent_concurrency", [None, 2])
def test_batch_timeout_exhaustion_visits_all_parents_with_bounded_attempts(
        setup, tmp_path, monkeypatch, parent_concurrency):
    policy = setup[4]
    policy["max_attempts"] = 3
    if parent_concurrency is not None:
        policy["parent_concurrency"] = parent_concurrency
    spec = specification()
    for parent_id in ("C2", "C3"):
        sibling = json.loads(json.dumps(specification()).replace("C1", parent_id))
        spec["input"]["rubrics"].extend(sibling["input"]["rubrics"])
        spec["detailed_rubrics"]["rubrics"].extend(sibling["detailed_rubrics"]["rubrics"])
        spec["semantic_review"]["rubrics"].extend(sibling["semantic_review"]["rubrics"])
    spec_path = tmp_path / "specification.json"
    driver.write(spec_path, spec)
    tasks = [{"id": f"T{index}", "source": str(setup[0]), "entry": "index.html",
              "specification": str(spec_path), "parent_ids": ["C1", "C2", "C3"]} for index in range(4)]
    manifest, output = tmp_path / "manifest.json", tmp_path / "output"
    driver.write(manifest, {"scope": "offline", "policy": policy, "tasks": tasks})
    dispatched = []
    original_sleep = asyncio.sleep

    async def no_backoff(*args):
        await original_sleep(0)

    async def invoke(work, prompt, name, *args):
        dispatched.append((work.parent.name, work.name, name))
        await original_sleep(0)
        raise TimeoutError("Provider timed out")

    monkeypatch.setattr(driver, "invoke_json", invoke)
    monkeypatch.setattr(driver.asyncio, "sleep", no_backoff)
    asyncio.run(driver.run(manifest, output))
    progress = driver.read(output / "progress.json")
    assert progress["status"] == "FINISHED"
    assert len(dispatched) == 36
    assert {parent for _, parent, _ in dispatched} == {"C1", "C2", "C3"}
    assert all(row["status"] == "NEEDS_ATTENTION" for row in progress["tasks"].values())
    assert len(list(output.glob("T*/C[23]"))) == 8
    assert all(parent["status"] == "ERROR" for row in progress["tasks"].values() for parent in row["parents"])
    asyncio.run(driver.run(manifest, output))
    assert len(dispatched) == 36  # A restart does not refill the failed stages.


def test_parent_queue_round_robins_tasks_and_scores_all_siblings(setup, tmp_path, monkeypatch):
    setup[4]["parent_concurrency"] = 4
    manifest, tasks = manifest_fixture(
        setup, tmp_path, ids=("T1", "T2", "T3"), parent_ids=("C1", "C2", "C3"))
    output = tmp_path / "output"

    async def exercise():
        four_entered, fifth_entered, release_all, release_first = (asyncio.Event() for _ in range(4))
        entered, active, peak = [], 0, 0

        async def parent(task, parent_id, *args, **kwargs):
            nonlocal active, peak
            key = (task["id"], parent_id)
            entered.append(key)
            active += 1
            peak = max(peak, active)
            if len(entered) == 4:
                four_entered.set()
            if len(entered) == 5:
                fifth_entered.set()
            await (release_first if key == ("T1", "C1") else release_all).wait()
            active -= 1
            return {"status": "ERROR" if key == ("T2", "C1") else "COMPLETED", "parent_id": parent_id}

        monkeypatch.setattr(driver, "run_parent", parent)
        running = asyncio.create_task(driver.run(manifest, output))
        try:
            await asyncio.wait_for(four_entered.wait(), 2)
            assert entered == [("T1", "C1"), ("T2", "C1"), ("T3", "C1"), ("T1", "C2")]
            row = driver.read(output / "progress.json")["tasks"]["T1"]
            assert row["current_parents"] == ["C1", "C2"]
            release_first.set()
            await asyncio.wait_for(fifth_entered.wait(), 2)
            assert entered[-1] == ("T2", "C2")
        finally:
            release_first.set()
            release_all.set()
            await running
        assert peak == 4 and active == 0
        assert sorted(entered) == sorted((task["id"], parent) for task in tasks for parent in task["parent_ids"])

    asyncio.run(exercise())
    progress = driver.read(output / "progress.json")
    assert progress["status"] == "FINISHED"
    for task_id, row in progress["tasks"].items():
        assert [parent["parent_id"] for parent in row["parents"]] == ["C1", "C2", "C3"]
        assert row["status"] == ("NEEDS_ATTENTION" if task_id == "T2" else "COMPLETED")
        assert "current_parents" not in row and "current_parent" not in row


@pytest.mark.parametrize("invalid", [0, -1, True, 1.5])
def test_parent_concurrency_requires_positive_integer(setup, tmp_path, invalid):
    setup[4]["parent_concurrency"] = invalid
    manifest, _ = manifest_fixture(setup, tmp_path)
    with pytest.raises(ValueError, match="Parent concurrency"):
        asyncio.run(driver.run(manifest, tmp_path / "output", prepare_only=True))
    assert not setup[-2]


def test_batch_passes_infrastructure_session_to_pool(setup, tmp_path, monkeypatch):
    manifest, _ = manifest_fixture(setup, tmp_path)
    observed = []

    async def parent(task, parent_id, output, policy, pool, identity, **kwargs):
        observed.append((pool.retry_infrastructure, pool.extra_attempts))
        return {"status": "COMPLETED", "parent_id": parent_id}

    monkeypatch.setattr(driver, "run_parent", parent)
    asyncio.run(driver.run(manifest, tmp_path / "output", retry_infrastructure="network-recovered",
                           extra_attempts=2))
    assert observed == [("network-recovered", 2)] * 2
    with pytest.raises(ValueError, match="either"):
        asyncio.run(driver.run(manifest, tmp_path / "conflicting", retry_failed="all",
                               retry_infrastructure="network-recovered"))


def test_batch_isolates_browser_errors_and_summary_errors(setup, tmp_path, monkeypatch):
    manifest, tasks = manifest_fixture(setup, tmp_path)
    original_acquire = driver.acquire

    async def acquire_or_fail(work, *args, **kwargs):
        if work.parent.name == "T1":
            from playwright.async_api import Error
            raise Error("Page.evaluate: JSON.parse failed")
        monkeypatch.setenv("JUDGE_USE_CURL", "0")
        return await original_acquire(work, *args, **kwargs)

    async def judge(work, *args, **kwargs):
        driver.write(work / "result.json", {"results": [{"criterion_id": "C1"}]})
        return [{"judgment_completed": True}]

    def broken_summary(*args, **kwargs):
        raise ValueError("Statistics unavailable")

    monkeypatch.setattr(driver, "acquire", acquire_or_fail)
    monkeypatch.setattr(driver, "judge_checkpoint", judge)
    monkeypatch.setattr(driver, "summarize_evaluation", broken_summary)
    output = tmp_path / "output"
    asyncio.run(driver.run(manifest, output))
    progress = driver.read(output / "progress.json")
    assert progress["status"] == "FINISHED"
    assert progress["tasks"]["T1"]["parents"][0]["status"] == "ERROR"
    assert progress["tasks"]["T2"]["parents"][0]["status"] == "COMPLETED"
    assert progress["tasks"]["T2"]["parents"][0]["record_status"] == "ERROR"
    assert all(row["status"] != "RUNNING" for row in progress["tasks"].values())
    frozen = driver.read(output / "frozen-batch.json")
    assert "judgment_migration_sha256" in frozen


def test_frozen_identity_failure_stops_all_new_dispatch(setup, tmp_path):
    _, tasks = manifest_fixture(setup, tmp_path, ("T1",))
    task = tasks[0]
    identity = {"specifications": {"T1": driver.file_sha256(task["specification"])},
                "sources": {"T1": driver.digest_files(setup[0])},
                "evaluator_code_sha256": driver.evaluator_fingerprint()[1]}
    (setup[0] / "index.html").write_text("changed after preflight")
    pool = driver.Pool(10)
    result = asyncio.run(driver.run_parent(task, "C1", tmp_path / "output", setup[4], pool, identity))
    assert result["status"] == "PAUSED" and result["error_type"] == "IntegrityError"
    with pytest.raises(driver.EvaluationInterrupted):
        pool.check_stopped()
    assert not setup[-2]


@pytest.mark.parametrize("parent_concurrency", [None, 2])
def test_batch_cancellation_drains_workers_and_clears_running(
        setup, tmp_path, monkeypatch, parent_concurrency):
    if parent_concurrency is not None:
        setup[4]["parent_concurrency"] = parent_concurrency
    manifest, _ = manifest_fixture(setup, tmp_path, parent_ids=("C1", "C2"))
    output = tmp_path / "output"
    clock = [100.0]
    monkeypatch.setattr(driver, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def exercise():
        started, finish = asyncio.Event(), asyncio.Event()
        completed = []

        async def invoke(name):
            clock[0] = 101.0
            started.set()
            await finish.wait()
            clock[0] = 150.0
            completed.append(name)
            return {}

        async def parent(task, parent_id, output, policy, pool, identity, **kwargs):
            await pool.call((task["id"], parent_id))
            return {"status": "COMPLETED", "parent_id": parent_id}

        monkeypatch.setattr(driver, "invoke_json", invoke)
        monkeypatch.setattr(driver, "run_parent", parent)
        running = asyncio.create_task(driver.run(manifest, output))
        await started.wait()
        running.cancel()
        await asyncio.sleep(0)
        assert not running.done()
        assert driver.read(output / "progress.json")["finished_at"] is None
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert completed and all(parent_id == "C1" for _, parent_id in completed)

    asyncio.run(exercise())
    progress = driver.read(output / "progress.json")
    assert progress["status"] == "PAUSED"
    assert progress["wall_seconds_this_run"] == 50
    assert datetime.fromisoformat(progress["finished_at"]) >= datetime.fromisoformat(progress["started_at"])
    assert all(row["status"] not in {"RUNNING", "QUEUED"} for row in progress["tasks"].values())


@pytest.mark.parametrize("infrastructure", [False, True])
def test_judgment_retry_and_migration_use_selected_repair(setup, tmp_path, monkeypatch, infrastructure):
    _, tasks = manifest_fixture(setup, tmp_path, ("T1",))
    task = tasks[0]
    identity = {"specifications": {"T1": driver.file_sha256(task["specification"])},
                "sources": {"T1": driver.digest_files(setup[0])},
                "evaluator_code_sha256": driver.evaluator_fingerprint()[1]}
    captured, migrated, judged = [], [], []

    async def execute(game, entry, parsed, work, **kwargs):
        captured.append(work)
        if len(captured) == 1:
            raise RuntimeError("Actual observer failure")
        return []

    def migrate(work, origin, frozen):
        migrated.append(work)
        driver.write(work / "judgment-migration.json", {"fixture": True})
        return {"fixture": True}

    async def judge(work, frozen, limiter, **kwargs):
        judged.append((work, kwargs))
        driver.write(work / "result.json", {"results": [{"criterion_id": "C1"}]})
        return [{"judgment_completed": False}]

    monkeypatch.setattr(driver, "execute_plan", execute)
    monkeypatch.setattr(driver, "migrate_judgments", migrate)
    monkeypatch.setattr(driver, "judge_checkpoint", judge)
    output = tmp_path / "output"
    pool = driver.Pool(10, retry_infrastructure="repair-20261110" if infrastructure else None,
                       extra_attempts=2)
    result = asyncio.run(driver.run_parent(task, "C1", output, setup[4], pool, identity,
                                          retry_failed=None if infrastructure else "repair-20261110",
                                          extra_attempts=2))
    selected = output / "T1" / "C1" / "acquisition-attempts" / "002"
    assert result["status"] == "NEEDS_RETRY"
    assert result["selected_attempt"] == "acquisition-attempts/002"
    assert result["judgment_migration"] == "acquisition-attempts/002/judgment-migration.json"
    assert migrated == [selected]
    assert judged == [(selected, {"retry_failed": "repair-20261110", "extra_attempts": 2,
                                 **({"retry_infrastructure_only": True} if infrastructure else {})})]


def test_old_unrecorded_capture_crash_reproduces_real_error_before_repair(setup, tmp_path, monkeypatch):
    captured = []

    async def execute(game, entry, parsed, work, **kwargs):
        captured.append(work)
        if len(captured) <= 2:
            from playwright.async_api import Error
            raise Error('Page.evaluate: SyntaxError: "[object Object]" is not valid JSON')
        return []

    monkeypatch.setattr(driver, "execute_plan", execute)
    old = tmp_path / "old"
    with pytest.raises(driver.CandidateFailure, match="valid JSON"):
        asyncio.run(driver._acquire_candidate(old, setup[1], setup[0], "index.html", setup[4], driver.Pool(10)))
    before = driver.files(old)
    work = tmp_path / "new"
    selected = asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", setup[4],
                                         driver.Pool(10), reuse_from=old))
    assert selected == work / "acquisition-attempts" / "002"
    assert captured == [old, work, selected] and len(setup[-2]) == 4
    assert "valid JSON" in driver.read(selected / "request.json")["repair_feedback"]["error"]
    assert driver.files(old) == before


def test_run_parent_resolves_relative_output_and_reuse_with_real_snapshot(setup, tmp_path, monkeypatch):
    _, tasks = manifest_fixture(setup, tmp_path, ("T1",))
    task = tasks[0]
    identity = {"specifications": {"T1": driver.file_sha256(task["specification"])},
                "sources": {"T1": driver.digest_files(setup[0])},
                "evaluator_code_sha256": driver.evaluator_fingerprint()[1]}
    working = tmp_path / "working"
    working.mkdir()
    monkeypatch.chdir(working)

    async def judge(work, *args, **kwargs):
        assert work.is_absolute()
        driver.write(work / "result.json", {"results": [{"criterion_id": "C1"}]})
        return [{"judgment_completed": True}]

    monkeypatch.setattr(driver, "judge_checkpoint", judge)
    first = asyncio.run(driver.run_parent(task, "C1", Path("../first"), setup[4], driver.Pool(10), identity))
    assert first["status"] == "COMPLETED", first
    game = tmp_path / "first" / "T1" / "C1" / "game"
    # web_files, snapshot and bridge application are the real implementations.
    assert driver.web_files(game) == [game / "index.html"]
    assert "window.__test_read" in (game / "index.html").read_text()
    assert setup[-1] == [tmp_path / "first" / "T1" / "C1"]
    before = driver.files(tmp_path / "first")

    async def forbidden(*args, **kwargs):
        pytest.fail("Relative-path reuse must not dispatch a model or recapture")

    monkeypatch.setattr(driver, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    second = asyncio.run(driver.run_parent(task, "C1", Path("../second"), setup[4], driver.Pool(10),
                                           identity, reuse_from=Path("../first")))
    assert second["status"] == "COMPLETED", second
    migrated = tmp_path / "second" / "T1" / "C1"
    assert driver.files(migrated / "game") == driver.files(game)
    assert driver.read(migrated / "capture-reuse.json")["origin"] == str(game.parent)
    assert driver.files(tmp_path / "first") == before


@pytest.mark.parametrize("invalid", [0, 11, True, False])
def test_browser_concurrency_rejects_out_of_range_and_boolean(invalid):
    with pytest.raises(ValueError, match="Browser concurrency"):
        driver.Pool(10, browser_concurrency=invalid)


def test_manifest_allows_ten_browser_slots_and_eleventh_waits(setup, tmp_path, monkeypatch):
    setup[4]["browser_concurrency"] = 10
    manifest, _ = manifest_fixture(setup, tmp_path, tuple(f"T{index}" for index in range(11)))

    async def exercise():
        releases = [asyncio.Event() for _ in range(11)]
        ten_entered, eleventh_entered = asyncio.Event(), asyncio.Event()
        entered, active, peak = [], 0, 0

        async def parent(task, parent_id, output, policy, pool, identity, **kwargs):
            nonlocal active, peak
            index = int(task["id"][1:])
            async with pool.browsers:
                active += 1
                peak = max(peak, active)
                entered.append(index)
                if len(entered) == 10:
                    ten_entered.set()
                if index == 10:
                    eleventh_entered.set()
                await releases[index].wait()
                active -= 1
            return {"status": "COMPLETED", "parent_id": parent_id}

        monkeypatch.setattr(driver, "run_parent", parent)
        running = asyncio.create_task(driver.run(manifest, tmp_path / "output"))
        try:
            await asyncio.wait_for(ten_entered.wait(), timeout=2)
            await asyncio.sleep(0)
            assert entered == list(range(10))
            assert active == peak == 10 and not eleventh_entered.is_set()
            releases[0].set()
            await asyncio.wait_for(eleventh_entered.wait(), timeout=2)
            assert active == peak == 10
        finally:
            for release in releases:
                release.set()
            await running
        assert active == 0 and peak == 10 and len(entered) == 11

    asyncio.run(exercise())
    assert not setup[-2]


@pytest.mark.parametrize("operation", [
    "stage_reuse", "reuse_capture", "check_inserted_javascript",
    "validate_captured_runtime", "migrate_judgments", "summarize_evaluation",
])
def test_local_checks_yield_and_cancellation_drains_before_unlock(
        setup, tmp_path, monkeypatch, operation):
    _, tasks = manifest_fixture(setup, tmp_path, ("T1",))
    task = tasks[0]
    identity = {"specifications": {"T1": driver.file_sha256(task["specification"])},
                "sources": {"T1": driver.digest_files(setup[0])},
                "evaluator_code_sha256": driver.evaluator_fingerprint()[1]}
    output, released = tmp_path / "output", threading.Event()
    work = output / "T1" / "C1"
    original = getattr(driver, operation)
    checked_threads = []
    clock = [100.0]
    monkeypatch.setattr(driver, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def judge(work, *args, **kwargs):
        driver.write(work / "result.json", {"results": [{"criterion_id": "C1"}]})
        return [{"judgment_completed": True}]

    monkeypatch.setattr(driver, "judge_checkpoint", judge)

    async def exercise():
        loop, loop_thread = asyncio.get_running_loop(), threading.get_ident()
        entered = asyncio.Event()
        pool = driver.Pool(10)

        def slow_check(*args, **kwargs):
            checked_threads.append(threading.get_ident())
            assert threading.get_ident() != loop_thread
            loop.call_soon_threadsafe(entered.set)
            assert released.wait(timeout=5), "Local check was not drained"
            clock[0] += 7
            return original(*args, **kwargs)

        monkeypatch.setattr(driver, operation, slow_check)
        running = asyncio.create_task(driver.run_parent(
            task, "C1", output, setup[4], pool, identity))
        try:
            # This callback must run while the synchronous check is still busy.
            await asyncio.wait_for(entered.wait(), timeout=2)
            for _ in range(2):
                running.cancel()
                await asyncio.sleep(0)
                assert not running.done()
                with pytest.raises(ValueError, match="already in use"):
                    with driver.output_lock(work):
                        pytest.fail("Cancelled worker released its output lock early")
            released.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(running, timeout=2)
        finally:
            released.set()
            await asyncio.gather(running, return_exceptions=True)
        with driver.output_lock(work):
            status = driver.read(work / "validation-status.json")
            assert status["status"] == "PAUSED"
            assert status["wall_seconds_this_run"] >= 7
        assert pool.stopped

    asyncio.run(exercise())
    assert checked_threads
    # Even cancellation during the final summary retains the completed record.
    assert (work / "evaluation-record.json").is_file()
def test_local_actor_timeout_drains_provider_without_stopping_other_parents(monkeypatch):
    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()
        completed = []

        async def provider(name):
            if name == "slow-actor":
                entered.set()
                await release.wait()
            completed.append(name)
            return {"name": name}

        monkeypatch.setattr(driver, "invoke_json", provider)
        pool = driver.Pool(2)
        slow = asyncio.create_task(asyncio.wait_for(pool.call("slow-actor"), timeout=.01))
        try:
            await entered.wait()
            await asyncio.sleep(.03)
            # The timed-out call still owns its provider writer until drained.
            assert not slow.done() and pool.stopped is None
            assert await pool.call("unrelated-parent") == {"name": "unrelated-parent"}
            assert completed == ["unrelated-parent"]
        finally:
            release.set()
            with pytest.raises(asyncio.TimeoutError):
                await slow
        assert completed == ["unrelated-parent", "slow-actor"]
        assert pool.stopped is None
        pool.check_stopped()

    asyncio.run(exercise())


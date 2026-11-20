"""Offline acquisition/resume checks; provider and browser never leave fixtures."""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime, timedelta
from functools import wraps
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
from scripts import run_full_task_evaluation as full_task
from test_atomic_scene import candidate, specification, verdict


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
    monkeypatch.setattr("app.services.deepseek_judge._curl_response",
                        lambda url, body, key, timeout: urllib.request.urlopen(
                            urllib.request.Request(url, data=body)).read())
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
    setup[4]["max_output_tokens"] = 32768
    acquire(setup, origin)
    policy = {**setup[4], "max_output_tokens": 65536, "concurrency": 40, "parent_concurrency": 20,
              "requests_per_minute": 120, "judgment_grouping": "scene"}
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
        pool.stop("Infrastructure unavailable")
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


def test_prepare_only_reports_source_over_the_prompt_budget(setup, tmp_path, monkeypatch):
    source, spec, _, _, policy, calls, _ = setup
    path = tmp_path / "spec.json"
    driver.write(path, spec)
    manifest = tmp_path / "manifest.json"
    driver.write(manifest, {"scope": "offline", "policy": policy,
        "tasks": [{"id": "T1", "source": str(source), "entry": "index.html",
                   "specification": str(path), "parent_ids": ["C1"]}]})
    monkeypatch.setattr(driver, "source_prompt_chars", lambda *_: 950_001)
    with pytest.raises(ValueError, match=r"950000-character prompt budget: \['T1'\]"):
        asyncio.run(driver.run(manifest, tmp_path / "output", prepare_only=True))
    preflight = driver.read(tmp_path / "output" / "preflight.json")
    assert preflight["status"] == "SOURCE_OVER_BUDGET" and preflight["source_prompt_chars"] == {"T1": 950_001}
    assert preflight["model_calls"] == 0 and not calls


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


def test_reused_32k_truncation_escalates_to_one_64k_call(setup, tmp_path, monkeypatch):
    calls = budget_fixture(setup, monkeypatch, ["truncated", "success", "success"])
    setup[4]["max_output_tokens_ceiling"] = 32768
    old = tmp_path / "old"
    with pytest.raises(JudgeUnmeasurable, match="truncat"):
        acquire(setup, old)
    before = driver.files(old)
    policy = {**setup[4], "max_output_tokens": 65536, "max_output_tokens_ceiling": 65536}
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "65536")
    work = tmp_path / "new"
    asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", policy,
                               driver.Pool(10), reuse_from=old))
    assert calls == [("build", 32768), ("build", 65536), ("review", 65536)]
    assert driver.files(old) == before
    assert driver.read(work / "build-reuse.json")["original_policy"]["max_output_tokens"] == 32768
    assert driver.read(work / "build-2-process.json")["request_parameters"]["sent"]["max_tokens"] == 65536
    driver.stage_history(work, "build")
    asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", policy, driver.Pool(10)))
    assert len(calls) == 3


def test_explicit_recovery_of_reused_running_build_adds_one_64k_call(setup, tmp_path, monkeypatch):
    calls = budget_fixture(setup, monkeypatch, ["truncated", "network", "network", "success", "success"])
    setup[4].update(max_attempts=3, max_output_tokens=32768, max_output_tokens_ceiling=65536)
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "32768")

    async def no_backoff(*args):
        pass

    monkeypatch.setattr(driver.asyncio, "sleep", no_backoff)
    old = tmp_path / "old"
    with pytest.raises(InvalidAttempt, match="transmission budget"):
        acquire(setup, old)
    assert calls == [("build", 32768), ("build", 65536), ("build", 65536)]
    for attempt in (2, 3):
        path = old / f"build-{attempt}-process.json"
        process = driver.read(path)
        process["status"] = "running"
        for key in ("finished_at", "duration_seconds", "error", "error_kind", "retryable"):
            process.pop(key, None)
        driver.write(path, process)
        driver.write(old / process["invocation"] / "process.json", process)
    before = driver.files(old)

    work = tmp_path / "recovered"
    with pytest.raises(InvalidAttempt, match="transmission budget"):
        asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", setup[4],
                                   driver.Pool(10), reuse_from=old))
    assert len(calls) == 3
    assert not (work / "stage-retry-budgets").exists()

    pool = driver.Pool(10, retry_infrastructure="interrupted-reuse")
    assert asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", setup[4],
                                      pool, reuse_from=old)) == work
    assert calls == [("build", 32768), ("build", 65536), ("build", 65536),
                     ("build", 65536), ("review", 32768)]
    assert driver.read(work / "build-4-process.json")["status"] == "completed"
    receipt = driver.read(work / "stage-retry-budgets/build-interrupted-reuse.json")
    assert receipt["previous_allowance"] == 3 and receipt["allowance"] == 6
    assert receipt["failed_process"] is None
    assert receipt["interrupted_reused_call"]["name"] == "build-3"
    assert driver.files(old) == before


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

        async def paced(**kwargs):
            await before_dispatch(**kwargs)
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


@pytest.mark.parametrize("kind", ["auth", "quota", "access_denied", "model_mismatch", "binary_missing"])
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
            async with pool.request_slot(in_flight=True):
                await pool.dispatch("next-actor-decision")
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


def test_inflight_actor_slot_passes_stop_but_still_shares_slots(tmp_path, monkeypatch):
    stop = tmp_path / "stop"

    async def remote(name):
        return {"name": name}

    async def run():
        monkeypatch.setattr(driver, "invoke_json", remote)
        pool = driver.Pool(1, stop)
        stop.touch()
        with pytest.raises(driver.EvaluationInterrupted, match="Stop file"):
            async with pool.request_slot():
                pytest.fail("A new scene or stage must not dispatch after a stop")
        async with pool.request_slot(in_flight=True):
            assert pool.limiter.locked()  # The single shared slot is held.
            assert await pool.dispatch("continuing-actor") == {"name": "continuing-actor"}
        assert not pool.limiter.locked()
        with pytest.raises(driver.EvaluationInterrupted):
            await pool.call("queued")

    asyncio.run(run())


@pytest.mark.parametrize("wait_for", ["slot", "pacing", "dispatch"])
def test_hard_stop_supersedes_operator_pause_before_actor_send(tmp_path, monkeypatch, wait_for):
    async def run():
        stop = tmp_path / "stop"
        pool = driver.Pool(1, stop)
        sends = []

        async def remote(name):
            sends.append(name)

        async def actor():
            async with pool.request_slot(in_flight=True):
                if wait_for == "dispatch":
                    pool.limiter.on_hard_failure("quota")
                await pool.dispatch("continuation")

        monkeypatch.setattr(driver, "invoke_json", remote)
        if wait_for == "slot":
            await pool.limiter.acquire()
        elif wait_for == "pacing":
            pool.limiter.next_dispatch = time.monotonic() + .1
        stop.touch()
        with pytest.raises(driver.EvaluationInterrupted, match="Stop file"):
            pool.check_stopped()
        queued = asyncio.create_task(actor())
        await asyncio.sleep(0)
        if wait_for != "dispatch":
            assert not queued.done()
            pool.limiter.on_hard_failure("quota")
        if wait_for == "slot":
            pool.limiter.release()
        with pytest.raises(driver.EvaluationInterrupted, match="quota"):
            await asyncio.wait_for(queued, 1)
        assert not sends and not pool.limiter.locked() and pool.stopped == "quota"

    asyncio.run(run())


def test_stop_before_browser_slot_resumes_same_candidate_without_repair(setup, tmp_path, monkeypatch):
    source, spec, _, _, policy, calls, captures = setup
    stop, work, snapshots = tmp_path / "stop", tmp_path / "run", []
    original_snapshot = driver.snapshot

    def snapshot(*args):
        snapshots.append(args[-1])
        return original_snapshot(*args)

    def syntax_then_stop(source, game, paths):
        if game == work / "game":
            stop.touch()  # The operator stops while the reviewed game is being frozen.
        return {"valid": True}

    monkeypatch.setattr(driver, "snapshot", snapshot)
    with monkeypatch.context() as patch:
        patch.setattr(driver, "check_inserted_javascript", syntax_then_stop)
        with pytest.raises(driver.EvaluationInterrupted, match="Stop file"):
            asyncio.run(driver.acquire(work, spec, source, "index.html", policy, driver.Pool(10, stop)))
    assert (work / "game").is_dir() and (work / "adapter-syntax.json").exists() and not captures
    game = driver.files(work / "game")
    stop.unlink()
    assert asyncio.run(driver.acquire(work, spec, source, "index.html", policy, driver.Pool(10))) == work
    assert len(calls) == 2 and captures == [work] and snapshots == [work / "source", work / "game"]
    assert driver.files(work / "game") == game
    assert not (work / "candidate-failure.json").exists() and not (work / "acquisition-attempts").exists()
    assert [a["status"] for a in driver.read(work / "acquisition-attempts.json")["attempts"]] == ["completed"]


def test_paused_origin_reason_is_not_carried_into_reuse_as_capture_failure(setup, tmp_path, monkeypatch):
    source, spec, _, _, policy, calls, captures = setup
    origin, work = tmp_path / "paused", tmp_path / "reused"

    async def interrupted(*args, **kwargs):
        raise driver.EvaluationInterrupted("Stop file requested: STOP")

    with monkeypatch.context() as patch:
        patch.setattr(driver, "execute_plan", interrupted)
        with pytest.raises(driver.EvaluationInterrupted):
            asyncio.run(driver.acquire(origin, spec, source, "index.html", policy, driver.Pool(10)))
    # run_parent publishes the pause reason; it is not a capture result.
    driver.write(origin / "validation-status.json", {
        "status": "PAUSED", "error_type": "EvaluationInterrupted", "error": "Stop file requested: STOP"})
    before = driver.files(origin)
    assert asyncio.run(driver.acquire(work, spec, source, "index.html", policy, driver.Pool(10),
                                      reuse_from=origin)) == work
    assert len(calls) == 2 and captures == [work] and driver.files(origin) == before
    assert not (work / "acquisition-attempts").exists() and not (work / "candidate-failure.json").exists()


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


def minimax_reuse_identity(setup, old, stage="build"):
    identity = deepcopy(driver.read(old / f"{stage}-identity.json"))
    identity["policy"] = {
        **setup[4], "harness": "minimax-api+MiniMax-M2.1",
        "base_url": "https://minimax.invalid/v1", "api_protocol": "anthropic",
        "transport": "offline-minimax", "allow_capture_reuse_with_judge_change": True,
    }
    identity["inputs"]["request.json"].update(
        judge_harness=identity["policy"]["harness"], progress_harness=identity["policy"]["harness"])
    return identity


def adaptive_review_identities(setup, tmp_path, monkeypatch, cases=None):
    source, spec, raw, _, policy, _, _ = setup
    policy["harness"] = "deepseek-api+step-5-preview"
    if cases is not None:
        spec.clear()
        spec.update(driver.project_parent(specification(cases=cases), "C1", "a" * 64))
        raw.clear()
        raw.update(candidate(spec))
        first = raw["scenarios"][0]
        second = deepcopy(first)
        first["atomic_checks"] = first["atomic_checks"][:1]
        second["atomic_checks"] = second["atomic_checks"][1:]
        raw["scenarios"] = [first, second]
    for index, scenario in enumerate(raw["scenarios"]):
        scenario.update(id=f"actor-{index}", acquisition_mode="adaptive",
                        adaptive_policy={"harness_id": policy["harness"], "max_decisions": 2}, actions=[])
    original_provider = __import__("urllib.request", fromlist=["urlopen"]).urlopen

    def step_provider(request, **kwargs):
        document = json.loads(original_provider(request, **kwargs).read())
        document["model"] = "step-5-preview"
        return BytesIO(json.dumps(document).encode())

    monkeypatch.setattr("urllib.request.urlopen", step_provider)
    old = tmp_path / "old-step"
    acquire(setup, old)
    original = driver.read(old / "review-identity.json")
    identity = minimax_reuse_identity(setup, old, "review")
    harness = "deepseek-api+MiniMax-M3.1-Flash"
    identity["policy"]["harness"] = harness
    identity["inputs"]["request.json"].update(judge_harness=harness, progress_harness=harness)
    plan = driver.Plan.model_validate(identity["inputs"]["plan.json"])
    driver.bind_plan_actor(plan, identity["inputs"]["request.json"])
    identity["inputs"]["plan.json"] = plan.model_dump(mode="json")
    return old, original, identity


@pytest.mark.parametrize("cases", [None, ["first input", "second input"]], ids=["single", "multiple"])
def test_judge_change_reuses_review_with_host_rebound_actors(setup, tmp_path, monkeypatch, cases):
    old, _, identity = adaptive_review_identities(setup, tmp_path, monkeypatch, cases)
    monkeypatch.setattr(driver, "invoke_json", lambda *args, **kwargs: pytest.fail("No review dispatch"))
    work = tmp_path / "new-minimax"
    work.mkdir()
    reused, _, _, _ = driver.stage_reuse(work, old, "review", identity)
    assert reused == driver.read(old / "review.json")
    assert not (work / "invocations").exists()


@pytest.mark.parametrize("change", ["goal", "policy", "unbound_actor"])
def test_judge_change_rejects_adaptive_plan_changes_beyond_host_rebinding(
        setup, tmp_path, monkeypatch, change):
    _, original, identity = adaptive_review_identities(setup, tmp_path, monkeypatch)
    scenario = identity["inputs"]["plan.json"]["scenarios"][0]
    if change == "goal":
        scenario["goal"] += "changed"
    elif change == "policy":
        scenario["adaptive_policy"]["max_decisions"] += 1
    else:
        scenario["adaptive_policy"]["harness_id"] = "deepseek-api+unbound-actor"
    with pytest.raises(driver.IntegrityError):
        driver.compatible_stage(original, identity)


def test_adaptive_actor_rebinding_requires_judge_change_flag(setup, tmp_path, monkeypatch):
    _, original, identity = adaptive_review_identities(setup, tmp_path, monkeypatch)
    identity["policy"] = deepcopy(original["policy"])
    identity["inputs"]["request.json"] = deepcopy(original["inputs"]["request.json"])
    with pytest.raises(driver.IntegrityError):
        driver.compatible_stage(original, identity)


def test_explicit_judge_change_reuses_stage_with_only_request_harness_changes(setup, tmp_path, monkeypatch):
    old = tmp_path / "old"
    acquire(setup, old)
    identity = minimax_reuse_identity(setup, old)
    monkeypatch.setattr(driver, "invoke_json", lambda *args, **kwargs: pytest.fail("No acquisition dispatch"))
    work = tmp_path / "new"
    work.mkdir()
    reused, _, _, _ = driver.stage_reuse(work, old, "build", identity)
    assert reused == driver.read(old / "candidate.json")
    receipt = driver.read(work / "build-reuse.json")
    assert receipt["original_policy"]["harness"] == setup[4]["harness"]
    assert receipt["requested_policy"]["harness"] == identity["policy"]["harness"]
    assert not (work / "invocations").exists()


@pytest.mark.parametrize("change", ["request", "schema", "plan", "prompt", "source"])
def test_explicit_judge_change_stage_reuse_rejects_other_material_changes(setup, tmp_path, change):
    old = tmp_path / "old"
    acquire(setup, old)
    original = driver.read(old / "review-identity.json")
    identity = minimax_reuse_identity(setup, old, "review")
    if change == "request":
        identity["inputs"]["request.json"]["task_prompt"] += "changed"
    elif change == "schema":
        identity["inputs"]["schema.json"]["title"] = "changed"
    elif change == "plan":
        identity["inputs"]["plan.json"]["tampered"] = True
    elif change == "prompt":
        identity["prompt"] += "changed"
    else:
        identity["source"]["index.html"] = "0" * 64
    with pytest.raises(driver.IntegrityError):
        driver.compatible_stage(original, identity)


def test_request_harness_changes_require_explicit_judge_change_flag(setup, tmp_path):
    old = tmp_path / "old"
    acquire(setup, old)
    original = driver.read(old / "build-identity.json")
    identity = minimax_reuse_identity(setup, old)
    identity["policy"] = deepcopy(original["policy"])
    with pytest.raises(driver.IntegrityError):
        driver.compatible_stage(original, identity)


def test_judge_change_resets_failed_acquisition_budget_and_retry_receipts(setup, tmp_path, monkeypatch):
    calls = budget_fixture(setup, monkeypatch, ["truncated"] + ["network"] * 5)
    setup[4]["harness"] = "deepseek-api+step-test"
    original_provider = __import__("urllib.request", fromlist=["urlopen"]).urlopen

    def provider(request, **kwargs):
        document = json.loads(original_provider(request, **kwargs).read())
        document["model"] = json.loads(request.data)["model"]
        return BytesIO(json.dumps(document).encode())

    async def no_backoff(*args):
        pass

    monkeypatch.setattr("urllib.request.urlopen", provider)
    monkeypatch.setattr(driver.asyncio, "sleep", no_backoff)
    old = tmp_path / "old-step"
    with pytest.raises(InvalidAttempt, match="transmission budget"):
        acquire(setup, old)
    pool = driver.Pool(10, retry_infrastructure="step-64k")
    with pytest.raises(InvalidAttempt, match="transmission budget"):
        asyncio.run(driver.acquire(old, setup[1], setup[0], "index.html", setup[4], pool))
    retry_path = old / "stage-retry-budgets/build-step-64k.json"
    assert driver.read(retry_path)["failed_process"]["name"] == "build-3"
    assert driver.read(old / "build-6-process.json")["request_parameters"]["sent"]["max_tokens"] == 65536
    before = driver.files(old)

    policy = {**setup[4], "harness": "deepseek-api+MiniMax-M2.1",
              "base_url": "https://minimax.invalid/v1", "transport": "offline-minimax"}
    monkeypatch.setenv("JUDGE_BASE_URL", policy["base_url"])
    monkeypatch.setenv("JUDGE_TRANSPORT", policy["transport"])
    with pytest.raises(driver.IntegrityError):
        asyncio.run(driver.acquire(tmp_path / "without-flag", setup[1], setup[0], "index.html", policy,
                                   driver.Pool(10), reuse_from=old))
    policy["allow_capture_reuse_with_judge_change"] = True
    work = tmp_path / "new-minimax"
    assert asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", policy,
                                      driver.Pool(10), reuse_from=old)) == work
    assert calls == [("build", 32768)] + [("build", 65536)] * 5 + [
        ("build", 32768), ("review", 32768)]
    assert len(list(work.glob("build-*-process.json"))) == 1
    assert driver.read(work / "build-1-process.json")["request_parameters"]["sent"]["max_tokens"] == 32768
    assert not (work / "build-reuse.json").exists()
    assert not (work / "stage-retry-budgets").exists()
    assert driver.files(old) == before


def test_explicit_judge_change_reuses_identical_capture_without_calls(setup, tmp_path, monkeypatch):
    old = tmp_path / "old"
    acquire(setup, old)
    before = driver.files(old)
    policy = {**setup[4], "harness": "stepfun-api+step-test",
              "base_url": "https://step.invalid/v1", "api_protocol": "anthropic",
              "transport": "offline-step", "allow_capture_reuse_with_judge_change": True}

    async def forbidden(*args, **kwargs):
        pytest.fail("Changed judge must reuse evidence without acquisition calls")

    monkeypatch.setattr(driver, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    work = tmp_path / "new"
    for _ in range(2):
        assert asyncio.run(driver.acquire(work, setup[1], setup[0], "index.html", policy,
                                          driver.Pool(10), reuse_from=old)) == work
    assert driver.files(old) == before
    assert driver.files(work / "game") == driver.files(old / "game")
    assert driver.read(work / "request.json") == driver.read(old / "request.json")
    receipt = driver.read(work / "build-reuse.json")
    assert receipt["original_policy"]["harness"] == setup[4]["harness"]
    assert receipt["requested_policy"]["harness"] == policy["harness"]
    assert not (work / "invocations").exists()


@pytest.mark.parametrize("change", ["source", "prompt", "contract"])
def test_explicit_judge_change_still_rejects_changed_material(setup, tmp_path, monkeypatch, change):
    old = tmp_path / "old"
    acquire(setup, old)
    spec = deepcopy(setup[1])
    if change == "source":
        (setup[0] / "index.html").write_text("changed")
    elif change == "prompt":
        spec["input"]["task_prompt"] += "changed"
    else:
        spec["input"]["rubrics"][0]["text"] += "changed"
    policy = {**setup[4], "harness": "stepfun-api+step-test",
              "allow_capture_reuse_with_judge_change": True}
    monkeypatch.setattr(driver, "invoke_json", lambda *args, **kwargs: pytest.fail("No changed-input dispatch"))
    monkeypatch.setattr(driver, "execute_plan", lambda *args, **kwargs: pytest.fail("No changed-input capture"))
    with pytest.raises(driver.IntegrityError):
        asyncio.run(driver.acquire(tmp_path / "new", spec, setup[0], "index.html", policy,
                                   driver.Pool(10), reuse_from=old))


def test_capture_reuse_with_judge_change_never_migrates_old_votes(setup, tmp_path, monkeypatch):
    _, tasks = manifest_fixture(setup, tmp_path, ("T1",))
    task = tasks[0]
    identity = {"specifications": {"T1": driver.file_sha256(task["specification"])},
                "sources": {"T1": driver.digest_files(setup[0])},
                "evaluator_code_sha256": driver.evaluator_fingerprint()[1]}
    migrations, judge_models = [], []
    original_migrate = driver.migrate_judgments
    original_provider = __import__("urllib.request", fromlist=["urlopen"]).urlopen

    def step_provider(request, **kwargs):
        document = json.loads(original_provider(request, **kwargs).read())
        document["model"] = "step-test"
        return BytesIO(json.dumps(document).encode())

    def migrate(work, origin, frozen):
        migrations.append(origin)
        return original_migrate(work, origin, frozen)

    async def judge(work, frozen, limiter, **kwargs):
        judge_models.append(frozen["manifest"]["policy"]["harness"])
        driver.write(work / "result.json", {"results": [{"criterion_id": "C1"}]})
        return [{"judgment_completed": True}, {"judgment_completed": True}]

    monkeypatch.setattr("urllib.request.urlopen", step_provider)
    monkeypatch.setattr(driver, "migrate_judgments", migrate)
    monkeypatch.setattr(driver, "judge_checkpoint", judge)
    step_policy = {**setup[4], "harness": "deepseek-api+step-test"}
    first = asyncio.run(driver.run_parent(task, "C1", tmp_path / "first", step_policy, driver.Pool(10), identity))
    assert first["status"] == "COMPLETED", first
    old = tmp_path / "first" / "T1" / "C1"
    driver.write(old / "resume-identity.json", {"old_judge": step_policy["harness"]})
    driver.write(old / "slots" / "0001-r1.json", {"judgment_completed": True, "vote": "old"})
    before = driver.files(tmp_path / "first")

    policy = {**setup[4], "harness": "minimax-api+MiniMax-M2.1",
              "base_url": "https://minimax.invalid/v1", "api_protocol": "anthropic",
              "transport": "offline-minimax", "allow_capture_reuse_with_judge_change": True}
    monkeypatch.setattr(driver, "invoke_json", lambda *args, **kwargs: pytest.fail("No acquisition dispatch"))
    monkeypatch.setattr(driver, "execute_plan", lambda *args, **kwargs: pytest.fail("No recapture"))
    second = asyncio.run(driver.run_parent(task, "C1", tmp_path / "second", policy, driver.Pool(10),
                                           identity, reuse_from=tmp_path / "first"))
    new = tmp_path / "second" / "T1" / "C1"
    assert second["status"] == "COMPLETED" and second["completed_slots"] == 2
    assert migrations == [None, None]
    assert judge_models == [step_policy["harness"], policy["harness"]]
    assert driver.files(new / "game") == driver.files(old / "game")
    assert not (new / "slots").exists() and not (new / "resume-identity.json").exists()
    assert not (new / "judgment-migration.json").exists()
    assert driver.files(tmp_path / "first") == before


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


@pytest.mark.parametrize("judge_change", [False, True])
def test_same_high_failed_transmissions_are_imported_without_refund(setup, tmp_path, monkeypatch, judge_change):
    if judge_change:
        setup[4]["allow_capture_reuse_with_judge_change"] = True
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
        pool.stop("External batch cancellation")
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


@pytest.mark.parametrize("invalid", [0, -1, True, 1.5])
def test_judge_attempt_budget_requires_positive_integer(setup, tmp_path, invalid):
    setup[4]["judge_max_attempts"] = invalid
    manifest, _ = manifest_fixture(setup, tmp_path)
    with pytest.raises(ValueError, match="Judge attempt budget"):
        asyncio.run(driver.run(manifest, tmp_path / "output", prepare_only=True))
    assert not setup[-2]


def test_judge_attempt_budget_change_reuses_capture_without_model_calls(setup, tmp_path, monkeypatch):
    origin, work = tmp_path / "original", tmp_path / "rejudged"
    acquire(setup, origin)
    policy = {**setup[4], "judge_max_attempts": 4}

    async def forbidden(*args, **kwargs):
        pytest.fail("A judge-only budget must not rebuild, re-review or recapture")

    monkeypatch.setattr(driver, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    assert asyncio.run(driver.acquire(
        work, setup[1], setup[0], "index.html", policy, driver.Pool(10), reuse_from=origin)) == work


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
    stop = tmp_path / "stop"
    pool = driver.Pool(10, stop)
    stop.touch()
    with pytest.raises(driver.EvaluationInterrupted, match="Stop file"):
        pool.check_stopped()
    result = asyncio.run(driver.run_parent(task, "C1", tmp_path / "output", setup[4], pool, identity))
    assert result["status"] == "PAUSED" and result["error_type"] == "IntegrityError"
    async def continuation():
        async with pool.request_slot(in_flight=True):
            pytest.fail("Integrity failure allowed another adaptive decision")

    with pytest.raises(driver.EvaluationInterrupted, match="Original task changed"):
        asyncio.run(continuation())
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


@pytest.mark.parametrize("grouping", ["single", "scene"])
@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize("kind", ["auth", "model_mismatch"])
def test_judge_hard_stop_blocks_queued_parent_before_recap(setup, tmp_path, monkeypatch, grouping, concurrency, kind):
    setup[4].update(concurrency=concurrency, parent_concurrency=2, judgment_grouping=grouping)
    manifest, _ = manifest_fixture(setup, tmp_path)
    output = tmp_path / "output"
    parent, sibling = output / "T1/C1", output / "T2/C1"
    original_judge, original_invoke = driver.judge_checkpoint, full_task.invoke_json
    original_reply, original_local_check = urllib.request.urlopen, full_task.run_local_check
    current_work = ContextVar("current_work")
    current_invocation = ContextVar("current_invocation")
    sends = []

    async def execute(*args, **kwargs):
        return [{"id": "shot", "criterion_id": "C1", "errors": [], "events": [
            {"stage": "prepared", "t_ms": 0, "state": {"count": 0}},
            {"stage": "action", "t_ms": 100, "state": {"count": 1}},
        ]}]

    def reply(url, body, key, timeout):
        request = SimpleNamespace(data=body, full_url=url)
        prompt = json.loads(body)["messages"][1]["content"][0]["text"]
        if prompt.startswith((driver.BUILD_PROMPT, driver.REVIEW_PROMPT)):
            return original_reply(request).read()
        repeat, started, hard_stop = current_invocation.get()
        sends.append((current_work.get(), repeat))
        if current_work.get() == sibling or repeat == 1:
            if kind == "model_mismatch":
                return json.dumps({"model": "wrong-model", "choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps(verdict(setup[1]))}}]}).encode()
            raise urllib.error.HTTPError(url, 401, "unauthorized", {}, BytesIO(b"unauthorized"))
        started()
        assert hard_stop.wait(5), "The in-flight response must follow the hard stop"
        return json.dumps({"model": "gpt-test", "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(verdict(setup[1]))}}
        ]}).encode()

    async def exercise():
        sibling_ready, parent_sending = asyncio.Event(), asyncio.Event()
        sibling_queued, parent_recapping, finish_recap = (asyncio.Event() for _ in range(3))
        second_in_flight, hard_stop = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        sibling_finished = asyncio.Event()
        pool = driver.Pool(concurrency)
        original_acquire = pool.limiter.acquire
        original_stop = getattr(pool.limiter, "on_hard_failure", None)
        original_write = driver.write

        async def acquire(**kwargs):
            if current_work.get(None) == sibling and not sibling_queued.is_set():
                assert pool.limiter.locked()
                sibling_queued.set()
            return await original_acquire(**kwargs)

        async def judge(work, frozen, limiter, **kwargs):
            assert limiter is pool.limiter
            if work == sibling:
                sibling_ready.set()
                await parent_sending.wait()
            else:
                await sibling_ready.wait()
            token = current_work.set(work)
            try:
                return await original_judge(work, frozen, limiter, **kwargs)
            finally:
                current_work.reset(token)

        async def invoke(work, prompt, name, *args, **kwargs):
            repeat = 2 if "-r2-" in name else 1
            if work == parent and repeat == 1 and not kwargs.get("prepare_only"):
                if concurrency == 2:
                    await second_in_flight.wait()
                parent_sending.set()
                await sibling_queued.wait()
            token = current_invocation.set((
                repeat, lambda: loop.call_soon_threadsafe(second_in_flight.set), hard_stop))
            try:
                return await original_invoke(work, prompt, name, *args, **kwargs)
            finally:
                current_invocation.reset(token)

        def stop(kind):
            original_stop(kind)
            hard_stop.set()

        async def local_check(function, *args, **kwargs):
            if function is full_task.summarize_evaluation and args == (parent,):
                parent_recapping.set()
                await finish_recap.wait()
            return await original_local_check(function, *args, **kwargs)

        def write(path, value):
            original_write(path, value)
            if path == sibling / "validation-status.json":
                sibling_finished.set()

        monkeypatch.setattr(driver, "write", write)
        monkeypatch.setattr(pool.limiter, "acquire", acquire)
        if concurrency == 2:
            assert original_stop is not None
            monkeypatch.setattr(pool.limiter, "on_hard_failure", stop)
        monkeypatch.setattr(driver, "Pool", lambda *args, **kwargs: pool)
        monkeypatch.setattr(driver, "judge_checkpoint", judge)
        monkeypatch.setattr(full_task, "invoke_json", invoke)
        monkeypatch.setattr(full_task, "run_local_check", local_check)
        batch = asyncio.create_task(driver.run(manifest, output))
        try:
            await asyncio.wait_for(parent_recapping.wait(), 10)
            await asyncio.wait_for(sibling_finished.wait(), 10)
            assert sorted(sends) == [(parent, repeat) for repeat in range(1, concurrency + 1)]
            assert not list(sibling.glob("judgment-*-request.json"))
            assert not list((sibling / "judgment-batches").glob("*.json"))
        finally:
            finish_recap.set()
            hard_stop.set()
            await asyncio.wait_for(batch, 10)

    monkeypatch.setattr(driver, "execute_plan", execute)
    monkeypatch.setattr("app.services.deepseek_judge._curl_response", reply)
    asyncio.run(exercise())
    assert len(list(parent.glob("judgment-*-request.json"))) == concurrency
    if concurrency == 2:
        assert driver.read(parent / "slots/0001-r2.json")["judgment_completed"]
    assert driver.read(parent / "resume-status.json")["interruption"]["kind"] == kind
    assert driver.read(parent / "validation-status.json")["status"] == "PAUSED"
    assert driver.read(sibling / "validation-status.json")["status"] == "PAUSED"
    assert driver.read(output / "progress.json")["status"] == "PAUSED"


@pytest.mark.parametrize("recovered", [True, False])
def test_batch_automatic_judge_retry_drains_then_uses_selected_capture(
        setup, tmp_path, monkeypatch, recovered):
    setup[4]["parent_concurrency"] = 2
    manifest, _ = manifest_fixture(setup, tmp_path)
    output = tmp_path / "output"
    parent = output / "T1/C1"
    selected = parent / "acquisition-attempts/002"
    sibling = output / "T2/C1"
    captures, sends, passes = [], [], []
    original_judge = driver.judge_checkpoint
    original_reply = urllib.request.urlopen
    accepted_before_retry = {}
    current_send = ContextVar("current_send")
    original_invoke = full_task.invoke_json

    async def execute(game, entry, parsed, work, **kwargs):
        captures.append(work)
        if work == parent:
            raise RuntimeError("Actual observer failure")
        return [{"id": "shot", "criterion_id": "C1", "errors": [], "events": [
            {"stage": "prepared", "t_ms": 0, "state": {"count": 0}},
            {"stage": "action", "t_ms": 100, "state": {"count": 1}},
        ]}]

    def reply(url, body, key, timeout):
        request = SimpleNamespace(data=body, full_url=url)
        prompt = json.loads(body)["messages"][1]["content"][0]["text"]
        if prompt.startswith((driver.BUILD_PROMPT, driver.REVIEW_PROMPT)):
            return original_reply(request).read()
        name, work = current_send.get()
        sends.append((work, name))
        if recovered and work == selected and name == "judgment-0001-r1-a1":
            raise urllib.error.HTTPError(url, 503, "unavailable", {}, BytesIO(b"unavailable"))
        answer = verdict(setup[1])
        if not recovered and work == selected and name.startswith("judgment-0001-r1-"):
            answer["scenarios"] = [None]
        return json.dumps({"model": "gpt-test", "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]}).encode()

    async def invoke(work, prompt, name, *args, **kwargs):
        token = current_send.set((name, work))
        try:
            return await original_invoke(work, prompt, name, *args, **kwargs)
        finally:
            current_send.reset(token)

    async def exercise():
        sibling_judged = asyncio.Event()
        first_parent_published = asyncio.Event()
        original_write = driver.write

        def publish(path, value):
            original_write(path, value)
            if path == parent / "validation-status.json" and value.get("auto_retry_pending"):
                first_parent_published.set()

        @wraps(original_judge)
        async def judge(work, frozen, limiter, **kwargs):
            session = kwargs.get("retry_failed")
            passes.append((work, limiter, session))
            if session == driver.AUTO_JUDGE_RETRY:
                assert sibling_judged.is_set() and first_parent_published.is_set()
                assert work == selected and kwargs["extra_attempts"] == 1
                accepted_before_retry.update(driver.read(selected / "slots/0001-r2.json"))
            slots = await original_judge(work, frozen, limiter, **kwargs)
            if work == sibling:
                await first_parent_published.wait()
                sibling_judged.set()
            return slots

        monkeypatch.setattr(driver, "write", publish)
        monkeypatch.setattr(driver, "judge_checkpoint", judge)
        await asyncio.wait_for(driver.run(manifest, output), timeout=10)

    monkeypatch.setattr(driver, "execute_plan", execute)
    monkeypatch.setattr(full_task, "invoke_json", invoke)
    monkeypatch.setattr("app.services.deepseek_judge._curl_response", reply)
    asyncio.run(exercise())
    assert {work for work, _, session in passes if session is None} == {selected, sibling}
    assert [(work, session) for work, _, session in passes if session] == [(selected, driver.AUTO_JUDGE_RETRY)]
    assert len({id(limiter) for _, limiter, _ in passes}) == 1
    assert sorted(captures) == sorted((parent, selected, sibling))
    assert len(setup[-2]) == 6
    assert set(sends) == {(work, f"judgment-0001-r{repeat}-a1")
                          for work in (selected, sibling) for repeat in (1, 2)} | {
                              (selected, "judgment-0001-r1-a2")}
    assert len(sends) == 5
    assert driver.read(selected / "slots/0001-r2.json") == accepted_before_retry
    receipt = selected / "retry-budgets" / f"{driver.AUTO_JUDGE_RETRY}.json"
    assert driver.read(receipt)["limits"] == {"0001-r1.json": 2}
    progress = driver.read(output / "progress.json")
    status = driver.read(parent / "validation-status.json")
    assert progress["status"] == "FINISHED"
    assert progress["tasks"]["T1"]["parents"] == [status]
    assert status == driver.read(selected / "validation-status.json")
    assert status["status"] == ("COMPLETED" if recovered else "NEEDS_RETRY")
    assert status["selected_attempt"] == "acquisition-attempts/002"
    assert "auto_retry_pending" not in status

    async def forbidden(*args, **kwargs):
        pytest.fail("Resuming cannot transmit more judgments or recapture")

    monkeypatch.setattr(full_task, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "invoke_json", forbidden)
    monkeypatch.setattr(driver, "execute_plan", forbidden)
    monkeypatch.setattr(driver, "judge_checkpoint", original_judge)
    digest = driver.file_sha256(receipt)
    asyncio.run(driver.run(manifest, output))
    assert driver.file_sha256(receipt) == digest
    assert driver.read(parent / "validation-status.json")["status"] == status["status"]


@pytest.mark.parametrize("reason", [
    "stop_file", "worker_error", "integrity", "auth", "service", "retry_failed", "retry_infrastructure",
    "selection_changed", "receipt_missing", "receipt_replaced", "capture_changed", "local_preflight",
])
def test_batch_automatic_judge_retry_exclusions(setup, tmp_path, monkeypatch, reason):
    manifest, _ = manifest_fixture(setup, tmp_path)
    output, stop = tmp_path / "output", tmp_path / "stop"
    parent, sibling = output / "T1/C1", output / "T2/C1"
    judged = []
    original_parent = driver.run_parent
    async def judge(work, frozen, limiter, **kwargs):
        judged.append((work, kwargs.get("retry_failed")))
        if work == parent and reason in {"auth", "service"}:
            raise driver.JudgeInfrastructureInterrupted({"kind": reason, "slot": "0001-r1.json"})
        driver.write(work / "result.json", {"results": [{"criterion_id": "C1"}]})
        if work == sibling:
            return [{"judgment_completed": True}]
        return [{"judgment_completed": False, "last_error_kind": "service",
                 **({"preflight_error": "Unsupported evidence input"} if reason == "local_preflight" else {})}]

    async def run_parent(task, parent_id, *args, **kwargs):
        if task["id"] == "T2":
            while not (parent / "validation-status.json").exists():
                await asyncio.sleep(0)
            if reason == "worker_error":
                raise RuntimeError("Unexpected worker failure")
            if reason == "integrity":
                raise driver.IntegrityError("Unexpected frozen identity")
        result = await original_parent(task, parent_id, *args, **kwargs)
        if task["id"] == "T2":
            if reason == "stop_file":
                stop.touch()
            if reason == "selection_changed":
                ledger = parent / "acquisition-attempts.json"
                driver.write(ledger, {**driver.read(ledger), "selected_attempt": "acquisition-attempts/002"})
            if reason == "receipt_missing":
                (parent / "capture-completed.json").unlink()
            if reason == "receipt_replaced":
                receipt, ledger = parent / "capture-completed.json", parent / "acquisition-attempts.json"
                receipt.write_bytes(receipt.read_bytes() + b"\n")
                history = driver.read(ledger)
                history["attempts"][-1]["capture_sha256"] = driver.file_sha256(receipt)
                driver.write(ledger, history)
            if reason == "capture_changed":
                driver.write(parent / "runtime.json", [{"changed": True}])
        return result

    monkeypatch.setattr(driver, "judge_checkpoint", judge)
    monkeypatch.setattr(driver, "run_parent", run_parent)
    manual = {reason: "manual"} if reason.startswith("retry_") else {}
    asyncio.run(driver.run(manifest, output, stop_file=stop, **manual))
    progress = driver.read(output / "progress.json")
    assert progress["status"] == ("PAUSED" if reason in {
        "auth", "integrity", "stop_file", "selection_changed", "receipt_missing", "receipt_replaced",
        "capture_changed",
    } else "FINISHED")
    assert judged.count((parent, "manual" if manual else None)) == 1
    assert not any(session == driver.AUTO_JUDGE_RETRY for _, session in judged)
    assert len(setup[-2]) in {2, 4}
    assert len(setup[-1]) == len(setup[-2]) // 2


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



def test_prepare_only_allows_parent_subset_without_changing_specification(setup, tmp_path):
    source, _, _, _, policy, _, _ = setup
    spec = specification()

    def replace_id(value):
        if isinstance(value, dict):
            return {key: replace_id(item) for key, item in value.items()}
        if isinstance(value, list):
            return [replace_id(item) for item in value]
        return value.replace("C1", "C2") if isinstance(value, str) else value

    spec["input"]["rubrics"].append(replace_id(spec["input"]["rubrics"][0]))
    spec["detailed_rubrics"]["rubrics"].append(replace_id(spec["detailed_rubrics"]["rubrics"][0]))
    spec["semantic_review"]["rubrics"].append({"criterion_id": "C2", "issues": []})
    spec_path = tmp_path / "spec.json"
    driver.write(spec_path, spec)
    manifest_path = tmp_path / "manifest.json"
    driver.write(manifest_path, {"schema": "artifact-validation-batch/v1", "scope": "subset",
                                "policy": policy, "tasks": [{
                                    "id": "T1", "checkpoint": 1, "model": "fixture",
                                    "source": str(source), "entry": "index.html",
                                    "specification": str(spec_path), "parent_ids": ["C1"]}]})
    output = tmp_path / "output"
    asyncio.run(driver.run(manifest_path, output, prepare_only=True))
    assert driver.read(output / "preflight.json")["parents"] == 1
    assert driver.read(output / "frozen-batch.json")["specifications"]["T1"] == driver.file_sha256(spec_path)


def test_reuse_batch_inputs_allow_only_exact_subsets():
    original = {"sources": {"T1": "a", "T2": "b"}, "specifications": {"T1": "c", "T2": "d"}}
    subset = {"sources": {"T1": "a"}, "specifications": {"T1": "c"}}
    assert driver.compatible_batch_inputs(original, subset)
    for key in ("sources", "specifications"):
        changed = {name: dict(subset[name]) for name in ("sources", "specifications")}
        changed[key]["T1"] = "changed"
        assert not driver.compatible_batch_inputs(original, changed)
    missing = {"sources": {"T3": "a"}, "specifications": {"T3": "c"}}
    assert not driver.compatible_batch_inputs(original, missing)


def test_candidate_protocol_version_is_normalized_without_rewriting_builder_response(setup, tmp_path):
    setup[2]["version"] = 2
    work = tmp_path / "run"
    acquire(setup, work)
    assert driver.read(work / "candidate.json")["version"] == 2
    assert driver.read(work / "plan.json")["version"] == 1
    binding = driver.read(work / "protocol-binding.json")
    assert binding["from"] == 2 and binding["to"] == 1
    acquire(setup, work)
    assert len(setup[-2]) == 2
    assert len(setup[-1]) == 1


def prebuilt_bundle(setup, tmp_path, *, plan=None, gate=None):
    bundle = tmp_path / "prebuilt"
    bundle.mkdir()
    plan_path = bundle / "plan.json"
    driver.write(plan_path, deepcopy(setup[2] if plan is None else plan))
    provenance_path = bundle / "provenance.json"
    driver.write(provenance_path, {"builder": "offline-prebuilt"})
    reviewed = driver.Plan.model_validate(driver.read(plan_path))
    driver.bind_plan_actor(reviewed, {"progress_harness": setup[4]["harness"]})
    reviewed_path = tmp_path / "expected-reviewed.json"
    driver.write(reviewed_path, reviewed.model_dump(mode="json"))
    descriptor = {
        "task_id": "T1", "parent_id": "C1", "plan_path": "prebuilt/plan.json",
        "plan_sha256": driver.file_sha256(plan_path),
        "expected_reviewed_plan_sha256": driver.file_sha256(reviewed_path),
        "source_index_sha256": driver.file_sha256(setup[0] / "index.html"),
        "recovery_id": "offline-recovery-1",
        "provenance_files": {"prebuilt/provenance.json": driver.file_sha256(provenance_path)},
        "judgment_gate": None,
    }
    if gate is not None:
        gate_record = {"ready": True, "task_id": "T1", "parent_id": "C1",
                       "recovery_id": descriptor["recovery_id"], "plan_sha256": descriptor["plan_sha256"],
                       "reviewed_plan_sha256": descriptor["expected_reviewed_plan_sha256"],
                       "source_index_sha256": descriptor["source_index_sha256"], **gate}
        gate_path = bundle / "judgment-gate.json"
        driver.write(gate_path, gate_record)
        descriptor["judgment_gate"] = {"path": "prebuilt/judgment-gate.json",
                                       "sha256": driver.file_sha256(gate_path)}
    path = tmp_path / "prebuilt.json"
    driver.write(path, {"candidates": [descriptor]})
    return path


def prebuilt_identity(setup, manifest, bundle):
    tasks = driver.read(manifest)["tasks"]
    specifications = {task["id"]: driver.read(task["specification"]) for task in tasks}
    descriptors = driver.load_prebuilt_candidates(bundle, tasks, specifications, setup[4])
    task = tasks[0]
    return task, {
        "specifications": {"T1": driver.file_sha256(task["specification"])},
        "sources": {"T1": driver.digest_files(setup[0])},
        "evaluator_code_sha256": driver.evaluator_fingerprint()[1],
        "prebuilt_candidates": {
            "path": str(bundle.resolve()), "sha256": driver.file_sha256(bundle),
            "descriptors": {f"{task_id}/{parent_id}": descriptor
                            for (task_id, parent_id), descriptor in descriptors.items()}},
    }


def record_completed_judgments(monkeypatch):
    calls = []

    async def judge(work, *args, **kwargs):
        calls.append(work)
        driver.write(work / "result.json", {"results": [{"criterion_id": "C1"}]})
        return [{"judgment_completed": True}, {"judgment_completed": True}]

    monkeypatch.setattr(driver, "judge_checkpoint", judge)
    return calls


@pytest.mark.parametrize("gate", [None, {}])
def test_prebuilt_skips_builder_but_reviews_captures_and_judges(setup, tmp_path, monkeypatch, gate):
    bundle = prebuilt_bundle(setup, tmp_path, gate=gate)
    manifest, _ = manifest_fixture(setup, tmp_path, ids=("T1",))
    task, identity = prebuilt_identity(setup, manifest, bundle)
    judgments = record_completed_judgments(monkeypatch)
    output = tmp_path / "output"
    result = asyncio.run(driver.run_parent(task, "C1", output, setup[4], driver.Pool(10), identity))
    work = output / "T1" / "C1"
    assert result["status"] == "COMPLETED"
    assert len(setup[-2]) == 1 and setup[-2][0].startswith(driver.REVIEW_PROMPT)
    assert setup[-1] == [work] and judgments == [work]
    assert not list(work.glob("build-*"))
    receipt = driver.read(work / "prebuilt-candidate.json")
    assert receipt["descriptor"]["recovery_id"] == "offline-recovery-1"
    assert driver.file_sha256(work / "candidate.json") == receipt["descriptor"]["plan_sha256"]
    assert driver.scene_capture_identity(work, setup[4])["stages"]["build"]["prebuilt"] == receipt
    frozen = driver.read(work / "frozen-parent.json")["batch"]["prebuilt_candidates"]
    assert frozen["sha256"] == driver.file_sha256(bundle)
    assert frozen["descriptors"]["T1/C1"]["provenance_files"]


def test_prebuilt_prepare_only_freezes_bundle_without_calls(setup, tmp_path):
    bundle = prebuilt_bundle(setup, tmp_path, gate={})
    manifest, _ = manifest_fixture(setup, tmp_path, ids=("T1",))
    output = tmp_path / "output"
    asyncio.run(driver.run(manifest, output, prepare_only=True, prebuilt_candidates=bundle))
    frozen = driver.read(output / "frozen-batch.json")["prebuilt_candidates"]
    descriptor = frozen["descriptors"]["T1/C1"]
    assert frozen["sha256"] == driver.file_sha256(bundle)
    assert descriptor["plan_sha256"] == driver.file_sha256(tmp_path / "prebuilt" / "plan.json")
    assert descriptor["judgment_gate"]["sha256"] == driver.file_sha256(
        tmp_path / "prebuilt" / "judgment-gate.json")
    assert driver.read(output / "preflight.json")["status"] == "PREPARED"
    assert not setup[-2] and not setup[-1]


def test_prebuilt_prepare_only_rejects_candidate_hash_tampering(setup, tmp_path):
    bundle = prebuilt_bundle(setup, tmp_path)
    manifest, _ = manifest_fixture(setup, tmp_path, ids=("T1",))
    plan_path = tmp_path / "prebuilt" / "plan.json"
    plan_path.write_bytes(plan_path.read_bytes() + b"\n")
    with pytest.raises(driver.IntegrityError, match="material changed"):
        asyncio.run(driver.run(manifest, tmp_path / "output", prepare_only=True,
                               prebuilt_candidates=bundle))
    assert not setup[-2] and not setup[-1]


@pytest.mark.parametrize("defect", ["duplicate", "outside_manifest"])
def test_prebuilt_prepare_only_checks_manifest_ownership_and_uniqueness(setup, tmp_path, defect):
    bundle = prebuilt_bundle(setup, tmp_path)
    manifest, _ = manifest_fixture(setup, tmp_path, ids=("T1",))
    payload = driver.read(bundle)
    if defect == "duplicate":
        payload["candidates"].append(deepcopy(payload["candidates"][0]))
    else:
        payload["candidates"][0]["parent_id"] = "C2"
    driver.write(bundle, payload)
    with pytest.raises(ValueError, match="more than one|does not belong"):
        asyncio.run(driver.run(manifest, tmp_path / "output", prepare_only=True,
                               prebuilt_candidates=bundle))
    assert not setup[-2] and not setup[-1]


@pytest.mark.parametrize("gate", [{"ready": False}, {"plan_sha256": "0" * 64}])
def test_unsatisfied_prebuilt_gate_never_judges_or_reads_result(setup, tmp_path, monkeypatch, gate):
    bundle = prebuilt_bundle(setup, tmp_path, gate=gate)
    manifest, _ = manifest_fixture(setup, tmp_path, ids=("T1",))
    task, identity = prebuilt_identity(setup, manifest, bundle)

    async def forbidden(*args, **kwargs):
        pytest.fail("An unsatisfied judgment gate must not invoke the judge")

    monkeypatch.setattr(driver, "judge_checkpoint", forbidden)
    monkeypatch.setattr(driver, "migrate_judgments", forbidden)
    output = tmp_path / "output"
    result = asyncio.run(driver.run_parent(task, "C1", output, setup[4], driver.Pool(10), identity))
    work = output / "T1" / "C1"
    assert result["status"] == "INCOMPLETE_DO_NOT_JUDGE"
    assert result["judgment_status"] == "NOT_JUDGED" and result["completed_slots"] == 0
    assert (work / "capture-completed.json").exists()
    assert not (work / "result.json").exists() and not (work / "judgment.json").exists()
    assert len(setup[-2]) == 1 and setup[-1] == [work]


def test_prebuilt_adaptive_actor_is_rebound_to_host_step(setup, tmp_path, monkeypatch):
    plan = deepcopy(setup[2])
    scenario = plan["scenarios"][0]
    scenario["acquisition_mode"] = "adaptive"
    scenario["adaptive_policy"] = {"harness_id": "deepseek-api+builder-actor"}
    scenario["actions"] = []
    bundle = prebuilt_bundle(setup, tmp_path, plan=plan)
    manifest, _ = manifest_fixture(setup, tmp_path, ids=("T1",))
    task, identity = prebuilt_identity(setup, manifest, bundle)
    record_completed_judgments(monkeypatch)
    output = tmp_path / "output"
    result = asyncio.run(driver.run_parent(task, "C1", output, setup[4], driver.Pool(10), identity))
    work = output / "T1" / "C1"
    assert result["status"] == "COMPLETED"
    assert driver.read(work / "candidate.json")["scenarios"][0]["adaptive_policy"]["harness_id"] == (
        "deepseek-api+builder-actor")
    assert driver.read(work / "plan.json")["scenarios"][0]["adaptive_policy"]["harness_id"] == setup[4]["harness"]
    assert driver.read(work / "actor-binding.json")["changes"] == [{
        "scenario_id": "shot", "builder_harness": "deepseek-api+builder-actor",
        "host_harness": setup[4]["harness"]}]
    assert len(setup[-2]) == 1 and setup[-1] == [work]


def candidate_with_until_js(setup, expression):
    plan = deepcopy(setup[2])
    plan["scenarios"][0]["actions"].append({"kind": "wait", "ms": 1, "until_js": expression})
    return plan


def test_prebuilt_review_rejection_is_terminal_and_never_judged(setup, tmp_path, monkeypatch):
    setup[3].update(approved=False, issues=["Reject the only prebuilt candidate"])
    bundle = prebuilt_bundle(setup, tmp_path)
    manifest, _ = manifest_fixture(setup, tmp_path, ids=("T1",))
    task, identity = prebuilt_identity(setup, manifest, bundle)
    judgments = record_completed_judgments(monkeypatch)
    output = tmp_path / "output"
    results = [asyncio.run(driver.run_parent(
        task, "C1", output, setup[4], driver.Pool(10), identity)) for _ in range(2)]
    work = output / "T1" / "C1"
    assert [result["status"] for result in results] == ["ERROR", "ERROR"]
    assert len(setup[-2]) == 1 and setup[-2][0].startswith(driver.REVIEW_PROMPT)
    assert not setup[-1] and judgments == []
    assert not (work / "result.json").exists()
    attempts = driver.read(work / "acquisition-attempts.json")["attempts"]
    assert len(attempts) == 1
    assert attempts[0]["status"] == "failed" and attempts[0]["terminal"] is True
    assert driver.read(work / "candidate-failure.json")["phase"] == "review"


@pytest.mark.parametrize("defect", ["empty", "missing_parent"])
def test_prebuilt_preflight_rejects_incomplete_bundle_before_builders(setup, tmp_path, defect):
    bundle = prebuilt_bundle(setup, tmp_path)
    if defect == "empty":
        driver.write(bundle, {"candidates": []})
    parent_ids = ("C1",) if defect == "empty" else ("C1", "C2")
    manifest, _ = manifest_fixture(setup, tmp_path, ids=("T1",), parent_ids=parent_ids)
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="missing manifest parents"):
        asyncio.run(driver.run(manifest, output, prepare_only=True, prebuilt_candidates=bundle))
    assert not setup[-2] and not setup[-1]
    assert not output.exists()


@pytest.mark.parametrize("kind", ["ordinary", "prebuilt"])
def test_invalid_until_js_is_rejected_before_review(setup, tmp_path, kind):
    invalid = candidate_with_until_js(setup, "return window.count === 0")
    output = tmp_path / "output"
    if kind == "prebuilt":
        bundle = prebuilt_bundle(setup, tmp_path, plan=invalid)
        manifest, _ = manifest_fixture(setup, tmp_path, ids=("T1",))
        with pytest.raises(ValueError, match="until_js"):
            asyncio.run(driver.run(manifest, output, prepare_only=True, prebuilt_candidates=bundle))
        assert not setup[-2] and not output.exists()
    else:
        setup[2].clear()
        setup[2].update(invalid)
        work = output / "candidate"
        with pytest.raises(driver.CandidateFailure, match="until_js") as failure:
            asyncio.run(driver._acquire_candidate(
                work, setup[1], setup[0], "index.html", setup[4], driver.Pool(10)))
        assert failure.value.phase == "schema_or_coverage"
        assert len(setup[-2]) == 1 and setup[-2][0].startswith(driver.BUILD_PROMPT)
        assert not (work / "review.json").exists()
    assert not setup[-1]


@pytest.mark.parametrize("kind", ["ordinary", "prebuilt"])
@pytest.mark.parametrize("expression", ["(() => window.count === 0)()", "window.count === 0"])
def test_valid_until_js_iife_and_expression_complete_acquisition(
        setup, tmp_path, monkeypatch, kind, expression):
    valid = candidate_with_until_js(setup, expression)
    manifest, _ = manifest_fixture(setup, tmp_path, ids=("T1",))
    if kind == "prebuilt":
        bundle = prebuilt_bundle(setup, tmp_path, plan=valid)
        task, identity = prebuilt_identity(setup, manifest, bundle)
    else:
        setup[2].clear()
        setup[2].update(valid)
        task = driver.read(manifest)["tasks"][0]
        identity = {"specifications": {"T1": driver.file_sha256(task["specification"])},
                    "sources": {"T1": driver.digest_files(setup[0])},
                    "evaluator_code_sha256": driver.evaluator_fingerprint()[1]}
    judgments = record_completed_judgments(monkeypatch)
    output = tmp_path / "output"
    result = asyncio.run(driver.run_parent(task, "C1", output, setup[4], driver.Pool(10), identity))
    work = output / "T1" / "C1"
    assert result["status"] == "COMPLETED"
    assert len(setup[-2]) == (1 if kind == "prebuilt" else 2)
    assert setup[-2][-1].startswith(driver.REVIEW_PROMPT)
    assert setup[-1] == [work] and judgments == [work]
    assert driver.read(work / "plan.json")["scenarios"][0]["actions"][-1]["until_js"] == expression

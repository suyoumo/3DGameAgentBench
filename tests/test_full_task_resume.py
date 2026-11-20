"""Exercise outage/recovery through real request archives and formal host checks."""
import asyncio
from contextvars import ContextVar
from io import BytesIO
import json
from pathlib import Path
import shutil
import threading
from types import SimpleNamespace
import urllib.error
import urllib.request
from uuid import uuid4

import pytest

from app.services.local_judge_record import LocalJudgeRecord
from scripts import run_full_task_evaluation as driver
from test_atomic_scene import failure_evidence, verdict
from test_full_task_evaluation import checkpoint, release


def wire(monkeypatch, spec, outcomes):
    """Fake only the network: keep production prompts, archives and validators."""
    calls, waits = [], []
    active = ContextVar("active_invocation")
    original = driver.invoke_json
    for key, value in {"JUDGE_API_KEY": "offline-fixture", "JUDGE_USE_CURL": "0",
                       "JUDGE_BASE_URL": "https://offline.invalid/v1"}.items():
        monkeypatch.setenv(key, value)

    async def invoke(work, prompt, name, *args, **kwargs):
        token = active.set((name, kwargs["atomic_scope"]))
        try:
            return await original(work, prompt, name, *args, **kwargs)
        finally:
            active.reset(token)

    async def sleep(delay):
        waits.append(delay)

    def reply(request, **kwargs):
        name, target = active.get()
        calls.append(name)
        outcome = outcomes(name) if callable(outcomes) else outcomes.get(name, "PASS")
        if isinstance(outcome, Exception):
            raise outcome
        raw = verdict(spec)
        checks = raw["scenarios"][0]["checks"]
        index = next(i for i, check in enumerate(checks)
                     if (check["atom_id"], check["case_id"]) == target)
        check = checks[index]
        check["status"] = outcome
        if outcome == "FAIL":
            check["failure_evidence"] = failure_evidence(spec, index)
        elif outcome == "UNKNOWN":
            check["unknown_reason"] = "insufficient_evidence"
        raw["scenarios"][0]["checks"] = [check]
        provider = {"id": "chatcmpl-" + uuid4().hex, "model": "gpt-test",
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                    "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(raw)}}]}
        if outcome == "TRUNCATED":
            provider["choices"][0].update(finish_reason="length", message={"content": ""})
        return BytesIO(json.dumps(provider).encode())

    monkeypatch.setattr(driver, "invoke_json", invoke)
    monkeypatch.setattr(driver.asyncio, "sleep", sleep)
    monkeypatch.setattr("urllib.request.urlopen", reply)
    monkeypatch.setattr("app.services.deepseek_judge._curl_response",
                        lambda url, body, key, timeout: reply(SimpleNamespace(data=body)).read())
    return calls, waits


def judge(work, frozen, **kwargs):
    return asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1), **kwargs))


def http_failure(status):
    return urllib.error.HTTPError("https://offline.invalid/v1", status, "unavailable",
                                  {"Retry-After": "0"}, BytesIO(b'{"error":"unavailable"}'))


def test_three_transient_failures_recover_with_original_four_call_budget(tmp_path, monkeypatch):
    work, spec, frozen, spec_path = checkpoint(tmp_path)
    frozen["manifest"]["policy"]["max_attempts"] = 4
    failures = {f"judgment-0001-r1-a{attempt}": urllib.error.URLError("temporary DNS failure")
                for attempt in (1, 2, 3)}
    calls, waits = wire(monkeypatch, spec, failures)
    slots = judge(work, frozen)
    assert len(calls) == 7 and waits == [1, 2, 4]
    assert slots[0]["accepted_attempt"] == 4
    assert all(slot["judgment_completed"] for slot in slots)
    assert release(work, spec_path, slots)["status"] == "READY"
    before = driver.files(work / "invocations")
    assert judge(work, frozen) == slots
    assert len(calls) == 7 and driver.files(work / "invocations") == before


@pytest.mark.parametrize("status", [429, 503])
def test_exhausted_local_transport_keeps_healthy_slots_and_partial_score(tmp_path, monkeypatch, status):
    work, spec, frozen, spec_path = checkpoint(tmp_path)
    frozen["manifest"]["policy"]["max_attempts"] = 2
    failures = {
        f"judgment-0001-r1-a{attempt}": http_failure(status)
        for attempt in (1, 2)
    }
    calls, waits = wire(monkeypatch, spec, failures)

    slots = judge(work, frozen)

    assert len(calls) == 5 and waits == [1]
    assert [slot["judgment_completed"] for slot in slots] == [False, True, True, True]
    assert slots[0]["last_error_kind"] == ("rate_limit" if status == 429 else "service")
    state = driver.read(work / "resume-status.json")
    assert state["status"] == "NEEDS_ATTENTION" and state["unsent_slots"] == []
    report = release(work, spec_path, slots)
    assert report["result_status"] == "INCOMPLETE"
    assert report["candidate_score"] is None and not report["formal_ranking"]
    retained = driver.files(work / "invocations")
    assert judge(work, frozen) == slots and len(calls) == 5

    resumed = judge(work, frozen, retry_failed="restore-local", extra_attempts=1)

    assert calls[5:] == ["judgment-0001-r1-a3"]
    assert resumed[0]["accepted_attempt"] == 3 and resumed[1:] == slots[1:]
    assert all(driver.files(work / "invocations")[name] == digest for name, digest in retained.items())
    assert release(work, spec_path, resumed)["status"] == "READY"
    assert judge(work, frozen, retry_failed="restore-local", extra_attempts=1) == resumed
    assert len(calls) == 6


def test_both_repeats_of_same_scope_do_not_pause_other_cases(tmp_path, monkeypatch):
    work, spec, frozen, _ = checkpoint(tmp_path)
    calls, _ = wire(monkeypatch, spec, lambda name: http_failure(503) if "-0001-" in name else "PASS")
    slots = judge(work, frozen)
    assert len(calls) == 4
    assert [slot["judgment_completed"] for slot in slots] == [False, False, True, True]


def test_dispatch_rate_gate_counts_retries_but_not_cached_judgments(tmp_path, monkeypatch):
    work, spec, frozen, _ = checkpoint(tmp_path)
    frozen["manifest"]["policy"]["max_attempts"] = 2
    calls, _ = wire(monkeypatch, spec, {
        "judgment-0001-r1-a1": urllib.error.URLError("temporary DNS failure")})

    class PacedLimiter(asyncio.Semaphore):
        def __init__(self):
            super().__init__(1)
            self.sends = 0

        async def before_dispatch(self):
            self.sends += 1

    async def run():
        limiter = PacedLimiter()
        first = await driver.judge_checkpoint(work, frozen, limiter)
        assert len(calls) == limiter.sends == 5
        assert all(slot["judgment_completed"] for slot in first)
        assert await driver.judge_checkpoint(work, frozen, limiter) == first
        assert len(calls) == limiter.sends == 5

    asyncio.run(run())


def test_dispatch_stop_leaves_unsent_judgments_without_provider_attempts(tmp_path, monkeypatch):
    work, spec, frozen, _ = checkpoint(tmp_path)
    calls, _ = wire(monkeypatch, spec, {})

    class StoppedLimiter(asyncio.Semaphore):
        async def before_dispatch(self):
            raise driver.EvaluationInterrupted("Stopped while waiting for rate allowance")

    async def run():
        with pytest.raises(driver.EvaluationInterrupted, match="rate allowance"):
            await driver.judge_checkpoint(work, frozen, StoppedLimiter(1))

    asyncio.run(run())
    assert calls == []
    assert not list((work / "invocations").glob("*/process.json"))
    assert not list(work.glob("judgment-*-request.json"))


def test_rate_limit_notifies_shared_dispatch_gate_before_retry(tmp_path, monkeypatch):
    work, spec, frozen, _ = checkpoint(tmp_path)
    frozen["manifest"]["policy"]["max_attempts"] = 2
    failure = urllib.error.HTTPError("https://offline.invalid/v1", 429, "Too Many Requests",
                                    {"Retry-After": "0"}, BytesIO(b'{"error":"rate limit"}'))
    calls, _ = wire(monkeypatch, spec, {"judgment-0001-r1-a1": failure})
    events = []

    class CooldownLimiter(asyncio.Semaphore):
        async def before_dispatch(self):
            events.append("send")

        def on_rate_limit(self):
            events.append("cooldown")

    async def run():
        slots = await driver.judge_checkpoint(work, frozen, CooldownLimiter(1))
        assert all(slot["judgment_completed"] for slot in slots)

    asyncio.run(run())
    assert events == ["send", "cooldown", "send", "send", "send", "send"]
    assert len(calls) == 5


def test_dispatch_wait_rechecks_parent_interruption_before_creating_request(tmp_path, monkeypatch):
    work, spec, frozen, _ = checkpoint(tmp_path)
    calls, _ = wire(monkeypatch, spec, {"judgment-0001-r1-a1": http_failure(401)})

    async def run():
        waiting = asyncio.Event()
        rejected = asyncio.Event()
        write, invoke = driver.write, driver.invoke_json

        def notify(path, payload):
            write(path, payload)
            if path.name == "0001-r1.json":
                rejected.set()

        async def wait_for_competing_dispatch(*args, **kwargs):
            await waiting.wait()
            return await invoke(*args, **kwargs)

        monkeypatch.setattr(driver, "write", notify)
        monkeypatch.setattr(driver, "invoke_json", wait_for_competing_dispatch)

        class WaitingLimiter(asyncio.Semaphore):
            sends = 0

            async def before_dispatch(self):
                self.sends += 1
                if self.sends > 1:
                    waiting.set()
                    await rejected.wait()

        with pytest.raises(driver.JudgeInfrastructureInterrupted) as error:
            await driver.judge_checkpoint(work, frozen, WaitingLimiter(2))
        assert error.value.kind == "auth"

    asyncio.run(run())
    assert calls == ["judgment-0001-r1-a1"]
    assert len(list(work.glob("judgment-*-request.json"))) == 1
    assert [path.name for path in (work / "slots").glob("*.json")] == ["0001-r1.json"]
    assert driver.read(work / "resume-status.json")["unsent_slots"] == [
        "0001-r2.json", "0002-r1.json", "0002-r2.json"]


def test_outage_stops_queue_then_only_failed_and_unsent_slots_resume(tmp_path, monkeypatch):
    work, spec, frozen, spec_path = checkpoint(tmp_path)
    frozen["manifest"]["policy"]["max_attempts"] = 4
    down = True
    calls, _ = wire(monkeypatch, spec, lambda _: urllib.error.URLError("DNS unavailable") if down else "PASS")
    with pytest.raises(driver.JudgeInfrastructureInterrupted) as error:
        judge(work, frozen)
    assert error.value.kind == "service"
    assert len(calls) == 12  # First two are repeats of one scope; confirm on the next scope.
    assert len(list((work / "slots").glob("*.json"))) == 3
    state = driver.read(work / "resume-status.json")
    assert state["unsent_slots"] == ["0002-r2.json"]
    assert state["interruption"]["exhausted_scopes"] == 2
    assert driver.read(work / "result.json")["repeat_summary"]["missing_judgments"] == 4
    retained = driver.files(work / "invocations")
    down = False
    slots = judge(work, frozen, retry_failed="network-restored")
    assert len(calls) == 16
    assert [slot["accepted_attempt"] for slot in slots] == [5, 5, 5, 1]
    assert all(slot["judgment_completed"] for slot in slots)
    assert all(driver.files(work / "invocations")[name] == digest for name, digest in retained.items())
    assert len(list((work / "slot-history").glob("*.json"))) == 3
    assert release(work, spec_path, slots)["status"] == "READY"
    assert judge(work, frozen, retry_failed="network-restored") == slots
    assert len(calls) == 16  # The same retry id never grants a fresh allowance.


def test_model_mismatch_stops_the_queue_without_spending_retries(tmp_path, monkeypatch):
    work, spec, frozen, _ = checkpoint(tmp_path)
    frozen["manifest"]["policy"]["max_attempts"] = 4
    calls, _ = wire(monkeypatch, spec, {})
    reply = urllib.request.urlopen

    def dated(request, **kwargs):
        document = json.loads(reply(request, **kwargs).read())
        document["model"] = "gpt-test-2026-11-01"
        return BytesIO(json.dumps(document).encode())

    monkeypatch.setattr("urllib.request.urlopen", dated)
    stopped = []
    limiter = asyncio.Semaphore(1)
    limiter.on_hard_failure = stopped.append
    with pytest.raises(driver.JudgeInfrastructureInterrupted) as error:
        asyncio.run(driver.judge_checkpoint(work, frozen, limiter))
    assert error.value.kind == "model_mismatch" and stopped == ["model_mismatch"]
    assert calls == ["judgment-0001-r1-a1"]
    slot = driver.read(work / "slots/0001-r1.json")
    assert slot["last_error_kind"] == "model_mismatch" and slot["resume_state"] == "paused"
    assert driver.read(work / "resume-status.json")["status"] == "PAUSED"


@pytest.mark.parametrize("first_body", [{"model": "gpt-test"}, {}, {"model": ""}])
def test_malformed_2xx_envelope_retries_its_slot_without_cancelling_siblings(tmp_path, monkeypatch, first_body):
    work, spec, frozen, spec_path = checkpoint(tmp_path)
    frozen["manifest"]["policy"]["max_attempts"] = 2
    calls, waits = wire(monkeypatch, spec, {})
    reply = urllib.request.urlopen

    def first_without_choices(request, **kwargs):
        document = json.loads(reply(request, **kwargs).read())
        if calls == ["judgment-0001-r1-a1"]:
            document = first_body
        return BytesIO(json.dumps(document).encode())

    monkeypatch.setattr("urllib.request.urlopen", first_without_choices)
    slots = judge(work, frozen)
    assert all(slot["judgment_completed"] for slot in slots)
    assert [slot["accepted_attempt"] for slot in slots] == [2, 1, 1, 1]
    assert len(calls) == 5 and waits == [1]
    failed = driver.read(work / "judgment-0001-r1-a1-process.json")
    assert failed["status"] == "failed" and failed["error_kind"] == "service"
    assert release(work, spec_path, slots)["status"] == "READY"


def test_completed_pass_fail_and_unknown_are_never_selected_for_retry(tmp_path, monkeypatch):
    work, spec, frozen, _ = checkpoint(tmp_path)
    outcomes = {"judgment-0001-r1-a1": "FAIL", "judgment-0001-r2-a1": "UNKNOWN",
                "judgment-0002-r1-a1": "NOT_A_STATUS"}
    calls, _ = wire(monkeypatch, spec, outcomes)
    before = judge(work, frozen)
    assert [slot["judgment_completed"] for slot in before] == [True, True, False, True]
    originals = {path.name: path.read_bytes() for path in (work / "slots").glob("*.json")
                 if driver.read(path)["judgment_completed"]}
    after = judge(work, frozen, retry_failed="repair-invalid-json")
    assert calls[-1] == "judgment-0002-r1-a2" and len(calls) == 5
    assert after[0]["verdict"] == "FAIL" and after[1]["verdict"] == "UNKNOWN"
    assert all((work / "slots" / name).read_bytes() == raw for name, raw in originals.items())
    budget = driver.read(work / "retry-budgets/repair-invalid-json.json")
    assert budget["limits"] == {"0002-r1.json": 4}


def test_resume_preserves_verified_host_feedback_without_repeating_successes(tmp_path, monkeypatch):
    work, spec, frozen, _ = checkpoint(tmp_path)
    calls, _ = wire(monkeypatch, spec, {"judgment-0002-r1-a1": "NOT_A_STATUS"})
    before = judge(work, frozen)
    assert [slot["judgment_completed"] for slot in before] == [True, True, False, True]
    _, validation = driver.retained_judgment(work, "judgment-0002-r1-a1")
    assert validation and validation["valid"] is False
    originals = driver.files(work / "invocations")
    successful = {path.name: path.read_bytes() for path in (work / "slots").glob("*.json")
                  if driver.read(path)["judgment_completed"]}

    after = judge(work, frozen, retry_failed="restore-host-feedback", extra_attempts=1)

    assert calls[-1] == "judgment-0002-r1-a2" and len(calls) == 5
    prompt = driver.read(work / "judgment-0002-r1-a2-request.json")["prompt"]
    assert "Validation feedback:\n" + validation["error"][:4000] in prompt
    assert "do not preserve a previous status" in prompt
    assert all(slot["judgment_completed"] for slot in after)
    assert all(driver.files(work / "invocations")[name] == digest for name, digest in originals.items())
    assert all((work / "slots" / name).read_bytes() == raw for name, raw in successful.items())
    assert judge(work, frozen, retry_failed="restore-host-feedback", extra_attempts=1) == after
    assert len(calls) == 5


def test_restart_does_not_refill_exhausted_named_retry_budget(tmp_path, monkeypatch):
    work, spec, frozen, _ = checkpoint(tmp_path)
    outcomes = {"judgment-0002-r1-a1": "NOT_A_STATUS"}
    calls, _ = wire(monkeypatch, spec, outcomes)
    judge(work, frozen)
    outcomes.update({f"judgment-0002-r1-a{attempt}": urllib.error.URLError("offline") for attempt in (2, 3, 4)})
    exhausted = judge(work, frozen, retry_failed="bounded")
    assert exhausted[2]["judgment_completed"] is False
    assert len(calls) == 7
    rows = judge(work, frozen, retry_failed="bounded")
    assert len(calls) == 7 and rows[2]["judgment_completed"] is False
    with pytest.raises(ValueError, match="different allowance"):
        judge(work, frozen, retry_failed="bounded", extra_attempts=4)
    rows = judge(work, frozen, retry_failed="second-explicit-recovery")
    assert len(calls) == 8 and rows[2]["accepted_attempt"] == 5


def test_success_already_in_flight_is_kept_when_another_request_stops_queue(tmp_path, monkeypatch):
    work, spec, frozen, _ = checkpoint(tmp_path)
    both_started = threading.Barrier(2)

    def outcome(name):
        both_started.wait(timeout=5)
        return http_failure(402) if "-r1-" in name else "PASS"

    calls, _ = wire(monkeypatch, spec, outcome)
    with pytest.raises(driver.JudgeInfrastructureInterrupted) as error:
        asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(2)))
    assert error.value.kind == "quota"
    assert sorted(calls) == ["judgment-0001-r1-a1", "judgment-0001-r2-a1"]
    assert driver.read(work / "slots/0001-r2.json")["judgment_completed"] is True
    assert not (work / "slots/0002-r1.json").exists()


@pytest.mark.parametrize("changed", ["max_tokens", "endpoint", "plan"])
def test_changed_identity_cannot_reuse_success_or_send_new_calls(tmp_path, monkeypatch, changed):
    work, spec, frozen, _ = checkpoint(tmp_path)
    calls, _ = wire(monkeypatch, spec, {})
    judge(work, frozen)
    if changed == "max_tokens":
        monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "65536")
    elif changed == "endpoint":
        monkeypatch.setenv("JUDGE_BASE_URL", "https://different.invalid/v1")
    else:
        plan = driver.read(work / "plan.json")
        plan["scenarios"][0]["purpose"] = "changed evidence interpretation"
        driver.write(work / "plan.json", plan)
    with pytest.raises(ValueError):
        judge(work, frozen, retry_failed="changed")
    assert len(calls) == 4
    assert not (work / "retry-budgets/changed.json").exists()


def audited_empty_hidden(tmp_path, task, spec):
    """The final checkpoint's frozen empty hidden table, bound to its public specification."""
    from test_release_tracks import empty_authoring

    return empty_authoring(tmp_path, {"1": driver.canonical_hash(spec)}, task=task)["empty_authoring"]["path"]


def prepared_task(tmp_path):
    work, spec, frozen, spec_path = checkpoint(tmp_path)
    output = tmp_path / "output"
    output.mkdir()
    shutil.move(work, output / "cp1")
    work = output / "cp1"
    driver.write(work / "capture-completed.json", {"files": driver.files(work), "judge_calls": 0})
    manifest = {
        "task": "T001", "model": "opus5.5", "final_checkpoint": 1,
        "policy": {**frozen["manifest"]["policy"], "base_url": "https://offline.invalid/v1",
                   "api_protocol": "openai", "transport": "offline-openai-chat",
                   "max_output_tokens": 4096, "concurrency": 1},
        "checkpoints": [{"checkpoint": 1, "source": str(work / "source"),
                         "specification": str(spec_path), "plan": str(work / "plan.json"),
                         "review": str(work / "review.json"),
                         "hidden_empty_authoring": audited_empty_hidden(tmp_path, "T001", spec)}],
    }
    manifest_path = tmp_path / "manifest.json"
    driver.write(manifest_path, manifest)
    return manifest_path, output, spec


def prepared_batch(tmp_path, count=3, *, attempts=None):
    tasks = [prepared_task(tmp_path / f"task{i}") for i in range(count)]
    if attempts is not None:
        for manifest, _, _ in tasks:
            document = driver.read(manifest)
            document["policy"]["max_attempts"] = attempts
            driver.write(manifest, document)
    batch, state = tmp_path / "batch.json", tmp_path / "batch-state"
    driver.write(batch, {"tasks": [{"id": str(index), "manifest": str(manifest), "output": str(output)}
                                 for index, (manifest, output, _) in enumerate(tasks)]})
    return batch, state, tasks


@pytest.mark.parametrize("retained", ["legacy_marker", "new_order", "changed_bytes", "changed_game", "actor"])
def test_whole_task_recovers_only_matching_pre_capture_staging(tmp_path, monkeypatch, retained):
    manifest, _, _ = prepared_task(tmp_path)
    output = tmp_path / "new-capture"
    work = output / "cp1"
    write = driver.write
    staging_order = []

    async def execute(*args, **kwargs):
        pytest.fail("Capture must not begin before initialization is verified")

    def interrupt(path, value):
        if path == work / "interventions.json":
            raise asyncio.CancelledError
        if path.parent == work:
            staging_order.append(path.name)
        write(path, value)

    monkeypatch.setattr(driver, "execute_plan", execute)
    monkeypatch.setattr(driver, "write", interrupt)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(driver.run(manifest, output, capture_only=True))
    assert staging_order == ["plan.json", "review.json"]
    assert not (work / "request.json").exists()
    monkeypatch.setattr(driver, "write", write)

    if retained == "legacy_marker":
        source = driver.read(manifest)["checkpoints"][0]
        spec = driver.read(source["specification"])
        write(work / "request.json", {
            "entry": "index.html", "checkpoint": 1, "task_prompt": spec["input"]["task_prompt"],
            "criteria": [{"id": row["id"], "description": row["text"], "weight": row.get("weight", 1)}
                         for row in spec["input"]["rubrics"]],
            "rubric_specification": spec, "judge_harness": "deepseek-api+gpt-test",
            "progress_harness": "deepseek-api+gpt-test", "record_video": True,
        })
        (work / "plan.json").unlink()
        (work / "review.json").unlink()
    elif retained == "changed_bytes":
        path = work / "plan.json"
        path.write_bytes(path.read_bytes() + b"\n")
    elif retained == "changed_game":
        (work / "game/index.html").write_text("changed")
    elif retained == "actor":
        write(work / "acquisition/started.json", {"attempt": 1})
    before = driver.files(work)

    if retained in {"legacy_marker", "new_order"}:
        async def capture(*args, **kwargs):
            assert all((work / name).is_file() for name in (
                "request.json", "plan.json", "review.json", "interventions.json"))
            assert {name: driver.file_sha256(work / name) for name in before} == before
            return []

        monkeypatch.setattr(driver, "execute_plan", capture)
        monkeypatch.setattr(driver, "validate_captured_runtime", lambda *args, **kwargs: None)
        result = asyncio.run(driver.run(manifest, output, capture_only=True))
        assert result["status"] == "CAPTURED"
    else:
        with pytest.raises(ValueError, match="staging.*new output root"):
            asyncio.run(driver.run(manifest, output, capture_only=True))
        assert driver.files(work) == before


@pytest.mark.parametrize("record_video", [None, False])
def test_whole_task_capture_records_video_by_default_and_resumes_without_replay(
        tmp_path, monkeypatch, record_video):
    manifest_path, original, _ = prepared_task(tmp_path)
    (original / "cp1/source/index.html").write_text(
        '<html><button>Fire</button><script>window.__arena_state={count:0};'
        'onclick=()=>window.__arena_state.count++</script></html>')
    manifest = driver.read(manifest_path)
    if record_video is not None:
        manifest["policy"]["record_video"] = record_video
        driver.write(manifest_path, manifest)
    output = tmp_path / "new-capture"
    result = asyncio.run(driver.run(manifest_path, output, capture_only=True))
    work = output / "cp1"
    row = driver.read(work / "runtime.json")[0]
    receipt = driver.read(work / "capture-completed.json")
    assert result["status"] == "CAPTURED"
    assert receipt["judge_calls"] == 0
    assert receipt["record_video"] is (record_video is not False)
    assert driver.read(work / "request.json")["record_video"] == receipt["record_video"]
    assert len(row["events"]) == 3
    if record_video is None:
        assert (work / row["video"]).stat().st_size > 0
        assert receipt["files"][row["video"]] == driver.file_sha256(work / row["video"])
    else:
        assert not row.get("video")
    assert not (work / "invocations").exists()
    before = driver.files(work)

    async def no_capture(*args, **kwargs):
        raise AssertionError("Resume must not replay a completed capture")

    monkeypatch.setattr(driver, "execute_plan", no_capture)
    asyncio.run(driver.run(manifest_path, output, capture_only=True))
    assert driver.files(work) == before
    if record_video is None:
        (work / row["video"]).write_bytes(b"changed video")
        with pytest.raises(ValueError, match="Retained capture changed"):
            asyncio.run(driver.run(manifest_path, output, capture_only=True))


def test_legacy_capture_without_video_is_reused_and_not_upgraded(tmp_path, monkeypatch):
    manifest, output, _ = prepared_task(tmp_path)
    before = driver.files(output / "cp1")

    async def no_capture(*args, **kwargs):
        raise AssertionError("Video defaults must not invalidate old captures")

    monkeypatch.setattr(driver, "execute_plan", no_capture)
    asyncio.run(driver.run(manifest, output, capture_only=True))
    assert driver.files(output / "cp1") == before


@pytest.mark.parametrize("interrupt_after", ["first_scene", "assembly"])
def test_whole_task_capture_resumes_only_uncommitted_scenes(tmp_path, monkeypatch, interrupt_after):
    from app.services import scene_harness
    from app.services.scene_checkpoint import SceneCheckpointStore

    manifest_path, original, _ = prepared_task(tmp_path)
    source = original / "cp1/source"
    (source / "index.html").write_text('<button>Fire</button>')
    plan_path = original / "cp1/plan.json"
    plan = driver.read(plan_path)
    first = plan["scenarios"][0]
    first["frame_state_paths"] = ["count"]
    second = {**first, "id": "second", "depends_on": [first["id"]],
              "atomic_checks": [first["atomic_checks"][1]]}
    first["atomic_checks"] = first["atomic_checks"][:1]
    plan["scenarios"].append(second)
    driver.write(plan_path, plan)
    output = tmp_path / "resumable"
    work = output / "cp1"
    original_commit = SceneCheckpointStore.commit
    original_assemble = SceneCheckpointStore.assemble
    original_action = scene_harness.perform_action
    action_count = 0
    armed = True

    async def action(*args, **kwargs):
        nonlocal action_count
        action_count += 1
        return await original_action(*args, **kwargs)

    def commit(store, scenario, row):
        original_commit(store, scenario, row)
        if armed and interrupt_after == "first_scene":
            raise asyncio.CancelledError

    def assemble(store):
        result = original_assemble(store)
        if armed and interrupt_after == "assembly":
            raise asyncio.CancelledError
        return result

    monkeypatch.setattr(scene_harness, "perform_action", action)
    monkeypatch.setattr(SceneCheckpointStore, "commit", commit)
    monkeypatch.setattr(SceneCheckpointStore, "assemble", assemble)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(driver.run(manifest_path, output, capture_only=True))
    assert not (work / "capture-completed.json").exists()
    assert driver.read(output / "progress.json")["status"] == "INTERRUPTED"
    retained = driver.files(work / "capture-runs")
    expected = 1 if interrupt_after == "first_scene" else 2
    assert action_count == expected
    assert len(list(work.glob("capture-runs/*/completed/*.json"))) == expected

    armed = False
    assert asyncio.run(driver.run(manifest_path, output, capture_only=True))["status"] == "CAPTURED"
    assert action_count == 2
    assert all(driver.files(work / "capture-runs")[name] == digest for name, digest in retained.items())
    assembly = driver.read(work / "scene-assembly.json")
    receipt = driver.read(work / "capture-completed.json")
    assert [row["scenario_id"] for row in assembly["scenes"]] == [first["id"], second["id"]]
    assert (work / "frame-state-observer.js").is_file()
    assert receipt["files"]["scene-assembly.json"] == driver.file_sha256(work / "scene-assembly.json")
    assert not (work / "invocations").exists()


def test_adaptive_acquire_only_archives_calls_and_resumes_without_replaying(tmp_path, monkeypatch):
    manifest_path, original, _ = prepared_task(tmp_path)
    work = original / "cp1"
    (work / "source/index.html").write_text(
        '<html><body>Native input<script>window.__arena_state={count:0};'
        'onkeydown=()=>window.__arena_state.count++</script></body></html>')
    plan = driver.read(work / "plan.json")
    plan["scenarios"][0].update(
        acquisition_mode="adaptive", actions=[],
        adaptive_policy={"harness_id": "deepseek-api+gpt-test", "max_decisions": 2,
                         "max_actions": 2})
    driver.write(work / "plan.json", plan)
    monkeypatch.setenv("JUDGE_API_KEY", "offline-fixture")
    calls = []

    def reply(url, body, key, timeout):
        calls.append(json.loads(body))
        answer = ({"decision": "act", "actions": [{"kind": "press", "key": "j"}]}
                  if len(calls) == 1 else {"decision": "stop", "reason": "Acquisition complete"})
        return json.dumps({"model": "gpt-test", "usage": {"total_tokens": 10},
                           "choices": [{"finish_reason": "stop",
                                        "message": {"content": json.dumps(answer)}}]}).encode()

    monkeypatch.setattr("app.services.deepseek_judge._curl_response", reply)
    output = tmp_path / "adaptive"
    with pytest.raises(ValueError, match="use --acquire-only"):
        asyncio.run(driver.run(manifest_path, output, capture_only=True))
    assert calls == [] and not (output / "frozen-run.json").exists()
    result = asyncio.run(driver.run(manifest_path, output, acquire_only=True))
    assert result["status"] == "ACQUIRED"
    work = output / "cp1"
    assert driver.read(work / "runtime.json")[0]["events"][-1]["state"]["count"] == 1
    assert len(calls) == 2 and all(
        any(item.get("type") == "image_url" for item in call["messages"][-1]["content"])
        for call in calls)
    record = driver.read(work / "evaluation-record.json")
    assert record["by_role"]["acquisition"]["calls"] == 2
    assert "judgment" not in record["by_role"]
    assert not (work / "slots").exists()
    before = driver.files(work / "acquisition")
    from app.services.scene_evidence import replay_plan
    archived_plan = driver.Plan.model_validate(driver.read(work / "plan.json"))
    replay = replay_plan(work, archived_plan)
    assert replay.scenarios[0].acquisition_mode == "fixed"
    assert [a.kind for a in replay.scenarios[0].actions] == ["press"]
    assert archived_plan.scenarios[0].acquisition_mode == "adaptive"
    replay_output = tmp_path / "replay"
    replay_output.mkdir()
    replayed = asyncio.run(driver.execute_plan(work / "game", "index.html", replay,
                                              replay_output, record_video=False))
    assert replayed[0]["events"][-1]["state"]["count"] == 1
    assert len(calls) == 2

    async def forbidden(*args, **kwargs):
        raise AssertionError("Completed adaptive capture must not be replayed")

    monkeypatch.setattr(driver, "execute_plan", forbidden)
    asyncio.run(driver.run(manifest_path, output, acquire_only=True))
    assert len(calls) == 2 and driver.files(work / "acquisition") == before
    (work / "acquisition/shot/0001/response.json").write_text('{"changed":true}')
    with pytest.raises(ValueError, match="Retained capture changed"):
        asyncio.run(driver.run(manifest_path, output, acquire_only=True))
    assert len(calls) == 2


@pytest.mark.parametrize("record_video", ["false", 0, None])
def test_invalid_video_policy_is_rejected_before_freezing(tmp_path, record_video):
    manifest_path, output, _ = prepared_task(tmp_path)
    manifest = driver.read(manifest_path)
    manifest["policy"]["record_video"] = record_video
    driver.write(manifest_path, manifest)
    with pytest.raises(ValueError, match="record_video must be a boolean"):
        asyncio.run(driver.run(manifest_path, output, capture_only=True))
    assert not (output / "frozen-run.json").exists()


def test_batch_resumes_completed_failed_and_unstarted_tasks_without_recapture(tmp_path, monkeypatch):
    from scripts.run_full_task_batch import run_batch

    batch, state, tasks = prepared_batch(tmp_path)
    down = True
    calls, _ = wire(monkeypatch, tasks[0][2],
                    lambda _: urllib.error.URLError("network down") if down and len(calls) > 4 else "PASS")

    async def no_capture(*args, **kwargs):
        raise AssertionError("Resume must reuse these original captures")

    monkeypatch.setattr(driver, "execute_plan", no_capture)
    progress = asyncio.run(run_batch(batch, state))
    assert [row["status"] for row in progress["tasks"]] == ["COMPLETED", "PAUSED", "QUEUED"]
    assert len(calls) == 7
    original = driver.files(tasks[0][1] / "cp1/invocations")
    down = False
    progress = asyncio.run(run_batch(batch, state, retry_failed="restored"))
    assert progress["status"] == "COMPLETED" and len(calls) == 15
    assert driver.files(tasks[0][1] / "cp1/invocations") == original
    progress = asyncio.run(run_batch(batch, state, retry_failed="restored"))
    assert progress["status"] == "COMPLETED" and len(calls) == 15
    assert driver.read(tasks[1][1] / "cp1/slots/0001-r1.json")["accepted_attempt"] == 2


def batch_with_uncaptured_first_task(tmp_path):
    batch, state, tasks = prepared_batch(tmp_path, count=2)
    shutil.rmtree(tasks[0][1] / "cp1")
    # Point the failed task at another immutable source, not its removed fixture.
    manifest = driver.read(tasks[0][0])
    manifest["checkpoints"][0] = driver.read(tasks[1][0])["checkpoints"][0].copy()
    driver.write(tasks[0][0], manifest)
    return batch, state, tasks


@pytest.mark.parametrize("failure_mode", ["typed-error", "missing-entry", "missing-file-entry", "boot-timeout"])
def test_batch_reports_local_capture_failure_without_blocking_healthy_task(
        tmp_path, monkeypatch, failure_mode):
    from scripts.run_full_task_batch import run_batch

    batch, state, tasks = batch_with_uncaptured_first_task(tmp_path)
    failed = tasks[0][1]
    calls, _ = wire(monkeypatch, tasks[1][2], {})
    stale_input = {"task": "T001", "scope": {"kind": "task"},
                   "artifacts": {"checkpoints": [{"checkpoint": 1}]}}
    driver.write(failed / "release-input.json", stale_input)
    driver.write(failed / "release-report.json", {"status": "READY", "formal_ranking": True})

    if failure_mode == "typed-error":
        async def capture(*args, **kwargs):
            raise driver.TaskCaptureFailure("Original game entry failed to load")

        monkeypatch.setattr(driver, "execute_plan", capture)
        expected = "Original game entry failed to load"
    else:
        manifest = driver.read(tasks[0][0])
        manifest["policy"]["record_video"] = False
        if failure_mode in {"missing-entry", "missing-file-entry"}:
            manifest["checkpoints"][0]["entry"] = "missing.html"
        if failure_mode == "missing-entry":
            expected = "game entry did not load: http://127.0.0.1:"
        else:
            plan_path = tmp_path / "capture-plan.json"
            plan = driver.read(manifest["checkpoints"][0]["plan"])
            if failure_mode == "missing-file-entry":
                plan["scenarios"][0]["transport"] = "file"
                expected = "file transport game entry is missing"
            else:
                from playwright.async_api import Page

                plan["scenarios"][0]["boot_js"] = "false"
                wait_for_function = Page.wait_for_function

                async def short_boot_wait(self, expression, **kwargs):
                    if expression == "false":
                        kwargs["timeout"] = 100
                    return await wait_for_function(self, expression, **kwargs)

                monkeypatch.setattr(Page, "wait_for_function", short_boot_wait)
                expected = f'{plan["scenarios"][0]["id"]}: game boot readiness timed out'
            driver.write(plan_path, plan)
            manifest["checkpoints"][0]["plan"] = str(plan_path)
        driver.write(tasks[0][0], manifest)
    result = asyncio.run(run_batch(batch, state))
    assert result["status"] == "NEEDS_REVIEW"
    assert [row["status"] for row in result["tasks"]] == ["NEEDS_REVIEW", "COMPLETED"]
    report = driver.read(failed / "release-report.json")
    assert not report["formal_ranking"] and report["result_status"] == "INCOMPLETE"
    assert report["candidate_score"] is None and report["status"] == "REVIEW_REQUIRED"
    failure, = report["capture_failures"]
    assert failure["checkpoint"] == 1
    assert failure["error"].startswith(f"invalid_scene_attempt: {expected}")
    current_input = driver.read(failed / "release-input.json")
    assert current_input["capture_failures"] == report["capture_failures"]
    assert current_input["artifacts"]["checkpoints"] == []
    assert not driver.evaluate(current_input, base_dir=failed)["formal_ranking"]
    assert driver.read(failed / "progress.json")["status"] == "NEEDS_REVIEW"
    assert driver.read(state / "progress.json") == result and "phase" not in result
    assert not (failed / "cp1/invocations").exists() and len(calls) == 4
    assert driver.read(tasks[1][1] / "release-report.json")["formal_ranking"]


@pytest.mark.parametrize("stop", ["continuation", "config", "integrity", "untyped", "validation", "io", "auth"])
def test_batch_does_not_report_protected_stops_as_local_capture_failures(tmp_path, monkeypatch, stop):
    from app.services.scene_checkpoint import ContinuationRefused
    from scripts.run_full_task_batch import run_batch

    errors = {
        "continuation": ContinuationRefused("Frozen scene capture identity changed"),
        "config": driver.InvalidAttempt("adaptive acquisition requires an explicit supported model harness"),
        "integrity": driver.InvalidAttempt("scene: runtime identity or capture integrity failed"),
        "untyped": driver.InvalidAttempt("Original game entry failed to load"),
        "validation": driver.TaskCaptureFailure("Original game entry failed to load"),
        "io": OSError("Unexpected disk error"),
        "auth": driver.JudgeInfrastructureInterrupted({"kind": "auth"}),
    }
    error = errors[stop]
    batch, state, tasks = batch_with_uncaptured_first_task(tmp_path)
    calls, _ = wire(monkeypatch, tasks[1][2], {})

    async def capture(*args, **kwargs):
        if stop == "validation":
            return []
        raise error

    def reject_validation(*args, **kwargs):
        raise error

    monkeypatch.setattr(driver, "execute_plan", capture)
    if stop == "validation":
        # Even the subtype is not handled outside the acquisition call.
        monkeypatch.setattr(driver, "validate_captured_runtime", reject_validation)
    if stop == "auth":
        assert asyncio.run(run_batch(batch, state))["status"] == "PAUSED"
    else:
        with pytest.raises(type(error)) as exc:
            asyncio.run(run_batch(batch, state))
        assert exc.value is error
    progress = driver.read(state / "progress.json")
    assert progress["status"] == ("PAUSED" if stop == "auth" else "ERROR")
    assert progress["tasks"][1]["status"] == "QUEUED" and not calls
    assert not (tasks[0][1] / "release-report.json").exists()


@pytest.mark.parametrize("failure", ["invalid_reply", "service"])
@pytest.mark.parametrize("recover", [False, True])
def test_finished_batch_automatically_retries_only_failed_slots(
        tmp_path, monkeypatch, failure, recover):
    from scripts.run_full_task_batch import run_batch

    batch, state, tasks = prepared_batch(tmp_path, attempts=4)

    def outcome(name):
        if name == "judgment-0001-r1-a5":
            assert len(calls) == 16
            assert driver.read(tasks[2][1] / "progress.json")["status"] == "COMPLETED"
            report = driver.read(tasks[1][1] / "release-report.json")
            assert report["result_status"] == "INCOMPLETE" and report["candidate_score"] is None
        if 4 < len(calls) <= 8 or (name.endswith("-a5") and not recover):
            return http_failure(503) if failure == "service" else "NOT_A_STATUS"
        return "PASS"

    calls, _ = wire(monkeypatch, tasks[0][2], outcome)
    progress = asyncio.run(run_batch(batch, state))
    expected = "COMPLETED" if recover else "NEEDS_RETRY"
    assert progress["status"] == expected and len(calls) == 16
    assert [row["status"] for row in progress["tasks"]] == ["COMPLETED", expected, "COMPLETED"]
    assert calls[-1] == "judgment-0001-r1-a5"
    report = driver.read(tasks[1][1] / "release-report.json")
    assert report["result_status"] == ("COMPLETED" if recover else "INCOMPLETE")
    assert (report["candidate_score"] is not None) == recover
    slot = driver.read(tasks[1][1] / "cp1/slots/0001-r1.json")
    assert slot["accepted_attempt"] == (5 if recover else None)
    originals = {index: driver.files(output / "cp1/invocations")
                 for index, (_, output, _) in enumerate(tasks)}
    assert asyncio.run(run_batch(batch, state))["status"] == expected
    assert all(driver.files(tasks[index][1] / "cp1/invocations") == hashes
               for index, hashes in originals.items())
    assert len(calls) == 16


def test_batch_resumes_an_interrupted_automatic_pass_with_the_same_budget(tmp_path, monkeypatch):
    from scripts.run_full_task_batch import run_batch

    batch, state, [(_, output, spec)] = prepared_batch(tmp_path, count=1, attempts=1)
    calls, _ = wire(monkeypatch, spec, {"judgment-0001-r1-a1": "NOT_A_STATUS"})
    budget = output / "cp1/retry-budgets" / f"{driver.AUTO_JUDGE_RETRY}.json"
    write = driver.write

    def interrupt_after_budget(path, value):
        write(path, value)
        if path == budget:
            asyncio.current_task().cancel()

    monkeypatch.setattr(driver, "write", interrupt_after_budget)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run_batch(batch, state))
    assert len(calls) == 4
    assert driver.read(state / "progress.json")["status"] == "INTERRUPTED"
    assert driver.read(budget)["limits"] == {"0001-r1.json": 2}
    receipt = budget.read_bytes()
    assert asyncio.run(run_batch(batch, state))["status"] == "COMPLETED"
    assert calls[4:] == ["judgment-0001-r1-a2"]
    assert budget.read_bytes() == receipt


@pytest.mark.parametrize("terminal_receipt", [True, False])
def test_batch_replays_last_failed_attempt_before_allocating_automatic_retry(
        tmp_path, monkeypatch, terminal_receipt):
    from scripts.run_full_task_batch import run_batch

    batch, state, [(_, output, spec)] = prepared_batch(tmp_path, count=1, attempts=1)
    started, return_response = threading.Event(), threading.Event()
    yield_loop = asyncio.sleep
    name = "judgment-0001-r1-a1"

    def outcome(call):
        if call == name:
            started.set()
            assert return_response.wait(timeout=5)
            return http_failure(503)
        return "PASS"

    calls, _ = wire(monkeypatch, spec, outcome)
    work = output / "cp1"

    async def exercise():
        running = asyncio.create_task(run_batch(batch, state))
        assert await asyncio.to_thread(started.wait, 5)
        running.cancel()
        await yield_loop(0)
        return_response.set()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert calls == [name] and not (work / "slots/0001-r1.json").exists()
        if not terminal_receipt:
            # An actual crash can leave only the dispatch alias and running
            # provider process. It doesn't prove a terminal transient failure.
            path = work / f"{name}-process.json"
            process = driver.read(path)
            process.update(status="running", finished_at=None)
            driver.write(path, process)
            driver.write(work / process["invocation"] / "process.json", process)
        original = driver.files(work / "invocations")
        result = await run_batch(batch, state)
        expected = ["judgment-0001-r2-a1", "judgment-0002-r1-a1", "judgment-0002-r2-a1"]
        if terminal_receipt:
            assert result["status"] == "COMPLETED"
            expected.append("judgment-0001-r1-a2")
            allowance = work / "retry-budgets" / f"{driver.AUTO_JUDGE_RETRY}.json"
            assert driver.read(allowance)["limits"] == {"0001-r1.json": 2}
        else:
            assert result["status"] == "NEEDS_RETRY"
            assert not (work / "retry-budgets").exists()
        assert calls == [name, *expected]
        assert all(driver.files(work / "invocations")[path] == digest for path, digest in original.items())
        assert (await run_batch(batch, state))["status"] == result["status"]
        assert calls == [name, *expected]

    asyncio.run(exercise())


@pytest.mark.parametrize("outcome,expected", [
    ("TRUNCATED", "NEEDS_RETRY"), ("UNKNOWN", "COMPLETED"), ("FAIL", "COMPLETED"),
])
def test_batch_keeps_terminal_or_completed_votes_out_of_automatic_retry(
        tmp_path, monkeypatch, outcome, expected):
    from scripts.run_full_task_batch import run_batch

    batch, state, [(_, output, spec)] = prepared_batch(tmp_path, count=1, attempts=1)
    calls, _ = wire(monkeypatch, spec, {"judgment-0001-r1-a1": outcome})
    progress = asyncio.run(run_batch(batch, state))
    assert progress["status"] == expected and len(calls) == 4
    assert "phase" not in progress
    assert not (output / "cp1/retry-budgets").exists()


@pytest.mark.parametrize("missing_sibling", [False, True])
def test_batch_ranks_mixed_budgets_without_retrying_accepted_votes(tmp_path, monkeypatch, missing_sibling):
    from scripts.run_full_task_batch import run_batch

    batch, state, tasks = prepared_batch(tmp_path, attempts=2)
    manifest, output, spec = tasks[1]
    document = driver.read(manifest)
    document["policy"].update(max_output_tokens=32768, max_output_tokens_ceiling=65536)
    driver.write(manifest, document)

    def outcome(name):
        task = next(row["id"] for row in driver.read(state / "progress.json")["tasks"]
                    if row["status"] == "RUNNING")
        if task == "1" and name == "judgment-0001-r1-a1":
            return "TRUNCATED"
        if missing_sibling and task == "0" and name.startswith("judgment-0001-r1-"):
            return "NOT_A_STATUS"
        return "PASS"

    async def no_capture(*args, **kwargs):
        pytest.fail("Batch must reuse the original captures")

    monkeypatch.setattr(driver, "execute_plan", no_capture)
    calls, _ = wire(monkeypatch, spec, outcome)
    progress = asyncio.run(run_batch(batch, state))
    expected = "NEEDS_RETRY" if missing_sibling else "COMPLETED"
    assert [row["status"] for row in progress["tasks"]] == [
        expected, "COMPLETED", "COMPLETED"]
    assert progress["status"] == expected
    assert driver.read(state / "progress.json") == progress
    assert progress.get("phase") == ("AUTO_RETRY" if missing_sibling else None)
    row = progress["tasks"][1]
    assert row["completed_slots"] == 4 and row["missing_slots"] == 0
    assert not row.get("auto_retry_pending")
    report = driver.read(output / "release-report.json")
    assert report["result_status"] == "COMPLETED"
    assert report["candidate_score"] == 1 and report["formal_ranking"]
    assert row["release_status"] == report["status"] == "READY"
    assert driver.read(tasks[2][1] / "release-report.json")["formal_ranking"]

    work = output / "cp1"
    for repeat, (attempt, tokens) in enumerate(((2, 65536), (1, 32768)), 1):
        slot = driver.read(work / "slots" / f"0001-r{repeat}.json")
        assert slot["judgment_completed"] and slot["accepted_attempt"] == attempt
        process = driver.read(work / slot["process"])
        assert driver.read(work / process["invocation"] / "request.json")["max_tokens"] == tokens
    assert not (work / "retry-budgets").exists()
    assert (tasks[0][1] / "cp1/retry-budgets" / f"{driver.AUTO_JUDGE_RETRY}.json").exists() == missing_sibling
    assert len(calls) == (15 if missing_sibling else 13)

    retained = [driver.files(task_output / "cp1/invocations") for _, task_output, _ in tasks]
    resumed = asyncio.run(run_batch(batch, state))
    assert resumed["status"] == expected and resumed["tasks"][1]["status"] == "COMPLETED"
    assert not resumed.get("phase")
    assert len(calls) == (15 if missing_sibling else 13)
    assert [driver.files(task_output / "cp1/invocations") for _, task_output, _ in tasks] == retained


def test_explicit_batch_retry_does_not_add_an_automatic_pass(tmp_path, monkeypatch):
    from scripts.run_full_task_batch import run_batch

    batch, state, [(manifest, output, spec)] = prepared_batch(tmp_path, count=1, attempts=1)
    calls, _ = wire(monkeypatch, spec, lambda name: (
        "NOT_A_STATUS" if name.startswith("judgment-0001-r1") else "PASS"))
    assert asyncio.run(driver.run(manifest, output))["status"] == "NEEDS_RETRY"
    result = asyncio.run(run_batch(batch, state, retry_failed="manual", extra_attempts=1))
    assert result["status"] == "NEEDS_RETRY"
    assert calls[4:] == ["judgment-0001-r1-a2"]
    assert [path.stem for path in (output / "cp1/retry-budgets").glob("*.json")] == ["manual"]


def test_scheduler_migration_preserves_original_freeze_and_refuses_changed_inputs(tmp_path):
    manifest, output, _ = prepared_task(tmp_path)
    asyncio.run(driver.run(manifest, output, capture_only=True))
    frozen = driver.read(output / "frozen-run.json")
    old_driver = tmp_path / "old-driver.py"
    old_driver.write_text("# archived old scheduler\n")
    frozen["driver_sha256"] = driver.file_sha256(old_driver)
    driver.write(output / "frozen-run.json", frozen)
    before = (output / "frozen-run.json").read_bytes()
    with pytest.raises(ValueError, match="previous-driver"):
        asyncio.run(driver.run(manifest, output, capture_only=True))
    asyncio.run(driver.run(manifest, output, capture_only=True, previous_driver=old_driver))
    assert (output / "frozen-run.json").read_bytes() == before
    asyncio.run(driver.run(manifest, output, capture_only=True))
    document = driver.read(manifest)
    document["policy"]["max_output_tokens"] = 65536
    driver.write(manifest, document)
    with pytest.raises(ValueError, match="Frozen run inputs/code changed"):
        asyncio.run(driver.run(manifest, output, capture_only=True, previous_driver=old_driver))


def test_concurrent_resumes_of_same_output_cannot_both_run(tmp_path, monkeypatch):
    entered, release_run = asyncio.Event(), asyncio.Event()
    calls = []

    async def blocked(*args, **kwargs):
        calls.append(1)
        entered.set()
        await release_run.wait()

    monkeypatch.setattr(driver, "_run", blocked)

    async def exercise():
        first = asyncio.create_task(driver.run(Path("unused.json"), tmp_path))
        await entered.wait()
        try:
            with pytest.raises(ValueError, match="already in use"):
                await driver.run(Path("unused.json"), tmp_path)
            assert len(calls) == 1
        finally:
            release_run.set()
            await first

    asyncio.run(exercise())


def test_cancelled_run_keeps_lock_until_inflight_receipt_is_reusable(tmp_path, monkeypatch):
    manifest, output, spec = prepared_task(tmp_path)
    started, return_response = threading.Event(), threading.Event()
    yield_loop = asyncio.sleep

    def outcome(name):
        if name == "judgment-0001-r1-a1" and not return_response.is_set():
            started.set()
            assert return_response.wait(timeout=5)
        return "PASS"

    calls, _ = wire(monkeypatch, spec, outcome)

    async def exercise():
        running = asyncio.create_task(driver.run(manifest, output))
        assert await asyncio.to_thread(started.wait, 5)
        running.cancel()
        await yield_loop(0)
        with pytest.raises(ValueError, match="already in use"):
            with driver.output_lock(output):
                pass
        return_response.set()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert len(calls) == 1
        work = output / "cp1"
        assert driver.read(work / "judgment-0001-r1-a1-process.json")["status"] == "completed"
        assert not (work / "slots/0001-r1.json").exists()
        result = await driver.run(manifest, output)
        assert result["status"] == "COMPLETED" and len(calls) == 4
        assert driver.read(work / "slots/0001-r1.json")["accepted_attempt"] == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("truncated", [True, False])
def test_cancelled_failed_receipt_only_stops_verified_truncation(tmp_path, monkeypatch, truncated):
    work, spec, frozen, _ = checkpoint(tmp_path)
    frozen["manifest"]["policy"]["max_attempts"] = 3
    started, return_response = threading.Event(), threading.Event()
    yield_loop = asyncio.sleep

    def outcome(name):
        if name == "judgment-0001-r1-a1":
            started.set()
            assert return_response.wait(timeout=5)
            return "TRUNCATED" if truncated else urllib.error.URLError("truncated-looking transport failure")
        return "PASS"

    calls, _ = wire(monkeypatch, spec, outcome)

    async def exercise():
        running = asyncio.create_task(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
        assert await asyncio.to_thread(started.wait, 5)
        running.cancel()
        await yield_loop(0)
        return_response.set()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert len(calls) == 1
        process = driver.read(work / "judgment-0001-r1-a1-process.json")
        assert driver.verify_invocation(work / process["invocation"],
                                        require_completed=False)["process"]["status"] == "failed"
        assert not (work / "slots/0001-r1.json").exists()
        retained = driver.files(work / "invocations")
        slots = await driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1))
        assert len(calls) == (4 if truncated else 5)
        if truncated:
            assert not (work / "judgment-0001-r1-a2-request.json").exists()
            assert slots[0]["judgment_completed"] is False
            assert slots[0]["accepted_attempt"] is None
            assert slots[0]["last_error_kind"] == "truncated"
        else:
            assert slots[0]["judgment_completed"] is True
            assert slots[0]["accepted_attempt"] == 2
        assert slots[0]["attempt_limit"] == 3
        assert all(slot["judgment_completed"] for slot in slots[1:])
        assert all(driver.files(work / "invocations")[name] == digest for name, digest in retained.items())
        assert await driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)) == slots
        assert len(calls) == (4 if truncated else 5)

    asyncio.run(exercise())


@pytest.mark.parametrize("changed", ["wire", "identity", "request", "endpoint"])
def test_retained_truncation_rejects_tampered_evidence_before_new_calls(tmp_path, monkeypatch, changed):
    work, spec, frozen, _ = checkpoint(tmp_path)
    frozen["manifest"]["policy"]["max_attempts"] = 3
    name = "judgment-0001-r1-a1"
    calls, _ = wire(monkeypatch, spec, {name: "TRUNCATED"})
    judge(work, frozen)
    assert len(calls) == 4
    (work / "slots/0001-r1.json").unlink()
    process_path = work / f"{name}-process.json"
    process = driver.read(process_path)
    invocation = work / process["invocation"]
    if changed == "wire":
        path = invocation / "response-wire.bin"
        path.write_bytes(path.read_bytes() + b" ")
    elif changed == "identity":
        process["name"] = "different-slot"
        driver.write(process_path, process)
    elif changed == "request":
        path = work / f"{name}-request.json"
        request = driver.read(path)
        request["prompt"] += "\nChanged after the call."
        driver.write(path, request)
    else:
        process["endpoint_sha256"] = "changed-endpoint"
        driver.write(process_path, process)
        driver.write(invocation / "process.json", process)
    with pytest.raises(ValueError):
        judge(work, frozen)
    assert len(calls) == 4
    assert not (work / "slots/0001-r1.json").exists()
    assert not (work / "judgment-0001-r1-a2-request.json").exists()


def test_failed_local_receipt_keeps_existing_resume_behavior(tmp_path, monkeypatch):
    work, spec, frozen, _ = checkpoint(tmp_path)
    frozen["manifest"]["policy"]["max_attempts"] = 3
    name, prompt = "judgment-0001-r1-a1", "Original failed local request."
    driver.write(work / f"{name}-request.json", {"model": "gpt-test", "prompt": prompt})
    receipt = LocalJudgeRecord(work, name, "gpt-test", prompt,
                               transport="codex-cli", parameters={})
    receipt.finish("failed", stderr=b"Original CLI transport failure")
    retained = driver.files(receipt.directory)
    calls, _ = wire(monkeypatch, spec, {})
    slots = judge(work, frozen)
    assert len(calls) == 4 and calls[0] == "judgment-0001-r1-a2"
    assert all(slot["judgment_completed"] for slot in slots)
    assert slots[0]["accepted_attempt"] == 2 and slots[0]["attempt_limit"] == 3
    assert driver.files(receipt.directory) == retained


def test_retained_truncation_reuses_later_valid_receipt_without_new_calls(tmp_path, monkeypatch):
    work, spec, frozen, _ = checkpoint(tmp_path)
    frozen["manifest"]["policy"]["max_attempts"] = 3
    calls, _ = wire(monkeypatch, spec, {"judgment-0001-r1-a1": "TRUNCATED"})
    slots = judge(work, frozen)
    assert len(calls) == 4 and not slots[0]["judgment_completed"]
    plan = driver.Plan.model_validate(driver.read(work / "plan.json"))
    scene, binding = plan.scenarios[0], plan.scenarios[0].atomic_checks[0]
    policy = frozen["manifest"]["policy"]
    # An older runner could finish a2 after cancellation without committing its slot.
    asyncio.run(driver.invoke_json(
        work, driver.JUDGE_PROMPT, "judgment-0001-r1-a2", policy["harness"],
        policy["timeout_seconds"], scenario_ids=[scene.id],
        atomic_scope=(binding.atom_id, binding.case_id)))
    (work / "slots/0001-r1.json").unlink()
    retained = driver.files(work / "invocations")
    resumed = judge(work, frozen)
    assert len(calls) == 5
    assert all(slot["judgment_completed"] for slot in resumed)
    assert resumed[0]["accepted_attempt"] == 2 and resumed[0]["attempt_limit"] == 3
    assert resumed[0].get("last_error_kind") != "truncated"
    assert all(driver.files(work / "invocations")[name] == digest for name, digest in retained.items())
    assert judge(work, frozen) == resumed
    assert len(calls) == 5

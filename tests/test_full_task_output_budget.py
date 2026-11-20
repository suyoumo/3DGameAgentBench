"""Exercise slot-local output escalation through native offline wire receipts."""
import asyncio
from collections import Counter
from io import BytesIO
import json
import os
import threading
import urllib.error
import urllib.request

import pytest

from scripts import run_full_task_evaluation as driver
from test_full_task_evaluation import checkpoint, release
from test_full_task_resume import http_failure, judge, wire


@pytest.fixture(params=["openai", "anthropic"])
def protocol(request, monkeypatch):
    # checkpoint() constructs historical OpenAI fixture receipts before our wire.
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "32768")
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "max")
    monkeypatch.delenv("JUDGE_DISABLE_THINKING", raising=False)
    monkeypatch.delenv("JUDGE_TRANSPORT", raising=False)
    return request.param


def budget_checkpoint(tmp_path):
    work, spec, frozen, _ = checkpoint(tmp_path)
    frozen["manifest"]["policy"].update(
        max_attempts=3, max_output_tokens_ceiling=65536)
    return work, spec, frozen


def budget_wire(monkeypatch, spec, outcomes, protocol):
    monkeypatch.setenv("JUDGE_API_PROTOCOL", protocol)
    calls, waits = wire(monkeypatch, spec, outcomes)
    reply = urllib.request.urlopen
    sent = []

    def transport(request, **kwargs):
        sent.append(json.loads(request.data))
        response = reply(request, **kwargs)
        if protocol == "openai":
            return response
        with response:
            original = json.loads(response.read())
        choice = original["choices"][0]
        document = {
            "id": original["id"], "type": "message", "role": "assistant",
            "model": original["model"],
            "content": [{"type": "text", "text": choice["message"]["content"]}],
            "stop_reason": "max_tokens" if choice["finish_reason"] == "length" else "end_turn",
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }
        return BytesIO(json.dumps(document).encode())

    monkeypatch.setattr("urllib.request.urlopen", transport)
    return calls, waits, sent


def assert_archived_budgets(work, calls, sent, expected):
    """Compare actual transport bodies with receipts and frozen run identity."""
    assert Counter(calls) == Counter(expected.keys())
    baseline = driver.generation_request_parameters("gpt-test")
    assert baseline["max_tokens"] == 32768
    identity = driver.read(work / "resume-identity.json")["judge"]
    assert identity["parameters"] == baseline
    assert identity["max_output_tokens_ceiling"] == 65536
    archived = []
    for name, tokens in expected.items():
        process = driver.read(work / f"{name}-process.json")
        invocation = work / process["invocation"]
        checked = driver.verify_invocation(
            invocation, require_completed=process["status"] == "completed")
        assert checked["process"] == process
        payload = driver.read(invocation / "request.json")
        archived.append(payload)
        assert payload["max_tokens"] == process["max_output_tokens"] == tokens
        assert process["request_parameters"]["sent"] == {**baseline, "max_tokens": tokens}
        assert process["request_parameters"]["fields"]["max_output_tokens"] == {
            "status": "sent", "value": tokens, "request_field": "max_tokens"}
        assert process["reasoning_effort"] == "max"
    canonical = lambda payload: json.dumps(payload, sort_keys=True)
    assert Counter(map(canonical, sent)) == Counter(map(canonical, archived))
    assert os.environ["JUDGE_MAX_OUTPUT_TOKENS"] == "32768"
    assert os.environ["JUDGE_REASONING_EFFORT"] == "max"


def expected_calls(*, retry_tokens=65536):
    return {
        "judgment-0001-r1-a1": 32768,
        "judgment-0001-r1-a2": retry_tokens,
        "judgment-0001-r2-a1": 32768,
        "judgment-0002-r1-a1": 32768,
        "judgment-0002-r2-a1": 32768,
    }


def test_truncation_raises_only_its_slot_and_completed_resume_sends_nothing(
        tmp_path, monkeypatch, protocol):
    work, spec, frozen = budget_checkpoint(tmp_path)
    overlap = threading.Barrier(2)

    def outcome(name):
        if name in {"judgment-0001-r1-a2", "judgment-0001-r2-a1"}:
            overlap.wait(timeout=5)
        return "TRUNCATED" if name == "judgment-0001-r1-a1" else "PASS"

    calls, waits, sent = budget_wire(monkeypatch, spec, outcome, protocol)
    slots = asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(2)))
    assert all(slot["judgment_completed"] for slot in slots)
    assert [slot["accepted_attempt"] for slot in slots] == [2, 1, 1, 1]
    assert slots[0]["first_attempt"]["valid"] is False
    assert waits == []
    assert_archived_budgets(work, calls, sent, expected_calls())
    first, raised = (
        driver.read(work / driver.read(work / f"judgment-0001-r1-a{attempt}-process.json")[
            "invocation"] / "request.json") for attempt in (1, 2))
    assert raised == {**first, "max_tokens": 65536}
    before = driver.files(work / "invocations")
    assert judge(work, frozen) == slots
    assert len(calls) == 5 and driver.files(work / "invocations") == before


def test_judge_attempt_budget_falls_back_to_the_original_policy_key():
    assert driver.judge_attempt_budget({}) == 4
    assert driver.judge_attempt_budget({"max_attempts": 1}) == 1
    assert driver.judge_attempt_budget({"max_attempts": 1, "judge_max_attempts": 3}) == 3


def test_one_shot_acquisition_budget_keeps_judge_repair_and_escalation(
        tmp_path, monkeypatch, protocol):
    work, spec, frozen = budget_checkpoint(tmp_path)
    # Artifact validation freezes max_attempts as its 1..3 acquisition transmission budget.
    frozen["manifest"]["policy"].update(max_attempts=1, judge_max_attempts=3)
    outcomes = {"judgment-0001-r1-a1": "TRUNCATED", "judgment-0002-r1-a1": "NOT_A_STATUS"}
    calls, waits, sent = budget_wire(monkeypatch, spec, outcomes, protocol)
    slots = judge(work, frozen)
    assert all(slot["judgment_completed"] for slot in slots)
    assert [slot["accepted_attempt"] for slot in slots] == [2, 1, 2, 1]
    assert {slot["attempt_limit"] for slot in slots} == {3}
    assert waits == []
    assert_archived_budgets(work, calls, sent, {**expected_calls(), "judgment-0002-r1-a2": 32768})
    repair = driver.read(work / "judgment-0002-r1-a2-request.json")["prompt"]
    assert "Previous response failed host validation" in repair
    assert judge(work, frozen) == slots and len(calls) == 6


def test_ceiling_truncation_is_terminal_without_stopping_sibling_slots(
        tmp_path, monkeypatch, protocol):
    work, spec, frozen = budget_checkpoint(tmp_path)
    outcomes = {f"judgment-0001-r1-a{attempt}": "TRUNCATED" for attempt in (1, 2)}
    calls, waits, sent = budget_wire(monkeypatch, spec, outcomes, protocol)
    slots = judge(work, frozen)
    assert slots[0]["judgment_completed"] is False
    assert slots[0]["accepted_attempt"] is None
    assert slots[0]["last_error_kind"] == "truncated"
    assert slots[0]["attempt_limit"] == 3
    assert all(slot["judgment_completed"] for slot in slots[1:])
    assert driver.read(work / "result.json")["repeat_summary"]["missing_judgments"] == 1
    assert not (work / "judgment-0001-r1-a3-request.json").exists()
    assert waits == []
    assert_archived_budgets(work, calls, sent, expected_calls())
    before = driver.files(work / "invocations")
    assert judge(work, frozen) == slots
    assert judge(work, frozen, retry_failed="still-truncated") == slots
    assert len(calls) == 5 and driver.files(work / "invocations") == before


@pytest.mark.parametrize("error", [TimeoutError("request timed out"),
                                  urllib.error.URLError("network timed out")])
def test_transport_timeout_retries_at_original_budget(
        tmp_path, monkeypatch, protocol, error):
    work, spec, frozen = budget_checkpoint(tmp_path)
    calls, waits, sent = budget_wire(
        monkeypatch, spec, {"judgment-0001-r1-a1": error}, protocol)
    slots = judge(work, frozen)
    assert all(slot["judgment_completed"] for slot in slots)
    assert slots[0]["accepted_attempt"] == 2
    assert waits == [1]
    assert driver.retained_truncation(work, "judgment-0001-r1-a1") is False
    assert_archived_budgets(work, calls, sent, expected_calls(retry_tokens=32768))
    assert judge(work, frozen) == slots
    assert len(calls) == 5


def test_cancelled_32k_truncation_is_retained_and_resume_starts_at_64k(
        tmp_path, monkeypatch, protocol):
    work, spec, frozen = budget_checkpoint(tmp_path)
    started, return_response = threading.Event(), threading.Event()
    yield_loop = asyncio.sleep

    def outcome(name):
        if name == "judgment-0001-r1-a1":
            started.set()
            assert return_response.wait(timeout=5)
            return "TRUNCATED"
        return "PASS"

    calls, _, sent = budget_wire(monkeypatch, spec, outcome, protocol)

    async def exercise():
        running = asyncio.create_task(
            driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            running.cancel()
            await yield_loop(0)
        finally:
            return_response.set()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert calls == ["judgment-0001-r1-a1"]
        assert driver.retained_truncation(work, calls[0]) is True
        process_path = work / "judgment-0001-r1-a1-process.json"
        process_bytes = process_path.read_bytes()
        assert driver.read(process_path)["max_output_tokens"] == 32768
        assert not (work / "slots/0001-r1.json").exists()
        retained = driver.files(work / "invocations")
        slots = await driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1))
        assert all(slot["judgment_completed"] for slot in slots)
        assert slots[0]["accepted_attempt"] == 2
        assert calls[1] == "judgment-0001-r1-a2"
        assert process_path.read_bytes() == process_bytes
        after = driver.files(work / "invocations")
        assert all(after[name] == digest for name, digest in retained.items())
        assert_archived_budgets(work, calls, sent, expected_calls())
        assert await driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)) == slots
        assert len(calls) == 5

    asyncio.run(exercise())


@pytest.mark.parametrize("new_ceiling", [32768, None])
def test_changed_or_removed_ceiling_rejects_resume_before_new_calls(
        tmp_path, monkeypatch, protocol, new_ceiling):
    work, spec, frozen = budget_checkpoint(tmp_path)
    calls, _, sent = budget_wire(
        monkeypatch, spec, {"judgment-0001-r1-a1": "TRUNCATED"}, protocol)
    assert all(slot["judgment_completed"] for slot in judge(work, frozen))
    assert_archived_budgets(work, calls, sent, expected_calls())
    before = driver.files(work / "invocations")
    policy = frozen["manifest"]["policy"]
    if new_ceiling is None:
        policy.pop("max_output_tokens_ceiling")
    else:
        policy["max_output_tokens_ceiling"] = new_ceiling
    with pytest.raises(ValueError, match="Resume inputs or judge configuration changed"):
        judge(work, frozen)
    assert len(calls) == 5 and driver.files(work / "invocations") == before


def test_sibling_auth_pause_keeps_pending_64k_upgrade_resumable(
        tmp_path, monkeypatch, protocol):
    work, spec, frozen = budget_checkpoint(tmp_path)
    auth_committed = threading.Event()
    original_write = driver.write

    def write(path, value):
        original_write(path, value)
        if path == work / "slots/0001-r2.json" and value.get("last_error_kind") == "auth":
            auth_committed.set()

    def outcome(name):
        if name == "judgment-0001-r1-a1":
            assert auth_committed.wait(timeout=5)
            return "TRUNCATED"
        if name == "judgment-0001-r2-a1":
            return urllib.error.HTTPError(
                "https://offline.invalid/v1/chat/completions", 401, "Unauthorized", {},
                BytesIO(b'{"error":{"message":"offline invalid credential"}}'))
        return "PASS"

    calls, _, sent = budget_wire(monkeypatch, spec, outcome, protocol)
    monkeypatch.setattr(driver, "write", write)
    with pytest.raises(driver.EvaluationInterrupted):
        asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(2)))
    assert set(calls) == {"judgment-0001-r1-a1", "judgment-0001-r2-a1"}
    paused = driver.read(work / "slots/0001-r1.json")
    assert paused["judgment_completed"] is False
    assert paused["resume_state"] == "paused"
    assert paused["output_budget_pending"] == 65536
    assert not (work / "judgment-0001-r1-a2-request.json").exists()
    assert not (work / "slots/0002-r1.json").exists()
    retained = driver.files(work / "invocations")

    slots = judge(work, frozen)
    assert all(slot["judgment_completed"] for slot in slots)
    assert [slot["accepted_attempt"] for slot in slots] == [2, 2, 1, 1]
    assert "output_budget_pending" not in slots[0]
    assert_archived_budgets(
        work, calls, sent, {**expected_calls(), "judgment-0001-r2-a2": 32768})
    after = driver.files(work / "invocations")
    assert all(after[name] == digest for name, digest in retained.items())
    assert judge(work, frozen) == slots
    assert len(calls) == 6 and driver.files(work / "invocations") == after


def test_rate_gate_auth_pause_does_not_drop_unsent_budget_upgrade(tmp_path, monkeypatch, protocol):
    work, spec, frozen = budget_checkpoint(tmp_path)
    sibling_in_flight, gate_waiting = threading.Event(), threading.Event()
    auth_committed = asyncio.Event()
    original_write = driver.write
    dispatches = 0

    class PacedLimiter(asyncio.Semaphore):
        async def before_dispatch(self):
            nonlocal dispatches
            dispatches += 1
            if dispatches == 3:
                gate_waiting.set()
                await asyncio.wait_for(auth_committed.wait(), timeout=5)

    def write(path, value):
        original_write(path, value)
        if path == work / "slots/0001-r2.json" and value.get("last_error_kind") == "auth":
            auth_committed.set()

    def outcome(name):
        if name == "judgment-0001-r1-a1":
            assert sibling_in_flight.wait(timeout=5)
            return "TRUNCATED"
        if name == "judgment-0001-r2-a1":
            sibling_in_flight.set()
            assert gate_waiting.wait(timeout=5)
            return http_failure(401)
        return "PASS"

    calls, _, sent = budget_wire(monkeypatch, spec, outcome, protocol)
    monkeypatch.setattr(driver, "write", write)
    with pytest.raises(driver.EvaluationInterrupted):
        asyncio.run(driver.judge_checkpoint(work, frozen, PacedLimiter(2)))

    paused = driver.read(work / "slots/0001-r1.json")
    assert paused["output_budget_pending"] == 65536
    assert paused["resume_state"] == "paused"
    assert set(calls) == {"judgment-0001-r1-a1", "judgment-0001-r2-a1"}
    assert all(slot["judgment_completed"] for slot in judge(work, frozen))
    assert_archived_budgets(work, calls, sent, {**expected_calls(), "judgment-0001-r2-a2": 32768})


@pytest.mark.parametrize("both_upgrade", [False, True])
def test_release_ranks_independent_votes_with_their_original_budgets(
        tmp_path, monkeypatch, protocol, both_upgrade):
    work, spec, frozen, spec_path = checkpoint(tmp_path)
    frozen["manifest"]["policy"].update(max_attempts=2, max_output_tokens_ceiling=65536)
    truncated = {"judgment-0001-r1-a1": "TRUNCATED"}
    expected = expected_calls()
    if both_upgrade:
        truncated["judgment-0001-r2-a1"] = "TRUNCATED"
        expected["judgment-0001-r2-a2"] = 65536
    calls, _, sent = budget_wire(monkeypatch, spec, truncated, protocol)
    slots = judge(work, frozen)
    assert all(slot["judgment_completed"] for slot in slots)
    assert_archived_budgets(work, calls, sent, expected)
    report = release(work, spec_path, slots)
    assert report["status"] == "READY" and report["formal_ranking"]
    assert report["result_status"] == "COMPLETED" and report["candidate_score"] == 1
    original = driver.files(work / "invocations")
    assert judge(work, frozen) == slots
    assert driver.files(work / "invocations") == original and len(calls) == len(expected)


@pytest.mark.parametrize("raised_outcome", ["PASS", "TRUNCATED"])
def test_exhausted_32k_truncation_needs_explicit_bounded_retry_for_upgrade(
        tmp_path, monkeypatch, protocol, raised_outcome):
    work, spec, frozen = budget_checkpoint(tmp_path)
    frozen["manifest"]["policy"]["max_attempts"] = 4
    outcomes = {
        **{f"judgment-0001-r1-a{attempt}": urllib.error.URLError("temporary outage")
           for attempt in (1, 2, 3)},
        "judgment-0001-r1-a4": "TRUNCATED",
        "judgment-0001-r1-a5": raised_outcome,
    }
    calls, waits, sent = budget_wire(monkeypatch, spec, outcomes, protocol)
    slots = judge(work, frozen)
    assert waits == [1, 2, 4]
    assert slots[0]["judgment_completed"] is False
    assert slots[0]["attempt_limit"] == 4
    assert slots[0]["output_budget_pending"] == 65536
    assert all(slot["judgment_completed"] for slot in slots[1:])
    initial = {
        **{f"judgment-0001-r1-a{attempt}": 32768 for attempt in (1, 2, 3, 4)},
        "judgment-0001-r2-a1": 32768,
        "judgment-0002-r1-a1": 32768,
        "judgment-0002-r2-a1": 32768,
    }
    assert_archived_budgets(work, calls, sent, initial)
    retained = driver.files(work / "invocations")
    assert judge(work, frozen) == slots
    assert len(calls) == 7 and driver.files(work / "invocations") == retained
    assert not (work / "judgment-0001-r1-a5-request.json").exists()

    resumed = judge(work, frozen, retry_failed="explicit-output-upgrade", extra_attempts=2)
    assert driver.read(work / "retry-budgets/explicit-output-upgrade.json")["limits"] == {
        "0001-r1.json": 6}
    assert resumed[0]["attempt_limit"] == 6
    assert "output_budget_pending" not in resumed[0]
    if raised_outcome == "PASS":
        assert all(slot["judgment_completed"] for slot in resumed)
        assert resumed[0]["accepted_attempt"] == 5
    else:
        assert resumed[0]["judgment_completed"] is False
        assert resumed[0]["accepted_attempt"] is None
        assert resumed[0]["last_error_kind"] == "truncated"
        assert all(slot["judgment_completed"] for slot in resumed[1:])
    assert_archived_budgets(
        work, calls, sent, {**initial, "judgment-0001-r1-a5": 65536})
    after = driver.files(work / "invocations")
    assert all(after[name] == digest for name, digest in retained.items())
    assert judge(work, frozen, retry_failed="explicit-output-upgrade", extra_attempts=2) == resumed
    assert judge(work, frozen, retry_failed="another-retry", extra_attempts=2) == resumed
    assert driver.read(work / "retry-budgets/another-retry.json")["limits"] == {}
    assert len(calls) == 8 and driver.files(work / "invocations") == after
    assert not (work / "judgment-0001-r1-a6-request.json").exists()

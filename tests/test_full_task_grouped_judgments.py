"""Opt-in scene grouping with real native archives and an offline provider."""
import asyncio
from contextvars import ContextVar
from copy import deepcopy
from io import BytesIO
import json
import urllib.error
from uuid import uuid4

import pytest

from scripts import run_full_task_evaluation as driver
from test_atomic_scene import candidate, failure_evidence, specification, verdict
from test_full_task_evaluation import checkpoint, release
from test_full_task_resume import http_failure, wire as single_wire


def grouped_checkpoint(tmp_path, *, count=2, attempts=2):
    work, _, frozen, _ = checkpoint(tmp_path)
    spec = specification(cases=[f"condition {index}" for index in range(count)])
    request = driver.read(work / "request.json")
    request["rubric_specification"] = spec
    driver.write(work / "request.json", request)
    driver.write(work / "plan.json", candidate(spec))
    frozen["manifest"]["policy"].update(judgment_grouping="scene", max_attempts=attempts)
    return work, spec, frozen


def wire(monkeypatch, work, spec, outcome=None):
    calls, waits = [], []
    active = ContextVar("batch")
    original = driver.invoke_json
    for key, value in {"JUDGE_API_KEY": "offline-fixture", "JUDGE_USE_CURL": "0",
                       "JUDGE_BASE_URL": "https://offline.invalid/v1"}.items():
        monkeypatch.setenv(key, value)

    async def invoke(work, prompt, name, *args, **kwargs):
        if kwargs.get("prepare_only"):
            return await original(work, prompt, name, *args, **kwargs)
        scope = kwargs.get("check_scope")
        if scope is None:
            scope = [(kwargs["scenario_ids"][0], *kwargs["atomic_scope"])]
        token = active.set((name, scope))
        try:
            return await original(work, prompt, name, *args, **kwargs)
        finally:
            active.reset(token)

    async def sleep(delay):
        waits.append(delay)

    def reply(request, **kwargs):
        name, scope = active.get()
        payload = json.loads(request.data)
        if name.startswith("judgment-g"):
            reservation = driver.read(work / "judgment-batches" / f"{name.removeprefix('judgment-')}.json")
            assert [(m["scenario_id"], m["atom_id"], m["case_id"]) for m in reservation["members"]] == scope
        calls.append({"name": name, "scope": scope, "tokens": payload["max_tokens"]})
        response = outcome(name, scope) if outcome else None
        if isinstance(response, Exception):
            raise response
        raw = verdict(spec)
        raw["scenarios"][0]["checks"] = [
            check for check in raw["scenarios"][0]["checks"]
            if ("shot", check["atom_id"], check["case_id"]) in scope]
        if callable(response):
            response(raw)
        provider = {"id": "chatcmpl-" + uuid4().hex, "model": "gpt-test",
                    "choices": [{"finish_reason": "length" if response == "TRUNCATED" else "stop",
                                 "message": {"content": "" if response == "TRUNCATED" else json.dumps(raw)}}]}
        return BytesIO(json.dumps(provider).encode())

    monkeypatch.setattr(driver, "invoke_json", invoke)
    monkeypatch.setattr(driver.asyncio, "sleep", sleep)
    monkeypatch.setattr("urllib.request.urlopen", reply)
    return calls, waits


def judge(work, frozen, **kwargs):
    return asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1), **kwargs))


def test_grouping_preserves_two_native_repeats_and_resume_without_sends(tmp_path, monkeypatch):
    work, spec, frozen = grouped_checkpoint(tmp_path)
    calls, _ = wire(monkeypatch, work, spec)
    slots = judge(work, frozen)
    assert len(calls) == 2 and all(len(row["scope"]) == 2 for row in calls)
    assert len(slots) == 4 and all(slot["judgment_completed"] for slot in slots)
    assert len({slot["process"] for slot in slots}) == 2
    assert all(slot["accepted_attempt"] == slot["attempts_used"] == 1 for slot in slots)
    descriptors = driver.repeat_descriptors(slots)
    assert len(descriptors) == 2 and all(len(row["case_keys"]) == 2 for row in descriptors)
    original = driver.files(work / "invocations")
    assert judge(work, frozen) == slots
    assert len(calls) == 2 and driver.files(work / "invocations") == original
    assert driver.read(work / "result.json")["repeat_summary"]["expected_judgments"] == 4


def test_partial_reply_retries_only_missing_case_and_retains_parent_fail(tmp_path, monkeypatch):
    work, spec, frozen = grouped_checkpoint(tmp_path)

    def outcome(name, scope):
        if name == "judgment-g0001-r1-a1":
            def partial(raw):
                raw["scenarios"][0]["checks"].pop()
                raw["scenarios"][0]["checks"][0].update(status="FAIL", failure_evidence=failure_evidence(spec))
            return partial

    calls, _ = wire(monkeypatch, work, spec, outcome)
    slots = judge(work, frozen)
    assert [len(row["scope"]) for row in calls] == [2, 1, 2]
    assert [slot["accepted_attempt"] for slot in slots] == [1, 1, 2, 1]
    assert all(slot["judgment_completed"] for slot in slots)
    first = driver.read(work / "judgment-g0001-r1-a1-process.json")
    validation = driver.read(work / first["invocation"] / "host-validation.json")
    assert validation["valid"] is False and len(validation["normalized"]["accepted"]) == 1
    assert validation["normalized"]["accepted"][0]["status"] == "FAIL"
    assert len(driver.read(work / "judgment-g0001-r1-a1-parsed.json")["scenarios"][0]["checks"]) == 1
    originals = driver.files(work / "invocations")
    assert judge(work, frozen) == slots and len(calls) == 3
    assert driver.files(work / "invocations") == originals


@pytest.mark.parametrize("tamper", ["published_refs", "reservation"])
def test_release_uses_case_repeat_identity_after_partial_group_repair(tmp_path, monkeypatch, tamper):
    work, spec, frozen = grouped_checkpoint(tmp_path)
    spec_path = work / "spec.json"
    driver.write(spec_path, spec)

    def outcome(name, scope):
        def update(raw):
            checks = raw["scenarios"][0]["checks"]
            if name == "judgment-g0001-r1-a1":
                checks.pop()
            if name == "judgment-g0002-r2-a1":
                checks[1]["evidence_refs"].insert(0, {"kind": "event", "event_index": 1})
        return update

    calls, _ = wire(monkeypatch, work, spec, outcome)
    slots = judge(work, frozen)
    descriptors = driver.repeat_descriptors(slots)
    assert len(calls) == 3 and all(slot["judgment_completed"] for slot in slots)
    # Repeat 2 is emitted first for the repaired case, because it was already emitted for its sibling.
    assert descriptors[1]["process"] == slots[3]["process"]
    assert descriptors[2]["process"] == slots[2]["process"]
    report = release(work, spec_path, slots)
    assert report["formal_ranking"], report["failed_reasons"]

    if tamper == "published_refs":
        path = work / "result.json"
        document = driver.read(path)
        diagnostic = document["results"][0]["diagnostics"][1]
        refs = deepcopy(diagnostic["evidence_refs"])
        refs.insert(0, {**refs[0], "kind": "event"})
        diagnostic["evidence_refs"] = diagnostic["evidence_contract"]["evidence_refs"] = refs
        expected = "published references differ from original judgment"
    else:
        path = work / slots[2]["batch_attempt"]
        document = driver.read(path)
        document["members"][0].update(repeat=2, slot="0002-r2.json")
        expected = "batch member repeat differs from its planned slot"
    driver.write(path, document)
    report = release(work, spec_path, slots)
    assert not report["formal_ranking"]
    assert any(expected in reason for reason in report["failed_reasons"])


@pytest.mark.parametrize("validation_saved", [False, True])
def test_recovery_commits_original_batch_receipt_without_spending_again(tmp_path, monkeypatch, validation_saved):
    work, spec, frozen = grouped_checkpoint(tmp_path)
    calls, _ = wire(monkeypatch, work, spec)
    slots = judge(work, frozen)
    for path in (work / "slots").glob("*-r1.json"):
        path.unlink()
    process = driver.read(work / slots[0]["process"])
    if not validation_saved:
        (work / process["invocation"] / "host-validation.json").unlink()
    original = driver.files(work / "invocations")
    resumed = judge(work, frozen)
    assert len(calls) == 2 and all(slot["judgment_completed"] for slot in resumed)
    assert [slot["process"] for slot in resumed] == [slot["process"] for slot in slots]
    assert all(driver.files(work / "invocations")[name] == digest for name, digest in original.items())


def test_recovery_after_one_member_commit_keeps_all_original_members(tmp_path, monkeypatch):
    work, spec, frozen = grouped_checkpoint(tmp_path)
    calls, _ = wire(monkeypatch, work, spec)
    original_write = driver.write
    interrupted = False

    def write(path, value):
        nonlocal interrupted
        if path.name == "0002-r1.json" and not interrupted:
            interrupted = True
            raise RuntimeError("process stopped between member commits")
        return original_write(path, value)

    monkeypatch.setattr(driver, "write", write)
    with pytest.raises(RuntimeError, match="between member"):
        judge(work, frozen)
    assert len(calls) == 1
    monkeypatch.setattr(driver, "write", original_write)
    slots = judge(work, frozen)
    assert len(calls) == 2 and all(slot["judgment_completed"] for slot in slots)
    assert all(slot["attempts_used"] == 1 for slot in slots)


def test_reservation_without_native_receipt_remains_spent(tmp_path, monkeypatch):
    work, spec, frozen = grouped_checkpoint(tmp_path)
    calls, _ = wire(monkeypatch, work, spec)
    invoke = driver.invoke_json

    async def stop(work, prompt, name, *args, **kwargs):
        if name == "judgment-g0001-r1-a1":
            raise RuntimeError("crash after reservation")
        return await invoke(work, prompt, name, *args, **kwargs)

    monkeypatch.setattr(driver, "invoke_json", stop)
    with pytest.raises(RuntimeError, match="after reservation"):
        judge(work, frozen)
    assert calls == []
    monkeypatch.setattr(driver, "invoke_json", invoke)
    slots = judge(work, frozen)
    assert calls[0]["name"] == "judgment-g0001-r1-a2"
    assert [slot["accepted_attempt"] for slot in slots] == [2, 1, 2, 1]


def test_single_successes_and_failed_attempts_reuse_their_original_budgets(tmp_path, monkeypatch):
    work, spec, frozen = grouped_checkpoint(tmp_path, attempts=1)
    frozen["manifest"]["policy"].pop("judgment_grouping")
    old_calls, _ = single_wire(monkeypatch, spec, {"judgment-0001-r1-a1": "TRUNCATED"})
    first = judge(work, frozen)
    assert len(old_calls) == 4 and not first[0]["judgment_completed"]
    originals = driver.files(work / "invocations")
    frozen["manifest"]["policy"]["judgment_grouping"] = "scene"
    calls, _ = wire(monkeypatch, work, spec)
    resumed = judge(work, frozen)
    assert calls == [] and resumed[1:] == first[1:]
    assert driver.files(work / "invocations") == originals
    assert not resumed[0]["judgment_completed"]


def test_named_retry_moves_only_failed_single_member_to_grouped_transport(tmp_path, monkeypatch):
    work, spec, frozen = grouped_checkpoint(tmp_path, attempts=1)
    frozen["manifest"]["policy"].pop("judgment_grouping")
    original_invoke = driver.invoke_json
    old_calls, _ = single_wire(monkeypatch, spec, {"judgment-0001-r1-a1": "INVALID"})
    first = judge(work, frozen)
    assert len(old_calls) == 4 and not first[0]["judgment_completed"]
    original = driver.files(work / "invocations")
    frozen["manifest"]["policy"]["judgment_grouping"] = "scene"
    monkeypatch.setattr(driver, "invoke_json", original_invoke)
    calls, _ = wire(monkeypatch, work, spec)
    slots = judge(work, frozen, retry_failed="repair-one", extra_attempts=1)
    assert len(calls) == 1 and len(calls[0]["scope"]) == 1
    assert slots[0]["accepted_attempt"] == 2 and slots[0]["batch_attempt"]
    assert slots[1:] == first[1:]
    assert all(driver.files(work / "invocations")[name] == digest for name, digest in original.items())
    assert judge(work, frozen, retry_failed="repair-one", extra_attempts=1) == slots
    assert len(calls) == 1


def test_network_attempts_are_bounded_and_named_infrastructure_recovery_is_local(tmp_path, monkeypatch):
    work, spec, frozen = grouped_checkpoint(tmp_path, attempts=2)
    calls, waits = wire(monkeypatch, work, spec, lambda name, scope:
                        urllib.error.URLError("offline transport failure") if name.startswith("judgment-g0001") else None)
    slots = judge(work, frozen)
    assert len(calls) == 3 and waits == [1]
    assert [slot["judgment_completed"] for slot in slots] == [False, True, False, True]
    first = driver.read(work / "slots/0001-r1.json")
    assert first["attempts_used"] == 2 and not first["judgment_completed"]
    assert judge(work, frozen) == slots and len(calls) == 3
    recovered_calls, _ = wire(monkeypatch, work, spec)
    slots = judge(work, frozen, retry_failed="network", extra_attempts=1, retry_infrastructure_only=True)
    assert len(recovered_calls) == 1
    assert [slot["accepted_attempt"] for slot in slots] == [3, 1, 3, 1]
    before = len(recovered_calls)
    assert judge(work, frozen, retry_failed="network", extra_attempts=1,
                 retry_infrastructure_only=True) == slots
    assert len(recovered_calls) == before


def test_grouped_auth_failure_stops_queue_without_another_send(tmp_path, monkeypatch):
    work, spec, frozen = grouped_checkpoint(tmp_path)
    calls, waits = wire(monkeypatch, work, spec, lambda _name, _scope: http_failure(401))
    with pytest.raises(driver.JudgeInfrastructureInterrupted) as error:
        judge(work, frozen)
    assert error.value.kind == "auth"
    assert len(calls) == 1 and not waits
    assert driver.read(work / "slots/0001-r1.json")["resume_state"] == "paused"
    assert driver.read(work / "resume-status.json")["unsent_slots"] == ["0001-r2.json", "0002-r2.json"]


def test_grouped_auth_pause_resumes_with_remaining_raised_budget(tmp_path, monkeypatch):
    work, spec, frozen = grouped_checkpoint(tmp_path, attempts=3)
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "32768")
    frozen["manifest"]["policy"]["max_output_tokens_ceiling"] = 65536
    calls, _ = wire(monkeypatch, work, spec, lambda name, _: {
        "judgment-g0001-r1-a1": "TRUNCATED",
        "judgment-g0001-r1-a2": http_failure(401),
    }.get(name))
    with pytest.raises(driver.JudgeInfrastructureInterrupted, match="auth"):
        judge(work, frozen)
    assert [(call["name"], call["tokens"]) for call in calls] == [
        ("judgment-g0001-r1-a1", 32768), ("judgment-g0001-r1-a2", 65536)]
    original = driver.files(work / "invocations")

    slots = judge(work, frozen)
    assert [slot["accepted_attempt"] for slot in slots] == [3, 1, 3, 1]
    assert [(call["name"], call["tokens"]) for call in calls[2:]] == [
        ("judgment-g0001-r1-a3", 65536), ("judgment-g0002-r2-a1", 32768)]
    assert all(driver.files(work / "invocations")[name] == digest for name, digest in original.items())
    assert judge(work, frozen) == slots and len(calls) == 4


def test_grouped_missing_binary_pauses_before_reserving_budget(tmp_path, monkeypatch):
    work, _, frozen = grouped_checkpoint(tmp_path)
    frozen["manifest"]["policy"]["harness"] = "codex+gpt-6-astra"
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: None)
    monkeypatch.delenv("ARENA_JUDGE_TRANSPORT", raising=False)
    with pytest.raises(driver.JudgeInfrastructureInterrupted) as error:
        judge(work, frozen)
    assert error.value.kind == "binary_missing"
    state = driver.read(work / "resume-status.json")
    assert state["status"] == "PAUSED"
    assert len(state["unsent_slots"]) == state["planned_slots"] == 4
    assert not (work / "judgment-batches").exists()


def test_only_native_truncation_authorizes_the_configured_output_increase(tmp_path, monkeypatch):
    work, spec, frozen = grouped_checkpoint(tmp_path)
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "32768")
    frozen["manifest"]["policy"]["max_output_tokens_ceiling"] = 65536
    calls, _ = wire(monkeypatch, work, spec, lambda name, scope:
                    "TRUNCATED" if name == "judgment-g0001-r1-a1" else None)
    slots = judge(work, frozen)
    assert [call["tokens"] for call in calls] == [32768, 65536, 32768]
    assert all(slot["judgment_completed"] for slot in slots)
    assert judge(work, frozen) == slots and len(calls) == 3


@pytest.mark.parametrize("resume", [False, True])
def test_grouped_service_failure_after_truncation_keeps_raised_output_budget(tmp_path, monkeypatch, resume):
    work, spec, frozen = grouped_checkpoint(tmp_path, attempts=2 if resume else 3)
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "32768")
    frozen["manifest"]["policy"]["max_output_tokens_ceiling"] = 65536

    def outcome(name, scope):
        if name == "judgment-g0001-r1-a1":
            return "TRUNCATED"
        if name == "judgment-g0001-r1-a2":
            return http_failure(503)

    calls, _ = wire(monkeypatch, work, spec, outcome)
    slots = judge(work, frozen)
    other_votes = slots[1::2]
    original = driver.files(work / "invocations")
    if resume:
        assert [slot["judgment_completed"] for slot in slots] == [False, True, False, True]
        slots = judge(work, frozen, retry_failed=driver.AUTO_JUDGE_RETRY, extra_attempts=1)
        assert slots[1::2] == other_votes
        assert all(driver.files(work / "invocations")[name] == digest for name, digest in original.items())
    assert all(slot["judgment_completed"] for slot in slots)
    assert [call["tokens"] for call in calls if call["name"].startswith("judgment-g0001-")] == [
        32768, 65536, 65536]
    assert [call["name"] for call in calls if call["name"].startswith("judgment-g0002-")] == [
        "judgment-g0002-r2-a1"]
    assert judge(work, frozen) == slots and len(calls) == 4


@pytest.mark.parametrize("outcome", ["transport", "ceiling_truncated"])
def test_output_increase_does_not_follow_transport_errors_or_repeat_at_the_ceiling(
        tmp_path, monkeypatch, outcome):
    work, spec, frozen = grouped_checkpoint(tmp_path, attempts=4)
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "32768")
    frozen["manifest"]["policy"]["max_output_tokens_ceiling"] = 65536

    def response(name, scope):
        if name.startswith("judgment-g0001"):
            if outcome == "ceiling_truncated":
                return "TRUNCATED"
            if name.endswith("-a1"):
                return urllib.error.URLError("transport failure mentioning truncated")

    calls, _ = wire(monkeypatch, work, spec, response)
    slots = judge(work, frozen)
    if outcome == "transport":
        assert [row["tokens"] for row in calls] == [32768, 32768, 32768]
        assert all(slot["judgment_completed"] for slot in slots)
    else:
        assert [row["tokens"] for row in calls] == [32768, 65536, 32768]
        assert [slot["judgment_completed"] for slot in slots] == [False, True, False, True]
        assert all(slot.get("last_error_kind") == "truncated" for slot in slots if slot["repeat"] == 1)
    assert judge(work, frozen) == slots and len(calls) == 3


def test_actual_prompt_capacity_splits_members_without_spending_preparation_attempts(tmp_path, monkeypatch):
    work, spec, frozen = grouped_checkpoint(tmp_path)
    calls, _ = wire(monkeypatch, work, spec)
    invoke = driver.invoke_json
    measurements = []

    async def capacity(*args, **kwargs):
        result = await invoke(*args, **kwargs)
        if kwargs.get("prepare_only"):
            measurements.append(deepcopy(kwargs["check_scope"]))
            # Synthetic capacity boundary only; native prompt/evidence remain untouched.
            result["prompt_chars"] = 950001 if len(kwargs["check_scope"]) > 1 else result["prompt_chars"]
        return result

    monkeypatch.setattr(driver, "invoke_json", capacity)
    slots = judge(work, frozen)
    assert len(calls) == 4 and all(len(row["scope"]) == 1 for row in calls)
    assert any(len(scope) == 2 for scope in measurements)
    assert all(slot["accepted_attempt"] == slot["attempts_used"] == 1 for slot in slots)
    assert len(list((work / "judgment-batches").glob("*.json"))) == 4
    assert not (work / "judgment-prepare-request.json").exists()


def test_oversize_complete_scene_stays_missing_without_any_native_call(tmp_path, monkeypatch):
    work, spec, frozen = grouped_checkpoint(tmp_path)
    frozen["manifest"]["policy"]["judgment_group_max_prompt_chars"] = 1
    calls, _ = wire(monkeypatch, work, spec)
    slots = judge(work, frozen)
    assert calls == [] and all(not slot["judgment_completed"] for slot in slots)
    assert all(slot["attempts_used"] == 0 and slot["preflight_error"] for slot in slots)
    assert not list((work / "judgment-batches").glob("*.json"))
    assert driver.read(work / "result.json")["repeat_summary"]["missing_judgments"] == 4


def test_temporal_or_different_evidence_checks_remain_independent(tmp_path, monkeypatch):
    work, spec, frozen = grouped_checkpoint(tmp_path)
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["template"]["temporal_mode"] = "sequence"
    request = driver.read(work / "request.json")
    request["rubric_specification"] = spec
    driver.write(work / "request.json", request)

    def unknown(name, scope):
        def apply(raw):
            for check in raw["scenarios"][0]["checks"]:
                check.update(status="UNKNOWN", unknown_reason="insufficient temporal evidence")
        return apply

    calls, _ = wire(monkeypatch, work, spec, unknown)
    slots = judge(work, frozen)
    assert len(calls) == 4 and all(len(call["scope"]) == 1 for call in calls)
    assert all(slot["judgment_completed"] for slot in slots)


def test_same_scene_different_evidence_routes_are_not_grouped(tmp_path, monkeypatch):
    work, spec, frozen, _ = checkpoint(tmp_path)
    frozen["manifest"]["policy"]["judgment_grouping"] = "scene"
    calls, _ = wire(monkeypatch, work, spec)
    slots = judge(work, frozen)
    assert len(calls) == 4 and all(len(row["scope"]) == 1 for row in calls)
    assert all(slot["judgment_completed"] for slot in slots)


@pytest.mark.parametrize("defect", ["member_attempt", "original_alias", "completed_slot"])
def test_changed_reservation_or_original_member_is_rejected_before_resending(tmp_path, monkeypatch, defect):
    work, spec, frozen = grouped_checkpoint(tmp_path)
    calls, _ = wire(monkeypatch, work, spec)
    slots = judge(work, frozen)
    if defect == "member_attempt":
        path = work / slots[0]["batch_attempt"]
        document = driver.read(path)
        document["members"][0]["attempt"] += 1
    elif defect == "original_alias":
        path = work / slots[0]["judgment"]
        document = driver.read(path)
        document["scenarios"][0]["checks"][0]["reasoning"] = "changed after the call"
    else:
        path = work / "slots/0001-r1.json"
        document = driver.read(path)
        document["accepted_attempt"] = 2
    driver.write(path, document)
    with pytest.raises(ValueError):
        judge(work, frozen)
    assert len(calls) == 2

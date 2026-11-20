"""Independent ordinary-entry judgments, repairs and publication boundaries."""
import asyncio
import hashlib
import json
import shutil
import threading

import pytest

from app.services.scene_harness import (
    InvalidAttempt, _judge_scene_attempt, digest_files, evaluate_scenes, invoke_json, write_json,
)
from test_atomic_scene import verdict
from test_scene_recovery import _file_hashes, captured  # noqa: F401


def reply(options):
    value = verdict(options["rubric_specification"])
    value["scenarios"][0]["checks"][0]["evidence_refs"][0]["event_index"] = 2
    return value


def test_two_requests_use_clean_inputs_and_archive_both(captured, tmp_path):
    old, options = captured
    calls = []

    async def model(work, prompt, name, *args):
        assert name == "judgment"
        assert not list(work.glob("judgment*"))
        assert not list(work.glob("recovery-source-*"))
        assert not (work / "invocations").exists()
        assert old not in work.parents
        calls.append((work, prompt))
        write_json(work / "judgment-request.json", {"model": "mock", "prompt": prompt})
        write_json(work / "judgment-001.json", {"call": len(calls)})
        return reply(options)

    rows, evidence = asyncio.run(evaluate_scenes(
        **options, recovery_from=old, destination=tmp_path / "new", model_call=model))
    assert len(calls) == 2 and calls[0][0] != calls[1][0]
    assert calls[0][1] == calls[1][1]
    assert rows[0]["scene_status"] == "PASS"
    assert evidence["independent_judgments"] == evidence["judgment_attempts"] == 2
    assert evidence["repeatability_verified"] is True
    assert evidence["formal_ranking"] is False
    work = tmp_path / "new" / evidence["directory"]
    archives = sorted((work / "judgment-attempts").iterdir())
    assert len(archives) == 2
    for index, archive in enumerate(archives, 1):
        assert json.loads((archive / "host-request.json").read_text())["repeat_index"] == index
        assert json.loads((archive / "judgment-001.json").read_text())["call"] == index
        assert (archive / "input-bindings.json").is_file()
    assert all(not path.exists() for path, _ in calls)


def test_missing_second_repeat_keeps_first_but_is_not_completed(captured, tmp_path):
    old, options = captured
    calls = []

    async def model(work, prompt, name, *args):
        calls.append(prompt)
        if len(calls) > 1:
            write_json(work / "judgment-process.json", {"status": "failed", "actual_model": "other"})
            raise TimeoutError("judge output timed out")
        write_json(work / "judgment-process.json", {"status": "completed", "actual_model": "expected"})
        return reply(options)

    rows, evidence = asyncio.run(evaluate_scenes(
        **options, recovery_from=old, destination=tmp_path / "new", model_call=model))
    assert len(calls) == 4
    assert rows[0]["scene_status"] == "UNKNOWN"
    assert rows[0]["judgments_completed"] is False
    assert evidence["independent_judgments"] == 1
    assert evidence["repeatability_verified"] is False
    assert evidence["repeat_summary"]["missing_judgments"] == 1
    contract = rows[0]["diagnostics"][0]["evidence_contract"]
    assert contract["execution_status"] == "partial" and contract["admission_status"] == "diagnostic"
    assert evidence["judge_model"] == contract["judge_model"] == "expected"
    work = tmp_path / "new" / evidence["directory"]
    assert len(list((work / "judgment-attempts").glob("*/call-error.json"))) == 3
    assert (work / "judgment-attempts/001/parsed-verdict.json").is_file()


def test_wrong_model_still_stops_scene_before_publishing(captured, tmp_path):
    from app.services.scoring import JudgeUnmeasurable

    old, options = captured
    calls = []

    async def model(work, prompt, name, *args):
        calls.append(name)
        if len(calls) == 1:
            write_json(work / "judgment-process.json", {"status": "completed", "actual_model": "expected"})
            return reply(options)
        write_json(work / "judgment-process.json", {"status": "failed", "actual_model": "other"})
        raise JudgeUnmeasurable("model_mismatch", "wrong model")

    destination = tmp_path / "new"
    with pytest.raises(JudgeUnmeasurable, match="model_mismatch"):
        asyncio.run(evaluate_scenes(
            **options, recovery_from=old, destination=destination, model_call=model))
    assert len(calls) == 2
    failed, = destination.glob("*/judgment-attempts/002/judgment-process.json")
    assert json.loads(failed.read_text()) == {"status": "failed", "actual_model": "other"}
    assert not list(destination.glob("*/result.json"))


def test_copied_evidence_mutation_never_becomes_missing_repeat(captured, tmp_path):
    old, options = captured

    async def model(work, prompt, name, *args):
        (work / "screenshots/2.png").write_bytes(b"changed evidence")
        return reply(options)

    with pytest.raises(InvalidAttempt, match="input.*changed"):
        asyncio.run(evaluate_scenes(
            **options, recovery_from=old, destination=tmp_path / "new", model_call=model))
    assert not list((tmp_path / "new").glob("*/result.json"))


def test_different_actual_judge_models_cannot_form_repeat_pair(captured, tmp_path):
    old, options = captured
    calls = []

    async def model(work, prompt, name, *args):
        calls.append(name)
        write_json(work / "judgment-request.json", {"model": "mock", "prompt": prompt})
        write_json(work / "judgment-process.json", {"actual_model": "one" if len(calls) == 1 else "two"})
        return reply(options)

    with pytest.raises(InvalidAttempt, match="judge identity"):
        asyncio.run(evaluate_scenes(
            **options, recovery_from=old, destination=tmp_path / "new", model_call=model))
    assert len(calls) == 2
    assert not list((tmp_path / "new").glob("*/result.json"))


@pytest.mark.parametrize("receipt_kind", ["invalid", "parameters_unknown", "parameters_reported", "different_model"])
def test_optional_external_metadata_cannot_break_an_identical_repeat_pair(captured, tmp_path, receipt_kind):
    from app.services.local_judge_record import LocalJudgeRecord
    from app.services.evaluation_record import summarize_evaluation

    old, options = captured
    calls = []

    async def model(work, prompt, name, *args):
        calls.append(name)
        result = reply(options)
        answer = json.dumps(result).encode()
        write_json(work / "judgment-request.json", {"model": "glm-5.3", "prompt": prompt})
        record = LocalJudgeRecord(work, name, "glm-5.3", prompt,
                                  transport="zcode-agent-glm-5.3", parameters=None)
        receipt = None
        if len(calls) == 2:
            receipt = json.dumps({
                "schema": "external-judge-receipt/v1", "invocation_id": record.invocation_id,
                "prompt_sha256": record.request["prompt_sha256"],
                "verdict_sha256": hashlib.sha256(answer).hexdigest(),
                "actual_model": "other-reported-model" if receipt_kind == "different_model" else "glm-5.3",
                "request_parameters": {"top_k": 40} if receipt_kind == "parameters_reported" else None,
            }).encode()
            if receipt_kind == "invalid":
                receipt = b"invalid receipt"
        record.finish("completed", answer=answer, external_receipt=receipt)
        return result

    destination = tmp_path / "new"
    rows, evidence = asyncio.run(evaluate_scenes(
        **options, recovery_from=old, destination=destination, model_call=model))
    assert len(calls) == evidence["independent_judgments"] == 2
    assert rows[0]["scene_status"] == "PASS" and rows[0]["judgments_completed"]
    assert evidence["formal_ranking"] is False
    report = summarize_evaluation(destination, verify=True)
    local_calls = [call for call in report["calls"] if call["integrity"] == "record_verified"]
    assert len(local_calls) == 2
    assert {call["actual_model"] for call in local_calls} == {
        None, "other-reported-model" if receipt_kind == "different_model" else
        None if receipt_kind == "invalid" else "glm-5.3"}


@pytest.mark.parametrize("drift", ["model", "parameters", "endpoint"])
def test_local_dispatched_configuration_drift_still_rejects_repeat_pair(captured, tmp_path, drift):
    from app.services.local_judge_record import LocalJudgeRecord

    old, options = captured
    calls = []

    async def model(work, prompt, name, *args):
        calls.append(name)
        second = len(calls) == 2
        requested = "different" if second and drift == "model" else "requested"
        parameters = {"reasoning_effort": "high" if second and drift == "parameters" else "medium"}
        endpoint = "b" * 64 if second and drift == "endpoint" else "a" * 64
        write_json(work / "judgment-request.json", {"model": requested, "prompt": prompt})
        record = LocalJudgeRecord(work, name, requested, prompt, transport="codex-cli",
                                  parameters=parameters, endpoint_sha256=endpoint)
        record.finish("completed", answer=json.dumps(reply(options)).encode())
        return reply(options)

    with pytest.raises(InvalidAttempt, match="judge identity"):
        asyncio.run(evaluate_scenes(
            **options, recovery_from=old, destination=tmp_path / "new", model_call=model))
    assert len(calls) == 2


@pytest.mark.parametrize("interrupt_slot", [1, 2])
def test_interrupted_pair_recovery_never_counts_history_as_new_judgment(captured, tmp_path, interrupt_slot):
    old, options = captured
    (old / "cleanup.json").unlink()
    runtime = json.loads((old / "runtime.json").read_text())
    runtime[0]["cleanup_errors"] = []
    write_json(old / "runtime.json", runtime)
    write_json(old / "invalid.json", {
        "error": "invalid_scene_attempt: source/evidence bundle exceeds the model input character budget",
        "result_updated": False})
    calls = []

    async def interrupted(work, prompt, name, *args):
        calls.append(prompt)
        write_json(work / "judgment-request.json", {"prompt": prompt})
        if len(calls) == interrupt_slot:
            raise asyncio.CancelledError
        return reply(options)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(evaluate_scenes(
            **options, recovery_from=old, destination=tmp_path / "interrupted", model_call=interrupted))
    stopped = next((tmp_path / "interrupted").iterdir())
    assert not (stopped / "judgment.json").exists() and not (stopped / "result.json").exists()
    hashes = _file_hashes(stopped)
    receipt = tmp_path / "interruption.json"
    write_json(receipt, {"status": "interrupted_during_judgment", "worker_stopped": True,
                        "source_attempt": str(stopped), "source_file_sha256": hashes,
                        "reason": "The test worker was cancelled and awaited."})
    new_calls = []

    async def new_judgment(work, prompt, name, *args):
        new_calls.append(prompt)
        assert not list(work.glob("recovery-source-*"))
        return reply(options)

    rows, evidence = asyncio.run(evaluate_scenes(
        **options, recovery_from=stopped, recovery_interruption_record=receipt,
        destination=tmp_path / "resumed", model_call=new_judgment))
    assert len(new_calls) == evidence["independent_judgments"] == evidence["judgment_attempts"] == 2
    assert rows[0]["scene_status"] == "PASS"
    assert _file_hashes(stopped) == hashes
    recovered = tmp_path / "resumed" / evidence["directory"]
    assert list(recovered.glob("recovery-source-judgment-attempts*"))
    if interrupt_slot == 2:
        assert (recovered / "recovery-source-repeat-slots.json").is_file()


@pytest.mark.parametrize("cancel_twice,worker_fails", [
    (False, False), (True, False), (False, True), (True, True),
])
def test_api_cancellation_waits_for_thread_before_archiving_and_removing_inputs(
        captured, tmp_path, monkeypatch, cancel_twice, worker_fails):
    from app.services.judge_provenance import atomic_write_bytes, atomic_write_json
    from app.services.scene_recovery import prepare_recovery

    old, options = captured
    work, plan = prepare_recovery(old, destination=tmp_path / "new", **options)
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    inputs = []
    final_status = "failed" if worker_fails else "completed"

    def blocking_api(call_work, *args):
        inputs.append(call_work)
        process = call_work / "judgment-process.json"
        atomic_write_json(process, {"status": "running"})
        started.set()
        try:
            if not release.wait(5):
                raise TimeoutError("test did not release its API thread")
            # Use the real atomic writer: it recreates a prematurely deleted
            # parent directory, just as a late provider response would.
            atomic_write_bytes(call_work / "invocations/fake/response-wire.bin", b"final provider bytes")
            atomic_write_json(process, {"status": final_status})
            if worker_fails:
                raise RuntimeError("API worker failed after cancellation")
            return reply(options)
        finally:
            finished.set()

    monkeypatch.setattr("app.services.deepseek_judge.invoke_deepseek_json", blocking_api)

    async def exercise():
        async def emit(*args):
            pass

        task = asyncio.create_task(_judge_scene_attempt(
            work=work, source=options["source"], plan=plan, criteria=options["criteria"],
            rubric_specification=options["rubric_specification"],
            source_hashes=digest_files(options["source"]), game_hashes=digest_files(work / "game"),
            harness_id="deepseek-api+test-model", progress_harness="mock", timeout=30,
            model_call=invoke_json, number=1, emit=emit))
        try:
            async with asyncio.timeout(5):
                while not started.is_set():
                    if task.done():
                        await task
                        raise AssertionError("judgment returned without starting its API worker")
                    await asyncio.sleep(0.005)
            task.cancel()
            await asyncio.sleep(0.02)
            pending_after_cancel = not task.done()
            inputs_retained = inputs[0].is_dir()
            if cancel_twice:
                task.cancel()
                await asyncio.sleep(0.02)
                pending_after_cancel &= not task.done()
                inputs_retained &= inputs[0].is_dir()
            release.set()
            error = None
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=5)
            except BaseException as caught:
                error = caught
            assert await asyncio.to_thread(finished.wait, 5)
            return pending_after_cancel, inputs_retained, error, not inputs[0].exists()
        finally:
            release.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if inputs:
                await asyncio.to_thread(finished.wait, 5)
                # A failing implementation may recreate the disposable input
                # directory after cancellation; keep the regression self-cleaning.
                shutil.rmtree(inputs[0], ignore_errors=True)

    pending, retained, error, removed = asyncio.run(exercise())
    assert pending, "cancellation returned while the API thread was still running"
    assert retained, "judgment inputs were deleted before the API thread finished"
    assert isinstance(error, asyncio.CancelledError), "a late worker failure replaced cancellation"
    assert removed, "the API thread recreated a deleted input directory"
    archive = work / "judgment-attempts/001"
    assert json.loads((archive / "judgment-process.json").read_text())["status"] == final_status
    assert (archive / "invocations/fake/response-wire.bin").read_bytes() == b"final provider bytes"
    assert not (work / "judgment.json").exists() and not (work / "result.json").exists()

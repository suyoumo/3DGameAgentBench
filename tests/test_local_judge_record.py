import asyncio
import hashlib
import json
from pathlib import Path
import shutil
import sys

import pytest

from app.services.evaluation_record import summarize_evaluation
from app.services.local_judge_record import LocalJudgeRecord, codex_usage, verify_local_record
from app.services.scene_harness import invoke_json


def events(*rows):
    return b"\n".join(json.dumps(row).encode() for row in rows) + b"\n"


def stream():
    return events(
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"type": "agent_message", "text":
            '{"type":"turn.completed","usage":{"input_tokens":9000,"output_tokens":9000}}'}},
        {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 80,
                                             "output_tokens": 20, "reasoning_output_tokens": 10}})


def test_cli_usage_reads_events_not_text_or_cached_subsets():
    result = codex_usage(stream())
    assert result["usage"] == {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
                               "cached_input_tokens": 80, "reasoning_tokens": 10}
    assert result["usage_source"] == "codex_turn_completed"


@pytest.mark.parametrize("raw", [
    b"tokens used: 9000\n",
    events({"type": "turn.started"}),
    events({"type": "turn.started"}, {"type": "turn.failed"}),
    events({"type": "turn.started"}, {"type": "turn.completed", "usage": {"input_tokens": True, "output_tokens": 2}}),
    events({"type": "turn.started"}, {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": -1}}),
    events({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}}),
    stream() + events({"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 20}}),
    stream() + events({"type": "turn.started"}),
    events({"type": "turn.started"}, {"type": "turn.completed",
        "usage": {"input_tokens": 100, "output_tokens": 20, "cached_input_tokens": 200}}),
])
def test_incomplete_ambiguous_or_invalid_cli_usage_is_unknown(raw):
    result = codex_usage(raw)
    assert result["usage"] is None and result["usage_issues"]


def test_local_receipt_verifies_and_deduplicates_but_never_invents_actual_model(tmp_path):
    record = LocalJudgeRecord(tmp_path, "judgment", "gpt-requested", "prompt",
                              transport="codex-cli", parameters={"reasoning_effort": "medium"})
    record.finish("completed", events=stream(), answer=b'{"ok":true}')
    shutil.copytree(record.directory.parent, tmp_path / "copy" / "invocations")
    report = summarize_evaluation(tmp_path, verify=True)
    assert report["all_recorded"]["calls"] == 1
    assert report["all_recorded"]["tokens"]["total_tokens"]["known"] == 120
    assert report["all_recorded"]["actual_models"] == []
    assert report["calls"][0]["integrity"] == "record_verified"
    parameters = report["calls"][0]["request_parameters"]
    assert parameters["source"] == "cli_configuration" and parameters["complete_request"] is False
    assert parameters["fields"]["top_k"]["status"] == "unknown"
    assert parameters["fields"]["reasoning_effort"] == {"status": "sent", "value": "medium"}
    assert not report["record_issues"]


def test_configured_parameters_are_frozen_separately_from_reported_parameters(tmp_path):
    parameters = {"reasoning_effort": "medium", "thinking": {"type": "disabled"}}
    record = LocalJudgeRecord(tmp_path, "judgment", "glm-5.3", "prompt",
                              transport="zcode-agent-glm-5.3", parameters=parameters)
    parameters["reasoning_effort"] = "high"
    parameters["thinking"]["type"] = "changed"
    configured = {"reasoning_effort": "medium", "thinking": {"type": "disabled"}}
    assert record.request["parameters"] == record.process["configured_parameters"] == configured
    assert record.request["parameters"] is not record.process["configured_parameters"]
    answer = b'{"valid":true}'
    receipt = {
        "schema": "external-judge-receipt/v1", "invocation_id": record.invocation_id,
        "prompt_sha256": record.request["prompt_sha256"],
        "verdict_sha256": hashlib.sha256(answer).hexdigest(),
        "request_parameters": {"reasoning_effort": "high", "top_p": .9}}
    record.finish("completed", answer=answer, external_receipt=json.dumps(receipt).encode())
    verified = verify_local_record(record.directory)
    assert verified["configured_parameters"] == configured
    assert verified["request_parameters"]["sent"] == receipt["request_parameters"]
    assert verified["request_parameters"]["source"] == "external_agent_reported"


@pytest.mark.parametrize("tamper", ["change", "remove"])
def test_configured_parameter_snapshot_must_match_retained_request(tmp_path, tamper):
    record = LocalJudgeRecord(tmp_path, "judgment", "gpt-requested", "prompt",
                              transport="codex-cli", parameters={"reasoning_effort": "medium"})
    record.finish("completed", events=stream())
    path = record.directory / "process.json"
    process = json.loads(path.read_bytes())
    if tamper == "change":
        process["configured_parameters"] = {"reasoning_effort": "high"}
    else:
        del process["configured_parameters"]
    path.write_text(json.dumps(process))
    with pytest.raises(ValueError, match="configured parameters differ"):
        verify_local_record(record.directory)


@pytest.mark.parametrize("usage", [
    {"prompt_tokens": 80, "total_tokens": 100},
    {"completion_tokens": 20, "total_tokens": 100},
    {"prompt_tokens": 80, "completion_tokens": 20},
    {"total_tokens": 100},
])
def test_consistent_partial_external_usage_remains_available(tmp_path, usage):
    record = LocalJudgeRecord(tmp_path, "judgment", "glm-5.3", "prompt",
                              transport="zcode-agent-glm-5.3", parameters=None)
    answer = b'{"valid":true}'
    receipt = {
        "schema": "external-judge-receipt/v1", "invocation_id": record.invocation_id,
        "prompt_sha256": record.request["prompt_sha256"],
        "verdict_sha256": hashlib.sha256(answer).hexdigest(), "usage": usage}
    record.finish("completed", answer=answer, external_receipt=json.dumps(receipt).encode())
    report = summarize_evaluation(tmp_path, verify=True)
    assert report["calls"][0]["usage"]["total_tokens"] == 100
    assert report["calls"][0]["usage_issues"] == []
    assert report["calls"][0]["integrity"] == "record_verified"
    assert not report["record_issues"]


@pytest.mark.parametrize("artifact", ["request.json", "prompt.txt", "events.jsonl", "raw-response.txt", "images/000.png"])
def test_local_receipt_checks_original_request_output_and_image_bytes(tmp_path, artifact):
    image = tmp_path / "shot.png"
    image.write_bytes(b"image bytes")
    record = LocalJudgeRecord(tmp_path, "judgment", "gpt-requested", "prompt",
                              transport="codex-cli", parameters={}, images=[image])
    record.finish("completed", events=stream(), answer=b'{"ok":true}')
    (record.directory / artifact).write_bytes(b"changed")
    report = summarize_evaluation(tmp_path, verify=True)
    assert report["calls"][0]["integrity"] == "failed"
    assert report["all_recorded"]["tokens"]["total_tokens"]["known"] is None
    assert report["record_issues"]


def test_capture_process_does_not_inflate_judge_call_count_or_latency(tmp_path):
    (tmp_path / "capture-process.json").write_text(json.dumps({
        "status": "completed", "started_unix": 1, "finished_unix": 999}))
    record = LocalJudgeRecord(tmp_path, "judgment", "gpt-requested", "prompt",
                              transport="codex-cli", parameters={})
    record.finish("completed", events=stream())
    totals = summarize_evaluation(tmp_path)["all_recorded"]
    assert totals["calls"] == 1
    assert totals["tokens"]["total_tokens"]["unavailable_calls"] == 0
    assert totals["timing"]["call_seconds_sum"] < 10


def test_actual_local_cli_subprocess_records_structured_stdout_and_separate_stderr(tmp_path, monkeypatch):
    (tmp_path / "request.json").write_text("{}")
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    original = asyncio.create_subprocess_exec

    async def launch(*args, **kwargs):
        assert "--json" in args
        output = args[args.index("--output-last-message") + 1]
        script = (
            "import pathlib,sys; sys.stdin.buffer.read(); "
            "sys.stderr.write('fixture diagnostic\\n'); "
            f"sys.stdout.buffer.write({stream()!r}); "
            "pathlib.Path(sys.argv[1]).write_text('{\"ok\":true}')")
        return await original(sys.executable, "-c", script, output, **kwargs)

    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", launch)
    result = asyncio.run(invoke_json(tmp_path, "Return JSON", "decomposition",
                                     "codex+gpt-6-astra", 10, data_only=True))
    assert result == {"ok": True}
    report = summarize_evaluation(tmp_path, verify=True)
    assert report["all_recorded"]["tokens"]["total_tokens"]["known"] == 120
    assert not report["record_issues"]
    assert "fixture diagnostic" in (tmp_path / "decomposition-stderr.log").read_text()
    assert "fixture diagnostic" not in (tmp_path / "decomposition.log").read_text()
    call = report["calls"][0]
    assert call["duration_seconds"] > 0 and call["status"] == "completed"
    assert call["actual_model"] is None


def external_inputs(tmp_path, monkeypatch):
    monkeypatch.setenv("ARENA_JUDGE_TRANSPORT", "zcode-agent")
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: None)
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>game</html>")
    (tmp_path / "request.json").write_text('{"entry":"index.html"}')
    (tmp_path / "runtime.json").write_text('[{"id":"s","events":[]}]')


@pytest.mark.parametrize("receipt_kind", [
    "bound", "missing", "wrong_invocation", "unreadable", "invalid_json",
    "total_below_input", "total_below_output",
])
def test_external_agent_preserves_wait_and_accepts_verdict_without_optional_usage(tmp_path, monkeypatch, receipt_kind):
    external_inputs(tmp_path, monkeypatch)
    name = "judgment-001"
    if receipt_kind == "unreadable":
        read_bytes = Path.read_bytes

        def read(path):
            if path == tmp_path / f"{name}-agent-receipt.json":
                raise PermissionError("optional receipt cannot be read")
            return read_bytes(path)

        monkeypatch.setattr(Path, "read_bytes", read)

    async def run():
        async def producer():
            request_path = tmp_path / f"{name}-agent-request.json"
            while not request_path.exists():
                await asyncio.sleep(.005)
            request = json.loads(request_path.read_text())
            await asyncio.sleep(.02)
            answer = b'{"valid":true,"scenarios":[{"id":"s"}]}'
            if receipt_kind != "missing":
                receipt = {
                    "schema": "external-judge-receipt/v1",
                    "invocation_id": "wrong" if receipt_kind == "wrong_invocation" else request["invocation_id"],
                    "prompt_sha256": request["prompt_sha256"],
                    "verdict_sha256": hashlib.sha256(answer).hexdigest(),
                    "actual_model": "glm-5.3",
                    "usage": {"prompt_tokens": 31, "completion_tokens": 7, "total_tokens": 38},
                    "request_parameters": {"temperature": .2, "top_p": .9, "top_k": 40, "max_tokens": 8192}}
                if receipt_kind == "total_below_input":
                    receipt["usage"] = {"prompt_tokens": 100, "total_tokens": 0}
                elif receipt_kind == "total_below_output":
                    receipt["usage"] = {"completion_tokens": 100, "total_tokens": 50}
                (tmp_path / f"{name}-agent-receipt.json").write_text(
                    "broken JSON" if receipt_kind == "invalid_json" else json.dumps(receipt))
            (tmp_path / f"{name}-agent-verdict.json").write_bytes(answer)
        sender = asyncio.create_task(producer())
        result = await invoke_json(tmp_path, "Judge", name, "codex+gpt-6-astra", 5, scenario_ids=["s"])
        await sender
        return result

    assert asyncio.run(run())["valid"]
    report = summarize_evaluation(tmp_path, verify=True)
    call = report["calls"][0]
    assert call["duration_seconds"] >= .02
    assert call["finished_unix"] - call["started_unix"] >= .02
    assert call["status"] == "completed" and call["requested_model"] == "glm-5.3"
    if receipt_kind == "bound":
        assert call["actual_model"] == "glm-5.3"
        assert call["usage"]["total_tokens"] == 38
        assert call["actual_model_source"] == "external_agent_reported"
        assert call["request_parameters"]["fields"]["top_k"]["value"] == 40
    else:
        assert call["actual_model"] is None and call["usage"]["total_tokens"] is None
        if receipt_kind != "missing":
            assert call["usage_issues"]
        if receipt_kind.startswith("total_below"):
            assert "smaller than" in call["usage_issues"][0]
            assert report["all_recorded"]["tokens_complete"] is False
    assert call["integrity"] == "record_verified"
    assert not report["record_issues"]


@pytest.mark.parametrize("failure", ["timeout", "cancelled"])
def test_external_wait_failure_has_terminal_receipt_and_unknown_usage(tmp_path, monkeypatch, failure):
    external_inputs(tmp_path, monkeypatch)

    async def run():
        task = asyncio.create_task(invoke_json(tmp_path, "Judge", "judgment-001",
                                               "codex+gpt-6-astra", .03, scenario_ids=["s"]))
        if failure == "cancelled":
            while not (tmp_path / "judgment-001-agent-request.json").exists():
                await asyncio.sleep(.001)
            task.cancel()
        with pytest.raises(asyncio.CancelledError if failure == "cancelled" else TimeoutError):
            await task

    asyncio.run(run())
    report = summarize_evaluation(tmp_path, verify=True)
    call = report["calls"][0]
    assert call["status"] == failure and call["duration_seconds"] >= 0
    assert call["usage"]["total_tokens"] is None
    assert not report["record_issues"]

"""Offline curl diagnostics: preserve wire data and never infer service phases."""

import hashlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from app.services import deepseek_judge as judge
from app.services.scoring import JudgeUnmeasurable


METRICS = {
    "time_namelookup": 0.01,
    "time_connect": 0.02,
    "time_appconnect": 0.04,
    "time_pretransfer": 0.05,
    "time_starttransfer": 1.5,
    "time_total": 2.0,
    "size_upload": 1234,
    "size_download": 234,
    "speed_upload": 617.0,
}
SECRET = "synthetic-test-secret-not-a-real-credential"
ANSWER = json.dumps({
    "model": "step-5-preview",
    "choices": [{"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
}).encode()


@pytest.fixture(autouse=True)
def offline_environment(monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", SECRET)
    monkeypatch.setenv("JUDGE_BASE_URL", "https://api.stepfun.com/step_plan/v1")
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.setenv("JUDGE_USE_CURL", "1")
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "65536")
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "low")
    monkeypatch.setenv("JUDGE_DISABLE_THINKING", "0")

    def no_network(*args, **kwargs):
        raise AssertionError("Offline tests must not use a real transport")

    monkeypatch.setattr(judge.subprocess, "run", no_network)
    monkeypatch.setattr(judge.urllib.request, "urlopen", no_network)


def footer(command, status=200, metrics=None):
    rendered = command[command.index("-w") + 1]
    for key, value in {"http_code": status, **(METRICS if metrics is None else metrics)}.items():
        rendered = rendered.replace("%{" + key + "}", f"{value:03d}" if key == "http_code" else str(value))
    return rendered.encode()


def fake_curl(monkeypatch, *, raw=ANSWER, status=200, returncode=0,
              mutate_footer=None, python_timeout=False, no_footer=False):
    calls = []

    def call(command, *, input, capture_output, timeout):
        assert SECRET not in " ".join(command)
        assert input and capture_output
        assert command[3:5] == ["45", "--connect-timeout"]
        assert timeout == 60
        assert command[command.index("--data-binary") + 1] == "@-"
        headers = Path(command[command.index("--dump-header") + 1])
        headers.write_text("HTTP/1.1 200 OK\r\nX-Request-ID: safe-id\r\n"
                           "Set-Cookie: private-cookie\r\nAuthorization: private-auth\r\n")
        trailer = b"" if no_footer else footer(command, status)
        if mutate_footer is not None:
            trailer = mutate_footer(trailer)
        Path(command[command.index("--output") + 1]).write_bytes(raw)
        calls.append({"body": input, "command": command})
        if python_timeout:
            raise subprocess.TimeoutExpired(command, timeout, output=trailer, stderr=b"offline timeout")
        return SimpleNamespace(returncode=returncode, stdout=trailer,
                               stderr=b"offline timeout" if returncode else b"")

    monkeypatch.setattr(judge.subprocess, "run", call)
    return calls


def invoke(work):
    return judge.invoke_deepseek_json(work, "Return exact JSON.", "judgment",
                                     "step-5-preview", 45, [])


def retained(work, calls):
    process = json.loads((work / "judgment-process.json").read_bytes())
    invocation = work / process["invocation"]
    body = calls[0]["body"]
    assert len(calls) == 1
    assert (invocation / "request.json").read_bytes() == body
    assert process["request_bytes"] == len(body)
    assert process["request_sha256"] == hashlib.sha256(body).hexdigest()
    assert SECRET not in json.dumps(process)
    assert "private-cookie" not in json.dumps(process)
    assert "private-auth" not in json.dumps(process)
    assert process["response_headers"]["x-request-id"].strip() == "safe-id"
    return process, invocation


def test_success_records_numeric_timing_and_exact_request_binding(tmp_path, monkeypatch):
    calls = fake_curl(monkeypatch)
    assert invoke(tmp_path) == {"ok": True}
    process, invocation = retained(tmp_path, calls)
    assert process["transport_diagnostics"] == {**METRICS, "returncode": 0}
    assert process["transport_diagnostics_status"] == "available"
    assert (invocation / "response-wire.bin").read_bytes() == ANSWER
    payload = json.loads(calls[0]["body"])
    assert payload == {
        "model": "step-5-preview",
        "messages": [{"role": "system", "content": judge.SYSTEM_PROMPT},
                     {"role": "user", "content": [{"type": "text", "text": "Return exact JSON."}]}],
        "temperature": 0.0, "max_tokens": 65536,
        "response_format": {"type": "json_object"}, "stream": False,
        "reasoning_effort": "low",
    }


@pytest.mark.parametrize("raw", [b"", b'{"unfinished":'])
def test_curl_timeout_keeps_partial_bytes_and_observed_timing(tmp_path, monkeypatch, raw):
    calls = fake_curl(monkeypatch, raw=raw, status=0, returncode=28)
    with pytest.raises(JudgeUnmeasurable) as error:
        invoke(tmp_path)
    assert error.value.kind == "service"
    process, invocation = retained(tmp_path, calls)
    assert process["transport_diagnostics"] == {**METRICS, "returncode": 28}
    assert process["http_status"] is None
    assert (invocation / "response-wire.bin").read_bytes() == raw


def test_http_error_records_timing_without_changing_error_body(tmp_path, monkeypatch):
    raw = b'{"error":{"message":"offline service unavailable"}}'
    calls = fake_curl(monkeypatch, raw=raw, status=503)
    with pytest.raises(JudgeUnmeasurable):
        invoke(tmp_path)
    process, invocation = retained(tmp_path, calls)
    assert process["http_status"] == 503
    assert process["transport_diagnostics"] == {**METRICS, "returncode": 0}
    assert (invocation / "response-wire.bin").read_bytes() == raw


def test_python_timeout_without_footer_does_not_invent_timing_or_returncode(tmp_path, monkeypatch):
    raw = b'{"unfinished":'
    calls = fake_curl(monkeypatch, raw=raw, python_timeout=True, no_footer=True)
    with pytest.raises(JudgeUnmeasurable):
        invoke(tmp_path)
    process, invocation = retained(tmp_path, calls)
    assert process["transport_diagnostics"] == {}
    assert process["transport_diagnostics_status"] == "missing_footer"
    assert (invocation / "response-wire.bin").read_bytes() == raw


def test_python_timeout_strips_its_completed_footer_but_has_no_returncode(tmp_path, monkeypatch):
    raw = b'{"unfinished":'
    calls = fake_curl(monkeypatch, raw=raw, python_timeout=True)
    with pytest.raises(JudgeUnmeasurable):
        invoke(tmp_path)
    process, invocation = retained(tmp_path, calls)
    assert process["transport_diagnostics"] == METRICS
    assert (invocation / "response-wire.bin").read_bytes() == raw


@pytest.mark.parametrize("bad", ['"secret-value"', "NaN", "true", "-1"])
def test_malformed_numeric_footer_never_enters_model_json(tmp_path, monkeypatch, bad):
    calls = fake_curl(monkeypatch, mutate_footer=lambda value: value.replace(
        b'"time_total":2.0', ('"time_total":' + bad).encode()))
    assert invoke(tmp_path) == {"ok": True}
    process, invocation = retained(tmp_path, calls)
    assert process["transport_diagnostics"] == {"returncode": 0}
    assert process["transport_diagnostics_status"] == "malformed_footer"
    assert (invocation / "response-wire.bin").read_bytes() == ANSWER


def test_footer_drops_unknown_secret_and_url_fields(tmp_path, monkeypatch):
    calls = fake_curl(monkeypatch, mutate_footer=lambda value: value.replace(
        b'"speed_upload":617.0}', ('"speed_upload":617.0,"url_effective":"https://private/",'
                                 '"authorization":"' + SECRET + '"}').encode()))
    assert invoke(tmp_path) == {"ok": True}
    process, invocation = retained(tmp_path, calls)
    assert process["transport_diagnostics"] == {**METRICS, "returncode": 0}
    assert "private/" not in json.dumps(process)
    assert (invocation / "response-wire.bin").read_bytes() == ANSWER


def test_incomplete_footer_after_python_timeout_preserves_only_partial_response(tmp_path, monkeypatch):
    raw = b'{"unfinished":'
    calls = fake_curl(monkeypatch, raw=raw, python_timeout=True,
                      mutate_footer=lambda value: value[:value.index(b'{"time_namelookup"') + 10])
    with pytest.raises(JudgeUnmeasurable):
        invoke(tmp_path)
    process, invocation = retained(tmp_path, calls)
    assert process["transport_diagnostics"] == {}
    assert process["transport_diagnostics_status"] == "malformed_footer"
    assert (invocation / "response-wire.bin").read_bytes() == raw


def test_timeout_after_opening_marker_does_not_retain_footer_in_partial_body(tmp_path, monkeypatch):
    raw = b'{"unfinished":'
    calls = fake_curl(monkeypatch, raw=raw, python_timeout=True,
                      mutate_footer=lambda value: value.split(b"\n200", 1)[0])
    with pytest.raises(JudgeUnmeasurable):
        invoke(tmp_path)
    process, invocation = retained(tmp_path, calls)
    assert process["transport_diagnostics"] == {}
    assert process["transport_diagnostics_status"] == "malformed_footer"
    assert (invocation / "response-wire.bin").read_bytes() == raw


@pytest.mark.parametrize("status,returncode", [(200, 0), (503, 0), (0, 28)])
def test_capacity_timing_is_bound_to_its_own_request(tmp_path, monkeypatch, status, returncode):
    calls = fake_curl(monkeypatch, raw=b'{"input_tokens":1000}', status=status, returncode=returncode)
    payload = {"model": judge.MINIMAX_MODEL, "system": "test", "messages": [],
               "thinking": {"type": "adaptive"}, "max_tokens": 32768}
    generation_body = json.dumps(payload).encode()
    process = {}

    def check():
        judge._check_minimax_capacity(tmp_path, payload, generation_body,
                                     "https://api.minimax.cn/anthropic", SECRET, 45, True, process)

    if status == 200:
        check()
    else:
        with pytest.raises(JudgeUnmeasurable):
            check()
    record = json.loads((tmp_path / "capacity-check.json").read_bytes())
    assert len(calls) == 1
    assert record["request_sha256"] == hashlib.sha256(calls[0]["body"]).hexdigest()
    assert record["request_bytes"] == len(calls[0]["body"])
    assert record["generation_request_sha256"] == hashlib.sha256(generation_body).hexdigest()
    assert record["transport_diagnostics"] == {**METRICS, "returncode": returncode}
    assert record["transport_diagnostics_status"] == "available"
    assert "transport_diagnostics" not in process
    assert SECRET not in json.dumps(record)

"""Synthetic offline regression of separate curl body/diagnostic channels."""

import hashlib
import json
from pathlib import Path
import stat
import subprocess
from types import SimpleNamespace

import pytest

from app.services import deepseek_judge as judge
from app.services.scoring import JudgeUnmeasurable


KEY = "synthetic-transport-regression-key-not-a-real-secret"
BASE = "https://offline.invalid/private?token=synthetic-query"
URL = BASE + "/chat/completions"
OTHER_URL = "https://other-private.invalid/debug?nonce=synthetic"
MARKER = b"arena-curl-" + b"a" * 32
METRICS = {key: 1.0 for key in (
    "time_namelookup", "time_connect", "time_appconnect", "time_pretransfer",
    "time_starttransfer", "time_total", "size_upload", "size_download", "speed_upload",
)}
FOOTER = (b"\n" + MARKER + b"\n200\n"
          + json.dumps(METRICS, separators=(",", ":")).encode() + b"\n" + MARKER)
ANSWER = json.dumps({
    "model": "step-5-preview",
    "choices": [{"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 3},
}).encode()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name, value in {
        "JUDGE_API_KEY": KEY, "DEEPSEEK_API_KEY": KEY, "JUDGE_BASE_URL": BASE,
        "JUDGE_API_PROTOCOL": "openai", "JUDGE_USE_CURL": "1",
        "JUDGE_REASONING_EFFORT": "high",
        "JUDGE_DISABLE_THINKING": "0", "JUDGE_MAX_OUTPUT_TOKENS": "65536",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(judge, "uuid4", lambda: SimpleNamespace(hex="a" * 32))

    def forbidden(*args, **kwargs):
        raise AssertionError("Real transports are forbidden")

    monkeypatch.setattr(judge.subprocess, "run", forbidden)
    monkeypatch.setattr(judge.urllib.request, "urlopen", forbidden)
    monkeypatch.setattr(judge.time, "sleep", lambda seconds: None)


def fake(monkeypatch, *, raw=ANSWER, status=200, code=0, stderr=b"",
         timeout=False, trailer=None, write_body=True):
    calls = []

    def run(command, **kwargs):
        paths = [Path(command[command.index("--dump-header") + 1])]
        paths[0].write_text("HTTP/1.1 200 OK\r\nX-Request-ID: safe-id\r\n")
        suffix = FOOTER.replace(b"\n200\n", f"\n{status:03d}\n".encode())
        if trailer is not None:
            suffix = trailer
        if "--output" in command:
            output = Path(command[command.index("--output") + 1])
            paths.append(output)
            if write_body:
                output.write_bytes(raw)
            stdout = suffix
        else:
            # Baseline-only reproduction of the old combined-channel mock.
            stdout = raw + suffix
        calls.append({"command": command, "kwargs": kwargs, "paths": paths})
        if timeout:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"], output=stdout, stderr=stderr)
        return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(judge.subprocess, "run", run)
    return calls


def invoke(work):
    return judge.invoke_deepseek_json(work, "Synthetic request only.", "audit",
                                     "step-5-preview", 45, [])


def retained(work, calls, expected):
    process = json.loads((work / "audit-process.json").read_bytes())
    invocation = work / process["invocation"]
    assert len(calls) == 1
    assert (invocation / "response-wire.bin").read_bytes() == expected
    assert (work / "audit-response-wire.bin").read_bytes() == expected
    assert process["response_sha256"] == hashlib.sha256(expected).hexdigest()
    request = calls[0]["kwargs"]["input"]
    assert (invocation / "request.json").read_bytes() == request
    assert process["request_bytes"] == len(request)
    assert process["request_sha256"] == hashlib.sha256(request).hexdigest()
    assert all(not path.exists() for call in calls for path in call["paths"])
    return process, invocation


def test_partial_opening_marker_never_enters_failed_wire(tmp_path, monkeypatch):
    raw = b'{"unfinished":'
    calls = fake(monkeypatch, raw=raw, timeout=True, trailer=b"\n" + MARKER[:8])
    with pytest.raises(JudgeUnmeasurable):
        invoke(tmp_path)
    process, invocation = retained(tmp_path, calls, raw)
    assert process["status"] == "failed"
    assert process["transport_diagnostics"] == {}
    assert not (invocation / "parsed.json").exists()


def test_stderr_redacts_passed_key_and_urls_on_curl_failure(tmp_path, monkeypatch):
    stderr = f"curl: Authorization: Bearer {KEY}\nrequest={URL}\nother={OTHER_URL}".encode()
    calls = fake(monkeypatch, code=28, stderr=stderr)
    with pytest.raises(JudgeUnmeasurable) as caught:
        invoke(tmp_path)
    process, invocation = retained(tmp_path, calls, ANSWER)
    for text in ((invocation / "transport-stderr.txt").read_text(),
                 (tmp_path / "audit-transport-stderr.txt").read_text(),
                 process["error"], str(caught.value)):
        assert KEY not in text and URL not in text and OTHER_URL not in text
    assert "curl:" in (invocation / "transport-stderr.txt").read_text()


@pytest.mark.parametrize("cut", range(len(FOOTER) + 1))
def test_every_footer_cut_keeps_exact_file_body_and_never_accepts_timeout(tmp_path, monkeypatch, cut):
    raw = b'\x00\xff{"unfinished":\n' + MARKER[:8] + b"\n200"
    calls = fake(monkeypatch, raw=raw, timeout=True, trailer=FOOTER[:cut])
    with pytest.raises(JudgeUnmeasurable):
        invoke(tmp_path)
    process, invocation = retained(tmp_path, calls, raw)
    assert process["status"] == "failed"
    assert not (invocation / "parsed.json").exists()
    assert "returncode" not in process["transport_diagnostics"]
    assert set(process["transport_diagnostics"]).issubset(judge._CURL_METRICS)


@pytest.mark.parametrize("raw", [
    b"", b"\x00\xff", b"\n200", b"\narena-cu", b"\n" + MARKER,
    ANSWER + b"\n" + MARKER + b"\n200\n",
])
@pytest.mark.parametrize("mode", ["success", "curl_timeout", "python_timeout", "http_error"])
def test_real_body_suffixes_are_never_heuristically_trimmed(monkeypatch, raw, mode):
    calls = fake(monkeypatch, raw=raw, code=28 if mode == "curl_timeout" else 0,
                 timeout=mode == "python_timeout", status=503 if mode == "http_error" else 200)
    if mode == "success":
        response = judge._curl_response(URL, b'{"request":true}', KEY, 45)
        assert bytes(response) == raw
    else:
        with pytest.raises(Exception) as caught:
            judge._curl_response(URL, b'{"request":true}', KEY, 45)
        response = caught.value.read() if hasattr(caught.value, "read") else caught.value.raw
        assert response == raw
    assert len(calls) == 1 and "--output" in calls[0]["command"]
    assert all(not path.exists() for path in calls[0]["paths"])


@pytest.mark.parametrize("mode", ["success", "curl_timeout", "python_timeout", "http_error"])
def test_stderr_redaction_all_exit_paths_preserves_body(tmp_path, monkeypatch, mode):
    stderr = f"curl: Authorization: Bearer {KEY}\n{URL}\n{OTHER_URL}\nharmless note".encode()
    raw = b'{"error":{"message":"offline unavailable"}}' if mode == "http_error" else ANSWER
    calls = fake(monkeypatch, raw=raw, stderr=stderr,
                 code=28 if mode == "curl_timeout" else 0,
                 timeout=mode == "python_timeout", status=503 if mode == "http_error" else 200)
    if mode == "success":
        assert invoke(tmp_path) == {"ok": True}
    else:
        with pytest.raises(JudgeUnmeasurable) as caught:
            invoke(tmp_path)
        assert KEY not in str(caught.value) and URL not in str(caught.value)
    process, invocation = retained(tmp_path, calls, raw)
    for path in (invocation / "transport-stderr.txt", tmp_path / "audit-transport-stderr.txt"):
        text = path.read_text()
        assert KEY not in text and URL not in text and OTHER_URL not in text
        assert "harmless note" in text
    assert KEY not in process.get("error", "") and URL not in process.get("error", "")


def test_command_has_private_body_file_and_unchanged_request_generation_timeout(tmp_path, monkeypatch):
    captured = {}

    def run(command, **kwargs):
        assert "--output" in command
        for flag in ("--output", "--dump-header"):
            path = Path(command[command.index(flag) + 1])
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            captured[flag] = path
        authorization = Path(next(value[1:] for value in command if value.startswith("@") and value != "@-"))
        assert stat.S_IMODE(authorization.stat().st_mode) == 0o600
        captured["authorization"] = authorization
        assert KEY not in " ".join(command)
        assert command[command.index("--data-binary") + 1] == "@-"
        assert command[command.index("--max-time") + 1] == "45"
        assert command[command.index("--connect-timeout") + 1] == "30"
        assert kwargs["timeout"] == 60 and kwargs["capture_output"] is True
        payload = json.loads(kwargs["input"])
        assert payload["max_tokens"] == 64000
        assert payload["temperature"] == 0.0 and payload["reasoning_effort"] == "high"
        captured["--output"].write_bytes(ANSWER)
        return SimpleNamespace(returncode=0, stdout=FOOTER, stderr=b"")

    monkeypatch.setattr(judge.subprocess, "run", run)
    assert invoke(tmp_path) == {"ok": True}
    assert all(not path.exists() for path in captured.values())


def test_no_stdout_body_fallback_when_output_file_empty(tmp_path, monkeypatch):
    calls = fake(monkeypatch, write_body=False, trailer=ANSWER + FOOTER)
    with pytest.raises(JudgeUnmeasurable):
        invoke(tmp_path)
    process, invocation = retained(tmp_path, calls, b"")
    assert process["status"] == "failed"
    assert not (invocation / "parsed.json").exists()


def test_http_error_body_scrubs_only_the_key_and_error_summaries_redact_known_values(tmp_path, monkeypatch):
    raw = json.dumps({"error": {"message": f"service echoed {KEY} at {URL}"}}).encode()
    calls = fake(monkeypatch, raw=raw, status=503)
    with pytest.raises(JudgeUnmeasurable) as caught:
        invoke(tmp_path)
    # The archive may be published: keep the received bytes' hash, never the echoed key.
    stored = raw.replace(KEY.encode(), b"[REDACTED]")
    process, invocation = retained(tmp_path, calls, stored)
    assert process["received_response_sha256"] == hashlib.sha256(raw).hexdigest()
    assert json.loads((invocation / "api-response.json").read_bytes()) == json.loads(stored)
    assert KEY not in process["error"] and URL not in process["error"]
    assert KEY not in str(caught.value) and URL not in str(caught.value)


@pytest.mark.parametrize("mode", ["success", "curl_timeout", "python_timeout", "http_error"])
def test_capacity_stderr_is_sanitized_and_bound_to_its_own_call(tmp_path, monkeypatch, mode):
    endpoint = judge.MINIMAX_MESSAGES_URL + "/count_tokens"
    stderr = f"curl: {KEY}\n{endpoint}\n{OTHER_URL}\ncapacity diagnostic".encode()
    raw = b'{"error":{"message":"offline"}}' if mode == "http_error" else b'{"input_tokens":1000}'
    calls = fake(monkeypatch, raw=raw, stderr=stderr,
                 code=28 if mode == "curl_timeout" else 0,
                 timeout=mode == "python_timeout", status=503 if mode == "http_error" else 200)
    payload = {"model": judge.MINIMAX_MODEL, "system": "Synthetic only", "messages": [],
               "thinking": {"type": "adaptive"}, "max_tokens": 65536}
    process = {}

    def check():
        judge._check_minimax_capacity(tmp_path, payload, b"unchanged-generation-body",
                                     "https://api.minimax.cn/anthropic", KEY, 45, True, process)

    if mode == "success":
        check()
    else:
        with pytest.raises(JudgeUnmeasurable) as caught:
            check()
        assert KEY not in str(caught.value) and endpoint not in str(caught.value)
    assert len(calls) == 1
    record = json.loads((tmp_path / "capacity-check.json").read_bytes())
    assert record["request_sha256"] == hashlib.sha256(calls[0]["kwargs"]["input"]).hexdigest()
    assert record["generation_request_sha256"] == hashlib.sha256(b"unchanged-generation-body").hexdigest()
    assert (tmp_path / "capacity-response-wire.bin").read_bytes() == raw
    text = (tmp_path / "capacity-transport-stderr.txt").read_text()
    assert KEY not in text and endpoint not in text and OTHER_URL not in text
    assert "capacity diagnostic" in text
    assert KEY not in record.get("error", "") and endpoint not in record.get("error", "")


def test_600_second_policy_and_one_call_are_unchanged(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert command[command.index("--max-time") + 1] == "600"
        assert command[command.index("--connect-timeout") + 1] == "30"
        assert kwargs["timeout"] == 615 and kwargs["input"] == b"unchanged-request"
        Path(command[command.index("--output") + 1]).write_bytes(b"unchanged-response")
        return SimpleNamespace(returncode=0, stdout=FOOTER, stderr=b"")

    monkeypatch.setattr(judge.subprocess, "run", run)
    assert judge._curl_response(URL, b"unchanged-request", KEY, 600) == b"unchanged-response"
    assert len(calls) == 1


def test_redaction_is_limited_to_known_values_and_recognizable_urls():
    text = f"key={KEY} url={URL} HTTPS://OTHER.INVALID/path unrecognized-value"
    safe = judge._safe_transport_text(text, KEY, URL)
    assert KEY not in safe and URL not in safe and "OTHER.INVALID" not in safe
    assert "unrecognized-value" in safe

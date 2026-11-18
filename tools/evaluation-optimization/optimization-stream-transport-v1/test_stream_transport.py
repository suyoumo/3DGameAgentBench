"""Stream-transport tests for the deepseek_judge SSE fold (optimization-stream-transport-v1).

Run against the isolated patched actor copy:

    cd optimization-stream-transport-v1/actor-stream-copy
    actor-evidence-v61/.venv/bin/python -m pytest ../test_stream_transport.py -q

Coverage:
* SSE reassembly unit tests, with the fixture wire rebuilt from the REAL GLM
  anthropic-endpoint values recorded in diagnostic-absorb-exp/exp2-stream-probe.json
  (event census, final usage, stop reason, assistant text of the 1MB stream call).
* Stream-on behavior through invoke_deepseek_json with a mocked curl: command
  carries -N + Accept: text/event-stream, request body sets stream:true,
  provenance keeps the raw SSE wire while api-response.json stores the
  reassembled message, transport label gains "-stream".
* Fail-fast configuration errors and loud transport failures (no message_stop,
  error event, plain-JSON downgrade) -- never verdicts.
* ZERO-CHANGE comparison: with JUDGE_USE_STREAM unset, the patched module must
  produce byte-identical curl commands, request bodies and (masked) process
  records as the frozen actor-evidence-v61 module.
"""
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.deepseek_judge import (_curl_response, _parse_sse_events, _reassemble_sse_message,
                                         invoke_deepseek_json)
from app.services.judge_provenance import anthropic_response_text
from app.services.scoring import JudgeUnmeasurable

BASE_ACTOR = Path(__file__).resolve().parent.parent / "actor-evidence-v61"
GLM_BASE_URL = "https://open.bigmodel.cn/api/anthropic"
MODEL = "GLM-5.3-FlashX"

# Real values from diagnostic-absorb-exp exp2, 1MB stream call (call index 3):
# sse_event_types {"message_start":1,"ping":1,"content_block_start":2,
# "content_block_delta":72,"content_block_stop":2,"message_delta":1,
# "message_stop":1}, reassembled_usage and reassembled_text_head below.
EXP2_1MB_EVENT_CENSUS = {"message_start": 1, "ping": 1, "content_block_start": 2,
                         "content_block_delta": 72, "content_block_stop": 2,
                         "message_delta": 1, "message_stop": 1}
EXP2_1MB_FINAL_USAGE = {"input_tokens": 6, "output_tokens": 73,
                        "cache_read_input_tokens": 252416,
                        "server_tool_use": {"web_search_requests": 0},
                        "service_tier": "standard"}
EXP2_1MB_TEXT = '{"ok":true,"probe":"stream-transport","repeats":25}'
EXP2_1MB_STOP_REASON = "end_turn"


def _sse(event, obj=None):
    data = "" if obj is None else json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {data}\n\n".encode("utf-8")


def build_exp2_style_wire(*, thinking_pieces, text_pieces, line_endings=b"\n",
                          message_start_usage=None, final_usage=None,
                          include_message_stop=True):
    """Rebuild the exp2 wire shape with the recorded real census and values."""
    message_start_usage = {"input_tokens": 252416, "output_tokens": 1} if message_start_usage is None \
        else message_start_usage
    final_usage = EXP2_1MB_FINAL_USAGE if final_usage is None else final_usage
    parts = [
        _sse("message_start", {"message": {"id": "msg_exp2_1mb", "type": "message", "role": "assistant",
                                           "model": MODEL, "content": [], "stop_reason": None,
                                           "stop_sequence": None, "usage": message_start_usage}}),
        _sse("ping"),
        _sse("content_block_start", {"index": 0, "content_block": {"type": "thinking", "thinking": ""}}),
    ]
    parts += [_sse("content_block_delta", {"index": 0, "delta": {"type": "thinking_delta", "thinking": piece}})
              for piece in thinking_pieces]
    parts.append(_sse("content_block_stop", {"index": 0}))
    parts.append(_sse("content_block_start", {"index": 1, "content_block": {"type": "text", "text": ""}}))
    parts += [_sse("content_block_delta", {"index": 1, "delta": {"type": "text_delta", "text": piece}})
              for piece in text_pieces]
    parts.append(_sse("content_block_stop", {"index": 1}))
    parts.append(_sse("message_delta", {"delta": {"stop_reason": EXP2_1MB_STOP_REASON, "stop_sequence": None},
                                        "usage": final_usage}))
    if include_message_stop:
        parts.append(_sse("message_stop"))
    wire = b"".join(parts)
    if line_endings != b"\n":
        wire = wire.replace(b"\n", line_endings)
    return wire


def exp2_wire(total_deltas=72):
    """Split the recorded answer across exactly the recorded delta count."""
    thinking = [f"synthetic thinking step {i} of the exp2-shaped probe stream; " for i in range(total_deltas // 2)]
    text = [""] * (total_deltas // 2 - 1) + [EXP2_1MB_TEXT]
    return build_exp2_style_wire(thinking_pieces=thinking, text_pieces=text)


# ---------------------------------------------------------------- SSE parser

def test_sse_parser_ignores_ping_and_unknown_events_and_joins_data_lines():
    wire = (b"event: message_start\ndata: {\"message\": {\"id\": \"m1\"}}\n\n"
            b"event: ping\n\n"
            b": keep-alive comment\n\n"
            b"event: future_extension\n\n"
            b"event: message_stop\n")
    events = _parse_sse_events(wire)
    assert [name for name, _ in events] == ["message_start", "ping", "future_extension", "message_stop"]
    assert events[0][1] == {"message": {"id": "m1"}}
    assert events[1][1] is None


def test_sse_parser_normalizes_crlf_and_handles_split_data_lines():
    wire = b"event: message_start\r\ndata: {\"a\":\r\ndata: 1}\r\n\r\nevent: message_stop\r\n\r\n"
    events = _parse_sse_events(wire)
    assert events[0][0] == "message_start" and events[0][1] == {"a": 1}
    assert events[-1][0] == "message_stop"


# ------------------------------------------------------------- reassembly

def test_reassembly_rebuilds_isomorphic_message_from_exp2_wire():
    wire = exp2_wire()
    census = {}
    for name, _ in _parse_sse_events(wire):
        census[name] = census.get(name, 0) + 1
    assert census == EXP2_1MB_EVENT_CENSUS
    message = _reassemble_sse_message(wire)
    assert message["id"] == "msg_exp2_1mb"
    assert message["type"] == "message" and message["role"] == "assistant"
    assert message["model"] == MODEL
    assert [block["type"] for block in message["content"]] == ["thinking", "text"]
    assert anthropic_response_text(message) == EXP2_1MB_TEXT
    assert message["stop_reason"] == EXP2_1MB_STOP_REASON
    assert message["usage"] == EXP2_1MB_FINAL_USAGE  # message_delta usage accumulates over message_start


def test_reassembly_usage_merge_keeps_message_start_fields_absent_from_delta():
    wire = build_exp2_style_wire(
        thinking_pieces=["t"], text_pieces=["x"],
        message_start_usage={"input_tokens": 900, "cache_creation_input_tokens": 12},
        final_usage={"output_tokens": 5})
    message = _reassemble_sse_message(wire)
    assert message["usage"] == {"input_tokens": 900, "cache_creation_input_tokens": 12, "output_tokens": 5}


@pytest.mark.parametrize("wire,reason", [
    (b"", "before message_start"),
    (b"event: ping\n\n", "before message_start"),
    (build_exp2_style_wire(thinking_pieces=["t"], text_pieces=["x"], include_message_stop=False),
     "without message_stop"),
    (json.dumps({"id": "m", "type": "message", "role": "assistant", "content": []}).encode(),
     "before message_start"),  # server silently downgraded stream to plain JSON
])
def test_incomplete_or_downgraded_streams_are_loud_transport_failures(wire, reason):
    from app.services.deepseek_judge import _TransportFailure
    with pytest.raises(_TransportFailure, match=reason):
        _reassemble_sse_message(wire)


def test_midstream_error_event_is_a_transport_failure():
    wire = (_sse("message_start", {"message": {"id": "m", "type": "message", "role": "assistant",
                                               "model": MODEL, "content": [], "usage": {}}})
            + _sse("error", {"type": "overloaded_error", "message": "Internal temporary error"}))
    from app.services.deepseek_judge import _TransportFailure
    with pytest.raises(_TransportFailure, match="error event"):
        _reassemble_sse_message(wire)


def test_reassembly_crlf_wire_matches_lf_wire():
    lf = _reassemble_sse_message(build_exp2_style_wire(thinking_pieces=["a"], text_pieces=["b"]))
    crlf = _reassemble_sse_message(build_exp2_style_wire(thinking_pieces=["a"], text_pieces=["b"],
                                                         line_endings=b"\r\n"))
    assert lf == crlf


REAL_PARTIAL_WIRE = Path(__file__).resolve().parent / "fixtures" / "stream-partial.sse.bin"


def test_real_glm_truncated_stream_wire_is_a_loud_transport_failure():
    """The actual GLM wire captured when the gateway reset a live 10MB judgment
    stream (probe-v107-replay call B: message_start + ping + 3414 thinking
    deltas, then RST). The reassembler must fail loudly, never yield a verdict
    or a fabricated message."""
    from app.services.deepseek_judge import _TransportFailure
    assert REAL_PARTIAL_WIRE.is_file(), "real partial wire fixture missing"
    raw = REAL_PARTIAL_WIRE.read_bytes()
    census = {}
    for name, _ in _parse_sse_events(raw):
        census[name] = census.get(name, 0) + 1
    assert census["message_start"] == 1 and census["content_block_delta"] == 3414
    with pytest.raises(_TransportFailure, match="without message_stop"):
        _reassemble_sse_message(raw)


# ------------------------------------------------------- stream transport

@pytest.fixture
def glm_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "anthropic")
    monkeypatch.setenv("JUDGE_BASE_URL", GLM_BASE_URL)
    monkeypatch.setenv("JUDGE_API_KEY", "offline-glm-secret")
    monkeypatch.setenv("JUDGE_USE_CURL", "1")
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    return tmp_path


def fake_curl(stdout, monkeypatch, status_line="HTTP/2 200"):
    captured = {}

    def run(command, input, capture_output, timeout):
        captured["command"] = command
        captured["input"] = input
        captured["timeout"] = timeout
        Path(command[command.index("--dump-header") + 1]).write_text(status_line + "\n")
        return SimpleNamespace(returncode=0, stderr=b"", stdout=stdout)

    monkeypatch.setattr("subprocess.run", run)
    return captured


def test_stream_mode_curl_command_payload_and_provenance(glm_environment, monkeypatch):
    monkeypatch.setenv("JUDGE_USE_STREAM", "1")
    wire = exp2_wire()
    captured = fake_curl(wire + b"\n200", monkeypatch)
    result = invoke_deepseek_json(glm_environment, "Judge the frozen game", "judgment", MODEL, 600, [])
    assert result == {"ok": True, "probe": "stream-transport", "repeats": 25}
    # transport: curl gains -N right after -sS and the SSE Accept header
    command = captured["command"]
    assert command[0:2] == ["curl", "-sS"] and command[2] == "-N"
    assert command[command.index("-w") + 2:command.index("-w") + 4] == ["-H", "Accept: text/event-stream"]
    assert "offline-glm-secret" not in " ".join(command)
    assert captured["timeout"] == 600 + 15
    # request body: identical to the frozen non-stream payload except stream:true
    payload = json.loads(captured["input"])
    assert payload["stream"] is True and payload["max_tokens"] == 32768
    assert payload["output_config"] == {"effort": "high"}
    assert payload["thinking"] == {"type": "adaptive"}
    # provenance: raw SSE wire retained; api-response.json is the reassembled message
    assert (glm_environment / "judgment-response-wire.bin").read_bytes() == wire
    document = json.loads((glm_environment / "judgment-api-response.json").read_text())
    assert document["content"][1]["text"] == EXP2_1MB_TEXT
    assert document["usage"] == EXP2_1MB_FINAL_USAGE
    process = json.loads((glm_environment / "judgment-process.json").read_text())
    assert process["transport"].endswith("anthropic-messages-hard-timeout-stream")
    assert process["status"] == "completed"
    assert process["request_parameters"]["sent"]["stream"] is True
    assert process["usage"] == EXP2_1MB_FINAL_USAGE
    assert process["actual_model"] == MODEL
    assert (glm_environment / "judgment-raw-response.txt").read_text(encoding="utf-8") == EXP2_1MB_TEXT


def test_stream_mode_http_error_still_uses_the_json_error_path(glm_environment, monkeypatch):
    monkeypatch.setenv("JUDGE_USE_STREAM", "1")
    raw = b'{"type":"error","error":{"type":"rate_limit_error","message":"slow down"}}'
    fake_curl(raw + b"\n429", monkeypatch, status_line="HTTP/2 429")
    waits = []
    monkeypatch.setattr("app.services.deepseek_judge.time.sleep", waits.append)
    with pytest.raises(JudgeUnmeasurable) as error:
        invoke_deepseek_json(glm_environment, "Judge the frozen game", "judgment", MODEL, 600, [])
    assert error.value.kind == "rate_limit" and waits == [2.0]


def test_stream_mode_truncated_stream_is_service_failure_not_verdict(glm_environment, monkeypatch):
    monkeypatch.setenv("JUDGE_USE_STREAM", "1")
    wire = build_exp2_style_wire(thinking_pieces=["t"], text_pieces=["x"], include_message_stop=False)
    fake_curl(wire + b"\n200", monkeypatch)
    with pytest.raises(JudgeUnmeasurable) as error:
        invoke_deepseek_json(glm_environment, "Judge the frozen game", "judgment", MODEL, 600, [])
    assert error.value.kind == "service"
    process = json.loads((glm_environment / "judgment-process.json").read_text())
    assert process["status"] == "failed"
    assert (glm_environment / "judgment-response-wire.bin").read_bytes() == wire
    assert not list(glm_environment.rglob("accepted.json"))


@pytest.mark.parametrize("env", [
    {"JUDGE_USE_STREAM": "1"},  # JUDGE_USE_CURL missing
    {"JUDGE_USE_STREAM": "1", "JUDGE_API_PROTOCOL": "openai", "JUDGE_USE_CURL": "1"},
])
def test_stream_switch_misconfiguration_fails_fast_without_side_effects(glm_environment, monkeypatch, env):
    for key, value in env.items():
        if key == "JUDGE_USE_CURL":
            monkeypatch.setenv(key, value)
        elif key == "JUDGE_API_PROTOCOL":
            monkeypatch.setenv(key, value)
        else:
            monkeypatch.setenv(key, value)
    if "JUDGE_USE_CURL" not in env:
        monkeypatch.delenv("JUDGE_USE_CURL")
    with pytest.raises(ValueError, match="JUDGE_USE_STREAM=1 requires"):
        invoke_deepseek_json(glm_environment, "Judge the frozen game", "judgment", MODEL, 600, [])
    assert not (glm_environment / "invocations").exists()


def test_stream_flag_off_explicitly_restores_non_stream_body(glm_environment, monkeypatch):
    monkeypatch.setenv("JUDGE_USE_STREAM", "0")
    answer = {"id": "m", "type": "message", "role": "assistant", "model": MODEL,
              "content": [{"type": "text", "text": '{"ok":true}'}],
              "stop_reason": "end_turn", "usage": {"input_tokens": 3}}
    captured = fake_curl(json.dumps(answer).encode() + b"\n200", monkeypatch)
    assert invoke_deepseek_json(glm_environment, "Judge the frozen game", "judgment", MODEL, 600, []) == {"ok": True}
    assert json.loads(captured["input"])["stream"] is False
    assert "-N" not in captured["command"]
    assert "Accept: text/event-stream" not in captured["command"]


# --------------------------------------------------------- zero-change fold

VOLATILE = {"invocation_id", "invocation", "started_at", "finished_at", "duration_seconds"}


def _masked_process(work, name):
    record = json.loads((work / f"{name}-process.json").read_text())
    return {key: value for key, value in record.items() if key not in VOLATILE}


def _load_pristine_module():
    """Load the frozen actor-evidence-v61 deepseek_judge module for comparison."""
    for dependency in ("judge_provenance", "judge_request_parameters", "model_json_envelope", "scoring"):
        base = BASE_ACTOR / "app" / "services" / f"{dependency}.py"
        patched = Path(__file__).resolve().parent / "actor-stream-copy" / "app" / "services" / f"{dependency}.py"
        assert hashlib.sha256(base.read_bytes()).hexdigest() == hashlib.sha256(patched.read_bytes()).hexdigest(), \
            f"dependency {dependency} differs between the frozen base and the patched copy"
    spec = importlib.util.spec_from_file_location("pristine_deepseek_judge",
                                                  str(BASE_ACTOR / "app" / "services" / "deepseek_judge.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("use_curl", [True, False])
def test_stream_off_behavior_is_byte_identical_to_the_frozen_actor(monkeypatch, tmp_path, use_curl):
    pristine = _load_pristine_module()
    for key in list(__import__("os").environ):
        if key.startswith(("JUDGE_", "DEEPSEEK_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "anthropic")
    monkeypatch.setenv("JUDGE_BASE_URL", GLM_BASE_URL)
    monkeypatch.setenv("JUDGE_API_KEY", "offline-glm-secret")
    if use_curl:
        monkeypatch.setenv("JUDGE_USE_CURL", "1")
    answer = {"id": "m", "type": "message", "role": "assistant", "model": MODEL,
              "content": [{"type": "thinking", "thinking": "t"}, {"type": "text", "text": '{"ok":true}'}],
              "stop_reason": "end_turn", "usage": {"input_tokens": 3, "output_tokens": 4}}
    if use_curl:
        captured = {}

        def run(command, input, capture_output, timeout):
            captured.setdefault("calls", []).append((command, bytes(input)))
            Path(command[command.index("--dump-header") + 1]).write_text("HTTP/2 200\n")
            return SimpleNamespace(returncode=0, stderr=b"", stdout=json.dumps(answer).encode() + b"\n200")

        monkeypatch.setattr("subprocess.run", run)
    else:
        import urllib.request
        captured = {"calls": []}

        class Reply:
            def __init__(self, raw):
                self.raw = raw
                self.status, self.headers = 200, {}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                captured["calls"].append((None, None))
                return self.raw

        monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: Reply(
            json.dumps(answer).encode()))
    pristine_work, patched_work = tmp_path / "pristine", tmp_path / "patched"
    pristine_result = pristine.invoke_deepseek_json(pristine_work, "Judge the frozen game",
                                                    "judgment", MODEL, 600, [])
    patched_result = invoke_deepseek_json(patched_work, "Judge the frozen game",
                                          "judgment", MODEL, 600, [])
    assert pristine_result == patched_result == {"ok": True}
    assert len(captured["calls"]) == 2
    if use_curl:
        def normalize(command):
            masked = []
            for index, argument in enumerate(command):
                if command[index - 1] == "--dump-header" or argument.startswith("@/"):
                    argument = "<tempfile>"
                masked.append(argument)
            return masked
        first, second = captured["calls"]
        assert normalize(first[0]) == normalize(second[0])  # identical curl command (temp paths masked)
        assert first[1] == second[1]  # identical request body bytes
    assert next(pristine_work.glob("invocations/*/request.json")).read_bytes() == \
        next(patched_work.glob("invocations/*/request.json")).read_bytes()
    assert _masked_process(pristine_work, "judgment") == _masked_process(patched_work, "judgment")


def test_default_curl_command_matches_the_frozen_construction(glm_environment, monkeypatch):
    captured = fake_curl(b'{"model": "GLM-5.3-FlashX", "type": "message", "role": "assistant", "content": '
                         b'[{"type": "text", "text": "{}"}], "stop_reason": "end_turn"}\n200', monkeypatch)
    invoke_deepseek_json(glm_environment, "Judge the frozen game", "judgment", MODEL, 45, [])
    command = captured["command"]
    baseline = ["curl", "-sS", "--max-time", "45", "--connect-timeout", "30", "-X", "POST",
                GLM_BASE_URL + "/v1/messages",
                "-H", "Content-Type: application/json", "--data-binary", "@-", "-w", "\n%{http_code}"]
    assert command[:len(baseline)] == baseline
    tail = command[len(baseline):]
    assert tail[0] == "-H" and tail[1].startswith("@/")
    assert tail[2:4] == ["--dump-header", tail[3]] and len(tail) == 4
    assert captured["timeout"] == 45 + 15

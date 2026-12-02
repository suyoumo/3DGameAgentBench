"""Tests for opt-in external OpenAI/Anthropic SSE streaming and provenance verification."""
from __future__ import annotations

import io
import json
import pytest

from app.services import deepseek_judge
from app.services.judge_provenance import anthropic_stream_envelope, verify_invocation
from app.services.scoring import JudgeUnmeasurable


class _FakeSSEResponse:
    def __init__(self, raw: bytes, content_type: str = "text/event-stream; charset=utf-8"):
        self._buf = io.BytesIO(raw)
        self.status = 200
        self.headers = {"content-type": content_type}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def readline(self) -> bytes:
        return self._buf.readline()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _anthropic_sse(model: str, text_chunks: list[str], *, thinking_chunks: list[str] | None = None,
                   stop_reason: str = "end_turn") -> bytes:
    events = [
        ("message_start", {
            "type": "message_start",
            "message": {
                "id": "msg_01",
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": [],
                "usage": {"input_tokens": 120, "output_tokens": 1},
            },
        }),
    ]
    idx = 0
    if thinking_chunks:
        events.append(("content_block_start", {
            "type": "content_block_start",
            "index": idx,
            "content_block": {"type": "thinking", "thinking": ""},
        }))
        for tc in thinking_chunks:
            events.append(("content_block_delta", {
                "type": "content_block_delta",
                "index": idx,
                "delta": {"type": "thinking_delta", "thinking": tc},
            }))
        events.append(("content_block_stop", {"type": "content_block_stop", "index": idx}))
        idx += 1
    events.append(("content_block_start", {
        "type": "content_block_start",
        "index": idx,
        "content_block": {"type": "text", "text": ""},
    }))
    for chunk in text_chunks:
        events.append(("content_block_delta", {
            "type": "content_block_delta",
            "index": idx,
            "delta": {"type": "text_delta", "text": chunk},
        }))
    events.append(("content_block_stop", {"type": "content_block_stop", "index": idx}))
    events.append(("message_delta", {
        "type": "message_delta",
        "delta": {"stop_reason": stop_reason},
        "usage": {"output_tokens": 25},
    }))
    events.append(("message_stop", {"type": "message_stop"}))
    out = []
    for name, data in events:
        out.append(f"event: {name}\ndata: {json.dumps(data)}\n\n")
    return "".join(out).encode("utf-8")


def test_anthropic_stream_envelope_rebuilds_thinking_text_and_usage():
    wire = _anthropic_sse(
        "MiniMax-M3.1-Flash",
        ['{"status":', '"PASS"}'],
        thinking_chunks=["checking ", "gravity"],
    )
    env = anthropic_stream_envelope(wire)
    assert env["type"] == "message"
    assert env["role"] == "assistant"
    assert env["model"] == "MiniMax-M3.1-Flash"
    assert env["stop_reason"] == "end_turn"
    assert env["usage"] == {"input_tokens": 120, "output_tokens": 25}
    assert env["content"] == [
        {"type": "thinking", "thinking": "checking gravity"},
        {"type": "text", "text": '{"status":"PASS"}'},
    ]


def test_anthropic_stream_envelope_rejects_incomplete_stream():
    partial = b'event: message_start\ndata: {"type":"message_start","message":{"model":"glm-5.4"}}\n\n'
    with pytest.raises(ValueError, match="incomplete Anthropic"):
        anthropic_stream_envelope(partial)


def test_external_anthropic_sse_stream_passes_verify_invocation(tmp_path, monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", "secret-test-key")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://api.minimax.cn/anthropic")
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "anthropic")
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    monkeypatch.setenv("ARENA_JUDGE_STREAM", "1")

    wire = _anthropic_sse(
        "MiniMax-M3.1-Flash",
        ['{"verdict": ', '"PASS"}'],
        thinking_chunks=["step 1"],
    )
    seen_headers = {}
    seen_payload = {}

    def fake_urlopen(req, timeout=None):
        seen_headers.update(dict(req.header_items()))
        seen_payload.update(json.loads(req.data.decode("utf-8")))
        return _FakeSSEResponse(wire)

    monkeypatch.setattr(deepseek_judge.urllib.request, "urlopen", fake_urlopen)
    res = deepseek_judge.invoke_deepseek_json(
        tmp_path, "evaluate", "judge-stream", "MiniMax-M3.1-Flash", 30, [],
    )
    assert res == {"verdict": "PASS"}
    assert seen_payload["stream"] is True
    assert seen_headers.get("Accept") == "text/event-stream"
    verified = verify_invocation(tmp_path / res.invocation_path)
    assert verified["parsed"] == {"verdict": "PASS"}
    assert verified["process"]["usage"] == {"input_tokens": 120, "output_tokens": 25}


def test_external_anthropic_sse_stream_rejects_credential_echo(tmp_path, monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", "secret-echo-key-123")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://api.minimax.cn/anthropic")
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "anthropic")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    monkeypatch.setenv("ARENA_JUDGE_STREAM", "1")

    wire = _anthropic_sse("MiniMax-M3.1-Flash", ['{"leak": "secret-echo-key-123"}'])
    monkeypatch.setattr(deepseek_judge.urllib.request, "urlopen", lambda req, timeout=None: _FakeSSEResponse(wire))
    with pytest.raises(JudgeUnmeasurable, match="credential"):
        deepseek_judge.invoke_deepseek_json(
            tmp_path, "evaluate", "judge-leak", "MiniMax-M3.1-Flash", 30, [],
        )


def test_external_stream_disabled_by_default_and_when_curl_enabled(monkeypatch):
    monkeypatch.delenv("ARENA_JUDGE_STREAM", raising=False)
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    assert deepseek_judge.generation_request_parameters("step-5-preview")["stream"] is False

    monkeypatch.setenv("ARENA_JUDGE_STREAM", "1")
    monkeypatch.setenv("JUDGE_USE_CURL", "1")
    assert deepseek_judge.generation_request_parameters("step-5-preview")["stream"] is False

    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    assert deepseek_judge.generation_request_parameters("step-5-preview")["stream"] is True

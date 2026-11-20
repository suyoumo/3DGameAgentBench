import asyncio
import base64
import io
import json
from types import SimpleNamespace
import urllib.error

import pytest

from app.services.deepseek_judge import _request_url, generation_request_parameters, invoke_deepseek_json
from app.services.evaluation_identity import build_identity
from app.services.judge_provenance import (
    atomic_write_json, bind_accepted, record_host_validation, sha256, verify_accepted, verify_invocation,
)
from app.services.judge_request_parameters import generation_parameters
from app.services.scene_harness import invoke_json
from app.services.scoring import JudgeUnmeasurable


MODEL = "MiniMax-M3.1-Flash"
PROMPT = "Frozen evidence and original rubric"
ANSWER = {"verdict": "PASS", "evidence_snapshots": ["start"], "reasoning": "Seen"}


@pytest.fixture(autouse=True)
def isolated_anthropic_environment(monkeypatch):
    for key in ("JUDGE_REASONING_EFFORT", "JUDGE_DISABLE_THINKING", "JUDGE_MAX_OUTPUT_TOKENS",
                "JUDGE_TRANSPORT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "anthropic")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://api.minimax.cn/anthropic")
    monkeypatch.setenv("JUDGE_API_KEY", "offline-anthropic-secret")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")


def provider():
    text = json.dumps(ANSWER)
    return {"id": "msg_offline", "type": "message", "role": "assistant", "model": MODEL,
            "content": [{"type": "thinking", "thinking": '{"verdict":"FAIL"}', "signature": "opaque"},
                        {"type": "text", "text": text[:20]}, {"type": "text", "text": text[20:]}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 123, "output_tokens": 456, "cache_read_input_tokens": 17}}


def mock_response(monkeypatch, document):
    raw = json.dumps(document, ensure_ascii=False).encode()
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: io.BytesIO(raw))
    return raw


@pytest.mark.parametrize("message,request_id,kind,retryable", [
    ("已达到 Token Plan 用量上限：请升级 Token Plan 套餐或购买积分补充用量。 (2056)",
     "07425b76c6701fcbb43f3f21beb503a4", "quota", False),
    ("已达到 Token Plan 速率限制：请升级 Token Plan 套餐或切换为按量付费 API 使用。 (2062)",
     "07424eadc2c19bcce857642bb7057665", "rate_limit", True),
], ids=["quota-2056", "rate-2062"])
@pytest.mark.parametrize("escaped", [False, True])
@pytest.mark.parametrize("use_curl", [False, True])
def test_minimax_token_plan_native_429_receipts_distinguish_exhaustion_from_rate_limit(
        tmp_path, monkeypatch, message, request_id, kind, retryable, escaped, use_curl):
    # Retained native envelopes from the evaluation and its capacity probe.
    document = {"type": "error", "error": {"type": "rate_limit_error", "message": message},
                "request_id": request_id}
    raw = json.dumps(document, ensure_ascii=escaped, separators=(",", ":")).encode()
    waits = []
    monkeypatch.setenv("JUDGE_USE_CURL", "1" if use_curl else "0")
    monkeypatch.setattr("app.services.deepseek_judge.time.sleep", waits.append)

    def rejected(*args, **kwargs):
        raise urllib.error.HTTPError("https://api.minimax.cn/anthropic/v1/messages", 429, "limited",
                                     {"Retry-After": "60"}, io.BytesIO(raw))

    def curl(command, **kwargs):
        from pathlib import Path
        Path(command[command.index("--dump-header") + 1]).write_text("HTTP/2 429\nRetry-After: 60\n")
        Path(command[command.index("--output") + 1]).write_bytes(raw)
        marker = command[command.index("-w") + 1].split("\n")[1]
        return SimpleNamespace(returncode=0, stdout=f"\n{marker}\n429\n".encode(), stderr=b"")

    monkeypatch.setattr("urllib.request.urlopen", rejected)
    monkeypatch.setattr("subprocess.run", curl)
    with pytest.raises(JudgeUnmeasurable) as caught:
        invoke_deepseek_json(tmp_path, PROMPT, "judgment", MODEL, 30, [])
    assert caught.value.kind == kind and caught.value.retryable is retryable
    assert waits == ([60] if retryable else [])
    process = json.loads((tmp_path / "judgment-process.json").read_text())
    assert process["status"] == "failed" and process["http_status"] == 429
    assert process["error_kind"] == kind and process["retryable"] is retryable
    assert ("retry_delay_seconds" in process) is retryable
    invocation = tmp_path / process["invocation"]
    assert (invocation / "response-wire.bin").read_bytes() == raw
    assert json.loads((invocation / "api-response.json").read_text()) == document
    assert verify_invocation(invocation, require_completed=False)["parsed"] is None
    assert not list(tmp_path.rglob("accepted.json"))


def test_minimax_token_plan_exhaustion_stops_pool_after_one_request(tmp_path, monkeypatch):
    from scripts import run_artifact_validation as driver

    raw = json.dumps({"type": "error", "error": {"type": "rate_limit_error",
        "message": "已达到 Token Plan 用量上限：请升级 Token Plan 套餐或购买积分补充用量。 (2056)"}}).encode()
    calls = []

    def rejected(*args, **kwargs):
        calls.append(1)
        raise urllib.error.HTTPError("https://api.minimax.cn/anthropic/v1/messages", 429, "limited",
                                     {"Retry-After": "60"}, io.BytesIO(raw))

    async def invoke():
        return await asyncio.to_thread(invoke_deepseek_json, tmp_path, PROMPT, "build-1", MODEL, 30, [])

    monkeypatch.setattr("urllib.request.urlopen", rejected)
    monkeypatch.setattr("app.services.deepseek_judge.time.sleep",
                        lambda _: pytest.fail("Quota exhaustion must not wait for another retry"))
    monkeypatch.setattr(driver, "invoke_json", invoke)

    async def run():
        pool = driver.Pool(10, requests_per_minute=120)
        with pytest.raises(JudgeUnmeasurable) as caught:
            await pool.call()
        assert caught.value.kind == "quota" and not caught.value.retryable
        assert pool.stopped == "quota"
        with pytest.raises(driver.EvaluationInterrupted):
            await pool.call()
        assert calls == [1]

    asyncio.run(run())


@pytest.mark.parametrize("use_curl", [False, True])
def test_native_anthropic_request_response_and_provenance(tmp_path, monkeypatch, use_curl):
    monkeypatch.setenv("JUDGE_USE_CURL", "1" if use_curl else "0")
    images = []
    for suffix in ("png", "jpeg"):
        path = tmp_path / f"original.{suffix}"
        path.write_bytes(b"unchanged-native-image-" + suffix.encode())
        images.append(path)
    document = provider()
    raw = json.dumps(document, ensure_ascii=False).encode()
    captured = {}

    def urlopen(request, timeout):
        captured.update(url=request.full_url, payload=json.loads(request.data), timeout=timeout,
                        authorization=request.headers["Authorization"])
        return io.BytesIO(raw)

    def curl(command, input, **kwargs):
        from pathlib import Path
        captured.update(url=command[command.index("POST") + 1], payload=json.loads(input))
        assert "offline-anthropic-secret" not in " ".join(command)
        Path(command[command.index("--output") + 1]).write_bytes(raw)
        marker = command[command.index("-w") + 1].split("\n")[1]
        return SimpleNamespace(returncode=0, stdout=f"\n{marker}\n200\n".encode(), stderr=b"")

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    monkeypatch.setattr("subprocess.run", curl)
    result = invoke_deepseek_json(tmp_path, PROMPT, "judgment", MODEL, 180, images)
    assert result == ANSWER
    assert captured["url"] == "https://api.minimax.cn/anthropic/v1/messages"
    payload = captured["payload"]
    assert payload["model"] == MODEL and payload["system"]
    assert payload["max_tokens"] == 32768 and payload["stream"] is False
    assert payload["thinking"] == {"type": "adaptive"} and payload["output_config"] == {"effort": "max"}
    assert not {"temperature", "top_p", "top_k", "reasoning_effort", "response_format"} & payload.keys()
    assert len(payload["messages"]) == 1 and payload["messages"][0]["role"] == "user"
    content = payload["messages"][0]["content"]
    assert content[0] == {"type": "text", "text": PROMPT}
    for block, image, mime in zip(content[1:], images, ("image/png", "image/jpeg")):
        assert block["type"] == "image" and block["source"]["type"] == "base64"
        assert block["source"]["media_type"] == mime
        assert base64.b64decode(block["source"]["data"]) == image.read_bytes()
    if not use_curl:
        assert captured["authorization"] == "Bearer offline-anthropic-secret"
        assert captured["timeout"] == 180
    path = tmp_path / result.invocation_path
    verified = verify_invocation(path)
    process = verified["process"]
    assert verified["parsed"] == ANSWER
    assert process["api_protocol"] == "anthropic" and process["reasoning_effort"] == "max"
    assert process["transport"] == "anthropic-messages" + ("-hard-timeout" if use_curl else "")
    assert process["temperature"] is None and process["usage"] == document["usage"]
    assert process["request_parameters"] == generation_parameters(payload, source="api_request")
    assert (path / "response-wire.bin").read_bytes() == raw
    assert json.loads((path / "api-response.json").read_text()) == document
    assert (path / "raw-response.txt").read_text() == json.dumps(ANSWER)
    assert all(b"offline-anthropic-secret" not in file.read_bytes()
               for file in path.iterdir() if file.is_file())


def test_anthropic_accepted_receipt_is_bound_to_native_text_and_envelope(tmp_path, monkeypatch):
    mock_response(monkeypatch, provider())
    response = invoke_deepseek_json(tmp_path, PROMPT, "judgment", MODEL, 180, [])
    (tmp_path / "prompt.txt").write_text(PROMPT)
    normalized = dict(response, atom_id="A", coverage=None, judgment_completed=True)
    record_host_validation(tmp_path, response, True, normalized)
    accepted = bind_accepted(tmp_path, "judgment", response, {
        "result": normalized, "input_prompt_sha256": sha256(PROMPT.encode())})
    assert verify_accepted(tmp_path, accepted)["parsed"] == ANSWER
    path = tmp_path / response.invocation_path
    document = json.loads((path / "api-response.json").read_text())
    document["content"][0]["thinking"] = "Changed retained thinking"
    atomic_write_json(path / "api-response.json", document)
    with pytest.raises(ValueError, match="API envelope mismatch"):
        verify_accepted(tmp_path, accepted)


def test_key_split_between_native_text_blocks_does_not_reappear_in_answer(tmp_path, monkeypatch):
    document = provider()
    document["content"][1]["text"] = '{"echo":"offline-anthropic-'
    document["content"][2]["text"] = 'secret"}'
    raw = mock_response(monkeypatch, document)
    response = invoke_deepseek_json(tmp_path, PROMPT, "judgment", MODEL, 180, [])
    record = verify_invocation(tmp_path / response.invocation_path)
    assert record["parsed"] == response == {"echo": "[REDACTED]"}
    assert record["process"]["received_response_sha256"] == sha256(raw)
    assert all(b"offline-anthropic-secret" not in path.read_bytes()
               for path in tmp_path.rglob("*") if path.is_file())


def test_resume_recognizes_original_anthropic_truncation(tmp_path, monkeypatch):
    from scripts.run_full_task_evaluation import retained_truncation
    document = provider()
    document["stop_reason"] = "max_tokens"
    mock_response(monkeypatch, document)
    name = "judgment-0001-r1-a1"
    atomic_write_json(tmp_path / f"{name}-request.json", {"model": MODEL, "prompt": PROMPT})
    with pytest.raises(JudgeUnmeasurable) as caught:
        invoke_deepseek_json(tmp_path, PROMPT, name, MODEL, 180, [])
    assert caught.value.kind == "truncated"
    assert retained_truncation(tmp_path, name) is True
    # Detect changes before allowing a resumed caller to classify or reuse it.
    atomic_write_json(tmp_path / f"{name}-request.json", {"model": MODEL, "prompt": "Changed"})
    with pytest.raises(ValueError, match="bindings changed"):
        retained_truncation(tmp_path, name)


@pytest.mark.parametrize("failure", ["truncated", "thinking_only", "model_mismatch", "openai_envelope"])
def test_anthropic_failures_retain_wire_usage_without_creating_a_verdict(tmp_path, monkeypatch, failure):
    document = provider()
    if failure == "truncated":
        document["stop_reason"] = "max_tokens"
        document["content"] = document["content"][:1]
    elif failure == "thinking_only":
        document["content"] = document["content"][:1]
    elif failure == "model_mismatch":
        document["model"] = "another-model"
    else:
        document.pop("content")
        document.pop("type")
        document["choices"] = [{"message": {"content": json.dumps(ANSWER)}}]
    raw = mock_response(monkeypatch, document)
    # A malformed provider envelope is a transport failure, not an invalid answer.
    kinds = {"truncated": "truncated", "model_mismatch": "model_mismatch", "openai_envelope": "service"}
    expected = JudgeUnmeasurable if failure in kinds else ValueError
    with pytest.raises(expected) as error:
        invoke_deepseek_json(tmp_path, PROMPT, "judgment", MODEL, 180, [])
    if failure in kinds:
        assert error.value.kind == kinds[failure]
    path = next((tmp_path / "invocations").iterdir())
    verified = verify_invocation(path, require_completed=False)
    assert verified["parsed"] is None and verified["process"]["status"] == "failed"
    assert verified["process"]["usage"] == document["usage"]
    assert (path / "response-wire.bin").read_bytes() == raw
    assert not (path / "parsed.json").exists()
    assert not (path / "accepted.json").exists()


@pytest.mark.parametrize("tamper", ["protocol", "effort", "image"])
def test_anthropic_provenance_rejects_rehashed_request_drift(tmp_path, monkeypatch, tamper):
    mock_response(monkeypatch, provider())
    image = tmp_path / "frame.png"
    image.write_bytes(b"original-image")
    response = invoke_deepseek_json(tmp_path, PROMPT, "judgment", MODEL, 180, [image])
    path = tmp_path / response.invocation_path
    process = json.loads((path / "process.json").read_text())
    payload = json.loads((path / "request.json").read_text())
    if tamper == "protocol":
        process["api_protocol"] = "openai"
    elif tamper == "effort":
        payload["output_config"]["effort"] = "low"
    else:
        payload["messages"][0]["content"][1]["source"]["data"] = base64.b64encode(b"replaced").decode()
    raw = json.dumps(payload).encode()
    (path / "request.json").write_bytes(raw)
    process["request_sha256"] = sha256(raw)
    atomic_write_json(path / "process.json", process)
    with pytest.raises(ValueError, match="reasoning settings|request messages|parameter record|image hash"):
        verify_invocation(path)


def test_anthropic_protocol_and_effort_are_bound_to_run_identity(monkeypatch):
    config = {"judge_model": MODEL}
    identity = build_identity(config, b"{}", PROMPT, "code", {})
    assert identity["provider"]["api_protocol"] == "anthropic"
    assert identity["provider"]["request_parameters"]["sent"]["output_config"] == {"effort": "max"}
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    high = build_identity(config, b"{}", PROMPT, "code", {})
    assert high["identity_sha256"] != identity["identity_sha256"]
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    explicit_openai = build_identity(config, b"{}", PROMPT, "code", {})
    assert explicit_openai["identity_sha256"] != high["identity_sha256"]
    assert "api_protocol" not in explicit_openai["provider"]
    monkeypatch.delenv("JUDGE_API_PROTOCOL")
    assert build_identity(config, b"{}", PROMPT, "code", {}) == explicit_openai


@pytest.mark.parametrize("setting,value", [
    ("JUDGE_API_PROTOCOL", "unknown"), ("JUDGE_REASONING_EFFORT", "none"), ("JUDGE_DISABLE_THINKING", "1"),
])
def test_unsupported_anthropic_configuration_fails_before_transport(monkeypatch, setting, value):
    monkeypatch.setenv(setting, value)
    with pytest.raises(ValueError):
        generation_request_parameters(MODEL)


@pytest.mark.parametrize("suffix", ["", "/", "/v1", "/v1/", "/v1/messages", "/v1/messages/"])
def test_anthropic_endpoint_forms(suffix):
    assert _request_url("https://api.minimax.cn/anthropic" + suffix, "anthropic") == (
        "https://api.minimax.cn/anthropic/v1/messages")


def test_existing_generic_harness_dispatches_anthropic_without_cli(tmp_path, monkeypatch):
    (tmp_path / "request.json").write_text('{"entry":"index.html"}')
    mock_response(monkeypatch, provider())
    response = asyncio.run(invoke_json(tmp_path, PROMPT, "direct-authoring",
                                      "deepseek-api+" + MODEL, 180, data_only=True))
    assert response == ANSWER
    assert verify_invocation(tmp_path / response.invocation_path)["process"]["api_protocol"] == "anthropic"

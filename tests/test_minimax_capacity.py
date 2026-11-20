"""Offline capacity checks retain the complete input and never become judgments."""
import asyncio
import base64
import io
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import urllib.error

import pytest

from app.services import deepseek_judge as api
from app.services.judge_provenance import atomic_write_json, sha256, verify_invocation
from app.services.scene_harness import InvalidAttempt, invoke_json
from app.services.scoring import JudgeUnmeasurable


MODEL = "MiniMax-M3.1-Flash"
ENDPOINT = "https://api.minimax.cn/anthropic/v1/messages"
LARGE = "完整原始证据" * 160_000


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name in ("JUDGE_DISABLE_THINKING", "JUDGE_TRANSPORT", "JUDGE_RECORD_COMPRESSION_TOOL"):
        monkeypatch.delenv(name, raising=False)
    for name, value in {
        "JUDGE_API_PROTOCOL": "anthropic", "JUDGE_BASE_URL": "https://api.minimax.cn/anthropic",
        "JUDGE_API_KEY": "offline-capacity-key", "JUDGE_USE_CURL": "0",
        "JUDGE_REASONING_EFFORT": "high", "JUDGE_MAX_OUTPUT_TOKENS": "32768",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: pytest.fail("Unexpected network"))
    monkeypatch.setattr(api, "_capacity_urlopen", lambda *a, **k: pytest.fail("Unexpected capacity network"))
    monkeypatch.setattr("subprocess.run", lambda *a, **k: pytest.fail("Unexpected subprocess"))


def generation(model=MODEL, answer=None):
    return {"type": "message", "role": "assistant", "model": model,
            "content": [{"type": "text", "text": json.dumps(answer or {"valid": True})}],
            "stop_reason": "end_turn", "usage": {"input_tokens": 123, "output_tokens": 10}}


def install_transport(monkeypatch, count=None, *, use_curl=False, answer=None):
    calls = []
    if count is None:
        count = {"input_tokens": 336647}

    def handle(url, body):
        payload = json.loads(body)
        calls.append((url, payload, body))
        if url.endswith("/count_tokens"):
            if isinstance(count, Exception):
                raise count
            raw = count if isinstance(count, bytes) else json.dumps(count).encode()
        else:
            raw = json.dumps(generation(payload["model"], answer)).encode()
        return raw

    def urlopen(request, timeout):
        assert request.method == "POST"
        return io.BytesIO(handle(request.full_url, request.data))

    def curl(command, input, **kwargs):
        assert "offline-capacity-key" not in " ".join(command)
        url = command[command.index("POST") + 1]
        try:
            raw, status = handle(url, input), 200
        except urllib.error.HTTPError as error:
            raw, status = error.read(), error.code
            Path(command[command.index("--dump-header") + 1]).write_text(
                f"HTTP/2 {status}\nRetry-After: 0\n")
        Path(command[command.index("--output") + 1]).write_bytes(raw)
        marker = command[command.index("-w") + 1].split("\n")[1]
        return SimpleNamespace(returncode=0, stdout=f"\n{marker}\n{status:03d}\n".encode(), stderr=b"")

    monkeypatch.setenv("JUDGE_USE_CURL", "1" if use_curl else "0")
    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    monkeypatch.setattr(api, "_capacity_urlopen", urlopen)
    monkeypatch.setattr("subprocess.run", curl)
    return calls


@pytest.mark.parametrize("use_curl", [False, True])
def test_count_precedes_generation_with_exact_native_inputs_and_separate_provenance(
        tmp_path, monkeypatch, use_curl):
    image = tmp_path / "original.jpeg"
    image.write_bytes(b"all-original-image-bytes\x00\xff")
    calls = install_transport(monkeypatch, use_curl=use_curl)
    result = api.invoke_deepseek_json(tmp_path, LARGE, "judgment", MODEL, 30, [image])
    assert [call[0] for call in calls] == [ENDPOINT + "/count_tokens", ENDPOINT]
    counted, generated = calls[0][1], calls[1][1]
    assert counted == {key: generated[key] for key in ("model", "system", "messages", "thinking")}
    assert counted["messages"][0]["content"][0]["text"] == LARGE
    assert base64.b64decode(counted["messages"][0]["content"][1]["source"]["data"]) == image.read_bytes()
    invocation = tmp_path / result.invocation_path
    process = verify_invocation(invocation)["process"]
    capacity = json.loads((invocation / "capacity-check.json").read_text())
    assert capacity == process["capacity_check"]
    assert capacity["purpose"] == "capacity_only_not_judgment"
    assert capacity["status"] == "passed" and capacity["input_tokens"] == 336647
    assert capacity["output_reserve_tokens"] == 65536
    assert capacity["endpoint"] == ENDPOINT + "/count_tokens" and capacity["model"] == MODEL
    assert capacity["generation_request_sha256"] == process["request_sha256"]
    assert capacity["request_sha256"] == sha256(calls[0][2])
    assert capacity["response_sha256"] == sha256((invocation / "capacity-response-wire.bin").read_bytes())
    assert capacity["duration_seconds"] >= 0
    assert (invocation / "capacity-request.json").read_bytes() == calls[0][2]
    assert json.loads((invocation / "response-wire.bin").read_bytes()) == generation()
    assert len(list((tmp_path / "invocations").iterdir())) == 1
    assert not list(tmp_path.glob("judgment-capacity*"))
    assert all(b"offline-capacity-key" not in path.read_bytes()
               for path in invocation.iterdir() if path.is_file())


@pytest.mark.parametrize("budget,tokens,allowed", [
    (32768, 934464, True), (32768, 934465, False),
    (65536, 934464, True), (100000, 900000, True), (100000, 900001, False),
])
def test_capacity_reserves_at_least_64k_and_honors_larger_output_budgets(
        tmp_path, monkeypatch, budget, tokens, allowed):
    calls = install_transport(monkeypatch, {"input_tokens": tokens})
    with api.output_token_budget(budget):
        if allowed:
            api.invoke_deepseek_json(tmp_path, LARGE, "judgment", MODEL, 30, [])
        else:
            with pytest.raises(JudgeUnmeasurable) as caught:
                api.invoke_deepseek_json(tmp_path, LARGE, "judgment", MODEL, 30, [])
            assert caught.value.kind == "capacity" and not caught.value.retryable
    assert len(calls) == (2 if allowed else 1)
    invocation, = (tmp_path / "invocations").iterdir()
    checked = verify_invocation(invocation, require_completed=allowed)
    assert (checked["parsed"] is not None) == allowed
    assert (invocation / "response-wire.bin").exists() == allowed


@pytest.mark.parametrize("response", [
    b"bad JSON", {}, {"input_tokens": True}, {"input_tokens": 0},
    {"input_tokens": -1}, {"input_tokens": "123"},
    {"input_tokens": 123, "model": "another-model"}, TimeoutError("count timed out"),
])
def test_invalid_count_never_generates_or_fabricates_a_verdict(tmp_path, monkeypatch, response):
    calls = install_transport(monkeypatch, response)
    with pytest.raises(JudgeUnmeasurable):
        api.invoke_deepseek_json(tmp_path, LARGE, "judgment", MODEL, 30, [])
    assert len(calls) == 1 and calls[0][0].endswith("/count_tokens")
    invocation, = (tmp_path / "invocations").iterdir()
    checked = verify_invocation(invocation, require_completed=False)
    assert checked["parsed"] is None and checked["process"]["status"] == "failed"
    assert not (invocation / "response-wire.bin").exists()
    assert not (invocation / "parsed.json").exists()
    assert not (invocation / "accepted.json").exists()


@pytest.mark.parametrize("use_curl", [False, True])
@pytest.mark.parametrize("status,message,kind,retryable", [
    (401, "invalid API key", "auth", False),
    (429, "已达到 Token Plan 用量上限 (2056)", "quota", False),
    (429, "已达到 Token Plan 速率限制 (2062)", "rate_limit", True),
])
def test_count_preserves_auth_quota_and_shared_rate_limit_classification(
        tmp_path, monkeypatch, use_curl, status, message, kind, retryable):
    raw = json.dumps({"type": "error", "error": {"type": "rate_limit_error", "message": message}}).encode()
    error = urllib.error.HTTPError(ENDPOINT + "/count_tokens", status, "rejected",
                                   {"Retry-After": "0"}, io.BytesIO(raw))
    calls = install_transport(monkeypatch, error, use_curl=use_curl)
    notified = []
    observer = api._RATE_LIMIT_OBSERVER.set(lambda: notified.append(True))
    try:
        with pytest.raises(JudgeUnmeasurable) as caught:
            api.invoke_deepseek_json(tmp_path, LARGE, "judgment", MODEL, 30, [])
    finally:
        api._RATE_LIMIT_OBSERVER.reset(observer)
    assert caught.value.kind == kind and caught.value.retryable is retryable
    assert notified == ([True] if kind == "rate_limit" else [])
    assert len(calls) == 1
    invocation, = (tmp_path / "invocations").iterdir()
    process = verify_invocation(invocation, require_completed=False)["process"]
    assert process["error_kind"] == kind and process["retryable"] == retryable
    assert (invocation / "capacity-response-wire.bin").read_bytes() == raw
    assert not (invocation / "response-wire.bin").exists()


@pytest.mark.parametrize("use_curl", [False, True])
def test_count_scrubs_an_echoed_api_key_and_keeps_the_received_hash(tmp_path, monkeypatch, use_curl):
    raw = json.dumps({"type": "error", "error": {
        "type": "authentication_error", "message": "invalid API key offline-capacity-key"}}).encode()
    error = urllib.error.HTTPError(ENDPOINT + "/count_tokens", 401, "rejected", {}, io.BytesIO(raw))
    install_transport(monkeypatch, error, use_curl=use_curl)
    with pytest.raises(JudgeUnmeasurable) as caught:
        api.invoke_deepseek_json(tmp_path, LARGE, "judgment", MODEL, 30, [])
    assert caught.value.kind == "auth"
    invocation, = (tmp_path / "invocations").iterdir()
    record = verify_invocation(invocation, require_completed=False)["process"]["capacity_check"]
    stored = (invocation / "capacity-response-wire.bin").read_bytes()
    assert stored == raw.replace(b"offline-capacity-key", b"[REDACTED]")
    assert record["response_sha256"] == sha256(stored) and record["received_response_sha256"] == sha256(raw)
    assert not any(b"offline-capacity-key" in path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())


def test_count_http_200_quota_error_is_not_downgraded_to_retryable_service(tmp_path, monkeypatch):
    calls = install_transport(monkeypatch, {"error": {"message": "已达到 Token Plan 用量上限 (2056)"}})
    with pytest.raises(JudgeUnmeasurable) as caught:
        api.invoke_deepseek_json(tmp_path, LARGE, "judgment", MODEL, 30, [])
    assert caught.value.kind == "quota" and not caught.value.retryable and len(calls) == 1


@pytest.mark.parametrize("model,kind", [(None, "service"), (" ", "service"), ([], "service"),
                                        ("another-model", "model_mismatch")])
def test_count_only_pauses_for_an_explicit_other_model(tmp_path, monkeypatch, model, kind):
    calls = install_transport(monkeypatch, {"input_tokens": 10, "model": model})
    with pytest.raises(JudgeUnmeasurable) as caught:
        api.invoke_deepseek_json(tmp_path, LARGE, "judgment", MODEL, 30, [])
    assert len(calls) == 1
    assert caught.value.kind == kind and caught.value.retryable is (kind == "service")


def test_count_redacts_decoded_body_and_allowlisted_response_header(tmp_path, monkeypatch):
    raw = br'{"error":{"message":"invalid API key \u006fffline-capacity-key"}}'
    install_transport(monkeypatch, urllib.error.HTTPError(
        ENDPOINT, 401, "denied", {"Request-ID": "offline-capacity-key"}, io.BytesIO(raw)))
    with pytest.raises(JudgeUnmeasurable) as caught:
        api.invoke_deepseek_json(tmp_path, LARGE, "judgment", MODEL, 30, [])
    assert caught.value.kind == "auth"
    invocation, = (tmp_path / "invocations").iterdir()
    record = verify_invocation(invocation, require_completed=False)["process"]["capacity_check"]
    assert record["response_headers"] == {"request-id": "[REDACTED]"}
    assert record["received_response_sha256"] == sha256(raw)
    stored = (invocation / "capacity-response-wire.bin").read_bytes()
    assert json.loads(stored)["error"]["message"] == "invalid API key [REDACTED]"
    assert record["response_sha256"] == sha256(stored)
    assert all(b"offline-capacity-key" not in p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())


def test_capacity_redirect_rejected_with_original_response_retained():
    request = api.urllib.request.Request(ENDPOINT + "/count_tokens", data=b"complete", method="POST")
    response = io.BytesIO(b"redirect diagnostic")
    with pytest.raises(urllib.error.HTTPError) as caught:
        api._CapacityNoRedirect().redirect_request(
            request, response, 302, "redirect", {}, "https://elsewhere.example/count_tokens")
    assert caught.value.read() == b"redirect diagnostic"
    assert caught.value.url == ENDPOINT + "/count_tokens"


@pytest.mark.parametrize("base,protocol,model", [
    ("https://api.minimax.io/anthropic", "anthropic", MODEL),
    ("https://api.minimax.cn/anthropic-proxy", "anthropic", MODEL),
    ("https://api.minimax.cn.attacker.example/anthropic", "anthropic", MODEL),
    ("https://api.minimax.cn/anthropic", "anthropic", "MiniMax-M3.1"),
    ("https://api.minimax.cn/anthropic", "openai", MODEL),
])
def test_other_provider_or_model_retains_scene_character_rejection(tmp_path, monkeypatch, base, protocol, model):
    monkeypatch.setenv("JUDGE_BASE_URL", base)
    monkeypatch.setenv("JUDGE_API_PROTOCOL", protocol)
    (tmp_path / "request.json").write_text(json.dumps({"context": LARGE}))
    with pytest.raises(InvalidAttempt, match="character budget"):
        asyncio.run(invoke_json(tmp_path, "Judge", "direct-authoring", "deepseek-api+" + model, 30, data_only=True))
    assert not (tmp_path / "invocations").exists()


@pytest.mark.parametrize("prompt", ["small complete prompt", "x" * 950_000])
def test_small_requests_keep_one_generation_and_no_count(tmp_path, monkeypatch, prompt):
    calls = install_transport(monkeypatch)
    result = api.invoke_deepseek_json(tmp_path, prompt, "judgment", MODEL, 30, [])
    assert [call[0] for call in calls] == [ENDPOINT]
    invocation = tmp_path / result.invocation_path
    assert "capacity_check" not in verify_invocation(invocation)["process"]
    assert not list(invocation.glob("capacity-*"))


@pytest.mark.parametrize("kind", ["image", "body"])
def test_transport_byte_limits_reject_before_any_remote_call(tmp_path, monkeypatch, kind):
    image = tmp_path / "image.png"
    image.write_bytes(b"x" * (10_000_001 if kind == "image" else 1))
    if kind == "body":
        monkeypatch.setattr(api, "MINIMAX_MAX_BODY_BYTES", 100)
    with pytest.raises(JudgeUnmeasurable) as caught:
        api.invoke_deepseek_json(tmp_path, "small", "judgment", MODEL, 30, [image])
    assert caught.value.kind == "capacity" and not caught.value.retryable


@pytest.mark.parametrize("tamper", ["request", "wire", "endpoint", "reserve", "decision", "input_rehashed"])
def test_capacity_provenance_rejects_tampering(tmp_path, monkeypatch, tamper):
    install_transport(monkeypatch)
    result = api.invoke_deepseek_json(tmp_path, LARGE, "judgment", MODEL, 30, [])
    path = tmp_path / result.invocation_path
    process = json.loads((path / "process.json").read_text())
    capacity = process["capacity_check"]
    if tamper in {"request", "input_rehashed"}:
        payload = json.loads((path / "capacity-request.json").read_text())
        payload["messages"][0]["content"][0]["text"] = "replacement"
        raw = json.dumps(payload).encode()
        (path / "capacity-request.json").write_bytes(raw)
        if tamper == "input_rehashed":
            capacity["request_sha256"] = sha256(raw)
    elif tamper == "wire":
        (path / "capacity-response-wire.bin").write_bytes(b'{"input_tokens":1}')
    elif tamper == "endpoint":
        capacity["endpoint"] = "https://proxy.invalid/count_tokens"
    elif tamper == "reserve":
        capacity["output_reserve_tokens"] = 1
    else:
        capacity["status"] = "exceeded"
    atomic_write_json(path / "capacity-check.json", capacity)
    atomic_write_json(path / "process.json", process)
    with pytest.raises(ValueError, match="capacity"):
        verify_invocation(path)


def scene(tmp_path, *, atomic=False, image_count=0):
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>original</html>")
    (tmp_path / "screenshots").mkdir()
    events = []
    for index in range(image_count):
        filename = f"screenshots/{index:02d}.png"
        (tmp_path / filename).write_bytes(f"original-{index}".encode())
        events.append({"screenshot": filename, "state": {"visible": True}, "t_ms": index})
    plan = {"insertions": [], "unplannable": [], "scenarios": [
        {"id": "s", "atomic_checks": [{"atom_id": "a", "case_id": "default"}]}]}
    for name, value in {
        "request": {"entry": "index.html", "rubric_specification": {"frozen": "contract"}},
        "plan": plan, "runtime": [{"id": "s", "events": events, "complete_observation": LARGE}],
    }.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(value))


@pytest.mark.parametrize("atomic", [False, True])
def test_indivisible_batch_or_atom_reaches_count_with_complete_scope(tmp_path, monkeypatch, atomic):
    scene(tmp_path, atomic=atomic, image_count=2)
    originals = {p: p.read_bytes() for p in tmp_path.glob("*.json")}
    calls = install_transport(monkeypatch, answer={"valid": True, "scenarios": [{"id": "s", "checks": []}]})
    kwargs = {"scenario_ids": ["s"], "atomic_scope": ("a", "default")} if atomic else {}
    result = asyncio.run(invoke_json(tmp_path, "Judge", "judgment", "deepseek-api+" + MODEL, 30, **kwargs))
    assert result["valid"] is True
    assert [call[0] for call in calls] == [ENDPOINT + "/count_tokens", ENDPOINT]
    content = calls[0][1]["messages"][0]["content"]
    assert LARGE in content[0]["text"]
    assert len(content) == 3
    assert ('"judgment_atomic_scope"' in content[0]["text"]) == atomic
    assert all(path.read_bytes() == before for path, before in originals.items())


def test_single_scene_rejects_65_images_without_count(tmp_path, monkeypatch):
    scene(tmp_path, image_count=65)
    with pytest.raises(InvalidAttempt, match="image budget"):
        asyncio.run(invoke_json(tmp_path, "Judge", "judgment", "deepseek-api+" + MODEL, 30))


def test_count_and_generation_share_the_existing_executor_slot(tmp_path, monkeypatch):
    lock = threading.Lock()
    calls = []
    active = peak = 0

    def urlopen(request, timeout):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            calls.append((threading.get_ident(), request.full_url))
        time.sleep(0.005)
        with lock:
            active -= 1
        document = {"input_tokens": 123} if request.full_url.endswith("/count_tokens") else generation()
        return io.BytesIO(json.dumps(document).encode())

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    monkeypatch.setattr(api, "_capacity_urlopen", urlopen)

    async def run():
        with api.judge_api_executor(1):
            return await asyncio.gather(*(api.run_judge_api(api.invoke_deepseek_json, tmp_path / str(i),
                LARGE, "judgment", MODEL, 30, []) for i in range(2)))

    asyncio.run(run())
    assert peak == 1 and len({thread for thread, _ in calls}) == 1
    assert [url for _, url in calls] == [ENDPOINT + "/count_tokens", ENDPOINT] * 2

import asyncio
import io
import json
import os
import urllib.error

import pytest

from app.services.deepseek_judge import invoke_deepseek_json
from app.services.evidence_contract import canonical_hash, judge_identity
from app.services.scene_harness import invoke_json
from app.services.scoring import JudgeUnmeasurable
from scripts.acceptance_report import contract_integrity


@pytest.fixture(autouse=True)
def isolated_provider_environment(monkeypatch):
    # Batch-entry tests configure their own process environment. These wire
    # fixtures must still select their mocked transport regardless of test order.
    for key in list(os.environ):
        if key.startswith(("JUDGE_", "DEEPSEEK_")):
            monkeypatch.delenv(key)


class Response:
    def __init__(self, value):
        self.raw = json.dumps(value).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self):
        return self.raw


def test_deepseek_json_call_is_pinned_and_does_not_archive_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-secret")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    image = tmp_path / "frame.png"
    image.write_bytes(b"png-data")
    captured = {}

    def call(request, timeout):
        captured["payload"] = json.loads(request.data)
        captured["authorization"] = request.headers["Authorization"]
        captured["timeout"] = timeout
        return Response({"model": "deepseek-flash", "choices": [{"message": {"content": '{"ok":true}'}}],
                         "usage": {"total_tokens": 12}})

    monkeypatch.setattr("urllib.request.urlopen", call)
    result = invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "deepseek-flash", 30, [image])
    assert result == {"ok": True}
    assert captured["payload"]["temperature"] == 0
    assert captured["payload"]["response_format"] == {"type": "json_object"}
    assert captured["payload"]["max_tokens"] == 8192
    assert "reasoning_effort" not in captured["payload"]
    assert captured["payload"]["thinking"] == {"type": "disabled"}
    assert captured["payload"]["messages"][0]["role"] == "system"
    assert captured["payload"]["messages"][1]["content"][1]["type"] == "image_url"
    assert captured["authorization"] == "Bearer test-secret"
    assert captured["timeout"] == 30
    process = json.loads((tmp_path / "judgment-process.json").read_text())
    assert process["status"] == "completed"
    assert process["actual_model"] == "deepseek-flash"
    assert process["usage"] == {"total_tokens": 12}
    assert all("test-secret" not in path.read_text(errors="replace") for path in tmp_path.iterdir() if path.is_file())


def test_deepseek_actual_model_mismatch_is_not_silent(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-secret")
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: Response(
        {"model": "another-model", "choices": [{"message": {"content": "{}"}}]}))
    with pytest.raises(JudgeUnmeasurable) as error:
        invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "deepseek-flash", 30, [])
    assert error.value.kind == "model_mismatch"
    # Every later call returns the same model, so retrying only spends the budget.
    assert not error.value.retryable
    assert json.loads((tmp_path / "judgment-process.json").read_text())["retryable"] is False


@pytest.mark.parametrize("body,kind", [
    ({"error": {"message": "insufficient balance"}}, "quota"),
    ({"error": {"message": "upstream error"}}, "service"),
    ({"error": {"code": 500}, "usage": {"total_tokens": 3}}, "service"),
])
def test_http_200_error_body_is_classified_before_the_model_check(tmp_path, monkeypatch, body, kind):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-secret")
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: Response(body))
    with pytest.raises(JudgeUnmeasurable) as error:
        invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "deepseek-flash", 30, [])
    assert error.value.kind == kind
    process = json.loads((tmp_path / "judgment-process.json").read_text())
    assert process["status"] == "failed" and process["http_status"] == 200
    assert process["error_kind"] == kind and process["actual_model"] is None
    assert process["usage"] == body.get("usage")


def test_empty_deepseek_content_preserves_raw_response_and_finish_reason(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-secret")
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: Response({
        "model": "deepseek-flash", "choices": [{"finish_reason": "stop", "message": {"content": ""}}],
        "usage": {"total_tokens": 100}}))
    with pytest.raises(ValueError, match="finish_reason='stop'"):
        invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "deepseek-flash", 30, [])
    saved = json.loads((tmp_path / "judgment-api-response.json").read_text())
    assert saved["choices"][0]["finish_reason"] == "stop"
    process = json.loads((tmp_path / "judgment-process.json").read_text())
    assert process["status"] == "failed" and process["usage"] == {"total_tokens": 100}


def test_deepseek_transport_failure_is_service_error_not_game_verdict(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-secret")

    def fail(*args, **kwargs):
        raise urllib.error.URLError("temporary TLS EOF")

    monkeypatch.setattr("urllib.request.urlopen", fail)
    with pytest.raises(JudgeUnmeasurable) as error:
        invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "deepseek-flash", 30, [])
    assert error.value.kind == "service"
    process = json.loads((tmp_path / "judgment-process.json").read_text())
    assert process["status"] == "failed" and "TLS EOF" in process["error"]


def test_deepseek_http_auth_failure_is_not_a_game_verdict(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-secret")

    def deny(*args, **kwargs):
        raise urllib.error.HTTPError("https://api.deepseek.com/chat/completions", 401, "denied", {},
                                     io.BytesIO(b'{"error":{"message":"authentication failed"}}'))

    monkeypatch.setattr("urllib.request.urlopen", deny)
    with pytest.raises(JudgeUnmeasurable) as error:
        invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "deepseek-flash", 30, [])
    assert error.value.kind == "auth"
    assert json.loads((tmp_path / "judgment-process.json").read_text())["status"] == "failed"


@pytest.mark.parametrize("status,body,kind", [
    (400, b'{"error":{"message":"Invalid parameter: response_format"}}', "request_rejected"),
    (404, b"<html>Not Found</html>", "request_rejected"),
    (413, b'{"error":"payload too large"}', "request_rejected"),
    (422, b'{"detail":"unprocessable"}', "request_rejected"),
    (408, b"request timeout", "service"),
    (409, b'{"error":"conflict"}', "service"),
])
def test_unmatched_client_errors_are_classified_explicitly(tmp_path, monkeypatch, status, body, kind):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-secret")

    def rejected(*args, **kwargs):
        raise urllib.error.HTTPError("https://api.deepseek.com/chat/completions", status, "rejected", {},
                                     io.BytesIO(body))

    monkeypatch.setattr("urllib.request.urlopen", rejected)
    with pytest.raises(JudgeUnmeasurable) as error:
        invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "deepseek-flash", 30, [])
    # Resending an identical request the endpoint rejected cannot succeed.
    assert error.value.kind == kind and error.value.retryable is (kind == "service")
    process = json.loads((tmp_path / "judgment-process.json").read_text())
    assert process["error_kind"] == kind and process["retryable"] is (kind == "service")


@pytest.mark.parametrize("raw", [
    json.dumps({"model": "deepseek-flash", "usage": {"total_tokens": 1}}).encode(),
    json.dumps({"model": "deepseek-flash", "choices": []}).encode(),
    json.dumps({"model": "deepseek-flash", "choices": [{"message": "text"}]}).encode(),
    b"", b"{}", b'{"error":{}}', b'{"model":null}', b'{"model":"  "}', b'{"model":["other"]}',
    b"[]", b"<html>gateway ok</html>",
])
def test_malformed_2xx_envelope_is_a_retryable_transport_failure(tmp_path, monkeypatch, raw):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-secret")
    response = Response(None)
    response.raw = raw
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: response)
    with pytest.raises(JudgeUnmeasurable) as error:
        invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "deepseek-flash", 30, [])
    assert error.value.kind == "service" and error.value.retryable
    process = json.loads((tmp_path / "judgment-process.json").read_text())
    assert process["status"] == "failed" and process["error_kind"] == "service"
    assert (tmp_path / process["invocation"] / "response-wire.bin").read_bytes() == raw


@pytest.mark.parametrize("status", [401, 200])
def test_echoed_api_key_is_scrubbed_from_retained_wire_bytes(tmp_path, monkeypatch, status):
    import hashlib
    from app.services.judge_provenance import verify_invocation

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-echoed-secret")
    body = ({"error": {"message": "Incorrect API key provided: sk-echoed-secret"}} if status == 401 else
            {"model": "deepseek-flash", "choices": [{"message": {"content": '{"ok":true}'}}],
             "debug": "Authorization: Bearer sk-echoed-secret"})
    raw = json.dumps(body).encode()

    def reply(request, timeout):
        if status == 401:
            raise urllib.error.HTTPError(request.full_url, 401, "denied", {}, io.BytesIO(raw))
        response = Response(None)
        response.raw = raw
        return response

    monkeypatch.setattr("urllib.request.urlopen", reply)
    if status == 401:
        with pytest.raises(JudgeUnmeasurable) as error:
            invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "deepseek-flash", 30, [])
        assert error.value.kind == "auth"
    else:
        assert invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "deepseek-flash", 30, []) == {"ok": True}
    invocation, = (tmp_path / "invocations").iterdir()
    process = verify_invocation(invocation, require_completed=status == 200)["process"]
    stored = (invocation / "response-wire.bin").read_bytes()
    assert stored == raw.replace(b"sk-echoed-secret", b"[REDACTED]")
    assert process["response_sha256"] == hashlib.sha256(stored).hexdigest()
    assert process["received_response_sha256"] == hashlib.sha256(raw).hexdigest()
    assert process["response_redaction"] == "api_key"
    assert not any(b"sk-echoed-secret" in path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-32"])
@pytest.mark.parametrize("status", [200, 403])
def test_decoded_key_never_reaches_response_artifacts_or_headers(tmp_path, monkeypatch, encoding, status):
    from app.services.judge_provenance import sha256, verify_invocation

    key = "sk-echoed-secret"
    monkeypatch.setenv("DEEPSEEK_API_KEY", key)
    escaped = r"\u0073k-echoed-secret"
    # The answer has an additional JSON decoding step after the provider envelope.
    body = {"model": "deepseek-flash", "usage": {"notes": [key]},
            "choices": [{"message": {"content": '{"' + escaped + '":"' + escaped + '"}'}}]}
    raw = json.dumps(body).replace(key, escaped).replace(r"\\u0073", r"\u005cu0073").encode(encoding)
    headers = {"X-Request-Id": "debug:" + key, "Date": "harmless", "Set-Cookie": key}

    def respond(request, timeout):
        if status == 403:
            raise urllib.error.HTTPError(request.full_url, status, "denied", headers, io.BytesIO(raw))
        response = Response(None)
        response.raw, response.headers = raw, headers
        return response

    monkeypatch.setattr("urllib.request.urlopen", respond)
    if status == 403:
        with pytest.raises(JudgeUnmeasurable) as error:
            invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "deepseek-flash", 30, [])
        assert key not in str(error.value)
    else:
        assert invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "deepseek-flash", 30, []) == {
            "[REDACTED]": "[REDACTED]"}
    invocation, = (tmp_path / "invocations").iterdir()
    process = verify_invocation(invocation, require_completed=status == 200)["process"]
    assert process["usage"] == {"notes": ["[REDACTED]"]}
    assert process["response_headers"] == {"x-request-id": "debug:[REDACTED]", "date": "harmless"}
    assert process["received_response_sha256"] == sha256(raw)
    assert process["response_sha256"] == sha256((invocation / "response-wire.bin").read_bytes())
    for path in tmp_path.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert key.encode() not in data
            if path.name.endswith("wire.bin"):
                assert escaped not in data.decode(json.detect_encoding(data))
                content = json.loads(data)["choices"][0]["message"]["content"]
                assert json.loads(content) == {"[REDACTED]": "[REDACTED]"}


def test_partial_wire_redacts_escapes_without_changing_other_bytes(tmp_path, monkeypatch):
    from app.services.judge_provenance import sha256

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-echoed-secret")
    prefix = b'\xff\x80{"error":"'
    raw = prefix + br'\u0073k-echoed-secret'
    response = Response(None)
    response.raw = raw
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: response)
    with pytest.raises(JudgeUnmeasurable) as caught:
        invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "deepseek-flash", 30, [])
    assert caught.value.kind == "service"
    process = json.loads((tmp_path / "judgment-process.json").read_bytes())
    assert process["received_response_sha256"] == sha256(raw)
    assert (tmp_path / "judgment-response-wire.bin").read_bytes() == prefix + b"[REDACTED]"


def test_scene_entry_supports_explicit_deepseek_without_codex(tmp_path, monkeypatch):
    (tmp_path / "request.json").write_text('{"entry":"index.html"}')
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-secret")
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: Response(
        {"model": "deepseek-flash", "choices": [{"message": {"content": '{"scenarios":[]}'}}]}))
    result = asyncio.run(invoke_json(tmp_path, "Return JSON", "direct-authoring",
                                    "deepseek-api+deepseek-flash", 30, data_only=True))
    assert result == {"scenarios": []}
    request = json.loads((tmp_path / "direct-authoring-request.json").read_text())
    assert request["model"] == "deepseek-flash"


def test_contract_identity_uses_actual_model_not_transport(tmp_path):
    (tmp_path / "judgment-request.json").write_text('{"model":"deepseek-flash"}')
    (tmp_path / "judgment-process.json").write_text(json.dumps({
        "transport": "deepseek-openai-chat", "actual_model": "deepseek-flash",
        "reasoning_effort": "not_applicable"}))
    identity = judge_identity(tmp_path, "deepseek-api+deepseek-flash")
    assert identity == {"judge_model": "deepseek-flash", "judge_harness": "deepseek-api+deepseek-flash",
                        "judge_transport": "deepseek-openai-chat", "reasoning_effort": "not_applicable"}


def test_acceptance_accepts_deepseek_model_and_rejects_drift():
    manifest = {"evidence_contract_version": "evidence-contract/1",
                "judge_harness": "deepseek-api+deepseek-flash", "reasoning_effort": "not_applicable",
                "rubric_specification_sha256": "s" * 64, "source_hashes": {"index.html": "a" * 64}}
    evidence = {"evidence_contract_version": "evidence-contract/1", "protocol_version": "rubric_cp_v1",
                "judge_model": "deepseek-flash", "judge_harness": manifest["judge_harness"],
                "reasoning_effort": "not_applicable", "execution_status": "completed",
                "admission_status": "accepted", "spec_sha256": "s" * 64,
                "source_fingerprint_sha256": canonical_hash(manifest["source_hashes"]),
                "plan_sha256": "p" * 64, "runtime_sha256": "r" * 64, "evaluator_code_sha256": "e" * 64}
    metrics = {"scene_evidence": evidence}
    assert contract_integrity(manifest, {}, metrics) == []
    evidence["judge_model"] = "another-model"
    assert "differs from harness model" in contract_integrity(manifest, {}, metrics)[0]


def test_openai_compatible_stepfun_provider_and_model_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", "step-secret")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://api.stepfun.com/step_plan/v1")
    captured = {}

    def call(request, timeout):
        captured["url"] = request.full_url
        captured["authorization"] = request.headers["Authorization"]
        captured["payload"] = json.loads(request.data)
        return Response({"model": "step-5-preview",
                         "choices": [{"message": {"content": '{"ok":true}'}}]})

    monkeypatch.setattr("urllib.request.urlopen", call)
    result = invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "step-5-preview", 30, [])
    assert result == {"ok": True}
    assert captured["url"] == "https://api.stepfun.com/step_plan/v1/chat/completions"
    assert captured["authorization"] == "Bearer step-secret"
    assert "thinking" not in captured["payload"]
    process = json.loads((tmp_path / "judgment-process.json").read_text())
    assert process["transport"] == "stepfun-openai-chat"
    assert process["reasoning_effort"] == "not_applicable"
    assert all("step-secret" not in path.read_text(errors="replace")
               for path in tmp_path.iterdir() if path.is_file())


def test_curl_hard_timeout_transport_and_process_identity(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv("JUDGE_API_KEY", "step-secret")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://api.stepfun.com/step_plan/v1")
    monkeypatch.setenv("JUDGE_USE_CURL", "1")
    captured = {}

    def call(command, input, capture_output, timeout):
        from pathlib import Path
        captured["command"] = command
        captured["input"] = input
        captured["timeout"] = timeout
        raw = json.dumps({"model": "step-5-preview", "choices": [{"message": {"content": '{"ok":true}'}}]}).encode()
        Path(command[command.index("--output") + 1]).write_bytes(raw)
        marker = command[command.index("-w") + 1].split("\n")[1]
        return SimpleNamespace(returncode=0, stderr=b"", stdout=f"\n{marker}\n200\n".encode())

    monkeypatch.setattr("subprocess.run", call)
    result = invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "step-5-preview", 45, [])
    assert result == {"ok": True}
    assert captured["command"][3:5] == ["45", "--connect-timeout"]
    assert captured["timeout"] == 60
    assert "step-secret" not in " ".join(captured["command"])
    process = json.loads((tmp_path / "judgment-process.json").read_text())
    assert process["transport"] == "stepfun-openai-chat-hard-timeout"
    assert process["status"] == "completed"


def test_curl_timeout_is_service_failure_not_a_game_verdict(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv("JUDGE_API_KEY", "step-secret")
    monkeypatch.setenv("JUDGE_USE_CURL", "1")
    monkeypatch.setattr("subprocess.run", lambda *args, **kwargs: SimpleNamespace(
        returncode=28, stdout=b"", stderr=b"Operation timed out"))
    with pytest.raises(JudgeUnmeasurable) as error:
        invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "step-5-preview", 45, [])
    assert error.value.kind == "service"
    assert json.loads((tmp_path / "judgment-process.json").read_text())["status"] == "failed"


def test_max_output_tokens_is_configurable_and_recorded(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-secret")
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "4096")
    captured = {}
    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout: (
        captured.update(payload=json.loads(request.data)) or Response(
            {"model": "deepseek-flash", "choices": [{"message": {"content": "{}"}}]})))
    invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "deepseek-flash", 30, [])
    assert captured["payload"]["max_tokens"] == 4096
    assert json.loads((tmp_path / "judgment-process.json").read_text())["max_output_tokens"] == 4096


def test_stepfun_reasoning_effort_is_configurable_and_recorded(tmp_path, monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", "step-secret")
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "low")
    captured = {}
    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout: (
        captured.update(payload=json.loads(request.data)) or Response(
            {"model": "step-5-preview", "choices": [{"message": {"content": "{}"}}]})))
    invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "step-5-preview", 30, [])
    assert captured["payload"]["reasoning_effort"] == "low"
    assert json.loads((tmp_path / "judgment-process.json").read_text())["reasoning_effort"] == "low"


def test_stepfun_can_disable_thinking_explicitly(tmp_path, monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", "step-secret")
    monkeypatch.setenv("JUDGE_DISABLE_THINKING", "1")
    captured = {}
    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout: (
        captured.update(payload=json.loads(request.data)) or Response(
            {"model": "step-5-preview", "choices": [{"message": {"content": "{}"}}]})))
    invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "step-5-preview", 30, [])
    assert captured["payload"]["thinking"] == {"type": "disabled"}
    assert json.loads((tmp_path / "judgment-process.json").read_text())["reasoning_effort"] == "disabled"


def test_parseable_but_truncated_response_is_not_a_verdict(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-secret")
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: Response({
        "model": "deepseek-flash", "choices": [{"finish_reason": "length", "message": {"content": '{"verdict":"PASS"}'}}]}))
    with pytest.raises(JudgeUnmeasurable) as error:
        invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "deepseek-flash", 30, [])
    assert error.value.kind == "truncated"


def test_payment_required_is_quota_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-secret")
    def deny(*args, **kwargs):
        raise urllib.error.HTTPError("https://api.deepseek.com/chat/completions", 402, "payment", {}, io.BytesIO(b"Payment required"))
    monkeypatch.setattr("urllib.request.urlopen", deny)
    with pytest.raises(JudgeUnmeasurable) as error:
        invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "deepseek-flash", 30, [])
    assert error.value.kind == "quota"


@pytest.mark.parametrize("retry_after,delay", [
    ("3", 3), ("120", 60), ("-10", 0), ("invalid", 2),
    ("nan", 2), ("inf", 2), (None, 2),
])
def test_temporary_http_429_wait_is_bounded_and_remains_a_failed_invocation(
        tmp_path, monkeypatch, retry_after, delay):
    monkeypatch.setenv("JUDGE_API_KEY", "offline-secret")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    raw = b'{"error":{"message":"Too many requests; rate limit exceeded"}}'

    def limited(*args, **kwargs):
        raise urllib.error.HTTPError("https://example.invalid", 429, "limited", headers, io.BytesIO(raw))

    monkeypatch.setattr("urllib.request.urlopen", limited)
    with pytest.raises(JudgeUnmeasurable) as caught:
        invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "step-5-preview", 30, [])
    assert caught.value.kind == "rate_limit" and caught.value.retryable
    assert waits == ([delay] if delay else [])
    process = json.loads((tmp_path / "judgment-process.json").read_text())
    assert process["status"] == "failed"
    assert process["error_kind"] == "rate_limit"
    assert process["retryable"] is True and process["retry_delay_seconds"] == delay
    assert (tmp_path / process["invocation"] / "response-wire.bin").read_bytes() == raw
    assert not list(tmp_path.rglob("accepted.json"))


def test_retry_after_http_date_and_invalid_date_have_bounded_delays():
    from datetime import datetime, timezone
    from app.services.deepseek_judge import _retry_after_seconds

    now = datetime(2026, 11, 8, 12, 0, 0, tzinfo=timezone.utc)
    assert _retry_after_seconds({"retry-after": "Sun, 08 Nov 2026 12:00:25 GMT"}, now=now) == 25
    assert _retry_after_seconds({"retry-after": "Sun, 08 Nov 2026 12:30:00 GMT"}, now=now) == 60
    assert _retry_after_seconds({"retry-after": "Sun, 08 Nov 2026 11:59:00 GMT"}, now=now) == 0
    assert _retry_after_seconds({"retry-after": "not a date"}, now=now) == 2


def test_curl_http_429_with_unrecognized_body_uses_shared_retry_and_records(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    monkeypatch.setenv("JUDGE_API_KEY", "offline-secret")
    monkeypatch.setenv("JUDGE_USE_CURL", "1")
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)
    raw = b'{"error":{"message":"slow down"}}'

    def call(command, **kwargs):
        Path(command[command.index("--dump-header") + 1]).write_text("HTTP/2 429\nRetry-After: 4\n")
        Path(command[command.index("--output") + 1]).write_bytes(raw)
        marker = command[command.index("-w") + 1].split("\n")[1]
        return SimpleNamespace(returncode=0, stderr=b"", stdout=f"\n{marker}\n429\n".encode())

    monkeypatch.setattr("subprocess.run", call)
    with pytest.raises(JudgeUnmeasurable) as caught:
        invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "step-5-preview", 30, [])
    assert caught.value.kind == "rate_limit" and caught.value.retryable
    assert waits == [4]
    process = json.loads((tmp_path / "judgment-process.json").read_text())
    assert process["status"] == "failed" and process["http_status"] == 429
    assert process["retry_delay_seconds"] == 4
    assert (tmp_path / process["invocation"] / "response-wire.bin").read_bytes() == raw


@pytest.mark.parametrize("status,body,kind", [
    (401, b'{"message":"invalid API key"}', "auth"),
    (402, b'{"message":"Payment required"}', "quota"),
    (429, b'{"error":{"type":"insufficient_quota","message":"insufficient balance"}}', "quota"),
])
def test_auth_and_exhausted_balance_never_wait_or_become_retryable(tmp_path, monkeypatch, status, body, kind):
    monkeypatch.setenv("JUDGE_API_KEY", "offline-secret")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)

    def rejected(*args, **kwargs):
        raise urllib.error.HTTPError("https://example.invalid", status, "rejected",
                                     {"Retry-After": "30"}, io.BytesIO(body))

    monkeypatch.setattr("urllib.request.urlopen", rejected)
    with pytest.raises(JudgeUnmeasurable) as caught:
        invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "step-5-preview", 30, [])
    assert caught.value.kind == kind and not caught.value.retryable
    assert waits == []
    process = json.loads((tmp_path / "judgment-process.json").read_text())
    assert process["status"] == "failed" and process["retryable"] is False
    assert "retry_delay_seconds" not in process


@pytest.mark.parametrize("recover", [True, False])
def test_static_writer_retries_rate_limit_without_counting_failed_calls_as_repeats(tmp_path, monkeypatch, recover):
    from scripts.static_evidence_judge import evaluate_round
    from scripts.merge_evidence_scores import read_channel

    monkeypatch.setenv("JUDGE_API_KEY", "offline-secret")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("const value = 42;")
    spec = {"detailed_rubrics": {"rubrics": [
        {"criterion_id": "C1", "original_text": "value is defined", "weight": 1, "unresolved": [],
         "atoms": [{"id": "a1", "contract": {"evidence": [{"kind": "code"}]}}]}]}}
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps(spec))
    calls, waits = [], []
    monkeypatch.setattr("time.sleep", waits.append)

    def respond(request, timeout):
        calls.append(request)
        if not recover or len(calls) == 1:
            raise urllib.error.HTTPError("https://example.invalid", 429, "limited",
                                         {"Retry-After": "5"}, io.BytesIO(b"Too many requests"))
        answer = {"verdicts": [{"atom_id": "a1", "verdict": "PASS",
                               "evidence_kind": "code_static", "source_quote": "const value = 42;"}]}
        return Response({"id": f"offline-{len(calls)}", "model": "step-5-preview",
                         "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]})

    monkeypatch.setattr("urllib.request.urlopen", respond)
    output = tmp_path / "out"
    evaluate_round({"task": "T1", "checkpoint": 1, "model": "opus", "judge_model": "step-5-preview",
                    "source": str(source), "specification": str(specification), "output": str(output),
                    "repeats": 2, "workers": 1, "max_attempts": 2})
    result = read_channel(output / "result.json")
    assert len(calls) == (3 if recover else 4)
    assert waits == [5] * (1 if recover else 4)
    assert result["successful_judgments"] == (2 if recover else 0)
    assert result["missing_judgments"] == (0 if recover else 2)
    assert result["repair_assisted_repeats"] == (1 if recover else 0)
    assert result["first_attempt_valid_judgments"] == (1 if recover else 0)
    assert result["stability"] == (1 if recover else None)
    processes = [json.loads(path.read_text()) for path in output.glob("repeat-*/chunk-*/invocations/*/process.json")]
    assert sum(process["status"] == "failed" for process in processes) == (1 if recover else 4)


@pytest.mark.parametrize("outcome,status", [
    ("success", "completed"),
    ("http", "failed"),
    ("url_error", "failed"),
    ("timeout", "failed"),
    ("curl_failure", "failed"),
    ("invalid_json", "failed"),
    ("truncated", "failed"),
    ("model_mismatch", "failed"),
    ("cancelled", "cancelled"),
])
def test_invocation_duration_uses_monotonic_time_for_success_and_failures(
        tmp_path, monkeypatch, outcome, status):
    from datetime import datetime, timezone
    from app.services import deepseek_judge

    monkeypatch.setenv("JUDGE_API_KEY", "offline-secret")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    clock = iter([100.0, 102.75])
    monkeypatch.setattr(deepseek_judge.time, "monotonic", lambda: next(clock))
    wall = iter([datetime(2026, 11, 9, 12, tzinfo=timezone.utc),
                 datetime(2026, 11, 9, 11, tzinfo=timezone.utc)])

    class Clock:
        @staticmethod
        def now(tz):
            return next(wall)

    monkeypatch.setattr(deepseek_judge, "datetime", Clock)

    def respond(*args, **kwargs):
        if outcome == "http":
            raise urllib.error.HTTPError("https://example.invalid", 503, "unavailable", {},
                                         io.BytesIO(b"Service unavailable"))
        if outcome == "url_error":
            raise urllib.error.URLError("TLS EOF")
        if outcome == "timeout":
            raise TimeoutError("response timeout")
        if outcome == "curl_failure":
            raise deepseek_judge._TransportFailure("curl timeout", b"partial")
        if outcome == "cancelled":
            raise asyncio.CancelledError()
        return Response({
            "model": "other-model" if outcome == "model_mismatch" else "step-5-preview",
            "choices": [{"finish_reason": "length" if outcome == "truncated" else "stop",
                         "message": {"content": "not json" if outcome == "invalid_json" else "{}"}}],
            "usage": {"total_tokens": 12},
        })

    monkeypatch.setattr("urllib.request.urlopen", respond)
    if outcome == "success":
        assert invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "step-5-preview", 30, []) == {}
    else:
        expected = asyncio.CancelledError if outcome == "cancelled" else (
            ValueError if outcome == "invalid_json" else JudgeUnmeasurable)
        with pytest.raises(expected):
            invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "step-5-preview", 30, [])
    record = json.loads((tmp_path / "judgment-process.json").read_text())
    assert record["status"] == status
    assert record["duration_seconds"] == 2.75
    assert record["started_at"] == "2026-11-09T12:00:00+00:00"
    assert record["finished_at"] == "2026-11-09T11:00:00+00:00"
    assert json.loads((tmp_path / record["invocation"] / "process.json").read_text()) == record


@pytest.mark.parametrize("body,reported", [
    ({"error": {"message": "rate limit exceeded"}, "model": "reported-model",
      "usage": {"prompt_tokens": 70, "completion_tokens": 5, "total_tokens": 75,
                "prompt_tokens_details": {"cached_tokens": 32}}}, True),
    ({"error": {"message": "rate limit exceeded"}}, False),
    ("upstream unavailable", False),
])
def test_http_failure_retains_reported_usage_and_model_without_inventing_missing_values(
        tmp_path, monkeypatch, body, reported):
    from app.services import deepseek_judge

    monkeypatch.setenv("JUDGE_API_KEY", "offline-secret")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    now = [100.0]
    monkeypatch.setattr(deepseek_judge.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(deepseek_judge.time, "sleep", lambda delay: now.__setitem__(0, now[0] + delay))
    raw = json.dumps(body).encode() if isinstance(body, dict) else body.encode()

    def rejected(*args, **kwargs):
        now[0] += 2.5
        raise urllib.error.HTTPError("https://example.invalid", 429, "limited",
                                     {"Retry-After": "7"}, io.BytesIO(raw))

    monkeypatch.setattr("urllib.request.urlopen", rejected)
    with pytest.raises(JudgeUnmeasurable) as caught:
        invoke_deepseek_json(tmp_path, "Return JSON", "judgment", "step-5-preview", 30, [])
    assert caught.value.kind == "rate_limit"
    record = json.loads((tmp_path / "judgment-process.json").read_text())
    assert record["status"] == "failed"
    assert record["model"] == "step-5-preview"
    assert record["duration_seconds"] == 2.5
    assert record["retry_delay_seconds"] == 7
    assert now[0] == 109.5
    assert (tmp_path / record["invocation"] / "response-wire.bin").read_bytes() == raw
    if reported:
        assert record["actual_model"] == body["model"]
        assert record["usage"] == body["usage"]
        assert json.loads((tmp_path / record["invocation"] / "api-response.json").read_text()) == body
    else:
        assert record.get("actual_model") is None
        assert record.get("usage") is None
    assert not list(tmp_path.rglob("accepted.json"))

import asyncio
import io
import json
import urllib.error

import pytest

from app.services.deepseek_judge import invoke_deepseek_json
from app.services.evidence_contract import canonical_hash, judge_identity
from app.services.scene_harness import invoke_json
from app.services.scoring import JudgeUnmeasurable
from scripts.acceptance_report import contract_integrity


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
    assert captured["payload"]["max_tokens"] == 4096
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
        captured["command"] = command
        captured["input"] = input
        captured["timeout"] = timeout
        return SimpleNamespace(returncode=0, stderr=b"", stdout=(
            json.dumps({"model": "step-5-preview", "choices": [{"message": {"content": '{"ok":true}'}}]}).encode()
            + b"\n200"))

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

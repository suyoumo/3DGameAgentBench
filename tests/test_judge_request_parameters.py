import io
import json
import urllib.error

import pytest

from app.services.deepseek_judge import invoke_deepseek_json
from app.services.evaluation_identity import build_identity
from app.services.judge_provenance import atomic_write_json, sha256, verify_invocation
from app.services.judge_request_parameters import generation_parameters
from app.services.scoring import JudgeUnmeasurable


@pytest.fixture(autouse=True)
def isolated_provider_environment(monkeypatch):
    for name in ("JUDGE_DISABLE_THINKING", "JUDGE_REASONING_EFFORT", "JUDGE_MAX_OUTPUT_TOKENS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JUDGE_API_KEY", "offline-request-parameters-secret")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://judge.invalid/v1")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")


def invoke(tmp_path, monkeypatch, model="step-5-preview", *, fail=False):
    captured = {}

    def transport(request, timeout):
        captured.update(json.loads(request.data))
        if fail:
            raise urllib.error.URLError("offline connection failure")
        return io.BytesIO(json.dumps({
            "model": model,
            "choices": [{"finish_reason": "stop", "message": {"content": '{"ok":true}'}}],
            "usage": {"total_tokens": 12},
        }).encode())

    monkeypatch.setattr("urllib.request.urlopen", transport)
    if fail:
        with pytest.raises(JudgeUnmeasurable, match="connection failure"):
            invoke_deepseek_json(tmp_path, "Frozen prompt", "judgment", model, 10, [])
    else:
        assert invoke_deepseek_json(tmp_path, "Frozen prompt", "judgment", model, 10, []) == {"ok": True}
    path = next((tmp_path / "invocations").iterdir())
    return path, captured


def test_unknown_history_is_distinct_from_an_empty_recorded_request():
    unknown = generation_parameters(None, source="historical_request_unavailable")
    empty = generation_parameters({}, source="request.json")
    assert unknown["sent"] is None and empty["sent"] == {}
    assert unknown["complete_request"] is False and empty["complete_request"] is True
    assert all(field["status"] == "unknown" and field["value"] is None for field in unknown["fields"].values())
    assert all(field["status"] == "not_sent" and field["value"] is None for field in empty["fields"].values())
    assert unknown["fields"]["max_output_tokens"]["request_field"] is None
    assert empty["fields"]["max_output_tokens"]["request_field"] is None


def test_partial_cli_configuration_does_not_claim_absent_wire_fields_were_not_sent():
    result = generation_parameters({"reasoning_effort": "medium"}, source="cli_configuration",
                                   complete_request=False)
    assert result["source"] == "cli_configuration" and result["complete_request"] is False
    assert result["sent"] == {"reasoning_effort": "medium"}
    assert result["fields"]["reasoning_effort"] == {"status": "sent", "value": "medium"}
    assert all(field["status"] == "unknown" for name, field in result["fields"].items()
               if name != "reasoning_effort")
    empty = generation_parameters({}, source="cli_configuration", complete_request=False)
    assert empty["sent"] == {} and all(field["status"] == "unknown" for field in empty["fields"].values())


def test_partial_configuration_preserves_an_observed_output_budget_alias():
    result = generation_parameters({"max_completion_tokens": 32768}, source="cli_configuration",
                                   complete_request=False)
    assert result["sent"] == {"max_completion_tokens": 32768}
    assert result["fields"]["max_output_tokens"] == {
        "status": "sent", "value": 32768, "request_field": "max_completion_tokens"}
    assert result["fields"]["temperature"]["status"] == "unknown"


def test_actual_controls_keep_original_names_values_and_explicit_null():
    payload = {
        "temperature": 0.0, "top_p": 1.0, "top_k": 0, "max_tokens": 32768,
        "reasoning_effort": None, "reasoning": {"effort": "high"},
        "thinking": {"type": "disabled"}, "seed": 0,
        "stop": [], "stop_sequences": ["END"], "frequency_penalty": 0.0,
        "presence_penalty": 0, "repetition_penalty": 1, "logit_bias": {"42": -1},
        "n": 1, "response_format": {"type": "json_object"}, "stream": False,
        "stream_options": {"include_usage": True}, "logprobs": False, "top_logprobs": 0,
    }
    result = generation_parameters(payload, source="request.json")
    assert result["source"] == "request.json" and result["sent"] == payload
    assert all(field["status"] == "sent" for field in result["fields"].values())
    assert result["fields"]["reasoning_effort"] == {"status": "sent", "value": None}
    assert result["fields"]["max_output_tokens"] == {
        "status": "sent", "value": 32768, "request_field": "max_tokens"}
    assert "max_output_tokens" not in result["sent"]
    # Editing a report must not mutate either the request or another summary view.
    result["sent"]["thinking"]["type"] = "changed"
    result["fields"]["response_format"]["value"]["type"] = "changed"
    assert payload["thinking"] == {"type": "disabled"}
    assert result["fields"]["thinking"]["value"] == {"type": "disabled"}
    assert payload["response_format"] == result["sent"]["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize("request_field", ["max_tokens", "max_completion_tokens", "max_output_tokens"])
@pytest.mark.parametrize("value", [32768, None, 0])
def test_output_budget_alias_preserves_actual_field_name_and_value(request_field, value):
    result = generation_parameters({request_field: value}, source="external_agent_reported")
    assert result["sent"] == {request_field: value}
    assert result["fields"]["max_output_tokens"] == {
        "status": "sent", "value": value, "request_field": request_field}


@pytest.mark.parametrize("token_fields", [
    {"max_tokens": 4096, "max_output_tokens": 32768},
    {"max_completion_tokens": 4096, "max_output_tokens": 4096},
    {"max_tokens": None, "max_completion_tokens": 0, "max_output_tokens": 65536},
])
def test_multiple_output_budget_fields_are_retained_without_silent_precedence(token_fields):
    result = generation_parameters(token_fields, source="external_agent_reported")
    assert result["sent"] == token_fields
    assert result["fields"]["max_output_tokens"] == {
        "status": "ambiguous", "value": None, "request_field": None,
        "request_fields": token_fields}
    result["fields"]["max_output_tokens"]["request_fields"]["max_output_tokens"] = -1
    assert result["sent"] == token_fields


def test_responses_reasoning_is_recorded_without_inventing_reasoning_effort():
    payload = {"reasoning": {"effort": "high", "summary": "auto"}}
    result = generation_parameters(payload, source="external_agent_reported")
    assert result["sent"] == payload
    assert result["fields"]["reasoning"] == {"status": "sent", "value": payload["reasoning"]}
    assert result["fields"]["reasoning_effort"] == {"status": "not_sent", "value": None}
    assert result["fields"]["thinking"] == {"status": "not_sent", "value": None}


@pytest.mark.parametrize("parameters", [None, {}, {"temperature": 0.0, "max_tokens": 4096}])
def test_absent_output_config_does_not_change_legacy_parameter_summaries(parameters):
    result = generation_parameters(parameters, source="request.json")
    assert "output_config" not in result["fields"]
    assert result["sent"] is None or "output_config" not in result["sent"]


@pytest.mark.parametrize("value", [None, {"effort": "max"}])
def test_explicit_output_config_is_preserved_without_inventing_openai_effort(value):
    payload = {"output_config": value}
    result = generation_parameters(payload, source="request.json")
    assert result["sent"] == payload
    assert result["fields"]["output_config"] == {"status": "sent", "value": value}
    assert result["fields"]["reasoning_effort"] == {"status": "not_sent", "value": None}
    if value is not None:
        result["sent"]["output_config"]["effort"] = "changed"
        assert payload["output_config"] == result["fields"]["output_config"]["value"] == {"effort": "max"}


def test_generation_allowlist_excludes_identity_content_credentials_and_unknown_fields():
    secret = "must-not-appear-in-parameter-summary"
    result = generation_parameters({
        "model": secret, "messages": [{"content": secret}], "prompt": secret,
        "authorization": secret, "headers": {"Authorization": secret}, "api_key": secret,
        "access_token": secret, "base_url": secret, "user": secret, "extra_body": {"secret": secret},
        "temperature": 0.0, "max_tokens": 4096,
    }, source="request.json")
    assert secret not in json.dumps(result)
    assert result["sent"] == {"temperature": 0.0, "max_tokens": 4096}
    assert result["fields"]["top_p"] == {"status": "not_sent", "value": None}
    assert result["fields"]["top_k"] == {"status": "not_sent", "value": None}


@pytest.mark.parametrize("model,effort,disable,extra", [
    ("step-5-preview", None, None, {}),
    ("step-5-preview", "", None, {}),
    ("step-5-preview", "high", None, {"reasoning_effort": "high"}),
    ("step-5-preview", "high", "1", {"thinking": {"type": "disabled"}}),
    ("deepseek-flash", "high", None, {"thinking": {"type": "disabled"}}),
])
def test_actual_payload_process_and_run_identity_share_existing_controls(
        tmp_path, monkeypatch, model, effort, disable, extra):
    if effort is not None:
        monkeypatch.setenv("JUDGE_REASONING_EFFORT", effort)
    if disable is not None:
        monkeypatch.setenv("JUDGE_DISABLE_THINKING", disable)
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "32768")
    # These variables are intentionally not a newly introduced tuning interface.
    monkeypatch.setenv("JUDGE_TOP_P", "0.2")
    monkeypatch.setenv("JUDGE_TOP_K", "3")
    identity = build_identity({"judge_model": model}, b"{}", "Frozen prompt", "code", {})
    path, payload = invoke(tmp_path, monkeypatch, model)
    parameters = {
        "temperature": 0.0, "max_tokens": 32768,
        "response_format": {"type": "json_object"}, "stream": False, **extra}
    assert {key: value for key, value in payload.items() if key not in {"model", "messages"}} == parameters
    verified = verify_invocation(path)
    assert verified["process"]["request_parameters"] == generation_parameters(payload, source="api_request")
    assert identity["provider"]["request_parameters"] == generation_parameters(parameters, source="effective_configuration")
    summary = generation_parameters(payload, source="request.json")
    assert summary["fields"]["top_p"]["status"] == summary["fields"]["top_k"]["status"] == "not_sent"
    if "thinking" in extra:
        assert summary["fields"]["thinking"]["value"] == {"type": "disabled"}
        assert summary["fields"]["reasoning_effort"]["status"] == "not_sent"
    assert "offline-request-parameters-secret" not in json.dumps(verified["process"])
    assert "offline-request-parameters-secret" not in json.dumps(identity)


def test_failed_transport_keeps_parameters_of_the_attempted_actual_request(tmp_path, monkeypatch):
    path, payload = invoke(tmp_path, monkeypatch, fail=True)
    verified = verify_invocation(path, require_completed=False)
    assert verified["process"]["status"] == "failed"
    assert verified["process"]["request_parameters"] == generation_parameters(payload, source="api_request")
    assert verified["process"]["request_parameters"]["sent"]["max_tokens"] == 4096


@pytest.mark.parametrize("tamper", ["invent_top_p", "change_response_format", "unknown_record"])
def test_new_process_parameter_record_cannot_disagree_with_actual_request(tmp_path, monkeypatch, tamper):
    path, _ = invoke(tmp_path, monkeypatch)
    process = json.loads((path / "process.json").read_text())
    if tamper == "invent_top_p":
        process["request_parameters"]["sent"]["top_p"] = 0.5
    elif tamper == "change_response_format":
        process["request_parameters"]["sent"]["response_format"] = {"type": "text"}
    else:
        process["request_parameters"] = None
    atomic_write_json(path / "process.json", process)
    with pytest.raises(ValueError, match="request parameter record mismatch"):
        verify_invocation(path)


@pytest.mark.parametrize("field,value", [("top_p", 0.5), ("seed", 7), ("response_format", {"type": "text"})])
def test_rehashing_changed_request_still_detects_stale_generation_record(
        tmp_path, monkeypatch, field, value):
    path, payload = invoke(tmp_path, monkeypatch)
    payload[field] = value
    raw = json.dumps(payload).encode()
    (path / "request.json").write_bytes(raw)
    process = json.loads((path / "process.json").read_text())
    process["request_sha256"] = sha256(raw)
    atomic_write_json(path / "process.json", process)
    with pytest.raises(ValueError, match="request parameter record mismatch"):
        verify_invocation(path)


def test_legacy_receipt_without_parameter_summary_is_still_verifiable(tmp_path, monkeypatch):
    path, payload = invoke(tmp_path, monkeypatch)
    process = json.loads((path / "process.json").read_text())
    del process["request_parameters"]
    atomic_write_json(path / "process.json", process)
    verified = verify_invocation(path)
    assert verified["parsed"] == {"ok": True}
    assert "request_parameters" not in verified["process"]
    # Its retained actual request can still supply known controls to a reader.
    assert generation_parameters(payload, source="request.json")["fields"]["temperature"] == {
        "status": "sent", "value": 0.0}


def test_actual_generation_configuration_changes_run_identity(monkeypatch):
    config = {"judge_model": "step-5-preview"}
    first = build_identity(config, b"{}", "prompt", "code", {})
    assert first["provider"]["request_parameters"]["sent"]["max_tokens"] == 4096
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "65536")
    larger = build_identity(config, b"{}", "prompt", "code", {})
    assert larger["provider"]["request_parameters"]["sent"]["max_tokens"] == 65536
    assert larger["identity_sha256"] != first["identity_sha256"]
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    reasoned = build_identity(config, b"{}", "prompt", "code", {})
    assert reasoned["provider"]["request_parameters"]["sent"]["reasoning_effort"] == "high"
    assert reasoned["identity_sha256"] != larger["identity_sha256"]

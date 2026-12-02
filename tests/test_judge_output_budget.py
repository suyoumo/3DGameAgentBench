"""Task-local output budgets preserve provider controls and native request provenance."""
import asyncio
import io
import json
import os

import pytest

from app.services import deepseek_judge as judge
from app.services.evaluation_identity import build_identity
from app.services.judge_provenance import verify_invocation
from app.services.judge_request_parameters import generation_parameters


@pytest.fixture(autouse=True)
def isolated_provider_environment(monkeypatch):
    for name in ("JUDGE_DISABLE_THINKING", "JUDGE_REASONING_EFFORT", "JUDGE_MAX_OUTPUT_TOKENS",
                 "JUDGE_TRANSPORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.setenv("JUDGE_API_KEY", "offline-budget-fixture")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://judge.invalid")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")

    def no_network(*args, **kwargs):
        pytest.fail("Unexpected real judge transport")

    monkeypatch.setattr(judge.urllib.request, "urlopen", no_network)
    monkeypatch.setattr(judge, "_curl_response", no_network)


@pytest.mark.parametrize("protocol,model,expected", [
    ("openai", "step-5-preview",
     {"temperature": 0.0, "max_tokens": 8192, "response_format": {"type": "json_object"}, "stream": False}),
    ("openai", "deepseek-flash",
     {"temperature": 0.0, "max_tokens": 8192, "response_format": {"type": "json_object"},
      "stream": False, "thinking": {"type": "disabled"}}),
    ("anthropic", "MiniMax-M3.1-Flash",
     {"max_tokens": 32768, "thinking": {"type": "adaptive"},
      "output_config": {"effort": "max"}, "stream": False}),
])
def test_budget_changes_only_max_tokens_and_restores_defaults(monkeypatch, protocol, model, expected):
    monkeypatch.setenv("JUDGE_API_PROTOCOL", protocol)
    assert judge.generation_request_parameters(model) == expected
    with judge.output_token_budget(65536):
        assert judge.generation_request_parameters(model) == {
            **expected, "max_tokens": judge.output_budget_for(model, 65536),
        }
    assert judge.generation_request_parameters(model) == expected
    assert "JUDGE_MAX_OUTPUT_TOKENS" not in os.environ


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
def test_budget_preserves_configured_effort_and_environment(monkeypatch, protocol):
    monkeypatch.setenv("JUDGE_API_PROTOCOL", protocol)
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "8192")
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    before = judge.generation_request_parameters("judge-model")
    with judge.output_token_budget(32768):
        assert judge.generation_request_parameters("judge-model") == {**before, "max_tokens": 32768}
        assert os.environ["JUDGE_MAX_OUTPUT_TOKENS"] == "8192"
        assert os.environ["JUDGE_REASONING_EFFORT"] == "high"
    assert judge.generation_request_parameters("judge-model") == before


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
def test_concurrent_tasks_keep_32k_and_64k_budgets_through_to_thread(monkeypatch, protocol):
    monkeypatch.setenv("JUDGE_API_PROTOCOL", protocol)
    default = judge.generation_request_parameters("judge-model")

    async def exercise():
        ready32, ready64 = asyncio.Event(), asyncio.Event()

        async def worker(tokens, ready, other):
            with judge.output_token_budget(tokens):
                ready.set()
                await other.wait()
                direct = judge.generation_request_parameters("judge-model")
                threaded = await asyncio.to_thread(judge.generation_request_parameters, "judge-model")
                assert judge.generation_request_parameters("judge-model") == direct
                return direct, threaded

        results = await asyncio.gather(
            worker(32768, ready32, ready64), worker(65536, ready64, ready32))
        assert judge.generation_request_parameters("judge-model") == default
        assert await asyncio.to_thread(judge.generation_request_parameters, "judge-model") == default
        return results

    for tokens, (direct, threaded) in zip((32768, 65536), asyncio.run(exercise())):
        assert direct == threaded == {**default, "max_tokens": tokens}
    assert judge.generation_request_parameters("judge-model") == default


def test_thread_scope_restores_inherited_budget_without_changing_parent():
    def threaded():
        assert judge.generation_request_parameters("judge-model")["max_tokens"] == 32768
        with judge.output_token_budget(65536):
            assert judge.generation_request_parameters("judge-model")["max_tokens"] == 65536
        return judge.generation_request_parameters("judge-model")["max_tokens"]

    async def exercise():
        with judge.output_token_budget(32768):
            assert await asyncio.to_thread(threaded) == 32768
            assert judge.generation_request_parameters("judge-model")["max_tokens"] == 32768

    asyncio.run(exercise())
    assert judge.generation_request_parameters("judge-model")["max_tokens"] == 8192


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
def test_nested_budget_scopes_restore_after_exception(error):
    before = judge.generation_request_parameters("judge-model")
    with pytest.raises(error):
        with judge.output_token_budget(32768):
            with pytest.raises(error):
                with judge.output_token_budget(65536):
                    assert judge.generation_request_parameters("judge-model")["max_tokens"] == 65536
                    raise error()
            assert judge.generation_request_parameters("judge-model")["max_tokens"] == 32768
            raise error()
    assert judge.generation_request_parameters("judge-model") == before


def test_none_uses_normal_configuration_and_restores_outer_budget(monkeypatch):
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "8192")
    before = judge.generation_request_parameters("judge-model")
    with judge.output_token_budget(None):
        assert judge.generation_request_parameters("judge-model") == before
    with judge.output_token_budget(32768):
        with pytest.raises(RuntimeError):
            with judge.output_token_budget(None):
                assert judge.generation_request_parameters("judge-model") == before
                raise RuntimeError("exit optional budget scope")
        assert judge.generation_request_parameters("judge-model")["max_tokens"] == 32768
    assert judge.generation_request_parameters("judge-model") == before


@pytest.mark.parametrize("tokens", [0, -1, True, False, "32768", 32768.0, float("inf"), float("nan")])
def test_invalid_budget_is_rejected_without_changing_scope(tokens):
    with judge.output_token_budget(32768):
        with pytest.raises(ValueError, match="positive integer"):
            with judge.output_token_budget(tokens):
                pytest.fail("Invalid budget entered its scope")
        assert judge.generation_request_parameters("judge-model")["max_tokens"] == 32768
    assert judge.generation_request_parameters("judge-model")["max_tokens"] == 8192


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
@pytest.mark.parametrize("tokens", [32768, 65536])
def test_wire_retained_request_and_effective_identity_record_actual_budget(
        tmp_path, monkeypatch, protocol, tokens):
    monkeypatch.setenv("JUDGE_API_PROTOCOL", protocol)
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "8192")
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    model = "judge-model"
    captured = []

    def transport(request, timeout):
        payload = json.loads(request.data)
        captured.append(payload)
        document = ({"model": model, "type": "message", "role": "assistant", "stop_reason": "end_turn",
                     "content": [{"type": "text", "text": '{"ok":true}'}]} if protocol == "anthropic" else
                    {"model": model, "choices": [{"finish_reason": "stop",
                                                 "message": {"content": '{"ok":true}'}}]})
        return io.BytesIO(json.dumps(document).encode())

    monkeypatch.setattr(judge.urllib.request, "urlopen", transport)
    baseline_identity = build_identity({"judge_model": model}, b"{}", "prompt", "code", {})

    async def exercise():
        with judge.output_token_budget(tokens):
            identity = build_identity({"judge_model": model}, b"{}", "prompt", "code", {})
            expected = judge.generation_request_parameters(model)
            response = await asyncio.to_thread(
                judge.invoke_deepseek_json, tmp_path, "prompt", "judgment", model, 10, [])
            return identity, expected, response

    identity, expected, response = asyncio.run(exercise())
    assert response == {"ok": True}
    assert len(captured) == 1  # The budget helper does not introduce retries.
    path = tmp_path / response.invocation_path
    payload = json.loads((path / "request.json").read_text())
    assert payload == captured[0] and payload["max_tokens"] == tokens
    process = verify_invocation(path)["process"]
    assert process["max_output_tokens"] == tokens
    assert process["request_parameters"] == generation_parameters(payload, source="api_request")
    assert process["request_parameters"]["sent"] == expected
    assert process["request_parameters"]["fields"]["max_output_tokens"] == {
        "status": "sent", "value": tokens, "request_field": "max_tokens"}
    assert process["reasoning_effort"] == "high"
    assert identity["provider"]["max_output_tokens"] == tokens
    assert identity["provider"]["request_parameters"] == generation_parameters(
        expected, source="effective_configuration")
    assert identity["identity_sha256"] != baseline_identity["identity_sha256"]
    assert build_identity({"judge_model": model}, b"{}", "prompt", "code", {}) == baseline_identity

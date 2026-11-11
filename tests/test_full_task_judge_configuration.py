"""The formal entry point applies frozen provider settings before preparation/calls."""
import asyncio
import json
import os

import pytest

from app.services import deepseek_judge
from scripts import run_full_task_evaluation as driver
from test_atomic_scene import verdict
from test_full_task_resume import prepared_task


@pytest.mark.parametrize("anthropic", [True, False])
def test_manifest_provider_configuration_reaches_preparation_wire_and_resume_identity(
        tmp_path, monkeypatch, anthropic):
    manifest_path, output, spec = prepared_task(tmp_path)
    manifest = driver.read(manifest_path)
    model = "MiniMax-M3.1-Flash" if anthropic else "step-5-preview"
    protocol = "anthropic" if anthropic else "openai"
    transport = "minimax-anthropic-messages" if anthropic else "stepfun-openai-chat"
    policy = manifest["policy"]
    policy.update(harness="deepseek-api+" + model, max_output_tokens=32768,
                  base_url="https://api.minimax.cn/anthropic" if anthropic else "https://api.stepfun.com/step_plan/v1")
    if anthropic:
        policy.update(api_protocol=protocol, transport=transport, reasoning_effort="max")
    else:
        for key in ("api_protocol", "transport", "reasoning_effort"):
            policy.pop(key, None)
    driver.write(manifest_path, manifest)
    for key, value in {"JUDGE_API_KEY": "offline-fixture", "JUDGE_API_PROTOCOL": "openai" if anthropic else "anthropic",
                       "JUDGE_REASONING_EFFORT": "low", "JUDGE_TRANSPORT": "stale-transport",
                       "JUDGE_MAX_OUTPUT_TOKENS": "1", "JUDGE_BASE_URL": "https://stale.invalid",
                       "JUDGE_USE_CURL": "0", "JUDGE_DISABLE_THINKING": "1"}.items():
        monkeypatch.setenv(key, value)
    expected = ({"max_tokens": 32768, "thinking": {"type": "adaptive"},
                 "output_config": {"effort": "max"}, "stream": False} if anthropic else
                {"temperature": 0.0, "max_tokens": 32768, "response_format": {"type": "json_object"}, "stream": False})
    observed = []
    validate = driver.validate_rubric_specification

    def prepared(value, *args, **kwargs):
        assert os.environ["JUDGE_API_PROTOCOL"] == protocol
        assert os.environ["JUDGE_TRANSPORT"] == transport
        assert deepseek_judge.generation_request_parameters(model) == expected
        observed.append("prepared")
        return validate(value, *args, **kwargs)

    def reply(url, body, key, timeout):
        assert observed and observed[0] == "prepared"
        payload = json.loads(body)
        assert payload["model"] == model and key == "offline-fixture"
        assert driver.generation_parameters(payload, source="api_request")["sent"] == expected
        assert url == policy["base_url"] + ("/v1/messages" if anthropic else "/chat/completions")
        prompt = payload["messages"][0 if anthropic else 1]["content"][0]["text"]
        material = json.loads(prompt[prompt.index('{"request.json":'):])
        scope = material["judgment_atomic_scope"]
        answer = verdict(spec)
        answer["scenarios"][0]["checks"] = [row for row in answer["scenarios"][0]["checks"]
                                           if row["atom_id"] == scope["atom_id"] and row["case_id"] == scope["case_id"]]
        observed.append("call")
        content = json.dumps(answer)
        provider = ({"type": "message", "role": "assistant", "model": model, "stop_reason": "end_turn",
                     "content": [{"type": "text", "text": content}]} if anthropic else
                    {"model": model, "choices": [{"finish_reason": "stop", "message": {"content": content}}]})
        return json.dumps(provider).encode()

    monkeypatch.setattr(driver, "validate_rubric_specification", prepared)
    monkeypatch.setattr(deepseek_judge, "_curl_response", reply)
    monkeypatch.setattr(deepseek_judge.urllib.request, "urlopen",
                        lambda *args, **kwargs: pytest.fail("Unexpected real network transport"))
    status = asyncio.run(driver.run(manifest_path, output))
    assert status["completed_slots"] == 4 and observed.count("call") == 4
    assert driver.read(output / "frozen-run.json")["manifest"]["policy"] == policy
    identity = driver.read(output / "cp1/resume-identity.json")
    assert identity["judge"]["model"] == model and identity["judge"]["parameters"] == expected
    for invocation in (output / "cp1/invocations").iterdir():
        process = driver.verify_invocation(invocation)["process"]
        assert process["transport"] == transport + "-hard-timeout"
        assert process["request_parameters"]["sent"] == expected
    asyncio.run(driver.run(manifest_path, output))
    assert observed.count("call") == 4


@pytest.mark.parametrize("missing", ["api_protocol", "transport"])
def test_new_provider_cannot_silently_inherit_step_configuration(tmp_path, monkeypatch, missing):
    manifest_path, output, _ = prepared_task(tmp_path)
    manifest = driver.read(manifest_path)
    manifest["policy"].update(harness="deepseek-api+MiniMax-M3.1-Flash", api_protocol="anthropic",
                              transport="minimax-anthropic-messages", reasoning_effort="max")
    manifest["policy"].pop(missing)
    driver.write(manifest_path, manifest)
    monkeypatch.delenv("JUDGE_API_KEY", raising=False)
    monkeypatch.setattr(driver.getpass, "getpass", lambda *args: pytest.fail("Policy must be checked before credentials"))
    with pytest.raises(ValueError, match="Non-Step judge requires explicit"):
        asyncio.run(driver.run(manifest_path, output))
    assert not (output / "cp1/invocations").exists()

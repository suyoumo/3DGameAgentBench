"""The temperature a judge request carries.

Measured on the kimi lane: every call answered

  400 {"error":{"message":"invalid temperature: only 1 is allowed for this model", ...}}

before producing a token. `generation_request_parameters` hardcoded `temperature: 0.0` for the
OpenAI protocol, and `JUDGE_TEMPERATURE` -- which the operator sets and which `terra_judge`
documents as the override -- was read nowhere in that branch. A model that accepts only its own
temperature therefore failed on every request.
"""
import pytest

from app.services.deepseek_judge import judge_temperature


@pytest.fixture(autouse=True)
def clear_override(monkeypatch):
    monkeypatch.delenv("JUDGE_TEMPERATURE", raising=False)


def test_a_fixed_temperature_model_gets_its_own_value():
    assert judge_temperature("kimi-for-coding") == 1.0


def test_a_fixed_temperature_model_ignores_the_override():
    """The provider rejects anything else, so an override must not be able to break the lane."""
    import os
    os.environ["JUDGE_TEMPERATURE"] = "0"
    try:
        assert judge_temperature("kimi-for-coding") == 1.0
    finally:
        os.environ.pop("JUDGE_TEMPERATURE", None)


def test_an_ordinary_model_keeps_the_deterministic_default():
    assert judge_temperature("GLM-5.3-Flash") == 0.0


def test_an_ordinary_model_honours_the_override(monkeypatch):
    monkeypatch.setenv("JUDGE_TEMPERATURE", "1")
    assert judge_temperature("GLM-5.3-Flash") == 1.0


def test_a_malformed_override_is_rejected_rather_than_sent(monkeypatch):
    monkeypatch.setenv("JUDGE_TEMPERATURE", "warm")
    with pytest.raises(ValueError, match="JUDGE_TEMPERATURE"):
        judge_temperature("GLM-5.3-Flash")


def test_the_request_actually_carries_it(monkeypatch):
    """The value has to reach the payload, not just the helper."""
    import os
    from app.services import deepseek_judge
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.delenv("JUDGE_TEMPERATURE", raising=False)
    parameters = deepseek_judge.generation_request_parameters("kimi-for-coding")
    assert parameters["temperature"] == 1.0
    assert "max_tokens" in parameters and parameters["stream"] is False

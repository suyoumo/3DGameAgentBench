"""A judge harness must be one this code has vetted, not merely `deepseek-api+<anything>`.

The HardBench batch runs MiniMax, Step, Kimi and GLM as judges through the same
`deepseek-api+<model>` transport, selected by the server's JUDGE_BASE_URL. Before this list
existed, `rubric_cp_v1`'s preflight accepted only Codex and the direct Terra profile, so every
GLM/Kimi lane failed in one second with
`ValueError: rubric_cp_v1 requires a Codex or direct Terra @xhigh` -- 535 shards were consumed by
that refusal before it was noticed.
"""
import pytest

from app.services.deepseek_judge import EXTERNAL_JUDGE_MODELS, external_api_harness


@pytest.mark.parametrize("model", ["MiniMax-M3.1-Flash", "step-5-preview",
                                   "k3.1-pro-highspeed", "k3.1-pro", "kimi-for-coding",
                                   "glm-5.4", "GLM-5.3-FlashX", "GLM-5.3-Flash"])
def test_a_vetted_model_is_accepted(model):
    assert external_api_harness(f"deepseek-api+{model}")


@pytest.mark.parametrize("harness", [
    "deepseek-api+not-a-vetted-model",   # a typo must not point a run at an unvetted endpoint
    "deepseek-api+",
    "codex+gpt-6.1-terra@xhigh",         # a different transport entirely
    "openai+MiniMax-M3.1-Flash",         # right model, wrong prefix
    "",
])
def test_anything_else_is_refused(harness):
    assert external_api_harness(harness) is False


def test_the_set_is_a_plain_allow_list():
    assert isinstance(EXTERNAL_JUDGE_MODELS, set)
    assert all(isinstance(name, str) and name for name in EXTERNAL_JUDGE_MODELS)

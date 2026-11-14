"""Manifest-bound image admission before any credential, API, or capture access."""
import asyncio
from copy import deepcopy
import os
from pathlib import Path

import pytest

from scripts import run_artifact_validation as driver
from test_artifact_validation import manifest_fixture, prebuilt_bundle, setup


CN_BASE = "https://api.minimax.cn/anthropic"
MINIMAX = "deepseek-api+MiniMax-M3.1-Flash"
STEP = "deepseek-api+step-3.5-flash"
PUBLIC_ENV = (
    "JUDGE_API_PROTOCOL", "JUDGE_BASE_URL", "DEEPSEEK_BASE_URL",
    "JUDGE_TRANSPORT", "JUDGE_REASONING_EFFORT", "JUDGE_MAX_OUTPUT_TOKENS",
    "JUDGE_DISABLE_THINKING",
)


@pytest.fixture
def preflight(setup, tmp_path, monkeypatch):
    setup[4].update(harness=MINIMAX, api_protocol="anthropic", base_url=CN_BASE)

    def forbidden(*args, **kwargs):
        pytest.fail("Prebuilt prepare-only must not request credentials, API, or capture")

    for name in ("invoke_json", "execute_plan", "run_parent", "judge_checkpoint"):
        monkeypatch.setattr(driver, name, forbidden)
    monkeypatch.setattr(driver.getpass, "getpass", forbidden)
    monkeypatch.setattr("urllib.request.urlopen", forbidden)

    original_getitem = type(os.environ).__getitem__

    def public_only(environment, name):
        if name in {"JUDGE_API_KEY", "DEEPSEEK_API_KEY", "MINIMAX_API_KEY"}:
            pytest.fail("Prebuilt preflight read a credential environment variable")
        return original_getitem(environment, name)

    monkeypatch.setattr(type(os.environ), "__getitem__", public_only)
    original_open = Path.open

    def safe_open(path, *args, **kwargs):
        for candidate in (path, path.resolve()):
            if any(part.lower() == "data" or "credential" in part.lower()
                   or part.lower().startswith(".env") for part in candidate.parts):
                pytest.fail("Prebuilt preflight opened an excluded secret path")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", safe_open)

    def prepare(*, images=55, **provider):
        setup[4].update(provider)
        plan = deepcopy(setup[2])
        plan["scenarios"][0]["actions"] = [{"kind": "click"} for _ in range(images - 2)]
        registry = prebuilt_bundle(setup, tmp_path, plan=plan)
        manifest, _ = manifest_fixture(setup, tmp_path, ids=("T1",))
        output = tmp_path / "output"
        environment = {name: os.environ.get(name) for name in PUBLIC_ENV}
        policy = deepcopy(setup[4])
        try:
            asyncio.run(driver.run(manifest, output, prepare_only=True, prebuilt_candidates=registry))
        finally:
            assert {name: os.environ.get(name) for name in PUBLIC_ENV} == environment
            assert setup[4] == policy
            assert not setup[-2] and not setup[-1]
        assert driver.read(output / "preflight.json")["model_calls"] == 0
        assert driver.read(output / "progress.json")["status"] == "PREPARED"
        return output

    return prepare


@pytest.mark.parametrize("protocol,base", [
    ("openai", CN_BASE),
    ("anthropic", "https://wrong.invalid/v1"),
    ("openai", "https://wrong.invalid/v1"),
    ("invalid-inherited-protocol", "https://wrong.invalid/v1"),
    (None, None),
])
def test_cn_minimax_55_uses_manifest_without_credentials_and_restores_environment(
        preflight, monkeypatch, protocol, base):
    for name, value in (("JUDGE_API_PROTOCOL", protocol), ("JUDGE_BASE_URL", base)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    output = preflight()
    frozen = driver.read(output / "frozen-batch.json")
    assert frozen["prebuilt_candidates"]["descriptors"]["T1/C1"]["plan_sha256"]


@pytest.mark.parametrize("provider", [
    {"harness": STEP},
    {"base_url": "https://api.minimax.io/anthropic"},
    {"base_url": "https://api.minimax.cn.attacker.invalid/anthropic"},
    {"base_url": "https://api.minimax.cn/anthropic-proxy"},
    {"api_protocol": "openai"},
    {"harness": "deepseek-api+MiniMax-M3.1"},
])
def test_inherited_cn_minimax_cannot_widen_other_manifest_domains(preflight, monkeypatch, provider):
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "anthropic")
    monkeypatch.setenv("JUDGE_BASE_URL", CN_BASE)
    with pytest.raises(driver.InvalidAttempt, match="planned 55 screenshots exceeds the 48-image"):
        preflight(**provider)


def test_step_48_image_legacy_allowance_still_passes(preflight, monkeypatch):
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "anthropic")
    monkeypatch.setenv("JUDGE_BASE_URL", CN_BASE)
    preflight(images=48, harness=STEP)


@pytest.mark.parametrize("base", ["", None])
def test_empty_manifest_endpoint_cannot_use_inherited_fallback(preflight, monkeypatch, base):
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "anthropic")
    monkeypatch.setenv("JUDGE_BASE_URL", CN_BASE)
    monkeypatch.setenv("DEEPSEEK_BASE_URL", CN_BASE)
    with pytest.raises(ValueError, match="protocol and base URL must be nonempty strings"):
        preflight(base_url=base)


def test_preflight_restores_environment_after_unexpected_validator_exception(preflight, monkeypatch):
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.delenv("JUDGE_BASE_URL", raising=False)

    def fail(plan, *, harness_id):
        assert harness_id == MINIMAX
        assert os.environ["JUDGE_API_PROTOCOL"] == "anthropic"
        assert os.environ["JUDGE_BASE_URL"] == CN_BASE
        raise RuntimeError("local validator failed")

    monkeypatch.setattr(driver, "validate_plan_image_budget", fail)
    with pytest.raises(RuntimeError, match="local validator failed"):
        preflight()

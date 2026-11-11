import asyncio
import json

import pytest

from app.services.scene_harness import invoke_json
from test_single_atom_scene_transport import material


def write_material(work):
    supplied = material()
    (work / "source").mkdir()
    (work / "source/index.html").write_text("<html>original</html>")
    (work / "screenshots").mkdir()
    for name in ("request.json", "plan.json", "runtime.json"):
        (work / name).write_text(json.dumps(supplied[name]))


def test_prepared_group_matches_dispatch_without_writes_or_provider_calls(tmp_path, monkeypatch):
    import app.services.deepseek_judge as provider

    write_material(tmp_path)
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.json")}
    calls = []

    def fake_call(work, prompt, name, model, timeout, images):
        calls.append((prompt, images))
        return {"valid": True, "scenarios": []}

    monkeypatch.setattr(provider, "invoke_deepseek_json", fake_call)
    kwargs = {"scenario_ids": ["play"], "check_scope": [
        ("play", "a", "default"), ("play", "b", "default")]}
    prepared = asyncio.run(invoke_json(
        tmp_path, "Judge.", "judgment-parent", "deepseek-api+test", 10,
        prepare_only=True, **kwargs))
    assert not calls
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.json")} == before
    assert prepared["prompt_chars"] == len(prepared["prompt"])
    asyncio.run(invoke_json(
        tmp_path, "Judge.", "judgment-parent", "deepseek-api+test", 10, **kwargs))
    assert calls == [(prepared["prompt"], prepared["images"])]


def test_preparation_reports_oversized_input_for_local_partition_without_dispatch(tmp_path, monkeypatch):
    import app.services.deepseek_judge as provider

    write_material(tmp_path)
    path = tmp_path / "request.json"
    request = json.loads(path.read_text())
    request["large_frozen_context"] = "x" * 960_000
    path.write_text(json.dumps(request))
    monkeypatch.setattr(provider, "invoke_deepseek_json",
                        lambda *a, **kw: pytest.fail("measurement cannot invoke a provider"))
    prepared = asyncio.run(invoke_json(
        tmp_path, "Judge.", "judgment-parent", "deepseek-api+test", 10,
        scenario_ids=["play"], check_scope=[("play", "a", "default")], prepare_only=True))
    assert not prepared["within_character_budget"]
    assert prepared["prompt_chars"] > 950_000
    assert not list(tmp_path.glob("judgment*-request.json"))


def test_preparation_requires_explicit_scope_before_any_request_is_written(tmp_path):
    with pytest.raises(ValueError, match="explicit judgment scenarios"):
        asyncio.run(invoke_json(tmp_path, "Judge.", "judgment", "deepseek-api+test", 10,
                                prepare_only=True))


def test_preparation_never_enters_automatic_batch_dispatch(tmp_path, monkeypatch):
    import app.services.deepseek_judge as provider

    write_material(tmp_path)
    runtime = json.loads((tmp_path / "runtime.json").read_text())
    runtime[1]["events"] = []
    for index in range(49):
        path = f"screenshots/{index}.png"
        (tmp_path / path).write_bytes(f"frame-{index}".encode())
        runtime[1]["events"].append({"screenshot": path, "t_ms": index})
    (tmp_path / "runtime.json").write_text(json.dumps(runtime))
    monkeypatch.setattr(provider, "invoke_deepseek_json",
                        lambda *a, **kw: pytest.fail("preparation cannot start automatic batches"))
    prepared = asyncio.run(invoke_json(
        tmp_path, "Judge.", "judgment", "deepseek-api+test", 10,
        scenario_ids=["play"], prepare_only=True))
    assert len(prepared["images"]) == 49 > prepared["image_limit"]
    assert not list(tmp_path.glob("judgment*-request.json"))
    assert not (tmp_path / "judgment-capacity.json").exists()

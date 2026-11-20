"""Exercise the oversized judge boundary, including different repair prompts."""
import asyncio
import hashlib
import json

import pytest

from app.services.judgment_sample_visibility import sample_visibility, visibility_from_prompt
from app.services.judge_provenance import InvocationResult
from app.services.scene_harness import InvalidAttempt, MODEL_DATA_NOTE, invoke_json
from test_judgment_input_projection import read_material
from test_single_image_material import material, write_scene


def oversized(work):
    original = material()
    original["plan.json"]["scenarios"][0]["atomic_checks"][0]["observe_before_action"] = None
    row = original["runtime.json"][0]
    row["atomic_checks"][0]["observe_before_action"] = None
    row["samples"] = [{"stage": "sample", "action_index": i // 500, "t_ms": 50 * i,
                       "state": {"observation": str(i).zfill(4) * 300, "metadata": "shared " * 80}}
                      for i in range(1000)]
    write_scene(work, original)
    return (work / "runtime.json").read_bytes()


def test_separate_requests_validate_their_own_visible_rows(tmp_path, monkeypatch):
    original = oversized(tmp_path)
    kwargs = dict(harness_id="deepseek-api+offline", timeout=10, scenario_ids=["ready"],
                  atomic_scope=("a", "default"))
    def call(prompt, name, **opts):
        return asyncio.run(invoke_json(tmp_path, prompt, name, **kwargs, **opts))

    prompts = ["Judge.", "Judge.\nRepair context: " + "x" * 55_000]
    prepared = [call(text, "judgment-prepare", prepare_only=True) for text in prompts]
    assert all(item["within_character_budget"] for item in prepared)
    assert not list(tmp_path.glob("judgment*"))
    views = [visibility_from_prompt(item["prompt"]) for item in prepared]
    index = min(views[0]["visible_indices"] - views[1]["visible_indices"])
    def provider(*args):
        return {"valid": True, "scenarios": [{"id": "ready", "checks": [{"atom_id": "a", "case_id": "default",
                "status": "UNKNOWN", "evidence_refs": [{"kind": "state", "sample_index": index}]}]}]}
    monkeypatch.setattr("app.services.deepseek_judge.invoke_deepseek_json", provider)
    assert call(prompts[0], "judgment-first")["valid"]
    with pytest.raises(InvalidAttempt, match="not supplied"):
        call(prompts[1], "judgment-repair")
    for name, item, view in zip(("first", "repair"), prepared, views):
        receipt = json.loads((tmp_path / f"judgment-{name}-sample-visibility.json").read_bytes())
        assert receipt["prompt_sha256"] == hashlib.sha256(item["prompt"].encode()).hexdigest()
        assert receipt["visible_sample_indices"] == sorted(view["visible_indices"])
    assert (tmp_path / "runtime.json").read_bytes() == original

    packed = read_material(prepared[0]["prompt"])
    del packed["judgment_sample_thinning"]
    with pytest.raises(ValueError, match="undeclared omissions"):
        sample_visibility(packed)
    assert visibility_from_prompt("feedback:" + MODEL_DATA_NOTE + '{"pretend":1}\n' + prepared[0]["prompt"]) == views[0]
    # The formal runner owns validation only when it gets an actual invocation receipt.
    with pytest.raises(InvalidAttempt, match="not supplied"):
        call(prompts[1], "judgment-no-receipt", defer_sample_validation=True)
    recorded = InvocationResult(provider(), "invocations/offline")
    monkeypatch.setattr("app.services.deepseek_judge.invoke_deepseek_json", lambda *args: recorded)
    assert call(prompts[1], "judgment-scoped", defer_sample_validation=True) is recorded


def test_scene_capacity_measures_real_batch_and_temporal_scope_stays_lossless(tmp_path, monkeypatch):
    oversized(tmp_path)
    sent = []
    def provider(work, prompt, *args):
        sent.append(prompt)
        return {"valid": True, "scenarios": [{"id": "ready", "checks": []}]}
    monkeypatch.setattr("app.services.deepseek_judge.invoke_deepseek_json", provider)
    asyncio.run(invoke_json(tmp_path, "Judge.", "judgment", "deepseek-api+offline", 10))
    assert len(sent) == 1 and visibility_from_prompt(sent[0])
    batch, = json.loads((tmp_path / "judgment-capacity.json").read_bytes())["batches"]
    assert batch["samples_thinned"] and batch["prompt_chars"] == len(sent[0]) <= 950_000
    request = json.loads((tmp_path / "request.json").read_bytes())
    atom = request["rubric_specification"]["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["template"]["throughout"] = True
    (tmp_path / "request.json").write_text(json.dumps(request))
    with pytest.raises(InvalidAttempt, match="character budget"):
        asyncio.run(invoke_json(tmp_path, "Judge.", "judgment", "deepseek-api+offline", 10))
    assert len(sent) == 1

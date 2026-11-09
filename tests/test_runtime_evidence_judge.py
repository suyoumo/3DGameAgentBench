import json

import pytest
from diagnostic_test_support import observation

from scripts.evidence_routing import atom_route
from scripts.runtime_evidence_judge import evaluate_runtime, runtime_atoms


def atom(atom_id="logic", dimension="LOGIC", kinds=("state", "image", "code")):
    return {"id": atom_id, "dimension": dimension,
            "contract": {"input_or_trigger": "读取当前状态", "evidence": [{"kind": kind} for kind in kinds]}}


def spec():
    return {"detailed_rubrics": {"rubrics": [
        {"criterion_id": "C1", "original_text": "runtime", "atoms": [atom()]},
    ]}}


def test_runtime_route_uses_contract_not_dimension():
    assert atom_route(atom()) == "runtime_state"
    assert atom_route(atom(kinds=("code",))) == "static_source"
    assert atom_route(atom(kinds=("geometry", "state"))) == "runtime_unsupported"
    assert atom_route(atom(dimension="VISUAL", kinds=("image",))) == "native_visual"


def test_unmapped_trigger_is_recorded_without_a_paid_retry(tmp_path):
    evidence = tmp_path / "capture"
    evidence.mkdir()
    (evidence / "evidence.json").write_text(json.dumps({"snapshots": [], "source_file_hashes": {}}))
    document = spec()
    document["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["input_or_trigger"] = "click the enemy"
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps(document))
    def forbidden(*args):
        pytest.fail("unmapped trigger must not invoke the model")
    result = evaluate_runtime({"task": "T1", "checkpoint": 1, "model": "fixture",
        "specification": str(specification), "evidence_dir": str(evidence), "output": str(tmp_path / "out")},
        model_call=forbidden)
    assert result["missing_judgments"] == 2
    assert result["stability"] is None
    skipped = list((tmp_path / "out").rglob("judgment-skip.json"))
    assert len(skipped) == 2
    assert all(json.loads(path.read_text())["remote_call_made"] is False for path in skipped)


def test_runtime_judge_reuses_existing_state_and_image_evidence(tmp_path):
    evidence_dir = tmp_path / "evidence"
    (evidence_dir / "screenshots").mkdir(parents=True)
    (evidence_dir / "screenshots/title.jpg").write_bytes(b"image")
    evidence = {"snapshots": [{"label": "file-title", "path": "title.jpg", "state": {"hp": 100}}],
                "source_file_hashes": {"index.html": "a" * 64}, "evidence_sha256": "e" * 64,
                "new_game_execution": True}
    (evidence_dir / "evidence.json").write_text(json.dumps(evidence))
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps(spec()))
    calls = []

    def model(work, prompt, name, model, timeout, images):
        calls.append(images)
        (work / "judgment-process.json").write_text('{"status":"completed"}')
        return observation(label="file-title", reasoning="observed")

    config = {"task": "T001", "checkpoint": 1, "model": "opus5.5",
              "specification": str(specification), "evidence_dir": str(evidence_dir),
              "output": str(tmp_path / "out"), "repeats": 2, "workers": 1}
    first = evaluate_runtime(config, model_call=model)
    second = evaluate_runtime(config, model_call=model)
    assert len(calls) == 2
    assert all(images == [evidence_dir / "screenshots/title.jpg"] for images in calls)
    assert first["atom_count"] == 1
    assert first["all_state_agreement"] == 1.0
    assert first["new_game_execution"] is False
    assert first["evidence_new_game_execution"] is True
    assert second["atoms"][0]["static_code_required"] is True


def test_runtime_atoms_exclude_code_only_and_unsupported_geometry():
    document = spec()
    document["detailed_rubrics"]["rubrics"][0]["atoms"] += [
        atom("code", kinds=("code",)), atom("geometry", kinds=("geometry", "state"))]
    assert [row[1]["id"] for row in runtime_atoms(document)] == ["logic"]


@pytest.mark.parametrize("with_images", [False, True])
def test_runtime_prompt_preserves_native_state_without_local_identity(tmp_path, with_images):
    evidence_dir = tmp_path / "capture"
    (evidence_dir / "screenshots").mkdir(parents=True)
    (evidence_dir / "screenshots/known_failure.jpg").write_bytes(b"image")
    evidence = {
        "source": "/private/known_failure", "model": "model-to-score",
        "source_file_hashes": {}, "evidence_sha256": "e" * 64,
        "snapshots": [{"label": "observed", "path": "known_failure.jpg",
                       "state": {"hp": 37, "phase": "playing"}}],
        "events": [{"kind": "damage", "value": 63}],
    }
    raw = json.dumps(evidence)
    (evidence_dir / "evidence.json").write_text(raw)
    kinds = ("state", "image") if with_images else ("state",)
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps({"detailed_rubrics": {"rubrics": [
        {"criterion_id": "C1", "original_text": "health", "atoms": [atom(kinds=kinds)]}]}}))
    calls = []

    def model(work, prompt, name, model, timeout, images):
        payload = json.loads(prompt.split("\n\n", 1)[1])
        visible = payload["evidence"]
        assert "known_failure" not in prompt and "model-to-score" not in prompt
        snapshot = visible["snapshots"][0]
        assert snapshot["state"] == {"hp": 37, "phase": "playing"}
        assert visible["events"] == [{"kind": "damage", "value": 63}]
        assert ("image_index" in snapshot) is with_images
        assert len(images) == int(with_images)
        calls.append(prompt)
        return observation(label="observed", reasoning="Observed health is 37")

    result = evaluate_runtime({
        "task": "T1", "checkpoint": 1, "model": "fixture",
        "specification": str(specification), "evidence_dir": str(evidence_dir),
        "output": str(tmp_path / "out"), "workers": 1,
    }, model_call=model)
    assert len(calls) == 2 and result["successful_judgments"] == 2
    assert (evidence_dir / "evidence.json").read_text() == raw


def test_runtime_cache_does_not_mix_judge_models(tmp_path):
    evidence_dir = tmp_path / "evidence"
    (evidence_dir / "screenshots").mkdir(parents=True)
    (evidence_dir / "screenshots/title.jpg").write_bytes(b"image")
    evidence = {"snapshots": [{"label": "file-title", "path": "title.jpg", "state": {"hp": 100}}],
                "source_file_hashes": {}, "evidence_sha256": "e" * 64, "new_game_execution": True}
    (evidence_dir / "evidence.json").write_text(json.dumps(evidence))
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps(spec()))
    calls = []

    def model(work, prompt, name, model, timeout, images):
        calls.append(model)
        (work / "judgment-process.json").write_text(json.dumps({"status": "completed", "model": model}))
        return {"verdict": "UNKNOWN", "evidence_snapshots": [], "reasoning": "not captured"}

    config = {"task": "T001", "checkpoint": 1, "model": "opus5.5",
              "specification": str(specification), "evidence_dir": str(evidence_dir),
              "output": str(tmp_path / "out"), "repeats": 2, "workers": 1}
    evaluate_runtime(config, model_call=model)
    evaluate_runtime(config, model_call=model)
    assert calls == ["deepseek-flash", "deepseek-flash"]
    with pytest.raises(ValueError, match="cross-model cache import"):
        evaluate_runtime(config | {"judge_model": "step-5-preview",
                                   "accepted_cache_models": ["deepseek-flash"]}, model_call=model)
    with pytest.raises(ValueError, match="identity changed"):
        evaluate_runtime(config | {"judge_model": "step-5-preview"}, model_call=model)
    evaluate_runtime(config | {"judge_model": "step-5-preview", "output": str(tmp_path / "other-model")}, model_call=model)
    assert calls == ["deepseek-flash", "deepseek-flash", "step-5-preview", "step-5-preview"]


def test_runtime_atom_scope_crops_prompt_images_and_cache(tmp_path):
    import hashlib

    raw = json.dumps(spec()).encode()
    specification = tmp_path / "spec.json"
    specification.write_bytes(raw)
    evidence_dir = tmp_path / "evidence"
    (evidence_dir / "screenshots").mkdir(parents=True)
    labels = ["file-title", "started", "action-01", "action-02", "action-03", "reset"]
    for label in labels:
        (evidence_dir / "screenshots" / f"{label}.jpg").write_bytes(b"image")
    evidence = {"snapshots": [{"label": label, "path": f"{label}.jpg", "state": {"hp": 100}}
                              for label in labels],
                "source_file_hashes": {}, "evidence_sha256": "e" * 64,
                "new_game_execution": True}
    (evidence_dir / "evidence.json").write_text(json.dumps(evidence))
    plan = {"spec_sha256": hashlib.sha256(raw).hexdigest(), "plan_sha256": "p" * 64,
            "actions": [{"kind": "press", "key": "Enter"}, {"kind": "press", "key": "W"},
                        {"kind": "press", "key": "A"}, {"kind": "press", "key": "R"}],
            "atom_coverage": [{"atom_id": "logic", "status": "covered",
                               "covered_action_indices": [2]}]}
    action_plan = tmp_path / "actions.json"
    action_plan.write_text(json.dumps(plan))
    output = tmp_path / "out"
    calls = []

    def model(work, prompt, name, model, timeout, images):
        payload = json.loads(prompt.split("\n\n", 1)[1])
        assert payload["allowed_evidence_snapshot_labels"] == [row["label"] for row in payload["evidence"]["snapshots"]]
        calls.append({"labels": [row["label"] for row in payload["evidence"]["snapshots"]],
                      "images": images})
        (work / "judgment-process.json").write_text('{"status":"completed"}')
        return observation(label="action-03", reasoning="observed")

    config = {"task": "T001", "checkpoint": 1, "model": "opus5.5",
              "specification": str(specification), "evidence_dir": str(evidence_dir),
              "output": str(output), "action_plan": str(action_plan),
              "scope_evidence_by_atom": True, "repeats": 2, "workers": 1}
    result = evaluate_runtime(config, model_call=model)
    expected_labels = ["file-title", "started", "action-02", "action-03", "reset"]
    assert calls == [{"labels": expected_labels,
                      "images": [evidence_dir / "screenshots" / f"{label}.jpg"
                                 for label in expected_labels]}] * 2
    scope = result["atoms"][0]["evidence_scope"]
    assert scope["snapshot_labels"] == expected_labels
    assert len(scope["scope_sha256"]) == 64
    cached = json.loads((output / "logic" / "repeat-01" / "judgment.json").read_text())
    assert cached["scope_sha256"] == scope["scope_sha256"]
    evaluate_runtime(config, model_call=model)
    assert len(calls) == 2


def test_runtime_uses_only_the_selected_supported_alternative(tmp_path):
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir()
    (evidence_dir / "evidence.json").write_text(json.dumps({
        "snapshots": [], "inputs": [], "source_file_hashes": {}, "evidence_sha256": "legacy"}))
    document = spec()
    document["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"] = {
        "input_or_trigger": "读取当前状态", "evidence": [{"kind": "state"}],
        "evidence_any_of": [[{"kind": "event"}], [{"kind": "image"}, {"kind": "audio"}]]}
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps(document))
    calls = []
    def model(work, prompt, name, model, timeout, images):
        payload = json.loads(prompt.split("\n\n", 1)[1])
        assert payload["allowed_evidence_snapshot_labels"] == [row["label"] for row in payload["evidence"]["snapshots"]]
        calls.append((images, payload["selected_evidence"]))
        return {"verdict": "UNKNOWN", "reasoning": "missing event"}
    evaluate_runtime({"task": "T1", "checkpoint": 1, "model": "opus", "specification": str(specification),
                      "evidence_dir": str(evidence_dir), "output": str(tmp_path / "out")}, model_call=model)
    assert calls == [([], ["event", "state"])] * 2

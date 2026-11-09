import json
from pathlib import Path

import pytest
from diagnostic_test_support import observation

from app.services.scene_harness import digest_files
from scripts.native_visual_judge import evaluate_visual, json_safe, validate_visual, visual_summary


def spec():
    return {"detailed_rubrics": {"rubrics": [
        {"criterion_id": "C1", "original_text": "visual", "atoms": [
            {"id": "v1", "dimension": "VISUAL", "contract": {"input_or_trigger": "观察当前画面", "evidence": [{"kind": "image"}]}},
            {"id": "l1", "dimension": "LOGIC", "contract": {"evidence": [{"kind": "code"}]}}]}]}}


def test_nonfinite_native_values_are_explicitly_tagged():
    assert json_safe({"a": float("inf"), "b": [float("-inf"), float("nan")], "c": 1.5}) == {
        "a": "Infinity", "b": ["-Infinity", "NaN"], "c": 1.5}


def test_visual_validation_requires_known_image_for_decisive_verdict():
    atom = {"id": "v1", "contract": {"input_or_trigger": "观察当前画面"}}
    with pytest.raises(ValueError, match="unknown snapshot"):
        validate_visual(atom, {"verdict": "PASS", "evidence_snapshots": ["other"]}, {"file-title"})
    with pytest.raises(ValueError, match="requires an image"):
        validate_visual(atom, {"verdict": "FAIL", "evidence_snapshots": []}, {"file-title"})
    row = validate_visual(atom, {"verdict": "UNKNOWN", "evidence_snapshots": []}, {"file-title"})
    assert row["evidence_kind"] == "native_visual"


def test_visual_summary_counts_only_visual_atoms_and_flips():
    repeated = [
        {"v1": {"verdict": "PASS", "judgment_completed": True}, "l1": {"verdict": "FAIL"}},
        {"v1": {"verdict": "UNKNOWN", "judgment_completed": True}, "l1": {"verdict": "FAIL"}},
    ]
    result = visual_summary(spec(), repeated)
    assert result["atom_count"] == 1
    assert result["stable_atom_count"] == 0
    assert result["all_state_agreement"] == 0
    assert result["verdict_counts"] == {"PASS": 1, "UNKNOWN": 1}


def test_visual_round_uses_bound_screenshots_and_cache(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("<html>game</html>", encoding="utf-8")
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps(spec()))
    output = tmp_path / "out"
    (output / "screenshots").mkdir(parents=True)
    (output / "screenshots/title.jpg").write_bytes(b"image")
    evidence = {"snapshots": [{"label": "file-title", "path": "title.jpg", "state": {}}],
                "source_file_hashes": digest_files(source), "evidence_sha256": "e" * 64}
    (output / "evidence.json").write_text(json.dumps(evidence))
    calls = []

    def model(work, prompt, name, model, timeout, images):
        calls.append(images)
        (work / "judgment-process.json").write_text('{"status":"completed"}')
        return observation(label="file-title", reasoning="visible")

    config = {"task": "T001", "checkpoint": 1, "model": "opus5.5",
              "specification": str(specification), "source": str(source),
              "output": str(output), "repeats": 2, "workers": 1, "capture": False}
    first = evaluate_visual(config, model_call=model)
    second = evaluate_visual(config, model_call=model)
    assert len(calls) == 2
    assert all(images == [output / "screenshots/title.jpg"] for images in calls)
    assert first["all_state_agreement"] == 1.0
    assert first["formal_ranking"] is False
    assert first["new_game_execution"] is False
    assert second["all_state_agreement"] == 1.0


def test_visual_prompt_excludes_variant_identity_but_preserves_observations(tmp_path):
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps(spec()))
    prompts = []
    for name in ("candidate", "known_failure"):
        output = tmp_path / name
        (output / "screenshots").mkdir(parents=True)
        (output / "screenshots" / f"{name}.jpg").write_bytes(b"same image")
        evidence = {
            "model": name, "source": f"/private/{name}", "capture_id": name,
            "source_file_hashes": {}, "evidence_sha256": name,
            "inputs": [{"kind": "navigation", "entry": f"{name}.html", "start_ms": 0, "end_ms": 1}],
            "capture_capabilities": {"continuous_visual": False},
            "snapshots": [{"label": "file-title", "path": f"{name}.jpg",
                           "state": {"phase": "ready", "hp": 100}, "hud": {"title": "Game"},
                           "after_input_index": 0, "image_start_ms": 2, "image_end_ms": 3}],
            "page_errors": [], "console": [{"type": "log", "text": "observed event", "at_ms": 2}],
        }
        raw = json.dumps(evidence)
        (output / "evidence.json").write_text(raw)

        def model(work, prompt, attempt, model, timeout, images):
            prompts.append(prompt)
            assert len(images) == 1 and images[0].read_bytes() == b"same image"
            return observation(label="file-title", reasoning="visible")

        evaluate_visual({"task": "T1", "checkpoint": 1, "model": name,
                         "specification": str(specification), "output": str(output),
                         "capture": False, "workers": 1}, model_call=model)
        assert (output / "evidence.json").read_text() == raw
    assert len(prompts) == 4 and len(set(prompts)) == 1
    payload = json.loads(prompts[0].split("\n\n", 1)[1])
    visible = payload["evidence"]
    assert not {"model", "source", "source_file_hashes", "capture_id", "evidence_sha256"} & visible.keys()
    assert "entry" not in visible["inputs"][0]
    snapshot = visible["snapshots"][0]
    assert "path" not in snapshot and snapshot["image_index"] == 0
    assert snapshot["state"] == {"phase": "ready", "hp": 100}
    assert snapshot["hud"] == {"title": "Game"}
    assert snapshot["image_end_ms"] == 3
    assert visible["console"][0]["text"] == "observed event"


def test_visual_fail_cannot_be_inferred_from_missing_required_branch():
    atom = {"id": "v1", "contract": {"input_or_trigger": "观察当前画面", "expected": "Projectile points port"}}
    with pytest.raises(ValueError, match="untriggered or uncovered branch"):
        validate_visual(atom, {"verdict": "FAIL", "evidence_snapshots": ["file-title"],
                               "reasoning": "Q was never pressed and the required branch was not captured"},
                        {"file-title"})
    answer = observation("FAIL", reasoning="The actual visible projectile went starboard")
    answer["failure_evidence"] = {
        "basis": "observed_counterexample", "contract_quote": "Projectile points port",
        "observed_violation": "The visible projectile points starboard.",
        "preconditions": "The projectile is present in the actual rendering.",
        "why_not_pending": "The current direction is contrary to the required direction."}
    row = validate_visual(atom, answer,
                          {"file-title"}, evidence={"snapshots": [{"label": "file-title", "path": "title.jpg"}]})
    assert row["verdict"] == "FAIL"


def test_action_plan_is_spec_bound_and_preserves_the_complete_sequence(tmp_path):
    import hashlib
    from scripts.native_visual_judge import resolve_action_plan
    raw = json.dumps(spec()).encode()
    plan = {"spec_sha256": hashlib.sha256(raw).hexdigest(), "plan_sha256": "content",
            "uncovered": [{"atom_id": "v1", "reason": "no_explicit_native_key"}],
            "actions": [{"kind": "press", "key": "Enter"}, {"kind": "hold", "key": "W", "ms": 600},
                        {"kind": "press", "key": "R"}]}
    path = tmp_path / "actions.json"
    path.write_text(json.dumps(plan))
    actions, metadata = resolve_action_plan({"action_plan": str(path)}, raw)
    assert [action["key"] for action in actions] == ["Enter", "W", "R"]
    assert metadata["action_plan_uncovered"][0]["atom_id"] == "v1"
    assert len(metadata["action_plan_sha256"]) == 64
    with pytest.raises(ValueError, match="different specification"):
        resolve_action_plan({"action_plan": str(path)}, b"{}")


def test_empty_visual_round_preserves_identity_metadata(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("<html>game</html>")
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps({"detailed_rubrics": {"rubrics": [
        {"criterion_id": "C1", "original_text": "logic", "atoms": [
            {"id": "l1", "dimension": "LOGIC", "contract": {"evidence": [{"kind": "code"}]}}]}]}}))
    output = tmp_path / "out"
    output.mkdir()
    (output / "evidence.json").write_text(json.dumps({
        "snapshots": [], "source_file_hashes": digest_files(source), "evidence_sha256": "e" * 64,
        "new_game_execution": True}))
    result = evaluate_visual({"task": "T001", "checkpoint": 3, "model": "opus5.5",
                              "specification": str(specification), "source": str(source),
                              "output": str(output), "capture": False})
    assert result["task"] == "T001"
    assert result["checkpoint"] == 3
    assert result["formal_ranking"] is False
    assert len(result["evidence_sha256"]) == 64
    assert result["evidence_sha256"] != "e" * 64
    assert result["new_game_execution"] is False
    assert result["evidence_new_game_execution"] is True


def test_atom_scoped_evidence_crops_prompt_images_and_binds_cache(tmp_path):
    import hashlib

    document = spec()
    document["detailed_rubrics"]["rubrics"][0]["atoms"].append(
        {"id": "v2", "dimension": "VISUAL", "contract": {"input_or_trigger": "观察当前画面", "evidence": [{"kind": "image"}]}})
    raw = json.dumps(document).encode()
    specification = tmp_path / "spec.json"
    specification.write_bytes(raw)
    labels = ["file-title", "started", "action-01", "action-02", "action-03", "action-04", "reset"]
    output = tmp_path / "out"
    (output / "screenshots").mkdir(parents=True)
    for label in labels:
        (output / "screenshots" / f"{label}.jpg").write_bytes(b"image")
    evidence = {"snapshots": [{"label": label, "path": f"{label}.jpg", "state": {}}
                              for label in labels],
                "source_file_hashes": {}, "evidence_sha256": "e" * 64,
                "new_game_execution": True}
    (output / "evidence.json").write_text(json.dumps(evidence))
    plan = {"spec_sha256": hashlib.sha256(raw).hexdigest(), "plan_sha256": "p" * 64,
            "actions": [{"kind": "press", "key": "Enter"}, {"kind": "press", "key": "W"},
                        {"kind": "press", "key": "A"}, {"kind": "press", "key": "R"}],
            "atom_coverage": [
                {"atom_id": "v1", "status": "covered", "covered_action_indices": [2]},
                {"atom_id": "v2", "status": "uncovered", "covered_action_indices": []}],
            "uncovered": []}
    action_plan = tmp_path / "actions.json"
    action_plan.write_text(json.dumps(plan))
    calls = []

    def model(work, prompt, name, model, timeout, images):
        payload = json.loads(prompt.split("\n\n", 1)[1])
        assert payload["allowed_evidence_snapshot_labels"] == [row["label"] for row in payload["evidence"]["snapshots"]]
        calls.append({"atom_id": payload["atom"]["id"],
                      "labels": [row["label"] for row in payload["evidence"]["snapshots"]],
                      "images": images})
        (work / "judgment-process.json").write_text('{"status":"completed"}')
        return observation(label="started", reasoning="visible")

    config = {"task": "T001", "checkpoint": 1, "model": "opus5.5",
              "specification": str(specification), "output": str(output), "capture": False,
              "action_plan": str(action_plan), "scope_evidence_by_atom": True,
              "repeats": 2, "workers": 1}
    first = evaluate_visual(config, model_call=model)
    rows = {row["atom_id"]: row for row in first["atoms"]}
    assert calls[0]["labels"] == ["file-title", "started", "action-02", "action-03", "reset"]
    assert calls[2]["labels"] == ["file-title", "started", "reset"]
    for call in calls:
        assert call["images"] == [output / "screenshots" / f"{label}.jpg" for label in call["labels"]]
    assert rows["v1"]["evidence_scope"]["snapshot_labels"] == calls[0]["labels"]
    assert rows["v2"]["evidence_scope"]["snapshot_labels"] == calls[2]["labels"]
    first_scope = rows["v1"]["evidence_scope"]["scope_sha256"]
    assert len(first_scope) == 64
    cached = json.loads((output / "v1" / "repeat-01" / "judgment.json").read_text())
    assert cached["scope_sha256"] == first_scope

    evaluate_visual(config, model_call=model)
    assert len(calls) == 4
    plan["atom_coverage"][0]["covered_action_indices"] = [3]
    action_plan.write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="identity changed"):
        evaluate_visual(config, model_call=model)
    changed = evaluate_visual(config | {"output": str(tmp_path / "new"), "evidence_dir": str(output)}, model_call=model)
    assert len(calls) == 8
    changed_scope = changed["atoms"][0]["evidence_scope"]
    assert changed_scope["scope_sha256"] != first_scope
    assert changed_scope["snapshot_labels"] == [
        "file-title", "started", "action-03", "action-04", "reset"]
    assert len(json.loads((output / "evidence.json").read_text())["snapshots"]) == len(labels)


def test_scope_disabled_or_missing_action_plan_keeps_original_evidence():
    from scripts.native_visual_judge import scope_evidence_for_atom

    evidence = {"evidence_sha256": "e" * 64,
                "snapshots": [{"label": "file-title"}, {"label": "action-01"}]}
    metadata = {"action_plan_sha256": "a" * 64,
                "action_plan_atom_coverage": [{"atom_id": "v1", "covered_action_indices": []}]}
    scoped, scope = scope_evidence_for_atom("v1", evidence, enabled=True)
    assert scoped is evidence and scope is None
    scoped, scope = scope_evidence_for_atom("v1", evidence, metadata, enabled=False)
    assert scoped is evidence and scope is None


@pytest.mark.parametrize("changed", ["spec", "image", "state", "prompt"])
def test_visual_cache_rehashes_actual_evidence_and_freezes_inputs(tmp_path, monkeypatch, changed):
    import scripts.native_visual_judge as module
    output = tmp_path / "out"
    (output / "screenshots").mkdir(parents=True)
    image = output / "screenshots/title.jpg"
    image.write_bytes(b"before")
    evidence = {"snapshots": [{"label": "file-title", "path": "title.jpg", "state": {}}],
                "source_file_hashes": {}, "evidence_sha256": "unchanged-claimed-hash"}
    evidence_path = output / "evidence.json"
    evidence_path.write_text(json.dumps(evidence))
    document = spec()
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps(document))
    config = {"task": "T1", "checkpoint": 1, "model": "opus", "specification": str(specification),
              "output": str(output), "capture": False, "workers": 1}
    calls = []
    def model(*args):
        calls.append(1)
        return observation(label="file-title", reasoning="visible")
    evaluate_visual(config, model_call=model)
    prompt_path = output / "v1/repeat-01/prompt.txt"
    old_prompt = prompt_path.read_bytes()
    if changed == "spec":
        document["detailed_rubrics"]["rubrics"][0]["original_text"] = "different condition"
        specification.write_text(json.dumps(document))
    elif changed == "image":
        image.write_bytes(b"different-image")
    elif changed == "state":
        evidence["snapshots"][0]["state"] = {"changed": True}
        evidence_path.write_text(json.dumps(evidence))
    else:
        monkeypatch.setattr(module, "PROMPT", module.PROMPT + "different policy")
    with pytest.raises(ValueError, match="identity changed"):
        evaluate_visual(config, model_call=model)
    assert calls == [1, 1]
    assert prompt_path.read_bytes() == old_prompt


def test_visual_plan_selects_image_evidence_even_for_logic_atoms(tmp_path):
    document = spec()
    atoms = document["detailed_rubrics"]["rubrics"][0]["atoms"]
    atoms[0]["dimension"] = "LOGIC"
    atoms[1]["dimension"] = "VISUAL"
    from scripts.native_visual_judge import visual_atoms
    assert [a["id"] for _, a in visual_atoms(document)] == ["v1"]

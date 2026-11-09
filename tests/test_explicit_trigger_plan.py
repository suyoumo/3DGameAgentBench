import hashlib
import json

import pytest

from diagnostic_test_support import observation
from scripts.native_visual_judge import evaluate_visual, resolve_action_plan
from scripts.runtime_evidence_judge import evaluate_runtime


def inputs(tmp_path, channel="visual"):
    trigger = "观察并原生移动、转向玩家。"
    atom = {"id": "player", "dimension": "VISUAL", "contract": {
        "input_or_trigger": trigger, "expected": "Player is visible",
        "evidence": [{"kind": "image" if channel == "visual" else "state"}]}}
    spec = {"detailed_rubrics": {"rubrics": [
        {"criterion_id": "C1", "original_text": "Player is visible", "atoms": [atom]}]}}
    raw = json.dumps(spec).encode()
    spec_path = tmp_path / "spec.json"
    spec_path.write_bytes(raw)
    actions = [{"kind": "press", "key": "Enter"}, {"kind": "hold", "key": "d", "ms": 250}]
    plan = {"spec_sha256": hashlib.sha256(raw).hexdigest(), "actions": actions,
            "atom_coverage": [{"atom_id": "player", "covered_action_indices": [1],
                              "trigger_mapping": {"input_or_trigger": trigger, "actions": actions}}]}
    plan_path = tmp_path / "actions.json"
    plan_path.write_text(json.dumps(plan))
    return raw, spec_path, plan, plan_path


@pytest.mark.parametrize("channel", ["visual", "runtime"])
def test_explicit_mapping_reaches_prompt_validation_and_cache_without_scoping(tmp_path, channel):
    _, spec_path, plan, plan_path = inputs(tmp_path, channel)
    evidence = tmp_path / "capture"
    (evidence / "screenshots").mkdir(parents=True)
    (evidence / "screenshots/observed.jpg").write_bytes(b"image")
    (evidence / "evidence.json").write_text(json.dumps({
        "inputs": [{"kind": "navigation"}, *plan["actions"]],
        "snapshots": [{"label": "observed", "path": "observed.jpg", "after_input_index": 2,
                       "state": {"player": {"x": 1, "heading": 90}}}],
        "source_file_hashes": {}, "evidence_sha256": "e" * 64}))
    calls = []

    def model(work, prompt, name, model, timeout, images):
        payload = json.loads(prompt.split("\n\n", 1)[1])
        assert payload["required_native_inputs"] == plan["actions"]
        assert payload["atom"]["contract"]["input_or_trigger"] == "观察并原生移动、转向玩家。"
        calls.append(prompt)
        result = observation(label="observed")
        result["coverage"].update(trigger="observed", input_indices=[1, 2])
        return result

    config = {"task": "T175", "checkpoint": 1, "model": "fixture", "capture": False,
              "specification": str(spec_path), "action_plan": str(plan_path),
              "evidence_dir": str(evidence), "output": str(tmp_path / "out"), "workers": 1}
    evaluate = evaluate_visual if channel == "visual" else evaluate_runtime
    result = evaluate(config, model_call=model)
    assert result["successful_judgments"] == 2 and result["stable_atom_count"] == 1
    evaluate(config, model_call=model)
    assert len(calls) == 2
    plan["atom_coverage"][0]["trigger_mapping"]["actions"] = plan["actions"][:1]
    plan_path.write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="identity changed"):
        evaluate(config, model_call=model)
    assert len(calls) == 2


def test_mapping_cannot_claim_actions_absent_from_its_frozen_plan(tmp_path):
    raw, _, plan, plan_path = inputs(tmp_path)
    plan["atom_coverage"][0]["trigger_mapping"]["actions"] = [{"kind": "hold", "key": "w", "ms": 250}]
    plan_path.write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="absent from the frozen"):
        resolve_action_plan({"action_plan": str(plan_path)}, raw)


def test_mapping_rejects_duplicate_or_unknown_atom_bindings(tmp_path):
    raw, _, plan, plan_path = inputs(tmp_path)
    plan["atom_coverage"].append(dict(plan["atom_coverage"][0]))
    plan_path.write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="one known atom exactly once"):
        resolve_action_plan({"action_plan": str(plan_path)}, raw)

import copy
import hashlib
import json

import pytest

from app.services.requirement_context import requirement_context_by_atom
from scripts.native_visual_judge import evaluate_visual


def specification():
    source = "Original task\nEnter: start from Ready; R: fully reset after the match ends.\nOther requirements."
    return {
        "detailed_rubrics": {"rubrics": [{"criterion_id": "C1", "original_text": "Show all controls",
            "atoms": [{"id": "controls", "dimension": "VISUAL", "contract": {
                "input_or_trigger": "观察当前画面", "expected": "Show all controls",
                "evidence": [{"kind": "image"}]}},
                {"id": "other", "dimension": "LOGIC", "contract": {"evidence": [{"kind": "code"}]}}]}]},
        "requirement_context": [{"atom_ids": ["controls"], "source_text": source,
            "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
            "excerpts": ["Enter: start from Ready; R: fully reset after the match ends."]}],
    }


def test_context_is_exact_scoped_requirement_not_full_source():
    spec = specification()
    before = copy.deepcopy(spec)
    contexts = requirement_context_by_atom(spec)
    assert set(contexts) == {"controls"}
    assert contexts["controls"]["sources"][0]["excerpts"] == spec["requirement_context"][0]["excerpts"]
    assert "Other requirements" not in json.dumps(contexts)
    assert "source_text" not in json.dumps(contexts)
    assert spec == before


@pytest.mark.parametrize(("field", "value", "error"), [
    ("source_text", "Altered original", "hash mismatch"),
    ("source_sha256", "0" * 64, "hash mismatch"),
    ("excerpts", ["Enter: start; R: reset"], "exact source"),
    ("atom_ids", ["absent"], "known atoms"),
    ("atom_ids", ["controls", "controls"], "exactly once"),
])
def test_invalid_context_rejected_before_paid_call(tmp_path, field, value, error):
    spec = specification()
    spec["requirement_context"][0][field] = value
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec))
    with pytest.raises(ValueError, match=error):
        evaluate_visual({"task": "T016", "checkpoint": 1, "model": "fixture",
                         "specification": str(path), "output": str(tmp_path / "out")},
                        model_call=lambda *args: pytest.fail("invalid source must not be sent"))


@pytest.mark.parametrize("channel", ["visual", "runtime", "static"])
def test_judge_prompt_receives_original_control_inventory(tmp_path, channel):
    from diagnostic_test_support import observation
    from app.services.scene_harness import digest_files
    from scripts.runtime_evidence_judge import evaluate_runtime
    from scripts.static_evidence_judge import evaluate_round
    spec = specification()
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    spec["detailed_rubrics"]["rubrics"][0]["atoms"] = [atom]
    atom["contract"]["evidence"] = [{"kind": {"visual": "image", "runtime": "state", "static": "code"}[channel]}]
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec))
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("<p>Enter: start; R: reset</p>")
    evidence = tmp_path / "evidence"
    (evidence / "screenshots").mkdir(parents=True)
    (evidence / "screenshots/title.png").write_bytes(b"image")
    (evidence / "evidence.json").write_text(json.dumps({
        "snapshots": [{"label": "file-title", "path": "title.png", "state": {"phase": "ready"}}],
        "source_file_hashes": digest_files(source), "evidence_sha256": "e" * 64,
    }))
    calls = []

    def model(work, prompt, name, model, timeout, images):
        payload = json.loads(prompt.split("\n\n", 1)[1])
        context = payload["atoms"][0] if channel == "static" else payload
        assert context["requirement_context"]["sources"][0]["excerpts"] == spec["requirement_context"][0]["excerpts"]
        assert "Other requirements" not in prompt
        calls.append(prompt)
        if channel == "static":
            return {"verdicts": [{"atom_id": "controls", "verdict": "PASS",
                                  "evidence_kind": "code_static",
                                  "source_quote": "Enter: start; R: reset", "reasoning": "Both listed"}]}
        return observation(label="file-title")

    evaluate = {"visual": evaluate_visual, "runtime": evaluate_runtime, "static": evaluate_round}[channel]
    result = evaluate({"task": "T016", "checkpoint": 1, "model": "fixture", "source": str(source),
                              "specification": str(path), "output": str(tmp_path / "out"),
                              "evidence_dir": str(evidence), "capture": False, "workers": 1},
                             model_call=model)
    assert len(calls) == 2 and result["successful_judgments"] == 2

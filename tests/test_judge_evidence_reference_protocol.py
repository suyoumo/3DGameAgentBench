import json
from collections import Counter

import pytest

from app.services.scene_harness import digest_files
from scripts.native_visual_judge import evaluate_visual, validate_visual
from scripts.runtime_evidence_judge import evaluate_runtime
from scripts.static_evidence_judge import evaluate_round


def make_config(tmp_path, channel):
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("const value = 42;")
    kinds = {"static": ["code"], "visual": ["image"], "runtime": ["state", "image"]}[channel]
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps({"detailed_rubrics": {"rubrics": [
        {"criterion_id": "C1", "original_text": "original requirement", "atoms": [
            {"id": "atom", "dimension": "LOGIC", "contract": {
                "expected": "source implementation" if channel == "static" else "observed result",
                "evidence": [{"kind": kind} for kind in kinds]}}]}]}}))
    evidence = tmp_path / "evidence"
    (evidence / "screenshots").mkdir(parents=True)
    (evidence / "screenshots/T016-native_03_action.png").write_bytes(b"image")
    (evidence / "evidence.json").write_text(json.dumps({
        "snapshots": [{"label": "T016-native-03", "path": "T016-native_03_action.png", "state": {}}],
        "source_file_hashes": digest_files(source), "evidence_sha256": "e" * 64}))
    return {"task": "T016", "checkpoint": 1, "model": "game-model", "source": str(source),
            "specification": str(specification), "evidence_dir": str(evidence),
            "output": str(tmp_path / "out"), "repeats": 2, "workers": 1, "capture": False}


def response(channel, valid):
    if channel == "static":
        return {"verdicts": [{"atom_id": "atom", "verdict": "PASS", "evidence_kind": "code_static",
                              "source_quote": "const value = 42;" if valid else "not supplied"}]}
    return {"verdict": "PASS", "evidence_snapshots": ["T016-native-03" if valid else "T016-native-03_action.png"],
            "reasoning": "observed"}


@pytest.mark.parametrize("channel,evaluate", [("visual", evaluate_visual), ("runtime", evaluate_runtime)])
def test_first_prompt_explicitly_lists_scoped_snapshot_labels(tmp_path, channel, evaluate):
    config = make_config(tmp_path, channel)
    calls = []

    def model(work, prompt, name, judge_model, timeout, images):
        payload = json.loads(prompt.split("\n\n", 1)[1])
        assert payload["allowed_evidence_snapshot_labels"] == ["T016-native-03"]
        assert payload["allowed_evidence_snapshot_labels"] == [row["label"] for row in payload["evidence"]["snapshots"]]
        assert payload["allowed_evidence_snapshot_labels"] != [row["path"] for row in payload["evidence"]["snapshots"]]
        assert "never paths, filenames, or invented labels" in prompt
        calls.append(name)
        return response(channel, True)

    result = evaluate(config, model_call=model)
    assert calls == ["judgment", "judgment"]
    assert result["atoms"][0]["verdicts"] == ["PASS", "PASS"]


@pytest.mark.parametrize("channel,evaluate", [
    ("static", evaluate_round), ("visual", evaluate_visual), ("runtime", evaluate_runtime)])
def test_every_repair_attempt_retains_its_transport_logs(tmp_path, channel, evaluate):
    config = make_config(tmp_path, channel)
    counts = Counter()
    names = []

    def model(work, prompt, name, judge_model, timeout, images):
        counts[work] += 1
        attempt = counts[work]
        names.append(name)
        # Emulate the transport file naming contract; each attempted request must survive.
        for suffix in ["-process.json", "-api-response.json", "-raw-response.txt"]:
            (work / (name + suffix)).write_text(json.dumps({"attempt": attempt}))
        return response(channel, attempt == 3)

    result = evaluate(config, model_call=model)
    expected = ["judgment", "judgment-repair-02", "judgment-repair-03"]
    assert names == expected * 2
    for work in counts:
        for attempt, name in enumerate(expected, 1):
            for suffix in ["-process.json", "-api-response.json", "-raw-response.txt"]:
                assert json.loads((work / (name + suffix)).read_text()) == {"attempt": attempt}
    assert result["atoms"][0]["verdicts"] == ["PASS", "PASS"]


@pytest.mark.parametrize("reference", ["T016-native_03_action.png", "screenshots/T016-native_03_action.png", "T016-native-03_action"])
def test_filename_and_path_aliases_are_still_rejected(reference):
    with pytest.raises(ValueError, match="unknown snapshot"):
        validate_visual({"id": "atom"}, {"verdict": "PASS", "evidence_snapshots": [reference]}, {"T016-native-03"})

import json

import pytest

from app.services.evaluation_identity import evidence_identity
from scripts.native_visual_judge import evaluate_visual
from scripts.runtime_evidence_judge import evaluate_runtime


def test_unique_snapshot_labels_bind_distinct_images(tmp_path):
    (tmp_path / "screenshots").mkdir()
    (tmp_path / "screenshots" / "before.jpg").write_bytes(b"before")
    (tmp_path / "screenshots" / "after.jpg").write_bytes(b"after")
    evidence = {"snapshots": [
        {"label": "before", "path": "before.jpg"},
        {"label": "after", "path": "after.jpg"}]}
    original = evidence_identity(tmp_path, evidence)
    (tmp_path / "screenshots" / "after.jpg").write_bytes(b"changed")
    assert evidence_identity(tmp_path, evidence) != original


@pytest.mark.parametrize("label", [None, "", " ", True, ["invalid"]])
def test_snapshot_reference_identity_requires_a_nonempty_string_before_file_read(tmp_path, label):
    with pytest.raises(ValueError, match="snapshot label"):
        evidence_identity(tmp_path, {"snapshots": [{"label": label, "path": "missing.jpg"}]})


@pytest.mark.parametrize("evaluate", [evaluate_visual, evaluate_runtime])
def test_duplicate_labels_are_rejected_before_any_judge_call_or_paid_retry(tmp_path, evaluate):
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps({"detailed_rubrics": {"rubrics": [{
        "criterion_id": "c1", "original_text": "observed",
        "atoms": [{"id": "a1", "dimension": "LOGIC", "contract": {
            "input_or_trigger": "观察当前画面", "expected": "A visible player",
            "evidence": [{"kind": "image"}]}}]}]}}))
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir()
    # Label validation runs before reading either missing image.
    (evidence_dir / "evidence.json").write_text(json.dumps({"snapshots": [
        {"label": "same", "path": "before.jpg"}, {"label": "same", "path": "after.jpg"}]}))
    config = {"task": "T1", "checkpoint": 1, "model": "offline",
              "output": str(tmp_path / "output"), "capture": False,
              "specification": str(specification), "evidence_dir": str(evidence_dir)}
    calls = []

    def unexpected_call(*args, **kwargs):
        calls.append(True)
        pytest.fail("invalid evidence must be rejected before calling the judge")

    with pytest.raises(ValueError, match="duplicate snapshot label"):
        evaluate(config, model_call=unexpected_call)
    assert calls == []
    assert not (tmp_path / "output" / "run-identity.json").exists()

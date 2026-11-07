import json
import io

import pytest

from scripts.merge_evaluation_batch import merge_batch
from scripts.static_evidence_judge import evaluate_round


def prepared_round(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("const x = true;")
    document = {"detailed_rubrics": {"rubrics": [{"criterion_id": "C1", "original_text": "source",
        "weight": 1, "unresolved": [], "atoms": [{"id": "T001.cp1.C1.a1", "dimension": "LOGIC",
        "contract": {"expected": "交付源码", "input_or_trigger": "查看", "evidence": [{"kind": "code"}]}}]}]}}
    specification = tmp_path / "spec.json"
    specification.write_text(json.dumps(document))
    round_dir = tmp_path / "static/T001/cp01"
    config = {"task": "T001", "checkpoint": 1, "model": "opus5.5", "source": str(source),
              "specification": str(specification), "output": str(round_dir), "workers": 1}
    monkeypatch.setenv("JUDGE_API_KEY", "offline-test")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    def transport(request, timeout):
        payload = json.loads(request.data)
        verdict = {"verdicts": [{"atom_id": "T001.cp1.C1.a1", "verdict": "PASS",
                    "evidence_kind": "code_static", "source_quote": "const x = true;"}]}
        return io.BytesIO(json.dumps({"model": payload["model"], "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(verdict)}}]}).encode())
    monkeypatch.setattr("urllib.request.urlopen", transport)
    evaluate_round(config)
    (round_dir / "config.json").write_text(json.dumps(config))
    return round_dir


def test_batch_merge_verifies_identity_and_saved_repeats(tmp_path, monkeypatch):
    prepared_round(tmp_path, monkeypatch)
    results = merge_batch(tmp_path / "static", tmp_path / "merged")
    assert len(results) == 1
    assert results[0]["counts"] == {"PASS": 1}
    assert results[0]["completed_atoms"] == 1
    assert results[0]["stability"] == 1


def test_deleted_repeat_does_not_become_completed_unknown(tmp_path, monkeypatch):
    round_dir = prepared_round(tmp_path, monkeypatch)
    next((round_dir / "repeat-02").rglob("judgment.json")).unlink()
    result = merge_batch(tmp_path / "static", tmp_path / "merged")[0]
    assert result["counts"] == {"UNKNOWN": 1}
    assert result["unjudged_atoms"] == 1
    assert result["stability"] is None


def test_batch_rejects_changed_spec_and_cache(tmp_path, monkeypatch):
    round_dir = prepared_round(tmp_path, monkeypatch)
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(spec_path.read_text() + "\n")
    with pytest.raises(ValueError, match="specification_sha256 mismatch"):
        merge_batch(tmp_path / "static", tmp_path / "merged")

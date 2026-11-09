import json
import sys
import pytest

from scripts.compare_judge_policies import compare_policies, main


def make_round(tmp_path):
    output = tmp_path / "out"
    output.mkdir()
    result = {
        "task": "T001",
        "checkpoint": 1,
        "model": "game-model",
        "judge_model": "judge-v1",
        "specification_sha256": "spec-sha",
        "source_sha256": "source-sha",
        "evaluator_code_sha256": "evaluator-sha",
        "atoms": [
            {"atom_id": "a1", "verdicts": ["PASS", "UNKNOWN"], "all_state_agreement": False},
            {"atom_id": "a2", "verdicts": ["FAIL", "PASS"], "all_state_agreement": False},
            {"atom_id": "uncovered", "verdicts": ["UNKNOWN", "UNKNOWN"], "all_state_agreement": True},
        ],
    }
    (output / "result.json").write_text(json.dumps(result), encoding="utf-8")
    config = {"task": "T001", "checkpoint": 1, "model": "game-model", "output": str(output)}
    config_path = output / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    return config_path, output


def write_recheck(output):
    recheck = {
        "schema": "static-flip-recheck/v1",
        "judge_model": "judge-v1",
        "specification_sha256": "spec-sha",
        "source_sha256": "source-sha",
        "evaluator_code_sha256": "evaluator-sha",
        "atoms": [
            {"atom_id": "a1", "criterion_id": "C1", "original_verdicts": ["PASS", "UNKNOWN"],
             "recheck": {"atom_id": "a1", "verdict": "FAIL"}},
            {"atom_id": "a2", "criterion_id": "C2", "original_verdicts": ["FAIL", "PASS"],
             "recheck": {"atom_id": "a2", "verdict": "UNKNOWN"}},
        ],
    }
    (output / "flip-recheck.json").write_text(json.dumps(recheck), encoding="utf-8")


def test_compares_only_rechecked_atoms_and_reports_direction_changes(tmp_path):
    config_path, output = make_round(tmp_path)
    write_recheck(output)

    report = compare_policies(json.loads(config_path.read_text(encoding="utf-8")))

    assert report["status"] == "available"
    assert report["compared_atom_count"] == 2
    assert report["original_verdict_counts"] == {"PASS": 2, "UNKNOWN": 1, "FAIL": 1}
    assert report["original_round_verdict_counts"] == [
        {"PASS": 1, "UNKNOWN": 0, "FAIL": 1},
        {"PASS": 1, "UNKNOWN": 1, "FAIL": 0},
    ]
    assert report["flip_count"] == 2
    assert report["recheck_verdict_counts"] == {"PASS": 0, "UNKNOWN": 1, "FAIL": 1}
    assert report["direction_changes"] == [
        {"atom_id": "a1", "criterion_id": "C1", "original_verdicts": ["PASS", "UNKNOWN"],
         "recheck_verdict": "FAIL"},
        {"atom_id": "a2", "criterion_id": "C2", "original_verdicts": ["FAIL", "PASS"],
         "recheck_verdict": "UNKNOWN"},
    ]
    assert report["judge_model"] == "judge-v1"
    assert report["specification_sha256"] == "spec-sha"
    assert report["source_sha256"] == "source-sha"
    assert report["evaluator_code_sha256"] == "evaluator-sha"
    assert report["formal_ranking"] is False
    assert report["new_game_execution"] is False
    assert json.loads((output / "flip-policy-comparison.json").read_text(encoding="utf-8")) == report


def test_missing_recheck_writes_unavailable_report_through_cli(tmp_path, monkeypatch, capsys):
    config_path, output = make_round(tmp_path)
    monkeypatch.setattr(sys, "argv", ["compare_judge_policies.py", "--config", str(config_path)])

    main()

    report = json.loads((output / "flip-policy-comparison.json").read_text(encoding="utf-8"))
    assert report["status"] == "unavailable"
    assert report["unavailable_reason"] == "flip-recheck.json is missing"
    assert report["compared_atom_count"] == 0
    assert report["original_verdict_counts"] is None
    assert report["original_round_verdict_counts"] is None
    assert report["flip_count"] is None
    assert report["recheck_verdict_counts"] is None
    assert report["direction_changes"] == []
    assert report["formal_ranking"] is False
    cli_output = json.loads(capsys.readouterr().out)
    assert cli_output == {
        "output": str(output / "flip-policy-comparison.json"),
        "status": "unavailable",
        "compared_atom_count": 0,
    }


@pytest.mark.parametrize("field", ["judge_model", "specification_sha256", "source_sha256", "evaluator_code_sha256"])
def test_rejects_recheck_from_other_identity(tmp_path, field):
    config_path, output = make_round(tmp_path)
    write_recheck(output)
    path = output / "flip-recheck.json"
    value = json.loads(path.read_text())
    value[field] = "different"
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="identity mismatch"):
        compare_policies(json.loads(config_path.read_text()))


def test_recheck_cannot_erase_original_flip(tmp_path):
    config_path, output = make_round(tmp_path)
    write_recheck(output)
    path = output / "flip-recheck.json"
    value = json.loads(path.read_text())
    value["atoms"][0]["original_verdicts"] = ["PASS", "PASS"]
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="Original repeats changed"):
        compare_policies(json.loads(config_path.read_text()))


def bind_recheck(output):
    import hashlib
    from app.services.evidence_contract import canonical_hash

    previous_path = output / "result.json"
    previous = json.loads(previous_path.read_text())
    identity = {"provider": {"max_output_tokens": 32768}, "effective_config": {"judge_model": "judge-v1"}}
    identity["identity_sha256"] = canonical_hash(identity)
    previous.update(run_identity=identity, run_identity_sha256=identity["identity_sha256"])
    previous_path.write_text(json.dumps(previous))
    previous_sha = hashlib.sha256(previous_path.read_bytes()).hexdigest()
    recheck_path = output / "flip-recheck.json"
    recheck = json.loads(recheck_path.read_text())
    identity = {key: value for key, value in identity.items() if key != "identity_sha256"}
    identity.update(purpose="static-flip-recheck", previous_result_sha256=previous_sha)
    identity["identity_sha256"] = canonical_hash(identity)
    recheck.update(previous_result_sha256=previous_sha, run_identity=identity,
                   run_identity_sha256=identity["identity_sha256"])
    recheck_path.write_text(json.dumps(recheck))


def test_legacy_comparison_is_explicitly_unverified(tmp_path):
    config, output = make_round(tmp_path)
    write_recheck(output)
    report = compare_policies(json.loads(config.read_text()))
    assert report["binding_status"] == "legacy_unverified"
    assert report["provenance_status"] == "legacy_unverified"
    assert report["formal_ranking"] is False


def test_bound_comparison_checks_previous_bytes_and_full_identity(tmp_path):
    config, output = make_round(tmp_path)
    write_recheck(output)
    bind_recheck(output)
    assert compare_policies(json.loads(config.read_text()))["binding_status"] == "identity_bound"
    previous = output / "result.json"
    previous.write_text(previous.read_text() + "\n")
    with pytest.raises(ValueError, match="previous_result_sha256"):
        compare_policies(json.loads(config.read_text()))


def test_recheck_cannot_reuse_different_provider_budget(tmp_path):
    from app.services.evidence_contract import canonical_hash

    config, output = make_round(tmp_path)
    write_recheck(output)
    bind_recheck(output)
    path = output / "flip-recheck.json"
    document = json.loads(path.read_text())
    identity = document["run_identity"]
    identity["provider"]["max_output_tokens"] = 4096
    identity["identity_sha256"] = canonical_hash({k: v for k, v in identity.items() if k != "identity_sha256"})
    document["run_identity_sha256"] = identity["identity_sha256"]
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="full run identity"):
        compare_policies(json.loads(config.read_text()))

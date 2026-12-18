import json
from pathlib import Path

import pytest

from scripts.hardbench_release import audit_live_v31_stage_conflicts as audit
from scripts.hardbench_release.score_model_irt_dw2 import score_from_frozen


def _row(task, atom, weight, beta, bucket="state_only"):
    return {
        "task_id": task,
        "atom_id": atom,
        "frozen_irt_beta": beta,
        "frozen_scheme_weight": weight,
        "zero_unk_imputation": False,
        "bucket": bucket,
        "is_hidden": False,
        "irt_calibration_reg": 0.5,
    }


@pytest.fixture
def synthetic_model(tmp_path):
    rows = [
        _row("T001", "T001.a1", 5.0, 0.0),
        _row("T001", "T001.a2", 2.0, 0.5),
        _row("T001", "T001.a3", 1.0, -0.5),
        _row("T002", "H01.A1", 4.0, 1.0),
    ]
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(rows), encoding="utf-8")

    model = "synthetic-model"
    model_dir = tmp_path / "model"
    s1 = model_dir / "stage1_route_a_v5" / model
    s2 = model_dir / "stage2_hybrid_v2" / model

    def write(base, task_id, atom_id, status):
        p = base / task_id / "atoms" / atom_id / "result.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"task_id": task_id, "atom_id": atom_id, "status": status}),
                     encoding="utf-8")

    # T001: a1 is a Stage-1 PASS / Stage-2 FAIL conflict; a2 has Stage-1 UNKNOWN -> Stage-2 PASS;
    # a3 agrees PASS; T002/H01.A1 has only Stage-1 PASS.
    write(s1, "T001", "T001.a1", "PASS")
    write(s2, "T001", "T001.a1", "FAIL")
    write(s1, "T001", "T001.a2", "UNKNOWN")
    write(s2, "T001", "T001.a2", "PASS")
    write(s1, "T001", "T001.a3", "PASS")
    write(s2, "T001", "T001.a3", "PASS")
    write(s1, "T002", "H01.A1", "PASS")
    return rows, manifest, model_dir, model


def test_stage1_first_baseline_reports_conflict_and_stage2_override_rescores(synthetic_model):
    rows, manifest, model_dir, model = synthetic_model

    base = audit.audit(manifest, model_dir, model=model)
    assert base["conflict_count"] == 1
    assert base["conflicts"][0]["task_id"] == "T001"
    assert base["conflicts"][0]["atom_id"] == "T001.a1"
    assert base["conflicts"][0]["stage1"] == "PASS"
    assert base["conflicts"][0]["stage2"] == "FAIL"
    assert base["conflicts"][0]["baseline"] == "PASS"
    assert base["conflicts"][0]["resolved"] == "PASS"
    assert base["conflict_weight"] == pytest.approx(5.0)
    assert base["baseline"]["counts"] == {"PASS": 4, "FAIL": 0, "UNKNOWN": 0}

    fixed = audit.audit(manifest, model_dir, model=model, stage2_overrides_conflicts=True)
    assert fixed["conflicts"][0]["resolved"] == "FAIL"
    assert fixed["resolved"]["counts"] == {"PASS": 3, "FAIL": 1, "UNKNOWN": 0}
    expected_base = score_from_frozen(rows, ["PASS", "PASS", "PASS", "PASS"], reg=0.5)
    expected_fixed = score_from_frozen(rows, ["FAIL", "PASS", "PASS", "PASS"], reg=0.5)
    assert base["baseline"]["irt_dw2_pct"] == pytest.approx(expected_base["irt_dw2_pct"], abs=1e-4)
    assert fixed["resolved"]["irt_dw2_pct"] == pytest.approx(expected_fixed["irt_dw2_pct"], abs=1e-4)
    assert fixed["resolved"]["irt_dw2_pct"] < base["baseline"]["irt_dw2_pct"]


def test_explicit_override_applies_without_stage2_result_and_rejects_unknown_key(synthetic_model):
    _, manifest, model_dir, model = synthetic_model
    ov = {"T002|H01.A1": "FAIL"}
    report = audit.audit(manifest, model_dir, model=model, overrides=ov)
    assert report["resolved"]["counts"] == {"PASS": 3, "FAIL": 1, "UNKNOWN": 0}
    assert len(report["overrides_applied"]) == 1
    assert report["overrides_applied"][0]["atom_id"] == "H01.A1"
    assert report["overrides_applied"][0]["before"] == "PASS"
    assert report["overrides_applied"][0]["after"] == "FAIL"

    with pytest.raises(ValueError, match="override keys not found"):
        audit.audit(manifest, model_dir, model=model, overrides={"T999|nope": "FAIL"})


def test_cli_writes_json_report_and_verdicts(synthetic_model, tmp_path):
    _, manifest, model_dir, model = synthetic_model
    ov_path = tmp_path / "ov.json"
    ov_path.write_text(json.dumps([{"task_id": "T002", "atom_id": "H01.A1", "verdict": "FAIL"}]),
                       encoding="utf-8")
    json_out = tmp_path / "out.json"
    verdicts_out = tmp_path / "verdicts.json"
    rc = audit.main([
        "--manifest", str(manifest),
        "--model-dir", str(model_dir),
        "--model", model,
        "--stage2-overrides-conflicts",
        "--override-file", str(ov_path),
        "--json-out", str(json_out),
        "--verdicts-out", str(verdicts_out),
    ])
    assert rc == 0
    report = json.loads(json_out.read_text(encoding="utf-8"))
    assert report["conflict_count"] == 1
    assert report["resolved"]["counts"] == {"PASS": 2, "FAIL": 2, "UNKNOWN": 0}
    verdicts = json.loads(verdicts_out.read_text(encoding="utf-8"))
    assert verdicts["T001"]["T001.a1"] == "FAIL"
    assert verdicts["T001"]["T001.a2"] == "PASS"
    assert verdicts["T002"]["H01.A1"] == "FAIL"


def test_uncovered_tasks_are_skipped_in_partial_model_scores(tmp_path):
    rows = [
        _row("T001", "T001.a1", 5.0, 0.0),
        _row("T002", "T002.a1", 3.0, 0.5),
    ]
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(rows), encoding="utf-8")
    model_dir = tmp_path / "model"
    p = model_dir / "stage1_route_a_v5" / "m" / "T001" / "atoms" / "T001.a1" / "result.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"task_id": "T001", "atom_id": "T001.a1", "status": "PASS"}),
                 encoding="utf-8")
    report = audit.audit(manifest, model_dir, model="m")
    assert report["covered_tasks"] == 1
    assert report["baseline"]["counts"] == {"PASS": 1, "FAIL": 0, "UNKNOWN": 0}
    assert report["baseline"]["skipped_missing_task_atoms"] == 1
    expected = score_from_frozen(rows, ["PASS", "SKIP_MISSING_TASK"], reg=0.5)
    assert report["baseline"]["irt_dw2_pct"] == pytest.approx(expected["irt_dw2_pct"], abs=1e-4)
    assert report["baseline"]["decided_pct"] == pytest.approx(100.0)

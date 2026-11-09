import pytest

from scripts import inspect_full_task_scope as inventory
from scripts import run_full_task_evaluation as driver
from test_full_task_resume import prepared_task


def test_scope_records_supported_and_unsupported_before_judging(tmp_path):
    manifest_path, output, _ = prepared_task(tmp_path)
    manifest = driver.read(manifest_path)
    item = manifest["checkpoints"][0]
    spec = driver.read(item["specification"])
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["contract"]["evidence"] = [{"kind": "geometry", "requirement": "Measure actual scene geometry."}]
    driver.write(item["specification"], spec)
    plan = driver.read(item["plan"])
    plan["scenarios"][0]["atomic_checks"] = plan["scenarios"][0]["atomic_checks"][1:]
    plan["unplannable"] = [{"atom_id": atom["id"], "case_id": "default", "reason": "Geometry channel unavailable."}]
    driver.write(item["plan"], plan)
    report = inventory.inspect_scope(manifest_path)
    assert report["counts"] == {"SKIPPED_UNSUPPORTED": 1, "WILL_JUDGE": 1}
    assert report["planned_initial_judge_calls"] == 2 and report["judge_calls_made"] == 0
    skipped = report["rows"][0]
    assert skipped["reason"] == "Geometry channel unavailable." and skipped["source_refs"]
    assert skipped["planned_judge_calls"] == 0
    assert not (output / "cp1/invocations").exists()
    manifest["model"] = "a-different-tested-model"
    driver.write(manifest_path, manifest)
    assert inventory.inspect_scope(manifest_path)["support_scope_sha256"] == report["support_scope_sha256"]


def test_supported_case_cannot_be_skipped_as_if_unsupported(tmp_path):
    manifest_path, _, _ = prepared_task(tmp_path)
    item = driver.read(manifest_path)["checkpoints"][0]
    plan = driver.read(item["plan"])
    binding = plan["scenarios"][0]["atomic_checks"].pop(0)
    plan["unplannable"] = [{"atom_id": binding["atom_id"], "case_id": binding["case_id"],
                           "reason": "This model's screenshot is unclear."}]
    driver.write(item["plan"], plan)
    with pytest.raises(ValueError, match="support differs"):
        inventory.inspect_scope(manifest_path)


def test_unsupported_case_cannot_be_sent_to_judge(tmp_path):
    manifest_path, _, _ = prepared_task(tmp_path)
    item = driver.read(manifest_path)["checkpoints"][0]
    spec = driver.read(item["specification"])
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"] = [
        {"kind": "geometry", "requirement": "Actual measured coordinates required."}]
    driver.write(item["specification"], spec)
    with pytest.raises(ValueError, match="support differs"):
        inventory.inspect_scope(manifest_path)

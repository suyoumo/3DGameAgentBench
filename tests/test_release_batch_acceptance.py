from copy import deepcopy
import json

import pytest

from app.services.release_artifacts import ArtifactError, _repeat_checks


def partial_batch():
    good = {"atom_id": "a", "case_id": "default", "status": "PASS",
            "reasoning": "Observed target.", "evidence_refs": [{"kind": "image", "event_index": 1}]}
    raw = {"valid": True, "scenarios": [{"id": "play", "checks": [
        good, {"atom_id": "b", "case_id": "default", "status": "PASS", "evidence_refs": []}]}]}
    descriptor = {"case_keys": [["play", "a", "default"]]}
    verified = {"host_validation": {"valid": False, "normalized": {
        "schema": "atomic-judge-batch-validation/v1",
        "case_keys": [["play", "a", "default"], ["play", "b", "default"]],
        "valid": False, "errors": ["b has no evidence"],
        "accepted": [{**good, "scenario_id": "play"}], "missing": [["play", "b", "default"]]}}}
    return raw, descriptor, verified


def test_partial_batch_retains_original_good_sibling_without_cropping_raw():
    raw, descriptor, verified = partial_batch()
    before = deepcopy(raw)
    selected = _repeat_checks(raw, descriptor, verified)
    assert selected == {("a", "default"): verified["host_validation"]["normalized"]["accepted"][0]}
    assert raw == before


@pytest.mark.parametrize("defect,message", [
    ("rejected", "unaccepted case"),
    ("duplicate_selection", "duplicate batch case key"),
    ("missing_table", "retained per-case host validation"),
    ("changed_acceptance", "differs from original check"),
    ("duplicate_raw", "duplicate accepted original"),
    ("wrong_scenario", "unaccepted case"),
    ("invented_acceptance", "invalid membership"),
])
def test_partial_selection_cannot_invent_or_duplicate_original_votes(defect, message):
    raw, descriptor, verified = partial_batch()
    table = verified["host_validation"]["normalized"]
    if defect == "rejected":
        descriptor["case_keys"] = [["play", "b", "default"]]
    elif defect == "duplicate_selection":
        descriptor["case_keys"] *= 2
    elif defect == "missing_table":
        verified = {}
    elif defect == "changed_acceptance":
        table["accepted"][0]["status"] = "FAIL"
    elif defect == "duplicate_raw":
        raw["scenarios"][0]["checks"].append(deepcopy(raw["scenarios"][0]["checks"][0]))
    elif defect == "wrong_scenario":
        descriptor["case_keys"][0][0] = "other"
    elif defect == "invented_acceptance":
        table["case_keys"] = [["play", "b", "default"]]
    with pytest.raises(ArtifactError, match=message):
        _repeat_checks(raw, descriptor, verified)


def archived_partial_release(tmp_path):
    from app.services.judge_provenance import InvocationResult, record_host_validation
    from test_release_practical import document, candidate_run
    from test_release_readiness import _fixture_batches, _replace_fixture_batches, _refresh_run_manifest

    data = document(tmp_path, visual=True)
    run = candidate_run(data)
    first, second = _fixture_batches(tmp_path, run)
    missing = deepcopy(first["scenarios"][0]["checks"][1])
    # The original first call contains one invalid sibling. Its valid check is
    # retained; a distinct native call supplies only the missing sibling.
    first["scenarios"][0]["checks"][1]["evidence_refs"] = []
    repair = {"valid": True, "issues": [], "scenarios": [{"id": "shot", "checks": [missing]}]}
    _replace_fixture_batches(tmp_path, run, [first, repair, second])
    work = tmp_path / run["directory"]
    for index, repeat in enumerate(run["repeats"]):
        if index == 1:
            continue  # A legacy single-case reply remains valid.
        process_path = work / repeat["process"]
        process = json.loads(process_path.read_text())
        native_work = process_path.parent
        raw = json.loads((work / repeat["judgment"]).read_text())
        originals = raw["scenarios"][0]["checks"]
        accepted = originals[:1] if index == 0 else originals
        table = {
            "schema": "atomic-judge-batch-validation/v1",
            "case_keys": [["shot", check["atom_id"], check["case_id"]] for check in originals],
            "valid": index != 0, "errors": ["sibling evidence absent"] if index == 0 else [],
            "accepted": [{**check, "scenario_id": "shot"} for check in accepted],
            "missing": [["shot", missing["atom_id"], missing["case_id"]]] if index == 0 else [],
        }
        record_host_validation(
            native_work, InvocationResult(raw, process["invocation"]), table["valid"], normalized=table)
        repeat["case_keys"] = [["shot", check["atom_id"], check["case_id"]] for check in accepted]
    _refresh_run_manifest(work, run)
    return data


def test_release_accepts_partial_native_batch_plus_only_missing_repair(tmp_path):
    from scripts.release_readiness import evaluate

    data = archived_partial_release(tmp_path)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["candidate_score"] == 1
    assert report["judgment_completed"] is True


def test_release_cannot_count_partial_batch_bad_sibling_as_completed(tmp_path):
    from scripts.release_readiness import evaluate
    from test_release_practical import candidate_run

    data = archived_partial_release(tmp_path)
    run = candidate_run(data)
    run["repeats"].pop(1)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED"
    assert any("two independent" in reason for reason in report["failed_reasons"])


def test_release_requires_partial_acceptance_table_in_hashed_manifest(tmp_path):
    from scripts.release_readiness import evaluate
    from test_release_practical import candidate_run

    data = archived_partial_release(tmp_path)
    run = candidate_run(data)
    path = next(name for name in run["files"] if name.startswith("revised-0/")
                and name.endswith("/host-validation.json"))
    del run["files"][path]
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED"
    assert any("batch host validation not in manifest" in reason for reason in report["failed_reasons"])

"""Separate frozen tracks use retained provider/evidence chains; no API calls."""
import json
from pathlib import Path

import pytest

from app.services.evidence_contract import attach_evidence_contracts, canonical_hash, file_sha256
from app.services.release_artifacts import _parent_scores
from scripts.release_readiness import evaluate
from test_release_practical import document, votes
from test_release_readiness import (
    _fixture_batches, _replace_fixture_batches, _refresh_run_manifest, _change_fixture_invocation,
)


def save(path, value):
    path.write_text(json.dumps(value))
    return {"path": str(path), "sha256": file_sha256(path)}


def track_bundle(root, track, *, cp=1, public_hashes=None, failing=False, weight=1):
    folder = root / f"{track}-{cp}"
    folder.mkdir()
    data = document(folder, visual=False)
    bundle = data["artifacts"]["checkpoints"][0]
    run = bundle["candidate"]
    if failing:
        votes(folder, data, {"C1.a1": ["FAIL", "FAIL"]})
    prefix = "H1" if track == "hidden" else f"P{cp}"

    def convert(value):
        if isinstance(value, str):
            return value.replace("C1", prefix)
        if isinstance(value, list):
            return [convert(item) for item in value]
        if isinstance(value, dict):
            return {key: cp if key == "checkpoint" else convert(item) for key, item in value.items()}
        return value

    spec = convert(json.loads((folder / "spec.json").read_text()))
    spec["rubric_track"] = track
    spec["input"]["rubrics"][0]["weight"] = weight
    spec["detailed_rubrics"]["rubrics"][0]["weight"] = weight
    if track == "hidden":
        spec["public_specification_hashes"] = public_hashes
    bundle["specification"] = save(folder / "spec.json", spec)
    work = folder / run["directory"]
    batches = convert(_fixture_batches(folder, run))
    for name in ["plan.json", "runtime.json", "result.json"]:
        save(work / name, convert(json.loads((work / name).read_text())))
    _replace_fixture_batches(folder, run, batches)
    result = json.loads((work / "result.json").read_text())
    result.update(attach_evidence_contracts(
        result["results"], work=work, harness_id="codex+gpt-test",
        spec_sha256=canonical_hash(spec), source_hashes=result["source_sha256"],
        plan_path=work / "plan.json", runtime_path=work / "runtime.json"))
    save(work / "result.json", result)
    _refresh_run_manifest(work, run)
    run["id"] = f"{track}-cp{cp}-candidate"
    run["directory"] = str(work)
    bundle["checkpoint"] = cp
    return bundle, spec


def dual_document(tmp_path, *, hidden_fails=False):
    public, spec = track_bundle(tmp_path, "public")
    hidden, _ = track_bundle(
        tmp_path, "hidden", public_hashes={"1": canonical_hash(spec)},
        failing=hidden_fails, weight=3)
    return {"task": "T001", "final_checkpoint": 1, "scope": {"kind": "task"},
            "artifacts": {"checkpoints": [
                {"checkpoint": 1, "tracks": {"public": public, "hidden": hidden}}]}}


def empty_authoring(tmp_path, public_hashes, *, task="T001"):
    artifact = {"module": "hidden_atomic_authoring", "status": "AUDITED_EMPTY_HIDDEN",
                "task_id": task, "rubric_track": "hidden", "specification_sha256": None,
                "draft": {"parents": [], "detailed_rubrics": None, "rejected_ideas": []},
                "public_specification_hashes": public_hashes}
    artifact["authoring_sha256"] = canonical_hash(artifact)
    return {"empty_authoring": save(tmp_path / "empty-hidden.json", artifact)}


def attach_track_inventory(tmp_path, data):
    tracks = {}
    for track, part in data["artifacts"]["checkpoints"][0]["tracks"].items():
        spec = json.loads(Path(part["specification"]["path"]).read_text())
        tracks[track] = {
            "specification_sha256": part["specification"]["sha256"],
            "input_sha256": canonical_hash(spec["input"]),
            "parent_ids": [parent["id"] for parent in spec["input"]["rubrics"]],
            "atom_ids": [atom["id"] for parent in spec["detailed_rubrics"]["rubrics"] for atom in parent["atoms"]],
        }
    inventory = {"task": data["task"], "checkpoints": [{"checkpoint": 1, "tracks": tracks}]}
    data["artifacts"]["task_scope"] = save(tmp_path / "task-scope.json", inventory)
    return inventory


def test_frozen_empty_hidden_cannot_erase_existing_inventory_failure(tmp_path):
    data = dual_document(tmp_path, hidden_fails=True)
    attach_track_inventory(tmp_path, data)
    before = evaluate(data, base_dir=tmp_path)
    assert before["status"] == "READY" and before["formal_ranking"]
    assert before["candidate_score"] == .25
    parts = data["artifacts"]["checkpoints"][0]["tracks"]
    public_spec = json.loads(Path(parts["public"]["specification"]["path"]).read_text())
    parts["hidden"] = empty_authoring(tmp_path, {"1": canonical_hash(public_spec)})
    after = evaluate(data, base_dir=tmp_path)
    assert after["status"] == "REVIEW_REQUIRED" and not after["formal_ranking"]
    assert after["candidate_score"] is None and after["candidate_score_valid"] is False
    assert after["final_scores"] is None
    assert any("inventory differs from empty hidden" in reason for reason in after["failed_reasons"])


@pytest.mark.parametrize("defect", [None, "unbound", "specification", "input", "authoring", "parents", "atoms"])
def test_empty_hidden_inventory_must_agree_with_the_frozen_empty_table(tmp_path, defect):
    data = dual_document(tmp_path)
    inventory = attach_track_inventory(tmp_path, data)
    parts = data["artifacts"]["checkpoints"][0]["tracks"]
    public_spec = json.loads(Path(parts["public"]["specification"]["path"]).read_text())
    parts["hidden"] = empty_authoring(tmp_path, {"1": canonical_hash(public_spec)})
    hidden_scope = {
        "parent_ids": [], "atom_ids": [], "specification_sha256": None, "input_sha256": None,
        "empty_authoring_sha256": parts["hidden"]["empty_authoring"]["sha256"],
    }
    if defect in {"specification", "input"}:
        hidden_scope[defect + "_sha256"] = "a" * 64
    elif defect == "authoring":
        hidden_scope["empty_authoring_sha256"] = "a" * 64
    elif defect == "parents":
        hidden_scope["parent_ids"] = ["H1"]
    elif defect == "atoms":
        hidden_scope["atom_ids"] = ["H1.a1"]
    elif defect == "unbound":
        hidden_scope.pop("empty_authoring_sha256")
    inventory["checkpoints"][0]["tracks"]["hidden"] = hidden_scope
    data["artifacts"]["task_scope"] = save(tmp_path / "task-scope.json", inventory)
    report = evaluate(data, base_dir=tmp_path)
    if defect in {None, "unbound"}:
        assert report["status"] == "READY", report["failed_reasons"]
        assert report["formal_ranking"] and report["candidate_score"] == 1
        assert report["final_scores"]["hidden"]["applicable"] is False
    else:
        assert report["status"] == "REVIEW_REQUIRED" and not report["formal_ranking"]
        assert report["candidate_score"] is None and report["candidate_score_valid"] is False
        assert any("inventory differs from empty hidden" in reason for reason in report["failed_reasons"])


def test_separate_tracks_release_with_original_weights_and_full_evidence(tmp_path):
    data = dual_document(tmp_path, hidden_fails=True)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["formal_ranking"] is True
    assert report["candidate_score"] == .25
    assert report["repeatability"]["completed_pairs"] == 2
    assert report["final_scores"]["public"]["score"] == 1
    assert report["final_scores"]["hidden"]["score"] == 0
    assert report["final_scores"]["hidden"]["total_weight"] == 3
    checkpoint = report["verified_checkpoints"][0]
    assert set(checkpoint["candidate"]["runs_by_track"]) == {"public", "hidden"}
    assert {parent["criterion_id"] for parent in checkpoint["parents"]} == {"P1", "H1"}
    assert checkpoint["score_tracks"]["combined"]["total_weight"] == 4


def test_declared_hidden_without_run_retains_unknown_weight(tmp_path):
    data = dual_document(tmp_path)
    data["artifacts"]["checkpoints"][0]["tracks"]["hidden"].pop("candidate")
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED" and not report["formal_ranking"]
    scores = report["final_scores"]
    assert scores["public"]["score"] == 1
    assert scores["hidden"]["score"] is None and scores["hidden"]["total_weight"] == 3
    assert scores["hidden"]["unknown"] == 1
    assert scores["combined"]["score_bounds"] == {"lower": .25, "upper": 1}
    assert not scores["combined"]["processing_completed"]


def test_missing_hidden_table_is_a_gap_not_empty(tmp_path):
    data = dual_document(tmp_path)
    del data["artifacts"]["checkpoints"][0]["tracks"]["hidden"]
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED"
    assert report["final_scores"]["public"]["score"] == 1
    assert report["final_scores"]["hidden"]["missing_track"] is True
    assert report["final_scores"]["hidden"]["total_weight"] is None
    assert report["candidate_score"] is None
    assert report["candidate_score_lower"] == 0 and report["candidate_score_upper"] == 1


def test_verified_empty_hidden_is_na_and_needs_no_new_quality_packets(tmp_path):
    data = dual_document(tmp_path)
    public = data["artifacts"]["checkpoints"][0]["tracks"]["public"]
    spec = json.loads(Path(public["specification"]["path"]).read_text())
    data["artifacts"]["checkpoints"][0]["tracks"]["hidden"] = empty_authoring(
        tmp_path, {"1": canonical_hash(spec)})
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["candidate_score"] == 1 and report["formal_ranking"]
    assert report["final_scores"]["hidden"]["applicable"] is False
    assert report["final_scores"]["hidden"]["score"] is None


@pytest.mark.parametrize("defect", [
    "source", "model", "public_binding", "checkpoint", "parent_overlap", "atom_overlap",
])
def test_separate_tracks_reject_incompatible_identity(tmp_path, defect):
    data = dual_document(tmp_path)
    hidden = data["artifacts"]["checkpoints"][0]["tracks"]["hidden"]
    if defect == "source":
        run = hidden["candidate"]
        work = Path(run["directory"])
        (work / "source/index.html").write_text("window.__arena_state={count:1}; // different candidate")
        result = json.loads((work / "result.json").read_text())
        hashes = {"index.html": file_sha256(work / "source/index.html")}
        result.update(source_sha256=hashes)
        result.update(attach_evidence_contracts(
            result["results"], work=work, harness_id="codex+gpt-test",
            spec_sha256=canonical_hash(json.loads(Path(hidden["specification"]["path"]).read_text())),
            source_hashes=hashes, plan_path=work / "plan.json", runtime_path=work / "runtime.json"))
        save(work / "result.json", result)
        _refresh_run_manifest(work, run)
    elif defect == "model":
        hidden["candidate"]["model"] = "another-product"
    elif defect == "checkpoint":
        hidden["checkpoint"] = 2
    else:
        path = Path(hidden["specification"]["path"])
        spec = json.loads(path.read_text())
        if defect == "public_binding":
            spec["public_specification_hashes"]["1"] = "0" * 64
        elif defect == "parent_overlap":
            spec = json.loads(json.dumps(spec).replace("H1", "P1"))
        else:
            spec = json.loads(json.dumps(spec).replace("H1.a1", "P1.a1"))
        hidden["specification"] = save(path, spec)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED" and report["formal_ranking"] is False
    expected = {
        "source": "source/model identities differ", "model": "product model mismatch",
        "public_binding": "public specification bindings differ", "checkpoint": "bundle/checkpoint mismatch",
        "parent_overlap": "duplicate parent or atom", "atom_overlap": "duplicate parent or atom",
    }[defect]
    assert any(expected in reason for reason in report["failed_reasons"]), report["failed_reasons"]


def test_one_provider_response_cannot_be_reused_across_tracks(tmp_path):
    data = dual_document(tmp_path)
    parts = data["artifacts"]["checkpoints"][0]["tracks"]
    public, hidden = parts["public"]["candidate"], parts["hidden"]["candidate"]
    work = Path(public["directory"])
    process = json.loads((work / public["repeats"][0]["process"]).read_text())
    invocation = (work / public["repeats"][0]["process"]).parent / process["invocation"]
    response = json.loads((invocation / "api-response.json").read_text())
    _change_fixture_invocation(tmp_path, hidden, 0, provider_changes={"id": response["id"]})
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED"
    assert any("reused provider response" in reason for reason in report["failed_reasons"])


def test_public_every_round_final_hidden_only_and_missing_final_not_substituted(tmp_path):
    first, spec1 = track_bundle(tmp_path, "public", cp=1)
    last, spec2 = track_bundle(tmp_path, "public", cp=2)
    hidden, _ = track_bundle(tmp_path, "hidden", cp=2,
                            public_hashes={"1": canonical_hash(spec1), "2": canonical_hash(spec2)})
    data = {"task": "T001", "final_checkpoint": 2, "scope": {"kind": "task"}, "artifacts": {
        "checkpoints": [first, {"checkpoint": 2, "tracks": {"public": last, "hidden": hidden}}]}}
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["round_scores"][0]["score_tracks"]["hidden"]["applicable"] is False
    assert report["final_scores"]["hidden"]["score"] == 1
    data["artifacts"]["checkpoints"] = [{"checkpoint": 1, "tracks": {"public": first}}]
    report = evaluate(data, base_dir=tmp_path)
    assert report["candidate_score"] is None and report["final_scores"] is None
    assert report["missing_score_checkpoints"] == [2]
    assert not report["formal_ranking"]


def test_prefinal_hidden_rejected(tmp_path):
    data = dual_document(tmp_path)
    data["final_checkpoint"] = 2
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED"
    assert any("hidden applies only" in reason for reason in report["failed_reasons"])


@pytest.mark.parametrize("defect", ["public_binding", "task", "parents", "hash"])
def test_empty_hidden_must_match_task_public_and_empty_table(tmp_path, defect):
    data = dual_document(tmp_path)
    parts = data["artifacts"]["checkpoints"][0]["tracks"]
    public_spec = json.loads(Path(parts["public"]["specification"]["path"]).read_text())
    parts["hidden"] = empty_authoring(tmp_path, {"1": canonical_hash(public_spec)})
    path = Path(parts["hidden"]["empty_authoring"]["path"])
    artifact = json.loads(path.read_text())
    if defect == "public_binding":
        artifact["public_specification_hashes"]["1"] = "0" * 64
    elif defect == "task":
        artifact["task_id"] = "T999"
    elif defect == "parents":
        artifact["draft"]["parents"] = [{"id": "hidden-but-discarded"}]
    if defect != "hash":
        artifact["authoring_sha256"] = canonical_hash(
            {key: value for key, value in artifact.items() if key != "authoring_sha256"})
    else:
        artifact["authoring_sha256"] = "0" * 64
    parts["hidden"]["empty_authoring"] = save(path, artifact)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED" and not report["formal_ranking"]


def test_public_only_pilot_retains_unselected_hidden_denominator(tmp_path):
    data = dual_document(tmp_path)
    data["scope"] = {"kind": "pilot", "atom_ids": ["P1.a1"]}
    report = evaluate(data, base_dir=tmp_path)
    assert report["scope_status"] == "READY", report["failed_reasons"]
    assert report["task_status"] == "REVIEW_REQUIRED" and not report["formal_ranking"]
    assert report["final_scores"]["public"]["score"] == 1
    assert report["final_scores"]["hidden"]["score"] is None
    assert report["final_scores"]["combined"]["score_bounds"] == {"lower": .25, "upper": 1}


@pytest.mark.parametrize("artifact", [[], None, {"draft": []}, {"draft": None}])
def test_malformed_empty_hidden_is_reported_without_crashing(tmp_path, artifact):
    data = dual_document(tmp_path)
    data["artifacts"]["checkpoints"][0]["tracks"]["hidden"] = {
        "empty_authoring": save(tmp_path / "bad-empty.json", artifact)}
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED" and not report["formal_ranking"]
    assert any("frozen draft object" in reason for reason in report["failed_reasons"])


def test_parent_score_and_combined_use_identical_arithmetic():
    weights = [0.1, 0.2, 0.3, 0.1]
    spec = {
        "input": {"rubrics": [{"id": f"C{index}", "weight": weight} for index, weight in enumerate(weights)]},
        "detailed_rubrics": {"rubrics": [
            {"criterion_id": f"C{index}", "atoms": [{"id": f"A{index}"}]}
            for index in range(len(weights))]},
    }
    candidate = {"statuses": {"A0": "PASS", "A1": "FAIL", "A2": "PASS", "A3": "UNKNOWN"}}
    result = _parent_scores(spec, candidate, set(candidate["statuses"]))
    combined = result["score_tracks"]["combined"]
    for field in ("score", "score_lower", "score_upper", "score_exact"):
        assert result[field] == combined[field]

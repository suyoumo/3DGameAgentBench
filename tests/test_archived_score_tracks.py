import json

import pytest

from scripts.replay_archived_score_tracks import (
    declared_final_checkpoint,
    replay_cohort,
    replay_parent_rows,
    replay_saved_release,
)


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def archived_spec(checkpoint=1):
    return {"input": {"task": "T108", "checkpoint": checkpoint}, "detailed_rubrics": {
        "rubrics": [
            {"criterion_id": "H_public", "weight": 1, "origin": "original"},
            {"criterion_id": "P_hidden", "weight": 3, "origin": "hidden"},
        ]}}


def test_historical_labels_preserve_tracks_weights_and_unverified_completion():
    replay = replay_parent_rows(archived_spec(), [
        {"criterion_id": "H_public", "weight": 1, "status": "PASS"},
        {"criterion_id": "P_hidden", "weight": 3, "status": "FAIL"},
    ])
    tracks = replay["score_tracks"]
    assert tracks["public"]["score_bounds"] == {"lower": 1, "upper": 1}
    assert tracks["hidden"]["score_bounds"] == {"lower": 0, "upper": 0}
    assert tracks["combined"]["score_bounds"] == {"lower": .25, "upper": .25}
    assert tracks["combined"]["score"] is None
    assert not tracks["combined"]["score_exact"]
    assert all(row["judgments_completed"] is None for row in replay["parents"])
    assert replay["provenance_status"] == "legacy_unverified"


def test_absent_labels_retain_full_archived_denominator():
    replay = replay_parent_rows(archived_spec(), [
        {"criterion_id": "H_public", "weight": 1, "status": "PASS"},
    ])
    assert replay["score_tracks"]["combined"]["total_weight"] == 4
    assert replay["score_tracks"]["combined"]["score_bounds"] == {"lower": .25, "upper": 1}
    assert replay["score_tracks"]["hidden"]["applicable"]


@pytest.mark.parametrize("mutation,match", [
    ("weight", "weight"), ("duplicate", "duplicate"), ("undeclared", "undeclared"),
])
def test_incompatible_saved_labels_are_rejected(mutation, match):
    labels = [{"criterion_id": "H_public", "weight": 1, "status": "PASS"}]
    if mutation == "weight":
        labels[0]["weight"] = 7
    elif mutation == "duplicate":
        labels *= 2
    else:
        labels[0]["criterion_id"] = "other"
    with pytest.raises(ValueError, match=match):
        replay_parent_rows(archived_spec(), labels)


def test_missing_declared_final_never_promotes_previous_round(tmp_path):
    write(tmp_path / "task.json", {"rounds": [{"position": 0}, {"position": 1}]})
    for checkpoint in (1, 2):
        write(tmp_path / f"specs/T108-cp{checkpoint:02}.json", archived_spec(checkpoint))
    write(tmp_path / "results/cp01/result.json", {
        "task": "T108", "checkpoint": 1, "model": "opus5.5",
        "parents": [{"criterion_id": "H_public", "weight": 1, "status": "PASS"}],
    })
    report = replay_cohort({
        "task": "T108", "model": "opus5.5", "series": "merged",
        "task_source": "task.json", "specification_directory": "specs", "results_directory": "results",
    }, tmp_path)
    assert report["final_checkpoint"] == 2
    assert report["final_scores"] is None
    assert report["missing_checkpoints"] == [2]
    assert report["rounds"][1]["score_tracks"]["combined"]["total_weight"] == 4
    assert report["trajectory_scores"]["combined"]["score_upper"] is None


@pytest.mark.parametrize("document", [
    {"rounds": []}, {"rounds": [{"position": 1}]}, {"rounds": [{"position": False}]},
])
def test_final_round_requires_original_round_inventory(document):
    with pytest.raises(ValueError, match="positions"):
        declared_final_checkpoint(document)


def test_saved_release_keeps_original_denominator_and_missing_final(tmp_path):
    import hashlib

    specification = {"input": {"checkpoint": 1, "rubrics": [
        {"id": "C1", "weight": 1}, {"id": "C2", "weight": 1},
    ]}}
    path = tmp_path / "spec.json"
    write(path, specification)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    write(tmp_path / "input.json", {
        "task": "T003", "final_checkpoint": 9,
        "artifacts": {"checkpoints": [{"checkpoint": 1, "specification": {
            "path": "spec.json", "sha256": digest,
        }}]},
    })
    write(tmp_path / "readiness.json", {
        "task": "T003", "final_checkpoint": 9,
        "verified_checkpoints": [{"checkpoint": 1, "parents": [
            {"criterion_id": "C1", "weight": 1, "verdict": "PASS", "judgments_completed": True},
        ]}],
    })
    report = replay_saved_release({"release_input": "input.json", "readiness": "readiness.json"}, tmp_path)
    assert report["rounds"][0]["score_tracks"]["combined"]["score_bounds"] == {"lower": .5, "upper": 1}
    assert report["final_scores"] is None
    assert report["missing_checkpoints"] == list(range(2, 10))
    write(path, {"input": {"checkpoint": 1, "rubrics": [{"id": "C1"}]}})
    with pytest.raises(ValueError, match="hash mismatch"):
        replay_saved_release({"release_input": "input.json", "readiness": "readiness.json"}, tmp_path)

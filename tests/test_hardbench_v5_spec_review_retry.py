"""The per-checkpoint advisory specification review survives malformed and failed calls.

Kept apart from test_hardbench_v5_adapter.py so it merges cleanly with other changes to that file.
"""
import asyncio
import json

import pytest

from app.services import scene_harness
from scripts.prepare_hardbench_v5 import prepare_trajectory
from scripts.run_folder_trajectory import InvalidDecomposition, freeze_specification, prepare


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture
def package(tmp_path):
    """The same single-atom, two-checkpoint package as test_hardbench_v5_adapter.py."""
    root = tmp_path / "game"
    source = {"schema_version": "rubric-decomposition/v1", "task_key": "T001",
              "title": "Game", "rounds": []}
    bindings = {"root": "game", "isolated_checkpoints": True, "rounds": []}
    for cp, entry in [(1, "cp01/index.html"), (2, "cp02/rounds/cp2/index.html")]:
        page = root / entry
        page.parent.mkdir(parents=True)
        page.write_text("<html></html>", encoding="utf-8")
        prompt = tmp_path / f"prompt-{cp}.txt"
        prompt.write_text("Player is visible.", encoding="utf-8")
        pid = f"C{cp}#1"
        atom = {"atom_id": f"T001.cp{cp}.{pid}.a01", "parent_id": pid,
                "text": "Player is visible.", "check": "Look for the player.", "when": "After loading.",
                "do": "Open the game.", "expect": "Player is visible.", "evidence": ["image"],
                "source_quote": "Player is visible."}
        source["rounds"].append({"round": cp, "parents": [
            {"parent_id": pid, "parent_text": "Player is visible.", "weight": 2, "atoms": [atom]}
        ], "hidden_parents": []})
        bindings["rounds"].append({"checkpoint": cp, "entry": entry, "prompt_file": prompt.name})
    return write_json(tmp_path / "source.json", source), root, bindings


def test_candidate_freeze_fails_only_after_repeated_malformed_reviews(tmp_path, package, monkeypatch):
    from scripts.prepare_hardbench_v5 import SPEC_REVIEW_ATTEMPTS
    source, _, bindings = package
    path = write_json(tmp_path / "bindings.json", bindings)
    prepared = prepare(prepare_trajectory(source, path, tmp_path / "inputs"))
    item = prepared["rounds"][0]
    calls = []

    async def malformed(work, prompt, name, harness, timeout, *, data_only):
        calls.append(prompt)
        return {"rubrics": []}

    monkeypatch.setattr(scene_harness, "invoke_json", malformed)
    with pytest.raises(InvalidDecomposition, match="must cover every requested rubric"):
        asyncio.run(freeze_specification(item, prepared, tmp_path / "report.json"))
    assert len(calls) == SPEC_REVIEW_ATTEMPTS
    assert "failed host validation" in calls[-1] and "failed host validation" not in calls[0]
    retries = json.loads(next((tmp_path / "inputs").parent.rglob("review-retries.json")).read_text())
    assert len(retries["invalid_responses"]) == SPEC_REVIEW_ATTEMPTS   # every failure is recorded
    assert "rubric_specification" not in item


def test_candidate_freeze_stops_at_once_on_exhausted_credit(tmp_path, package, monkeypatch):
    from app.services.scoring import JudgeUnmeasurable
    source, _, bindings = package
    path = write_json(tmp_path / "bindings.json", bindings)
    prepared = prepare(prepare_trajectory(source, path, tmp_path / "inputs"))
    item = prepared["rounds"][0]
    calls = []

    async def exhausted(work, prompt, name, harness, timeout, *, data_only):
        calls.append(prompt)
        raise JudgeUnmeasurable("quota", "insufficient balance")

    monkeypatch.setattr(scene_harness, "invoke_json", exhausted)
    with pytest.raises(InvalidDecomposition, match="quota"):
        asyncio.run(freeze_specification(item, prepared, tmp_path / "report.json"))
    assert len(calls) == 1


def test_a_repeatedly_timed_out_spec_review_fails_the_checkpoint_cleanly(tmp_path, package, monkeypatch):
    from app.services import model_call_retry
    from scripts.prepare_hardbench_v5 import SPEC_REVIEW_ATTEMPTS
    source, _, bindings = package
    path = write_json(tmp_path / "bindings.json", bindings)
    prepared = prepare(prepare_trajectory(source, path, tmp_path / "inputs"))
    item = prepared["rounds"][0]
    calls = []

    async def no_sleep(seconds):
        pass

    async def slow(work, prompt, name, harness, timeout, *, data_only):
        calls.append(prompt)
        raise TimeoutError("review model call timed out after 900s")

    monkeypatch.setattr(model_call_retry, "_sleep", no_sleep)
    monkeypatch.setattr(scene_harness, "invoke_json", slow)
    with pytest.raises(InvalidDecomposition, match="TimeoutError"):
        asyncio.run(freeze_specification(item, prepared, tmp_path / "report.json"))
    assert len(calls) == SPEC_REVIEW_ATTEMPTS * (1 + model_call_retry.TIMEOUT_RETRIES)


def test_direct_api_spec_review_keeps_its_single_bound_invocation(tmp_path, package):
    """validate_publication binds a direct Terra API review to exactly one provider invocation."""
    from app.services import terra_judge
    from scripts.prepare_hardbench_v5 import review_candidate
    source, _, bindings = package
    path = write_json(tmp_path / "bindings.json", bindings)
    prepared = prepare(prepare_trajectory(source, path, tmp_path / "inputs"))
    item = prepared["rounds"][0]
    calls = []

    async def malformed(work, prompt, name, harness, timeout, *, data_only):
        calls.append(harness)
        return {"rubrics": []}

    work = tmp_path / "direct-review"
    with pytest.raises(ValueError, match="must cover every requested rubric"):
        asyncio.run(review_candidate(item["rubric_candidate"], item["decomposition_request"], item["criteria"],
                                     work, harness=terra_judge.HARNESS, timeout=60, model_call=malformed))
    assert calls == [terra_judge.HARNESS]          # no re-ask, so no second provider invocation
    assert not (work / "review-retries.json").exists()

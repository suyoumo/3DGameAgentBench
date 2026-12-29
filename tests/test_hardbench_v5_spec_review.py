"""Offline review of the same candidate that the public pack reader binds."""
import json

import pytest

from app.services import terra_judge
from app.services.rubric_decomposition import decompose_rubrics
from app.services.rubric_specification import bind_frozen_pack
from scripts.prepare_hardbench_v5 import (
    SPEC_REVIEW_ATTEMPTS, prepare_trajectory, review_candidate, validate_publication,
)
from scripts.run_folder_trajectory import prepare
from test_pack_reader import package, write_json


@pytest.fixture
def imported_candidate(tmp_path, package):
    source, _, bindings = package
    path = write_json(tmp_path / "bindings.json", bindings)
    manifest = prepare_trajectory(source, path, tmp_path / "inputs")
    item = prepare(manifest)["rounds"][0]
    candidate_path = manifest.parent / json.loads(manifest.read_text())["rounds"][0]["rubric_candidate_file"]
    return (json.loads(candidate_path.read_text()), item["frozen_rubric_input"],
            item["criteria"], tmp_path / "review")


async def test_imported_pack_cannot_resume_semantic_decomposition(imported_candidate):
    candidate, request, criteria, work = imported_candidate
    pack = bind_frozen_pack(candidate, request, criteria)

    async def forbidden(*args, **kwargs):
        pytest.fail("An imported pack has no previous semantic review to reuse")

    with pytest.raises(ValueError, match="frozen pack"):
        await decompose_rubrics(request, work, resume_specification=pack, model_call=forbidden)
    assert not work.exists()


async def test_advisory_review_preserves_pack_and_binds_response(imported_candidate):
    candidate, request, criteria, work = imported_candidate
    calls = []

    async def model(directory, prompt, name, harness, timeout, *, data_only):
        assert directory == work and name == "review" and data_only
        calls.append(prompt)
        if len(calls) == 1:
            return {"rubrics": []}
        return {"rubrics": [{"criterion_id": "C1#1", "issues": []}]}

    artifact = await review_candidate(candidate, request, criteria, work, harness="codex+gpt-6-astra",
                                      timeout=60, model_call=model)
    assert len(calls) == 2 and "failed host validation" in calls[-1]
    assert len(json.loads((work / "review-retries.json").read_text())["invalid_responses"]) == 1
    path = work / "detailed_rubrics.json"
    assert json.loads(path.read_text()) == artifact
    assert artifact["assurance_mode"] == "advisory_audit"
    validate_publication(candidate, artifact, path)
    write_json(work / "response.json", {"rubrics": []})
    with pytest.raises(ValueError, match="retained review"):
        validate_publication(candidate, artifact, path)


@pytest.mark.parametrize(("harness", "attempts"), [
    ("codex+gpt-6-astra", SPEC_REVIEW_ATTEMPTS),
    (terra_judge.HARNESS, 1),
])
async def test_invalid_review_never_publishes(imported_candidate, harness, attempts):
    calls = []

    async def malformed(work, prompt, name, harness, timeout, *, data_only):
        calls.append(harness)
        return {"rubrics": []}

    with pytest.raises(ValueError, match="must cover every requested rubric"):
        await review_candidate(*imported_candidate, harness=harness, timeout=60, model_call=malformed)
    assert calls == [harness] * attempts
    assert not (imported_candidate[-1] / "detailed_rubrics.json").exists()

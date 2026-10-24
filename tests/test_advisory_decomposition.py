import asyncio

import pytest

from app.services.rubric_decomposition import InvalidDecomposition, decompose_rubrics
from app.services.rubric_specification import validate_rubric_specification
from test_rubric_decomposition import request_data, response_data


def review_with_finding():
    return {"rubrics": [{"criterion_id": "r1", "issues": [{
        "kind": "WEAKENED_REQUIREMENT", "atom_ids": ["r1.a1"],
        "source_quote": "左键发射1颗子弹。", "explanation": "Needs a narrower contract",
        "counterexample": "A burst would not prove exactly one projectile",
    }]}]}


async def model_with_finding(work, prompt, name, *args, **kwargs):
    if name == "decomposition":
        return response_data()
    if name == "review":
        return review_with_finding()
    raise AssertionError(f"unexpected call: {name}")


def test_advisory_publishes_findings_without_a_veto(tmp_path):
    artifact = asyncio.run(decompose_rubrics(
        request_data(), tmp_path / "out", max_attempts=1,
        model_call=model_with_finding, review_mode="advisory",
    ))

    assert artifact["publication"] == "full"
    assert artifact["review_mode"] == "advisory"
    assert artifact["parent_status"][0]["review_findings"] == 1
    assert artifact["semantic_review"]["rubrics"][0]["issues"][0]["kind"] == "WEAKENED_REQUIREMENT"
    assert validate_rubric_specification(artifact) == artifact


def test_strict_still_rejects_the_same_finding(tmp_path):
    with pytest.raises(InvalidDecomposition):
        asyncio.run(decompose_rubrics(
            request_data(), tmp_path / "out", max_attempts=1,
            model_call=model_with_finding, review_mode="strict",
        ))


def test_advisory_still_requires_complete_review(tmp_path):
    async def incomplete(work, prompt, name, *args, **kwargs):
        if name == "decomposition":
            return response_data()
        return {"rubrics": []}

    with pytest.raises(InvalidDecomposition, match="review omitted this rubric"):
        asyncio.run(decompose_rubrics(
            request_data(), tmp_path / "out", max_attempts=1,
            model_call=incomplete, review_mode="advisory",
        ))


def test_advisory_still_rejects_invalid_review_quotes(tmp_path):
    async def invalid(work, prompt, name, *args, **kwargs):
        if name == "decomposition":
            return response_data()
        row = review_with_finding()["rubrics"][0]
        row["issues"][0]["source_quote"] = "not in the original rubric"
        return {"rubrics": [row]}

    with pytest.raises(InvalidDecomposition, match="review quote not in original parent rubric"):
        asyncio.run(decompose_rubrics(
            request_data(), tmp_path / "out", max_attempts=1,
            model_call=invalid, review_mode="advisory",
        ))


def test_resume_rejects_mixed_review_modes(tmp_path):
    artifact = asyncio.run(decompose_rubrics(
        request_data(), tmp_path / "out", max_attempts=1,
        model_call=model_with_finding, review_mode="advisory",
    ))

    with pytest.raises(ValueError, match="same review mode"):
        asyncio.run(decompose_rubrics(
            request_data(), tmp_path / "resume", max_attempts=1,
            model_call=model_with_finding, resume_specification=artifact,
        ))
    with pytest.raises(ValueError, match="review_mode must be strict or advisory"):
        asyncio.run(decompose_rubrics(request_data(), tmp_path / "invalid", review_mode="off"))

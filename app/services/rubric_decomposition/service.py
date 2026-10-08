"""Call the existing model transport and save a reusable, unexecuted specification."""
from __future__ import annotations

import hashlib
from pathlib import Path

from app.services.scene_harness import invoke_json, write_json

from .prompt import PROMPT, REVIEW_PROMPT
from .schema import VERSION, DecompositionRequest, DetailedRubrics, SemanticReview

DEFAULT_HARNESS = "codex+gpt-5.6-sol"


class InvalidDecomposition(ValueError):
    """No specification was published; rerun the model rather than repair it in code."""


async def decompose_rubrics(
    request: DecompositionRequest | dict, destination: Path, *,
    harness_id: str = DEFAULT_HARNESS, timeout: int = 300, max_attempts: int = 2,
    model_call=None,
) -> dict:
    request = DecompositionRequest.model_validate(request)
    if max_attempts < 1 or timeout < 1:
        raise ValueError("max_attempts and timeout must be positive")
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=False)
    model_call = model_call or invoke_json
    payload = request.model_dump(mode="json")
    write_json(destination / "input.json", payload)
    (destination / "prompt.txt").write_text(PROMPT, encoding="utf-8")
    (destination / "review_prompt.txt").write_text(REVIEW_PROMPT, encoding="utf-8")
    schema = DetailedRubrics.model_json_schema()
    review_schema = SemanticReview.model_json_schema()
    write_json(destination / "schema.json", schema)
    feedback = []
    for number in range(1, max_attempts + 1):
        work = destination / f"attempt-{number:02d}"
        work.mkdir()
        write_json(work / "request.json", {**payload, "validation_feedback": feedback})
        write_json(work / "schema.json", schema)
        try:
            raw = await model_call(work, PROMPT, "decomposition", harness_id, timeout, data_only=True)
            write_json(work / "response.json", raw)
            result = DetailedRubrics.model_validate(raw).validate_against(request)
            review_work = work / "review"
            review_work.mkdir()
            write_json(review_work / "request.json", {"original_request": payload, "candidate": raw})
            write_json(review_work / "schema.json", review_schema)
            review_raw = await model_call(review_work, REVIEW_PROMPT, "review", harness_id, timeout, data_only=True)
            write_json(review_work / "response.json", review_raw)
            review = SemanticReview.model_validate(review_raw).validate_against(request, result)
            if any(row.issues for row in review.rubrics):
                detail = {"error": "semantic_review_rejected", "review": review_raw}
                write_json(work / "invalid.json", detail)
                feedback.append({**detail, "candidate": raw})
                continue
        except Exception as error:
            detail = f"{type(error).__name__}: {error}"
            write_json(work / "invalid.json", {"error": detail})
            feedback.append(detail)
            continue
        artifact = {
            "module": "rubric_decomposition", "version": VERSION,
            "status": "SPECIFICATION_ONLY", "harness": harness_id, "attempt": number,
            "prompt_sha256": hashlib.sha256(PROMPT.encode("utf-8")).hexdigest(),
            "review_prompt_sha256": hashlib.sha256(REVIEW_PROMPT.encode("utf-8")).hexdigest(),
            "semantic_review": review.model_dump(mode="json"),
            "input": payload, "detailed_rubrics": result.model_dump(mode="json"),
        }
        # No atom synthesis, reclassification, majority vote, or score publication.
        write_json(destination / "detailed_rubrics.json", artifact)
        return artifact
    last_error = feedback[-1]
    if isinstance(last_error, dict):
        last_error = last_error["error"]
    raise InvalidDecomposition(
        f"{max_attempts} invalid attempts; no specification published: {last_error}; "
        f"see {work / 'invalid.json'}"
    )

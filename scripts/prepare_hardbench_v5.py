"""Bind HardBench v5 rubrics to a folder trajectory without scoring.

Preparation uses the same pack reader as launch_eval_from_pack.py. The optional
Python review_candidate API performs its own advisory review in a new directory.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.judge_provenance import atomic_write_json
from app.services.rubric_decomposition.schema import DecompositionRequest, DetailedRubrics, SemanticReview, VERSION
from app.services.rubric_specification import specification_hash, validate_rubric_specification
from scripts import pack_reader
# Keep the original adapter's import surface while using the public reader's
# compound evidence routing for every candidate.
from scripts.pack_reader import (  # noqa: F401
    ALTERNATIVE_EVIDENCE_MARKER,
    CANDIDATE_SCHEMA,
    EVIDENCE,
    EVIDENCE_REQUIREMENTS,
    HISTORICAL_MODEL,
    PROJECTION_SCHEMA,
    SOURCE_SCHEMA,
    _declared_alternative_routes,
    blind,
    candidate_input_hash,
    decode_round as project_round,
    load_projections,
    read_object,
    text,
    validate_candidate,
)


def prepare_trajectory(decomposition_path, bindings_path, output_dir) -> Path:
    return pack_reader.prepare_trajectory(decomposition_path, bindings_path, output_dir)


REVIEW_RULES = """
This is an imported, selected HardBench v5 candidate. Review only the supplied active
parents and atoms, including any declared unresolved limitations. Do not require
reinstating retired atoms, invent historical verdicts, or change the candidate.
Prompt excerpts may contextualize a title-only parent or an explicit scope distinction.
Keep genuine findings as advisory; they are neither game verdicts nor approval.
"""


def validate_publication(candidate, artifact, path, *, judge_api=None):
    detailed = DetailedRubrics.model_validate(candidate["detailed_rubrics"]).model_dump(mode="json")
    origin = artifact.get("review_origin", {})
    if (path is None or artifact.get("assurance_mode") != "advisory_audit"
            or artifact["detailed_rubrics"] != detailed
            or origin.get("kind") != "HARDBENCH_V5_ADVISORY_REVIEW"
            or origin.get("source") != candidate["source"]
            or origin.get("candidate_sha256") != specification_hash(candidate)):
        raise ValueError("Published HardBench specification differs from the imported candidate")
    path = Path(path).with_name("response.json")
    raw = read_object(path.read_bytes())
    if (origin.get("response_sha256") != specification_hash(raw)
            or artifact["semantic_audit"] != SemanticReview.model_validate(raw).model_dump(mode="json")):
        raise ValueError("Published HardBench specification differs from the retained review")
    if judge_api is not None:
        from app.services.judge_provenance import verify_invocation

        calls = list((path.parent / "invocations").glob("*/process.json"))
        if len(calls) != 1:
            raise ValueError("Direct judge review requires exactly one provider invocation")
        verified = verify_invocation(calls[0].parent)
        process = verified["process"]
        actual = {k: process.get(k) for k in ("api_protocol", "model", "endpoint_sha256", "transport")}
        actual["request_parameters"] = process.get("request_parameters", {}).get("sent")
        if verified["parsed"] != raw or process["name"] != "review" or actual != judge_api:
            raise ValueError("Published review differs from its frozen direct judge API settings or response")


SPEC_REVIEW_ATTEMPTS = 3


async def _advisory_review(call, work, prompt, request, detailed, *, harness, timeout):
    """One advisory semantic review that survives transient and malformed responses.

    This single call gates every checkpoint, so a 429, a crashed CLI or a response with the wrong
    shape used to leave the whole checkpoint without a specification. Transient failures are
    waited out; a response that fails host validation (shape, ids, protocol, never its findings)
    is asked for again, at most SPEC_REVIEW_ATTEMPTS times. Every retry is recorded.

    A review by the direct Terra API is published bound to exactly one provider invocation
    (validate_publication with judge_api), so it keeps that single call: no wait and no re-ask.
    """
    from app.services import terra_judge
    from app.services.model_call_retry import call_with_retry
    from app.services.scene_harness import InvalidAttempt

    request_model = DecompositionRequest.model_validate(request)
    if harness in terra_judge.HARNESSES:
        raw_review = await call(work, prompt, "review", harness, timeout, data_only=True)
        atomic_write_json(work / "response.json", raw_review)
        review = SemanticReview.model_validate(raw_review)
        review.validate_against(request_model, detailed)
        return raw_review, review
    waits, failures = [], []
    for attempt in range(1, SPEC_REVIEW_ATTEMPTS + 1):
        attempt_prompt = prompt if not failures else prompt + (
            "\nThe previous review response failed host validation of its shape, ids or protocol "
            "(not of its findings). Return a complete new review matching schema.json. "
            "Validation error: " + failures[-1]["error"][:2000] + "\n")
        accepted = False
        try:
            raw_review = await call_with_retry(call, work, attempt_prompt, "review", harness, timeout,
                                               ledger=waits, data_only=True)
            atomic_write_json(work / "response.json", raw_review)
            review = SemanticReview.model_validate(raw_review)
            review.validate_against(request_model, detailed)
        except InvalidAttempt as error:
            # Only an unparseable or error-field answer is malformed; a crashed or rate-limited call
            # that outlived its waits is an infrastructure failure and propagates.
            if not str(error.detail).startswith("review:"):
                raise
            failures.append({"attempt": attempt, "error": str(error)[:4000]})
        except (ValueError, TimeoutError) as error:
            # A malformed answer, or a call that timed out again after its own retry.
            failures.append({"attempt": attempt, "error": f"{type(error).__name__}: {error}"[:4000]})
        else:
            accepted = True
            if waits or failures:
                # The published review_prompt_sha256 names the base prompt (resume compares it);
                # a re-asked answer was produced by the extended prompt, recorded here.
                atomic_write_json(work / "review-retries.json", {
                    "transient_waits": waits, "invalid_responses": failures,
                    "accepted_prompt_sha256": hashlib.sha256(attempt_prompt.encode("utf-8")).hexdigest()})
            return raw_review, review
        finally:
            if (waits or failures) and not accepted:
                atomic_write_json(work / "review-retries.json", {"transient_waits": waits, "invalid_responses": failures})
    raise ValueError(f"advisory review failed host validation {SPEC_REVIEW_ATTEMPTS} times: {failures[-1]['error']}")


async def review_candidate(candidate, request, criteria, work, *, harness, timeout, model_call=None):
    """Freeze exactly the imported atoms only after an actual advisory review response."""
    from app.services.rubric_decomposition.prompt import REVIEW_PROMPT
    from app.services.scene_harness import invoke_json

    detailed = validate_candidate(candidate, request, criteria)
    work.mkdir(parents=True, exist_ok=False)
    payload = {"original_request": request, "candidate": detailed.model_dump(mode="json")}
    prompt = REVIEW_PROMPT + REVIEW_RULES
    atomic_write_json(work / "request.json", payload)
    atomic_write_json(work / "schema.json", SemanticReview.model_json_schema())
    (work / "prompt.txt").write_text(prompt, encoding="utf-8")
    raw_review, review = await _advisory_review(model_call or invoke_json, work, prompt, request, detailed,
                                                harness=harness, timeout=timeout)
    semantic = review.model_dump(mode="json")
    ids = [row["id"] for row in request["rubrics"]]
    artifact = {
        "module": "rubric_decomposition", "version": VERSION, "status": "SPECIFICATION_ONLY",
        "harness": harness, "assurance_mode": "advisory_audit",
        "prompt_sha256": specification_hash(payload),
        "review_prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "input": request, "detailed_rubrics": payload["candidate"],
        "parent_tracks": {row["id"]: row["rubric_track"] for row in criteria},
        "semantic_audit": semantic,
        "joint_audit": {"checked_original_ids": ids, "checked_parent_ids": ids,
                        "issues": [], "semantic_audit": semantic},
        "review_origin": {"kind": "HARDBENCH_V5_ADVISORY_REVIEW", "source": candidate["source"],
                          "candidate_sha256": specification_hash(candidate),
                          "response_sha256": specification_hash(raw_review)},
    }
    artifact = validate_rubric_specification(artifact, criteria, prompt=request["task_prompt"])
    atomic_write_json(work / "detailed_rubrics.json", artifact, exclusive=True)
    return artifact


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--decomposition", required=True, type=Path)
    parser.add_argument("--bindings", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    print(prepare_trajectory(args.decomposition, args.bindings, args.output_dir))


if __name__ == "__main__":
    main()

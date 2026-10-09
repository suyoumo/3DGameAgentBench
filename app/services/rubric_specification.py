"""Validate and fingerprint frozen rubric specifications without changing their meaning."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re


def specification_hash(spec: dict) -> str:
    encoded = json.dumps(spec, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def effective_weight(value) -> float:
    weight = 1.0 if value is None else float(value)
    if not math.isfinite(weight) or weight <= 0:
        raise ValueError("Scored rubric weights must be finite and positive")
    return weight


def validate_rubric_specification(spec: dict, criteria=None, *, prompt: str | None = None) -> dict:
    # Decomposition's package exports its service, which imports scene_harness.
    # Import only at call time so the scene runner can also use this validator.
    from app.services.rubric_decomposition.schema import (
        VERSION, DecompositionRequest, DetailedRubrics, SemanticReview,
    )

    if not isinstance(spec, dict) or spec.get("module") != "rubric_decomposition":
        raise ValueError("Expected a rubric_decomposition artifact")
    if spec.get("version") != VERSION or spec.get("status") != "SPECIFICATION_ONLY":
        raise ValueError("Unsupported rubric specification version or status")
    if not isinstance(spec.get("harness"), str) or not spec["harness"]:
        raise ValueError("Specification must record its decomposition harness")
    for key in ("prompt_sha256", "review_prompt_sha256"):
        if not isinstance(spec.get(key), str) or not re.fullmatch(r"[0-9a-f]{64}", spec[key]):
            raise ValueError(f"Specification must record {key}")
    try:
        request = DecompositionRequest.model_validate(spec["input"])
        detailed = DetailedRubrics.model_validate(spec["detailed_rubrics"]).validate_against(request)
        review = SemanticReview.model_validate(spec["semantic_review"]).validate_against(request, detailed)
    except KeyError as error:
        raise ValueError(f"Specification missing {error.args[0]}") from error
    if any(row.issues for row in review.rubrics):
        raise ValueError("Specification has unresolved semantic review rejections")
    if prompt is not None and request.task_prompt != prompt:
        raise ValueError("Task prompt differs from the frozen specification input")
    if criteria is not None:
        parents = {row.id: row for row in request.rubrics}
        ids = [row["id"] for row in criteria]
        if len(ids) != len(set(ids)) or set(ids) != set(parents):
            raise ValueError("Criteria must match every frozen parent rubric exactly once")
        for row in criteria:
            parent = parents[row["id"]]
            # The existing import API trims descriptions; preserve the original
            # text inside the artifact while tolerating only that outer whitespace.
            if row.get("description", "").strip() != parent.text.strip():
                raise ValueError(f"{parent.id}: criterion text differs from frozen specification")
            if effective_weight(row.get("weight")) != effective_weight(parent.weight):
                raise ValueError(f"{parent.id}: criterion weight differs from frozen specification")
    specification_hash(spec)  # Reject non-JSON/non-finite artifact metadata as well.
    return copy.deepcopy(spec)

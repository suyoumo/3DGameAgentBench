"""Hash-bound, per-requirement semantic coverage review; no model or scoring calls."""
from __future__ import annotations

import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from app.services.rubric_decomposition.schema import Strict, Text


Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


def fingerprint(value):
    """Return normalized JSON SHA256, including model defaults in the canonical payload."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _unique(values, label):
    if len(set(values)) != len(values):
        raise ValueError(f"{label} must be unique")


class RequirementCoverage(Strict):
    requirement_id: Text
    source_id: Text
    checkpoint: int = Field(ge=1)
    source_quote: Text
    property: Text
    disposition: Literal["covered", "unresolved", "out_of_scope"]
    rubric_ids: list[Text] = Field(default_factory=list)
    atom_ids: list[Text] = Field(default_factory=list)
    reason: Text

    @model_validator(mode="after")
    def mapping(self):
        _unique(self.rubric_ids, "requirement rubric IDs")
        _unique(self.atom_ids, "requirement atom IDs")
        if self.disposition == "covered" and (not self.rubric_ids or not self.atom_ids):
            raise ValueError("covered requirements need both parent and atom mappings")
        if self.disposition == "out_of_scope" and (self.rubric_ids or self.atom_ids):
            raise ValueError("out_of_scope requirements cannot have scored mappings")
        return self


class ReviewFinding(Strict):
    kind: Literal["DUPLICATE", "ADDED_REQUIREMENT", "STRENGTHENED_REQUIREMENT", "WEAKENED_REQUIREMENT"]
    requirement_ids: list[Text] = Field(default_factory=list)
    rubric_ids: list[Text] = Field(default_factory=list)
    atom_ids: list[Text] = Field(default_factory=list)
    source_quote: Text
    explanation: Text
    counterexample: Text | None = None

    @model_validator(mode="after")
    def evidence(self):
        _unique(self.requirement_ids, "finding requirement IDs")
        _unique(self.rubric_ids, "finding rubric IDs")
        _unique(self.atom_ids, "finding atom IDs")
        if (self.kind in {"STRENGTHENED_REQUIREMENT", "WEAKENED_REQUIREMENT"}
                and (self.counterexample is None or not self.counterexample.strip())):
            raise ValueError(f"{self.kind} requires a concrete counterexample")
        return self


class UntestedBranch(Strict):
    requirement_id: Text
    atom_id: Text | None = None
    case_id: Text | None = None
    model: Text | None = None
    branch: Text
    reason: Text
    source_id: Text


class SourceCoverage(Strict):
    source_id: Text
    kind: Literal["current_prompt", "history", "original_rubrics", "evaluation_scope",
                  "specification", "quality", "case_ledger", "plan", "calibration"]
    checkpoint: int | None = Field(default=None, ge=1)
    status: Literal["reviewed", "partial", "missing"]
    sha256: Sha256 | None = None
    reason: Text | None = None

    @model_validator(mode="after")
    def incomplete_reason(self):
        if self.status in {"partial", "missing"} and (self.reason is None or not self.reason.strip()):
            raise ValueError("partial/missing source coverage requires a substantive reason")
        return self


class CoverageReview(Strict):
    schema_version: Literal["rubric-review/v1"] = "rubric-review/v1"
    task_id: Text
    checkpoint: int = Field(ge=1)
    specification_sha256: Sha256
    requirement_count: int = Field(ge=1)
    requirements: list[RequirementCoverage]
    findings: list[ReviewFinding] = Field(default_factory=list)
    untested_branches: list[UntestedBranch] = Field(default_factory=list)
    source_coverage: list[SourceCoverage] = Field(default_factory=list)
    reviewer: Text
    reviewed_at: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    formal_ranking: bool = False
    review_sha256: Sha256

    @model_validator(mode="after")
    def ledger(self):
        if self.requirement_count != len(self.requirements):
            raise ValueError("requirement_count must equal the number of requirement rows")
        requirement_ids = [row.requirement_id for row in self.requirements]
        _unique(requirement_ids, "requirement IDs")
        source_ids = [row.source_id for row in self.source_coverage]
        _unique(source_ids, "source IDs")
        known_sources = set(source_ids)
        if any(row.source_id not in known_sources for row in self.requirements):
            raise ValueError("requirement refers to an undeclared source")
        if any(row.source_id not in known_sources for row in self.untested_branches):
            raise ValueError("untested branch refers to an undeclared source")
        known_requirements = set(requirement_ids)
        if any(not set(finding.requirement_ids) <= known_requirements for finding in self.findings):
            raise ValueError("finding refers to an unknown requirement")
        if any(row.requirement_id not in known_requirements for row in self.untested_branches):
            raise ValueError("untested branch refers to an unknown requirement")
        return self


def _list_field(document, key):
    value = document.get(key, [])
    if not isinstance(value, list):
        raise ValueError(f"specification {key} must be a list")
    return value


def _specification_bindings(spec):
    if not isinstance(spec, dict):
        raise ValueError("rubric review requires a JSON specification")
    input_document = spec.get("input") or {}
    detailed = spec.get("detailed_rubrics") or {}
    if not isinstance(input_document, dict) or not isinstance(detailed, dict):
        raise ValueError("specification input and detailed_rubrics must be objects")
    input_rows = _list_field(input_document, "rubrics")
    detailed_rows = _list_field(detailed, "rubrics")
    try:
        input_ids = [row["id"] for row in input_rows]
        detailed_ids = [row["criterion_id"] for row in detailed_rows]
    except (KeyError, TypeError) as error:
        raise ValueError("specification parent rows lack IDs") from error
    _unique(input_ids, "specification input parent IDs")
    _unique(detailed_ids, "specification detailed parent IDs")
    if input_ids and not set(detailed_ids) <= set(input_ids):
        raise ValueError("specification detailed parent is absent from its input")
    atom_parents = {}
    for row in detailed_rows:
        for atom in _list_field(row, "atoms"):
            try:
                atom_id = atom["id"]
            except (KeyError, TypeError) as error:
                raise ValueError("specification atom row lacks an ID") from error
            if atom_id in atom_parents:
                raise ValueError("specification atom IDs must be unique")
            atom_parents[atom_id] = row["criterion_id"]
    return set(input_ids) | set(detailed_ids), atom_parents


def _validate_bindings(rubric_ids, atom_ids, parents, atom_parents, context):
    if not set(rubric_ids) <= parents or not set(atom_ids) <= set(atom_parents):
        raise ValueError(f"{context} refers to IDs outside the specification")
    if rubric_ids:
        wrong_parents = [atom_id for atom_id in atom_ids if atom_parents[atom_id] not in rubric_ids]
        if wrong_parents:
            raise ValueError(f"{context} atoms do not belong to the mapped parents: {wrong_parents}")


def validate_rubric_review(review, spec):
    """Validate requirement accounting, source links and exact specification mappings."""
    review = CoverageReview.model_validate(review)
    if review.specification_sha256 != fingerprint(spec):
        raise ValueError("rubric review differs from the frozen specification hash")
    for checkpoint in [spec.get("input", {}).get("checkpoint"), spec.get("detailed_rubrics", {}).get("checkpoint")]:
        if checkpoint is not None and checkpoint != review.checkpoint:
            raise ValueError("rubric review checkpoint differs from the specification")
    parents, atom_parents = _specification_bindings(spec)
    if not atom_parents or not review.source_coverage:
        raise ValueError("rubric review requires nonempty atoms and source accounting")
    mapped = {atom_id for row in review.requirements for atom_id in row.atom_ids}
    if set(atom_parents) - mapped:
        raise ValueError("rubric review omits specification atoms")
    exclusions = {}
    for row in _list_field(spec.get("evaluation_scope") or {}, "exclusions"):
        try:
            exclusions[row["checkpoint"], row["source_quote"]] = row
        except (KeyError, TypeError) as error:
            raise ValueError("specification scope exclusion lacks a checkpoint or quote") from error
    requirements = {row.requirement_id: row for row in review.requirements}
    for row in review.requirements:
        _validate_bindings(row.rubric_ids, row.atom_ids, parents, atom_parents,
                           f"requirement {row.requirement_id}")
        exclusion = exclusions.get((row.checkpoint, row.source_quote))
        if row.disposition == "out_of_scope":
            if exclusion is None or row.reason != exclusion.get("reason"):
                raise ValueError("out_of_scope requirement must match a frozen exclusion and its reason")
        elif exclusion is not None:
            raise ValueError("a frozen exclusion cannot remain covered or unresolved")
    for finding in review.findings:
        _validate_bindings(finding.rubric_ids, finding.atom_ids, parents, atom_parents,
                           f"{finding.kind} finding")
    for branch in review.untested_branches:
        requirement = requirements[branch.requirement_id]
        if branch.atom_id is not None:
            if branch.atom_id not in atom_parents:
                raise ValueError("untested branch refers to an atom outside the specification")
            if branch.atom_id not in requirement.atom_ids:
                raise ValueError("untested branch atom is not mapped to its requirement")
    return review


def verify(review, spec):
    """Verify the self-hash over all fields except review_sha256, then validate mappings."""
    review = CoverageReview.model_validate(review)
    unsigned = review.model_dump(mode="json", exclude={"review_sha256"})
    if fingerprint(unsigned) != review.review_sha256:
        raise ValueError("rubric review self-hash mismatch")
    return validate_rubric_review(review, spec)

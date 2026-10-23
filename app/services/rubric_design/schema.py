"""Source-audited rubric authoring, before the existing atomic decomposition."""
from __future__ import annotations

from typing import Literal

from pydantic import Field, model_serializer, model_validator

from app.services.rubric_decomposition.schema import HumanRubric, Strict, Text
from app.services.rubric_scope import (
    EvaluationScope, validate_scope, validate_scope_audits, validate_scope_coverage, validate_scored_scope,
)


DiscoveryMode = Literal["five_candidate", "three_candidate_exploratory"]


def validate_candidate_pool(candidates, discovery_mode: DiscoveryMode, *, allow_empty=False):
    """Use one explicit cohort contract across preparation and native capture."""
    if discovery_mode not in {"five_candidate", "three_candidate_exploratory"}:
        raise ValueError("unknown discovery mode")
    if any(not isinstance(label, str) or not label.strip() or label != label.strip()
           for label in candidates):
        raise ValueError("candidate labels must be nonblank and have no surrounding whitespace")
    if len(set(candidates)) != len(candidates):
        raise ValueError("candidate IDs must be unique")
    if not candidates and allow_empty and discovery_mode == "five_candidate":
        return
    required = 3 if discovery_mode == "three_candidate_exploratory" else 5
    if len(candidates) != required:
        raise ValueError(f"{discovery_mode} requires {required} distinct declared candidates")


class Round(Strict):
    checkpoint: int = Field(ge=1)
    task_prompt: Text
    original_rubrics: list[HumanRubric] = Field(default_factory=list)


class EvidenceSample(Strict):
    id: Text
    candidate: Text
    checkpoint: int = Field(ge=1)
    kind: Literal["source", "observation", "image"]
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    content: str = ""
    image_file: str | None = None
    scope: Text = Field(description="Exact content range or capture context; no unsupported claims")

    @model_validator(mode="after")
    def content_type(self):
        if self.kind == "image":
            if not self.image_file or self.content:
                raise ValueError("image samples require a file and no textual substitute")
        elif not self.content or self.image_file is not None:
            raise ValueError("text samples require content and no image file")
        return self


class Capabilities(Strict):
    channels: list[Literal["state", "event", "geometry", "image", "source", "audio"]] = Field(
        default_factory=lambda: ["state", "event", "geometry", "image"])
    continuous_state: bool = False
    continuous_visual: bool = False


class DesignRequest(Strict):
    task_id: Text
    rounds: list[Round] = Field(min_length=1)
    evidence: list[EvidenceSample] = Field(default_factory=list)
    expected_candidates: list[Text] = Field(default_factory=list)
    discovery_mode: DiscoveryMode = "five_candidate"
    capabilities: Capabilities = Field(default_factory=Capabilities)
    evaluation_scope: EvaluationScope | None = None

    @model_serializer(mode='wrap')
    def omit_legacy_scope(self, handler):
        result = handler(self)
        if self.evaluation_scope is None:
            result.pop('evaluation_scope', None)
        return result

    @model_validator(mode="after")
    def integrity(self):
        validate_scope(self.evaluation_scope, {r.checkpoint: r for r in self.rounds})
        if [r.checkpoint for r in self.rounds] != list(range(1, len(self.rounds) + 1)):
            raise ValueError("supply every round in chronological order, starting at CP1")
        validate_candidate_pool(self.expected_candidates, self.discovery_mode,
                                allow_empty=not self.evidence)
        if len({e.id for e in self.evidence}) != len(self.evidence):
            raise ValueError("evidence IDs must be unique")
        for row in self.rounds:
            if len({r.id for r in row.original_rubrics}) != len(row.original_rubrics):
                raise ValueError("original rubric IDs must be unique per round")
        if any(e.checkpoint > len(self.rounds) for e in self.evidence):
            raise ValueError("evidence refers to an unsupplied round")
        if ((self.evidence or self.expected_candidates) and
                {e.candidate for e in self.evidence} != set(self.expected_candidates)):
            raise ValueError("artifact-informed design requires evidence from all declared candidates")
        scopes = [{e.checkpoint for e in self.evidence if e.candidate == candidate}
                  for candidate in self.expected_candidates]
        if self.evidence and any(scope != scopes[0] for scope in scopes):
            raise ValueError("all declared candidates need the same checkpoint discovery scope")
        return self


class PromptRef(Strict):
    checkpoint: int = Field(ge=1)
    quote: Text


class AuditFinding(Strict):
    kind: Literal["PROMPT_CONFLICT", "AMBIGUOUS_THRESHOLD", "UNSUPPORTED_EVIDENCE",
                  "CONFLATED_PROPERTIES", "MISSING_TRIGGER", "ADDED_CONSTRAINT",
                  "DUPLICATE", "SUBJECTIVE_CRITERION", "OMITTED_REQUIREMENT", "SCOPE_EXCLUSION"]
    rubric_quote: Text
    prompt_refs: list[PromptRef]
    explanation: Text
    suggested_action: Text


class OriginalAudit(Strict):
    checkpoint: int = Field(ge=1)
    criterion_id: Text
    disposition: Literal["keep", "revise", "block", "out_of_scope"]
    findings: list[AuditFinding]


class Testability(Strict):
    trigger: Text
    expected: Text
    channels: list[Literal["state", "event", "geometry", "image", "source", "audio"]] = Field(min_length=1)
    coverage: Literal["endpoint", "event", "sampled", "continuous_state", "continuous_visual"]
    status: Literal["testable", "capability_gap"]
    reason: Text
    tolerance: str | None


class PublicRubric(Strict):
    id: Text
    checkpoint: int = Field(ge=1)
    text: Text
    observable: Text
    prompt_refs: list[PromptRef] = Field(min_length=1)
    testability: Testability


class CoverageRow(Strict):
    checkpoint: int = Field(ge=1)
    source_quote: Text
    property: Text
    rubric_ids: list[Text] = Field(description="Related public IDs; for unresolved rows these are trace links, not proof of coverage")
    disposition: Literal["covered", "unresolved", "out_of_scope"]
    reason: Text


class PublicDraft(Strict):
    original_audit: list[OriginalAudit]
    public_rubrics: list[PublicRubric]
    coverage: list[CoverageRow] = Field(min_length=1)


class CoverageKey(Strict):
    checkpoint: int = Field(ge=1)
    source_quote: Text
    property: Text


class PublicRevision(Strict):
    base_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    original_audit: list[OriginalAudit]
    public_upserts: list[PublicRubric]
    remove_public_ids: list[Text]
    coverage_upserts: list[CoverageRow]
    remove_coverage: list[CoverageKey]


class HiddenRubric(Strict):
    id: Text
    checkpoint: int = Field(ge=1)
    origin_checkpoint: int = Field(ge=1)
    text: Text
    observable: Text
    basis: Literal["commonsense", "implicit_task_requirement"]
    normative_reason: Text
    prompt_refs: list[PromptRef] = Field(min_length=1)
    evidence_ids: list[Text]
    valid_alternative: Text
    distinction_from_public: Text
    final_applicability: Text
    testability: Testability


class HiddenDraft(Strict):
    hidden_rubrics: list[HiddenRubric]
    rejected_ideas: list[Text]


class DesignReview(Strict):
    approved: bool
    checks: list[Literal["original_audit", "public_coverage", "no_added_requirements",
                        "testability", "hidden_fairness", "no_duplicates", "final_applicability"]]
    issues: list[Text]


def validate_public(draft: PublicDraft, request: DesignRequest):
    rounds = {r.checkpoint: r for r in request.rounds}
    expected = {(r.checkpoint, p.id): p for r in request.rounds for p in r.original_rubrics}
    actual = [(r.checkpoint, r.criterion_id) for r in draft.original_audit]
    if len(actual) != len(set(actual)) or set(actual) != set(expected):
        raise ValueError("original audit must account for every original parent exactly once")
    validate_scope_audits(request.evaluation_scope, draft.original_audit, expected)
    for audit in draft.original_audit:
        if audit.disposition != "keep" and not audit.findings:
            raise ValueError("blocked/revised originals need an explicit finding")
        if any(f.kind == "PROMPT_CONFLICT" for f in audit.findings) and audit.disposition != "block":
            raise ValueError("a confirmed prompt conflict must block the original rubric")
        for finding in audit.findings:
            if finding.rubric_quote not in expected[audit.checkpoint, audit.criterion_id].text:
                raise ValueError(f"audit quote absent from original rubric CP{audit.checkpoint}/{audit.criterion_id}: {finding.rubric_quote!r}")
            if finding.kind == "PROMPT_CONFLICT" and not finding.prompt_refs:
                raise ValueError("prompt conflict requires both sides of the source conflict")
            validate_refs(finding.prompt_refs, rounds, audit.checkpoint,
                          context=f"audit CP{audit.checkpoint}/{audit.criterion_id}")
    ids = {r.id: r for r in draft.public_rubrics}
    if len(ids) != len(draft.public_rubrics):
        raise ValueError("public rubric IDs must be unique")
    for rubric in draft.public_rubrics:
        validate_refs(rubric.prompt_refs, rounds, rubric.checkpoint, context=rubric.id)
        validate_testability(rubric.testability, request.capabilities)
    validate_scored_scope(request.evaluation_scope, draft.public_rubrics)
    for checkpoint in rounds:
        validate_scope_coverage(request.evaluation_scope,
                               [r for r in draft.coverage if r.checkpoint == checkpoint], checkpoint)
    seen = set()
    used_ids = set()
    for row in draft.coverage:
        if row.checkpoint not in rounds or row.source_quote not in rounds[row.checkpoint].task_prompt:
            raise ValueError(f"coverage quote absent from the actual prompt CP{row.checkpoint}: {row.source_quote!r}")
        if row.disposition == "covered" and not row.rubric_ids:
            raise ValueError("covered requirements need rubric bindings")
        if any(cid not in ids or ids[cid].checkpoint != row.checkpoint for cid in row.rubric_ids):
            raise ValueError(f"coverage must bind existing public rubrics in the same round CP{row.checkpoint}: {row.rubric_ids}")
        used_ids.update(row.rubric_ids)
        seen.add(row.checkpoint)
    if seen != set(rounds) or used_ids != set(ids):
        raise ValueError("every round and public rubric needs a coverage ledger entry")


def validate_refs(refs, rounds, checkpoint, *, context=""):
    if checkpoint not in rounds:
        raise ValueError("rubric checkpoint is not in this trajectory")
    for ref in refs:
        if (ref.checkpoint not in rounds or ref.checkpoint > checkpoint or
                ref.quote not in rounds[ref.checkpoint].task_prompt):
            raise ValueError(f"source quote missing or leaks a future round: {context}, CP{ref.checkpoint}: {ref.quote!r}")


def validate_testability(test, capabilities):
    supported = set(test.channels) <= set(capabilities.channels)
    if test.coverage in {"continuous_state", "continuous_visual"}:
        supported = supported and getattr(capabilities, test.coverage)
    if not supported and test.status != "capability_gap":
        raise ValueError("unsupported evidence must be marked capability_gap, not testable")


def validate_hidden(draft: HiddenDraft, public: PublicDraft, request: DesignRequest):
    rounds = {r.checkpoint: r for r in request.rounds}
    evidence = {e.id: e for e in request.evidence}
    used = {r.id for r in public.public_rubrics}
    validate_scored_scope(request.evaluation_scope, draft.hidden_rubrics)
    for rubric in draft.hidden_rubrics:
        if rubric.id in used:
            raise ValueError("hidden IDs duplicate a public or hidden rubric")
        used.add(rubric.id)
        if rubric.checkpoint != len(rounds) or rubric.origin_checkpoint > rubric.checkpoint:
            raise ValueError("hidden rubrics apply only at the final checkpoint")
        validate_refs(rubric.prompt_refs, rounds, rubric.checkpoint, context=rubric.id)
        if not any(r.checkpoint == rubric.origin_checkpoint for r in rubric.prompt_refs):
            raise ValueError("hidden origin must cite its introducing task context")
        if len(set(rubric.evidence_ids)) != len(rubric.evidence_ids) or not set(rubric.evidence_ids) <= set(evidence):
            raise ValueError("hidden discovery must cite supplied evidence IDs")
        validate_testability(rubric.testability, request.capabilities)

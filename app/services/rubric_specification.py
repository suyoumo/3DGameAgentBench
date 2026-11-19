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
    if isinstance(value, bool):
        raise ValueError("Scored rubric weights cannot be boolean")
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
    from app.services.score_statistics import criterion_tracks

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
        detailed = DetailedRubrics.model_validate(spec["detailed_rubrics"])
        # Pydantic accepts booleans as floats; check the original scored rows.
        for section in (spec["input"], spec["detailed_rubrics"]):
            for row in section["rubrics"]:
                if isinstance(row.get("weight"), bool):
                    effective_weight(row["weight"])
        if detailed.checkpoint != request.checkpoint:
            raise ValueError("checkpoint changed")
        published = {row.criterion_id: row for row in detailed.rubrics}
        if len(published) != len(detailed.rubrics):
            raise ValueError("published parent rubric IDs must be unique")
        if len(published) == len(request.rubrics):
            detailed.validate_against(request, allow_prompt_unresolved=spec.get('assurance_mode') == 'advisory_audit')
        else:
            # [probe-2026-10-10 P0] Partially published spec: validate only the frozen
            # rows against the full request context (history quotes stay checkable).
            expected = {r.id: r for r in request.rubrics}
            contexts = {h.checkpoint: h for h in [*request.history, request]}
            atom_ids = set()
            for row in detailed.rubrics:
                if row.criterion_id not in expected:
                    raise ValueError(f"{row.criterion_id}: breakdown for an unsupplied rubric")
                row.validate_against_parent(expected[row.criterion_id], contexts,
                                            request.checkpoint, atom_ids,
                                            allow_prompt_unresolved=spec.get('assurance_mode') == 'advisory_audit')
        assurance = spec.get("assurance_mode", "independent_review")
        if assurance not in {"independent_review", "advisory_audit"}:
            raise ValueError("Unsupported rubric assurance mode")
        if spec.get('authoring_protocol') == 'direct_prompt_parent_atoms_v2' and 'authoring_source' not in spec:
            raise ValueError('Direct authoring v2 requires its original authoring source')
        if 'authoring_source' in spec and assurance != 'advisory_audit':
            raise ValueError('Direct authoring source requires advisory audit mode')
        if assurance == "advisory_audit":
            # An advisory audit preserves real open findings; it is never a forged
            # clean legacy approval. Structural scope/provenance checks still apply.
            from app.services.rubric_design.direct_authoring import DirectAudit
            if "semantic_review" in spec:
                raise ValueError("Advisory specifications must not claim legacy semantic review approval")
            audit = DirectAudit.model_validate(spec["joint_audit"])
            if (audit.semantic_audit.model_dump(mode="json") != spec["semantic_audit"]
                    or len(audit.checked_parent_ids) != len(set(audit.checked_parent_ids))
                    or set(audit.checked_parent_ids) != set(published)):
                raise ValueError("Advisory audit scope differs from the published specification")
            if 'authoring_source' in spec:
                from app.services.rubric_design.direct_authoring import validate_direct_source
                source = validate_direct_source(spec['authoring_source'], request, detailed, audit)
                if spec.get('evaluation_scope') != (source.evaluation_scope.model_dump(mode='json')
                                                   if source.evaluation_scope is not None else None):
                    raise ValueError('Specification evaluation scope differs from its frozen authoring source')
            review = audit.semantic_audit
        else:
            review = SemanticReview.model_validate(spec["semantic_review"])
        if len({row.criterion_id for row in review.rubrics}) != len(review.rubrics):
            raise ValueError("semantic review parent rubric IDs must be unique")
        if len(published) == len(request.rubrics):
            review.validate_against(request, detailed)
        else:
            parents = {r.id: r for r in request.rubrics}
            atoms = {row.criterion_id: {a.id for a in row.atoms} for row in detailed.rubrics}
            for row in review.rubrics:
                if row.criterion_id not in published:
                    raise ValueError(f"{row.criterion_id}: review row for an unpublished rubric")
                for issue in row.issues:
                    if issue.source_quote not in parents[row.criterion_id].text:
                        raise ValueError("review quote not in original parent rubric")
                    if not set(issue.atom_ids) <= atoms.get(row.criterion_id, set()):
                        raise ValueError("review refers to unknown atom IDs")
            if {row.criterion_id for row in review.rubrics} != set(published):
                raise ValueError("partial review must cover exactly the published rubrics")
    except KeyError as error:
        raise ValueError(f"Specification missing {error.args[0]}") from error
    if 'evaluation_scope' in spec:
        from app.services.rubric_scope import (
            EvaluationScope, validate_scope, validate_scored_scope, validate_legacy_public_scope_certificates,
        )
        scope = EvaluationScope.model_validate(spec['evaluation_scope'])
        if spec.get('rubric_track', 'public') == 'hidden':
            from app.services.rubric_design.schema import HiddenRubric, Round, validate_refs
            source = spec.get('hidden_scope_source')
            if (not isinstance(source, dict)
                    or set(source) not in ({'rounds', 'parents', 'evaluation_scope'},
                                          {'rounds', 'parents', 'evaluation_scope', 'legacy_public_scope_certificates'})
                    or source.get('evaluation_scope') != spec['evaluation_scope']):
                raise ValueError('Scoped hidden requires its frozen source and matching evaluation scope')
            if source.get('legacy_public_scope_certificates') != spec.get('legacy_public_scope_certificates'):
                raise ValueError('Hidden legacy scope certificates differ from the frozen source')
            validate_legacy_public_scope_certificates(spec.get('legacy_public_scope_certificates', []),
                                                      scope, spec.get('public_specification_hashes', {}))
            rounds = [Round.model_validate(r) for r in source['rounds']]
            validate_scope(scope, {r.checkpoint: r for r in rounds})
            if {r.checkpoint: r.task_prompt for r in rounds} != {
                    r.checkpoint: r.task_prompt for r in [*request.history, request]}:
                raise ValueError('Hidden scope source prompts differ from the specification input')
            parents = [HiddenRubric.model_validate(p) for p in source['parents']]
            for parent in parents:
                if parent.checkpoint != request.checkpoint or parent.origin_checkpoint > parent.checkpoint:
                    raise ValueError('Hidden scope source must retain final-checkpoint applicability')
                validate_refs(parent.prompt_refs, {r.checkpoint: r for r in rounds}, request.checkpoint)
                if not any(r.checkpoint == parent.origin_checkpoint for r in parent.prompt_refs):
                    raise ValueError('Hidden scope source must retain its introducing prompt reference')
            if [{'id': p.id, 'text': p.text, 'weight': 1.0} for p in parents] != [
                    p.model_dump(mode='json') for p in request.rubrics]:
                raise ValueError('Hidden scope source differs from the scored parent table')
            validate_scored_scope(scope, parents, detailed)
        elif 'authoring_source' not in spec:
            raise ValueError('Scoped public requires a frozen authoring source')
    elif 'hidden_scope_source' in spec:
        raise ValueError('Cannot remove the frozen hidden evaluation scope')
    if 'legacy_public_scope_certificates' in spec and (spec.get('rubric_track') != 'hidden' or 'evaluation_scope' not in spec):
        raise ValueError('Legacy public scope certificates require a scoped hidden specification')
    if spec.get('authoring_protocol') == 'hidden_parent_atoms_legacy_empty_audio_scope_v1' and not spec.get('legacy_public_scope_certificates'):
        raise ValueError('Legacy-compatible hidden protocol requires its frozen public scope certificates')
    if (assurance != "advisory_audit" and spec.get("review_mode", "strict") != "advisory"
            and any(row.issues for row in review.rubrics)):
        raise ValueError("Specification has unresolved semantic review rejections")
    if prompt is not None and request.task_prompt != prompt:
        raise ValueError("Task prompt differs from the frozen specification input")
    criterion_tracks([row.model_dump(mode="json") for row in request.rubrics], spec)
    if criteria is not None:
        ids = [row["id"] for row in criteria]
        if len(ids) != len(set(ids)):
            raise ValueError("Criteria IDs must be unique")
        expected = {row.id: row for row in request.rubrics}
        missing = set(expected) - set(ids)
        extra = set(ids) - set(expected)
        if missing or extra:
            raise ValueError(f"Criteria must cover exactly the original parent rubrics: missing={sorted(missing)}, extra={sorted(extra)}")
        for row in criteria:
            parent = expected[row["id"]]
            # The existing import API trims descriptions; preserve the original
            # text inside the artifact while tolerating only that outer whitespace.
            if row.get("description", "").strip() != parent.text.strip():
                raise ValueError(f"{parent.id}: criterion text differs from frozen specification")
            if effective_weight(row.get("weight")) != effective_weight(parent.weight):
                raise ValueError(f"{parent.id}: criterion weight differs from frozen specification")
        criterion_tracks(criteria, spec)
    specification_hash(spec)  # Reject non-JSON/non-finite artifact metadata as well.
    return copy.deepcopy(spec)

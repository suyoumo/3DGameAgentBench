"""Call the existing model transport and save a reusable, unexecuted specification."""
from __future__ import annotations

import hashlib
from pathlib import Path

from app.services.scene_harness import InvalidAttempt, invoke_json, write_json
from app.services.evidence_contract import canonical_hash
from app.services.legacy_evidence import validate_legacy_bundle

from .prompt import LEGACY_AUTHORING_RULES, PROMPT, REVIEW_PROMPT, REVISE_PROMPT
from .schema import (
    VERSION, DecompositionRequest, DetailedRubrics, RubricBreakdown, RubricReview, SemanticReview,
)

DEFAULT_HARNESS = "codex+gpt-6-astra"

# Parent-level terminal states (see golden20-pipeline-repair-plan P0).
PUBLISHED = "PUBLISHED"
SEMANTIC_REJECTED = "SEMANTIC_REJECTED"
SCHEMA_INVALID = "SCHEMA_INVALID"
REVIEW_INCOMPLETE = "REVIEW_INCOMPLETE"
OUTPUT_FORMAT_INVALID = "OUTPUT_FORMAT_INVALID"
INFRA_FAILED = "INFRA_FAILED"


class InvalidDecomposition(ValueError):
    """No specification was published; rerun the model rather than repair it in code."""


def _validate_candidate_rows(raw, request, *, required_ids=None, reserved_atom_ids=()):
    """Validate a raw generation per parent; returns (rows, statuses, statuses_last).

    rows: validated RubricBreakdown by criterion_id for structurally valid parents.
    statuses: terminal/attempt state per requested parent for this attempt.
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("rubrics"), list):
        raise ValueError("candidate is not a DetailedRubrics object")
    if raw.get("checkpoint") != request.checkpoint:
        raise ValueError("candidate checkpoint differs from the request")
    contexts = {h.checkpoint: h for h in [*request.history, request]}
    supplied = {r.id: r for r in request.rubrics}
    expected = supplied if required_ids is None else {cid: supplied[cid] for cid in required_ids}
    rows, statuses, seen_atom_ids = {}, {}, set(reserved_atom_ids)
    raw_rows = raw["rubrics"]
    ids = [r.get("criterion_id") for r in raw_rows if isinstance(r, dict)]
    if len(ids) != len(raw_rows) or len(ids) != len(set(ids)) or not set(ids) <= set(supplied):
        raise ValueError("candidate must contain unique known parent IDs; omissions are tracked per parent")
    for raw_row in raw_rows:
        if isinstance(raw_row, dict) and raw_row.get("criterion_id") not in expected:
            continue  # A legacy full response cannot replace already frozen rows.
        try:
            row = RubricBreakdown.model_validate(raw_row)
        except Exception as error:
            status = SCHEMA_INVALID if "validation" in type(error).__name__.lower() else SCHEMA_INVALID
            statuses[row_id_of(raw_row)] = {"status": status, "reason": f"{type(error).__name__}: {error}"}
            continue
        try:
            row_atom_ids = set(seen_atom_ids)
            row.validate_against_parent(expected[row.criterion_id], contexts,
                                        request.checkpoint, row_atom_ids)
        except Exception as error:
            statuses[row.criterion_id] = {"status": SCHEMA_INVALID, "reason": f"{type(error).__name__}: {error}"}
            continue
        rows[row.criterion_id] = row
        seen_atom_ids = row_atom_ids
    for parent_id in expected:
        statuses.setdefault(parent_id, {"status": SCHEMA_INVALID,
            "reason": "OMITTED_REQUIREMENT: candidate omitted this pending parent"})
    return rows, statuses


def row_id_of(raw_row):
    return raw_row.get("criterion_id") or "<unknown>"


def _validate_review_rows(raw_review, request, rows):
    """Per-parent review reading; returns (clean_ids, issues_by_parent, covered_ids)."""
    review = SemanticReview.model_validate(raw_review)
    parents = {r.id: r for r in request.rubrics}
    atoms = {r.criterion_id: {a.id for a in r.atoms} for r in rows.values()}
    review_rows = {row.criterion_id: row for row in review.rubrics}
    if len(review_rows) != len(review.rubrics):
        raise ValueError("semantic review parent IDs must be unique")
    issues_by_parent = {}
    for row in review.rubrics:
        if row.criterion_id not in parents:
            raise ValueError(f"review covers unknown rubric {row.criterion_id}")
        for issue in row.issues:
            if issue.source_quote not in parents[row.criterion_id].text:
                raise ValueError("review quote not in original parent rubric")
            if not set(issue.atom_ids) <= atoms.get(row.criterion_id, set()):
                raise ValueError("review refers to unknown atom IDs")
        issues_by_parent[row.criterion_id] = row.issues
    clean = {cid for cid in rows
             if cid in review_rows and not (review_rows[cid].issues or [])}
    covered = set(review_rows)
    return clean, issues_by_parent, covered


async def decompose_rubrics(
    request: DecompositionRequest | dict, destination: Path, *,
    harness_id: str = DEFAULT_HARNESS, timeout: int = 300, max_attempts: int = 2,
    model_call=None, resume_specification: dict | None = None, review_mode: str = "strict",
    legacy_evidence: dict | None = None,
) -> dict:
    request = DecompositionRequest.model_validate(request)
    if max_attempts < 1 or timeout < 1:
        raise ValueError("max_attempts and timeout must be positive")
    if review_mode not in {"strict", "advisory"}:
        raise ValueError("review_mode must be strict or advisory")
    if legacy_evidence is not None:
        validate_legacy_bundle(legacy_evidence)
    legacy_sha256 = canonical_hash(legacy_evidence) if legacy_evidence is not None else None
    generation_prompt = PROMPT + (LEGACY_AUTHORING_RULES if legacy_evidence is not None else "")
    review_prompt = REVIEW_PROMPT + (LEGACY_AUTHORING_RULES if legacy_evidence is not None else "")
    revise_prompt = REVISE_PROMPT + (LEGACY_AUTHORING_RULES if legacy_evidence is not None else "")
    payload = request.model_dump(mode="json")
    frozen, resume_hash = {}, None
    if resume_specification is not None:
        from app.services.rubric_specification import validate_rubric_specification, specification_hash
        previous = validate_rubric_specification(resume_specification)
        if previous.get("assurance_mode") == "advisory_audit":
            raise ValueError("Legacy decomposition resume does not accept advisory-authoring specifications")
        if previous.get("review_mode", "strict") != review_mode:
            raise ValueError("Resume specification must use the same review mode")
        if previous["input"] != payload or previous["harness"] != harness_id:
            raise ValueError("Resume specification must have the same complete input and harness")
        previous_legacy = previous.get("legacy_evidence")
        previous_legacy_sha256 = canonical_hash(previous_legacy) if previous_legacy is not None else None
        if previous_legacy_sha256 != legacy_sha256:
            raise ValueError("Resume specification must use the same legacy evidence bundle")
        reviews = {row["criterion_id"]: row for row in previous["semantic_review"]["rubrics"]}
        previous_status = {row["criterion_id"]: row for row in previous.get("parent_status", [])}
        resume_hash = specification_hash(previous)
        for row in previous["detailed_rubrics"]["rubrics"]:
            cid = row["criterion_id"]
            frozen[cid] = {"row": RubricBreakdown.model_validate(row),
                           "review_row": RubricReview.model_validate(reviews[cid]),
                           "attempt": previous_status.get(cid, {}).get("attempt", previous.get("attempt", 1))}
        if len(frozen) == len(request.rubrics):
            raise ValueError("Resume specification is already fully published")
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=False)
    model_call = model_call or invoke_json
    write_json(destination / "input.json", payload)
    if legacy_evidence is not None:
        write_json(destination / "legacy-evidence.json", legacy_evidence)
    if resume_hash is not None:
        write_json(destination / "resume-specification.json", previous)
    (destination / "prompt.txt").write_text(generation_prompt, encoding="utf-8")
    (destination / "review_prompt.txt").write_text(review_prompt, encoding="utf-8")
    (destination / "revise_prompt.txt").write_text(revise_prompt, encoding="utf-8")
    schema = DetailedRubrics.model_json_schema()
    review_schema = SemanticReview.model_json_schema()
    write_json(destination / "schema.json", schema)
    # [probe-2026-10-10 P0] Parent-level publication: strict mode freezes a parent
    # after schema and clean review; advisory mode preserves findings without making
    # them a veto. Structurally invalid or uncovered parents keep their failure states.
    inherited_ids = set(frozen)
    last_state = {}   # criterion_id -> {"status", "reason"} from the latest attempt
    feedback = []
    last_rejection = None  # (rejected candidate dict, review response dict) for revision
    revision_attempt = False
    for number in range(1, max_attempts + 1):
        work = destination / f"attempt-{number:02d}"
        work.mkdir()
        pending = [r for r in request.rubrics if r.id not in frozen]
        if last_rejection is not None:
            prev_raw, prev_review = last_rejection
            # Revision material carries only the still-failing parents; the original
            # request stays complete so the reviewer's context is unchanged.
            prev_subset = {"checkpoint": prev_raw.get("checkpoint"),
                           "rubrics": [row for row in prev_raw.get("rubrics", [])
                                       if isinstance(row, dict)
                                       and row.get("criterion_id") in {p.id for p in pending}]}
            issues_subset = [row for row in prev_review.get("rubrics", [])
                             if isinstance(row, dict)
                             and row.get("criterion_id") in {p.id for p in pending}]
            supplied_ids = {row.get("criterion_id") for row in prev_subset["rubrics"]}
            for parent in pending:
                if parent.id not in supplied_ids:
                    issues_subset.append({"criterion_id": parent.id, "issues": [{
                        "kind": "OMITTED_REQUIREMENT", "atom_ids": [], "source_quote": parent.text,
                        "explanation": "The candidate omitted this entire pending parent; add its complete breakdown.",
                        "counterexample": "The original parent is declared but has no candidate row."}]})
            write_json(work / "request.json", {"original_request": payload,
                                               "candidate": prev_subset,
                                               "review_issues": issues_subset,
                                               "pending_parent_ids": [p.id for p in pending],
                                               **({"legacy_evidence": legacy_evidence}
                                                  if legacy_evidence is not None else {})})
            call_prompt, call_name, revision_attempt = revise_prompt, "revision", True
        else:
            material = {**payload, "validation_feedback": feedback,
                        **({"legacy_evidence": legacy_evidence} if legacy_evidence is not None else {})}
            if resume_hash is not None:
                material.update(rubrics=[p.model_dump(mode="json") for p in pending],
                                original_request=payload, frozen_parent_ids=sorted(frozen))
            write_json(work / "request.json", material)
            call_prompt, call_name, revision_attempt = generation_prompt, "decomposition", False
        write_json(work / "schema.json", schema)
        attempt_failed_parents = False
        phase = "generation_call"
        try:
            raw = await model_call(work, call_prompt, call_name, harness_id, timeout, data_only=True)
            write_json(work / "response.json", raw)
            phase = "candidate_validation"
            rows, statuses = _validate_candidate_rows(
                raw, request, required_ids={p.id for p in pending},
                reserved_atom_ids={a.id for saved in frozen.values() for a in saved["row"].atoms})
            if not rows:
                last_state = statuses
                detail = {"error": "no_valid_pending_rows", "parent_status": statuses}
                write_json(work / "invalid.json", detail)
                feedback.append(detail)
                last_rejection = None
                continue
            review_work = work / "review"
            review_work.mkdir()
            write_json(review_work / "request.json", {"original_request": payload,
                "candidate": {"checkpoint": request.checkpoint,
                              "rubrics": [row.model_dump(mode="json") for row in rows.values()]},
                **({"legacy_evidence": legacy_evidence} if legacy_evidence is not None else {})})
            write_json(review_work / "schema.json", review_schema)
            phase = "review_call"
            review_raw = await model_call(review_work, review_prompt, "review", harness_id, timeout, data_only=True)
            write_json(review_work / "response.json", review_raw)
            phase = "review_validation"
            clean, issues_by_parent, covered = _validate_review_rows(review_raw, request, rows)
            review_rows = {row.criterion_id: row for row in SemanticReview.model_validate(review_raw).rubrics}
            last_state = {}
            for parent in request.rubrics:
                if parent.id in frozen:
                    continue
                if parent.id not in rows:
                    last_state[parent.id] = statuses[parent.id]
                elif parent.id not in covered:
                    last_state[parent.id] = {"status": REVIEW_INCOMPLETE,
                                             "reason": "review omitted this rubric"}
                elif parent.id in clean or review_mode == "advisory":
                    findings = issues_by_parent.get(parent.id, [])
                    frozen[parent.id] = {"row": rows[parent.id],
                                         "review_row": review_rows[parent.id],
                                         "attempt": number}
                    if review_mode == "advisory" and findings:
                        frozen[parent.id]["review_findings"] = len(findings)
                else:
                    last_state[parent.id] = {
                        "status": SEMANTIC_REJECTED,
                        "reason": "; ".join(
                            (getattr(i, "explanation", None) or str(i))[:160]
                            for i in issues_by_parent.get(parent.id, []))}
            if len(frozen) == len(request.rubrics):
                break
            detail = {"error": "semantic_review_rejected", "review": review_raw,
                      "parent_status": dict(last_state)}
            write_json(work / "invalid.json", detail)
            feedback.append({**detail, "candidate": raw})
            if rows and review_mode == "strict":
                # Structurally valid candidate with semantic rejections: revise it.
                last_rejection = (raw, review_raw)
            # else: nothing reviewable was produced; regenerate fresh with feedback.
            continue
        except Exception as error:
            detail = f"{type(error).__name__}: {error}"
            write_json(work / "invalid.json", {"error": detail})
            feedback.append(detail)
            status = (SCHEMA_INVALID if phase == "candidate_validation" else
                      REVIEW_INCOMPLETE if phase == "review_validation" else
                      OUTPUT_FORMAT_INVALID if isinstance(error, InvalidAttempt) or
                      "validation" in type(error).__name__.lower() else INFRA_FAILED)
            last_state = {p.id: {"status": status, "reason": detail}
                          for p in request.rubrics if p.id not in frozen}
            continue
    parent_status = []
    for parent in request.rubrics:
        if parent.id in frozen:
            entry = {"criterion_id": parent.id, "status": PUBLISHED,
                     "attempt": frozen[parent.id]["attempt"],
                     **({"inherited_from_sha256": resume_hash} if parent.id in inherited_ids else {})}
            if "review_findings" in frozen[parent.id]:
                entry["review_findings"] = frozen[parent.id]["review_findings"]
            parent_status.append(entry)
        else:
            state = last_state.get(parent.id, {"status": INFRA_FAILED, "reason": "no attempt recorded"})
            parent_status.append({"criterion_id": parent.id, "attempts": max_attempts,
                                  **state})
    if not frozen:
        reason = "; ".join(f"{p['criterion_id']}: {p.get('reason', p['status'])}"
                           for p in parent_status) or "unknown"
        write_json(destination / "parent_status.json", {"parents": parent_status})
        raise InvalidDecomposition(
            f"{max_attempts} invalid attempts; no specification published. "
            f"Every parent unpublished: {reason}; see {destination / 'parent_status.json'}")
    artifact = {
        "module": "rubric_decomposition", "version": VERSION,
        "status": "SPECIFICATION_ONLY", "harness": harness_id,
        "review_mode": review_mode,
        "attempt": number,
        "publication": "full" if len(frozen) == len(request.rubrics) else "partial",
        "parent_status": parent_status,
        "prompt_sha256": hashlib.sha256(generation_prompt.encode("utf-8")).hexdigest(),
        "review_prompt_sha256": hashlib.sha256(review_prompt.encode("utf-8")).hexdigest(),
        "semantic_review": {"rubrics": [frozen[p.id]["review_row"].model_dump(mode="json")
                                        for p in request.rubrics if p.id in frozen]},
        "input": payload,
        "detailed_rubrics": {"checkpoint": request.checkpoint,
                             "rubrics": [frozen[p.id]["row"].model_dump(mode="json")
                                         for p in request.rubrics if p.id in frozen]},
    }
    if revision_attempt or number > 1:
        artifact["revision_prompt_sha256"] = hashlib.sha256(
            revise_prompt.encode("utf-8")).hexdigest()
    if legacy_evidence is not None:
        artifact["legacy_evidence"] = legacy_evidence
        artifact["legacy_evidence_sha256"] = legacy_sha256
    if resume_hash is not None:
        artifact["resumed_from_sha256"] = resume_hash
    write_json(destination / "detailed_rubrics.json", artifact)
    write_json(destination / "parent_status.json", {"parents": parent_status})
    return artifact

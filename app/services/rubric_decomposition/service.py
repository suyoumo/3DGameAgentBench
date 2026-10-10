"""Call the existing model transport and save a reusable, unexecuted specification."""
from __future__ import annotations

import hashlib
from pathlib import Path

from app.services.scene_harness import invoke_json, write_json

from .prompt import PROMPT, REVIEW_PROMPT, REVISE_PROMPT
from .schema import (
    VERSION, DecompositionRequest, DetailedRubrics, RubricBreakdown, SemanticReview,
)

DEFAULT_HARNESS = "codex+gpt-5.6-sol"

# Parent-level terminal states (see golden20-pipeline-repair-plan P0).
PUBLISHED = "PUBLISHED"
SEMANTIC_REJECTED = "SEMANTIC_REJECTED"
SCHEMA_INVALID = "SCHEMA_INVALID"
REVIEW_INCOMPLETE = "REVIEW_INCOMPLETE"
OUTPUT_FORMAT_INVALID = "OUTPUT_FORMAT_INVALID"
INFRA_FAILED = "INFRA_FAILED"


class InvalidDecomposition(ValueError):
    """No specification was published; rerun the model rather than repair it in code."""


def _validate_candidate_rows(raw, request):
    """Validate a raw generation per parent; returns (rows, statuses, statuses_last).

    rows: validated RubricBreakdown by criterion_id for structurally valid parents.
    statuses: terminal/attempt state per requested parent for this attempt.
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("rubrics"), list):
        raise ValueError("candidate is not a DetailedRubrics object")
    if raw.get("checkpoint") != request.checkpoint:
        raise ValueError("candidate checkpoint differs from the request")
    contexts = {h.checkpoint: h for h in [*request.history, request]}
    expected = {r.id: r for r in request.rubrics}
    rows, statuses, seen_atom_ids = {}, {}, set()
    raw_rows = raw["rubrics"]
    ids = [r.get("criterion_id") for r in raw_rows if isinstance(r, dict)]
    if len(ids) != len(set(ids)) or set(ids) != set(expected):
        raise ValueError("candidate does not cover every requested rubric exactly once")
    for raw_row in raw_rows:
        try:
            row = RubricBreakdown.model_validate(raw_row)
        except Exception as error:
            status = SCHEMA_INVALID if "validation" in type(error).__name__.lower() else SCHEMA_INVALID
            statuses[row_id_of(raw_row)] = {"status": status, "reason": f"{type(error).__name__}: {error}"}
            continue
        try:
            row.validate_against_parent(expected[row.criterion_id], contexts,
                                        request.checkpoint, seen_atom_ids)
        except Exception as error:
            statuses[row.criterion_id] = {"status": SCHEMA_INVALID, "reason": f"{type(error).__name__}: {error}"}
            continue
        rows[row.criterion_id] = row
    for parent_id in expected:
        statuses.setdefault(parent_id, {"status": SCHEMA_INVALID, "reason": "candidate omitted this rubric"})
    return rows, statuses


def row_id_of(raw_row):
    return raw_row.get("criterion_id") or "<unknown>"


def _validate_review_rows(raw_review, request, rows):
    """Per-parent review reading; returns (clean_ids, issues_by_parent, covered_ids)."""
    review = SemanticReview.model_validate(raw_review)
    parents = {r.id: r for r in request.rubrics}
    atoms = {r.criterion_id: {a.id for a in r.atoms} for r in rows.values()}
    review_rows = {row.criterion_id: row for row in review.rubrics}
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
    (destination / "revise_prompt.txt").write_text(REVISE_PROMPT, encoding="utf-8")
    schema = DetailedRubrics.model_json_schema()
    review_schema = SemanticReview.model_json_schema()
    write_json(destination / "schema.json", schema)
    # [probe-2026-10-10 P0] Parent-level publication: a parent that passes schema and
    # review is frozen at its first success and never re-rolled; failing parents keep
    # revising. The final artifact publishes every frozen parent, so one bad parent no
    # longer masks its siblings (golden20-pipeline-repair-plan #1).
    frozen = {}       # criterion_id -> {"row", "review_row", "attempt"}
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
            write_json(work / "request.json", {"original_request": payload,
                                               "candidate": prev_subset,
                                               "review_issues": issues_subset})
            call_prompt, call_name, revision_attempt = REVISE_PROMPT, "revision", True
        else:
            write_json(work / "request.json", {**payload, "validation_feedback": feedback})
            call_prompt, call_name, revision_attempt = PROMPT, "decomposition", False
        write_json(work / "schema.json", schema)
        attempt_failed_parents = False
        try:
            raw = await model_call(work, call_prompt, call_name, harness_id, timeout, data_only=True)
            write_json(work / "response.json", raw)
            rows, statuses = _validate_candidate_rows(raw, request)
            review_work = work / "review"
            review_work.mkdir()
            write_json(review_work / "request.json", {"original_request": payload, "candidate": raw})
            write_json(review_work / "schema.json", review_schema)
            review_raw = await model_call(review_work, REVIEW_PROMPT, "review", harness_id, timeout, data_only=True)
            write_json(review_work / "response.json", review_raw)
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
                elif parent.id in clean:
                    frozen[parent.id] = {"row": rows[parent.id],
                                         "review_row": review_rows[parent.id],
                                         "attempt": number}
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
            if rows:
                # Structurally valid candidate with semantic rejections: revise it.
                last_rejection = (raw, review_raw)
            # else: nothing reviewable was produced; regenerate fresh with feedback.
            continue
        except Exception as error:
            detail = f"{type(error).__name__}: {error}"
            write_json(work / "invalid.json", {"error": detail})
            feedback.append(detail)
            last_state = {p.id: {"status": OUTPUT_FORMAT_INVALID if "validation" in type(error).__name__.lower()
                                 else INFRA_FAILED, "reason": detail}
                          for p in request.rubrics if p.id not in frozen}
            continue
    parent_status = []
    for parent in request.rubrics:
        if parent.id in frozen:
            parent_status.append({"criterion_id": parent.id, "status": PUBLISHED,
                                  "attempt": frozen[parent.id]["attempt"]})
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
        "attempt": number,
        "publication": "full" if len(frozen) == len(request.rubrics) else "partial",
        "parent_status": parent_status,
        "prompt_sha256": hashlib.sha256(PROMPT.encode("utf-8")).hexdigest(),
        "review_prompt_sha256": hashlib.sha256(REVIEW_PROMPT.encode("utf-8")).hexdigest(),
        "semantic_review": {"rubrics": [frozen[p.id]["review_row"].model_dump(mode="json")
                                        for p in request.rubrics if p.id in frozen]},
        "input": payload,
        "detailed_rubrics": {"checkpoint": request.checkpoint,
                             "rubrics": [frozen[p.id]["row"].model_dump(mode="json")
                                         for p in request.rubrics if p.id in frozen]},
    }
    if revision_attempt or number > 1:
        artifact["revision_prompt_sha256"] = hashlib.sha256(
            REVISE_PROMPT.encode("utf-8")).hexdigest()
    write_json(destination / "detailed_rubrics.json", artifact)
    write_json(destination / "parent_status.json", {"parents": parent_status})
    return artifact

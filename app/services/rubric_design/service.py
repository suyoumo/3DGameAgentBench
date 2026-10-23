"""Generate -> independent review -> targeted revision -> immutable design release."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil

from app.services.rubric_decomposition.schema import DecompositionRequest
from app.services.scene_harness import invoke_json, write_json
from app.services.scoring import ScoreOutcome, score_run

from .prompt import HIDDEN_PROMPT, PUBLIC_PROMPT, PUBLIC_REVISION_PROMPT, REVIEW_PROMPT
from .schema import (DesignRequest, DesignReview, HiddenDraft, PublicDraft, PublicRevision,
                     validate_hidden, validate_public)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def discovery_scope(request):
    """Describe supplied discovery material, never infer gameplay or scores from it."""
    return {"discovery_mode": request.discovery_mode,
            "candidate_ids": request.expected_candidates.copy(),
            "candidate_count": len(request.expected_candidates),
            "checkpoints": sorted({sample.checkpoint for sample in request.evidence}),
            "discovery_condition": "same_cohort_exploratory" if request.evidence else "prompt_only",
            "formal_ranking_ready": False}


def input_with_discovery_default(raw_input):
    """Only normalize the field absent from pre-1.5 inputs; preserve every other field."""
    return {**raw_input, "discovery_mode": raw_input.get("discovery_mode", "five_candidate")}


def apply_public_revision(base, revision):
    """Mechanically apply model-authored edits; never invent or silently repair a rubric."""
    revision = PublicRevision.model_validate(revision)
    if fingerprint(base) != revision.base_sha256:
        raise ValueError("public revision does not match its exact base draft")

    def merge(rows, upserts, removals, key):
        old, updates = {key(r): r for r in rows}, {key(r): r for r in upserts}
        removed = set(removals)
        if len(old) != len(rows) or len(updates) != len(upserts) or len(removed) != len(removals):
            raise ValueError("public revision contains duplicate edit keys or ambiguous base rows")
        if not removed <= set(old) or removed & set(updates):
            raise ValueError("public revision removes an unknown key or also upserts that key")
        return [updates.get(key(r), r) for r in rows if key(r) not in removed] + [
            r for r in upserts if key(r) not in old]

    edits = revision.model_dump(mode="json")
    audit_key = lambda r: (r["checkpoint"], r["criterion_id"])
    coverage_key = lambda r: (r["checkpoint"], r["source_quote"], r["property"])
    if not {audit_key(r) for r in edits["original_audit"]} <= {audit_key(r) for r in base["original_audit"]}:
        raise ValueError("public revision cannot invent original audit parents")
    result = {
        "original_audit": merge(base["original_audit"], edits["original_audit"], [], audit_key),
        "public_rubrics": merge(base["public_rubrics"], edits["public_upserts"], edits["remove_public_ids"], lambda r: r["id"]),
        "coverage": merge(base["coverage"], edits["coverage_upserts"],
                          [coverage_key(r) for r in edits["remove_coverage"]], coverage_key)}
    if fingerprint(result) == fingerprint(base):
        raise ValueError("public revision made no changes; do not reroll approval on an unchanged draft")
    return PublicDraft.model_validate(result)


def export_requests(public, hidden, request):
    """Existing decomposition inputs plus a separate public/hidden scoring ledger."""
    if request.evaluation_scope is not None:
        raise ValueError('Scoped authoring requires the direct public/hidden atomic authoring entry points')
    history, exports = [], {}
    final = len(request.rounds)
    for row in request.rounds:
        rubrics = [r for r in public.public_rubrics if r.checkpoint == row.checkpoint]
        if row.checkpoint == final:
            rubrics += hidden.hidden_rubrics
        def parent_text(rubric):
            if hasattr(rubric, "valid_alternative"):
                return (rubric.text + "\n判定对象：" + rubric.observable
                        + "\n与public的计分边界（拆分与复核必须保留）：" + rubric.distinction_from_public
                        + "\n最终轮适用范围：" + rubric.final_applicability
                        + "\n合法替代或例外（不得据此误扣分）：" + rubric.valid_alternative)
            return rubric.text
        payload = {"checkpoint": row.checkpoint, "task_prompt": row.task_prompt,
                   "rubrics": [{"id": r.id, "text": parent_text(r), "weight": 1.0} for r in rubrics],
                   "history": history.copy()}
        # A round may have only unresolved requirements; do not invent a scorable item.
        if rubrics:
            exports[f"CP{row.checkpoint:02d}.json"] = DecompositionRequest.model_validate(payload).model_dump(mode="json")
        history.append({k: payload[k] for k in ("checkpoint", "task_prompt", "rubrics")})
    return exports


def score_tracks(design, results, checkpoint):
    """Keep supplemental, outcome-informed criteria out of the public score."""
    by_id = {r["criterion_id"]: r for r in results}
    if len(by_id) != len(results):
        raise ValueError("duplicate scored parent IDs")
    if fingerprint({k: v for k, v in design.items() if k != "design_sha256"}) != design["design_sha256"]:
        raise ValueError("frozen design changed")
    declared = {r["id"] for track in ["public", "hidden"] for r in design[f"{track}_rubrics"]
                if r["checkpoint"] == checkpoint}
    if not set(by_id) <= declared:
        raise ValueError("result refers to an undeclared design rubric")
    if any(r.get("evidence_type") not in {"scene_harness", "undiscover", "spec_unavailable"} for r in results):
        raise ValueError("track aggregation requires validated native scene results")
    tracks = {}
    for name in ["public", "hidden"]:
        rubrics = [r for r in design[f"{name}_rubrics"] if r["checkpoint"] == checkpoint]
        criteria = [{"id": r["id"], "description": r["text"], "weight": 1.0} for r in rubrics]
        if not criteria:
            tracks[name] = ScoreOutcome(None, 0, 0, 0).as_metrics()
            tracks[name]["score_bounds"] = {"lower": None, "upper": None}
            continue
        rows = [by_id.get(r["id"], {"criterion_id": r["id"], "evidence_type": "spec_unavailable",
                "passed": False}) for r in rubrics]
        score, _ = score_run(criteria, rows)
        tracks[name] = score.as_metrics()
        tracks[name]["score_bounds"] = {
            "lower": score.passed / score.declared,
            "upper": (score.passed + score.declared - score.judged) / score.declared}
    return tracks


def validate_design_input(design, payload, *, allow_capability_gaps=False):
    """Refuse stale/tampered requests and known measurement gaps before paying to split."""
    if fingerprint({k: v for k, v in design.items() if k != "design_sha256"}) != design["design_sha256"]:
        raise ValueError("frozen design changed")
    filename = f"CP{payload['checkpoint']:02d}.json"
    if design["decomposition_request_sha256"].get(filename) != fingerprint(payload):
        raise ValueError("decomposition request differs from the reviewed design export")
    gap_ids = [r["id"] for track in ["public", "hidden"] for r in design[f"{track}_rubrics"]
               if r["checkpoint"] == payload["checkpoint"] and r["testability"]["status"] == "capability_gap"]
    unresolved = [r for r in design["coverage"] if r["checkpoint"] == payload["checkpoint"]
                  and r["disposition"] == "unresolved"]
    if (gap_ids or unresolved) and not allow_capability_gaps:
        raise ValueError(f"Known measurement gaps before decomposition: {gap_ids}; "
                         f"unresolved prompt requirements={len(unresolved)}. "
                         "Calibrate first, or explicitly retain gaps for an exploratory run.")
    return {"design_sha256": design["design_sha256"], "capability_gap_ids": gap_ids,
            "unresolved_prompt_requirements": len(unresolved)}


def calibration_request(design, payload, rubric_ids, *, allow_capability_gaps=False):
    """Select reviewed parents for an explicit pilot, retaining all exclusions in a ledger."""
    readiness = validate_design_input(design, payload, allow_capability_gaps=True)
    selected = set(rubric_ids)
    declared = {r["id"] for r in payload["rubrics"]}
    if not selected or len(selected) != len(rubric_ids) or not selected <= declared:
        raise ValueError("calibration requires unique existing parent IDs")
    gaps = selected & set(readiness["capability_gap_ids"])
    if gaps and not allow_capability_gaps:
        raise ValueError(f"selected calibration parents have capability gaps: {sorted(gaps)}")
    reduced = {**payload, "rubrics": [r for r in payload["rubrics"] if r["id"] in selected]}
    return reduced, {"status": "CALIBRATION_SUBSET_ONLY", **readiness,
        "full_request_sha256": fingerprint(payload), "selected_request_sha256": fingerprint(reduced),
        "selected_ids": [r["id"] for r in reduced["rubrics"]],
        "excluded_ids": [r["id"] for r in payload["rubrics"] if r["id"] not in selected],
        "formal_ranking_ready": False,
        "reason": "Pilot selection does not resolve ambiguous requirements or remove excluded parents from the full-score denominator."}


async def design_rubrics(request, destination, *, harness_id="codex+gpt-6.1-sol", timeout=900,
                         max_attempts=2, model_call=None, reuse_public=None):
    request = DesignRequest.model_validate(request)
    if request.evaluation_scope is not None:
        raise ValueError('Scoped authoring requires the direct public/hidden atomic authoring entry points')
    if timeout < 1 or max_attempts < 1:
        raise ValueError("timeout and max_attempts must be positive")
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=False)
    model_call = model_call or invoke_json
    original = request.model_dump(mode="json")
    write_json(destination / "input.json", original)
    feedback_public, feedback_hidden = [], []
    previous_public, previous_hidden, public, public_review = None, None, None, None
    image_samples = [e for e in request.evidence if e.kind == "image"]

    def check_images():
        for sample in image_samples:
            path = Path(sample.image_file)
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != sample.sha256:
                raise ValueError("discovery image differs from its frozen SHA256")

    async def call(work, payload, schema, prompt, name, images=False):
        work.mkdir()
        check_images()
        write_json(work / "request.json", payload)
        write_json(work / "schema.json", schema.model_json_schema())
        material_hash = fingerprint(payload)
        attachments = []
        if images:
            (work / "images").mkdir()
            for index, sample in enumerate(image_samples):
                path = work / "images" / f"{index:03d}.png"
                shutil.copyfile(sample.image_file, path)
                attachments.append(path)
        options = {"data_only": True}
        if attachments:
            options["data_images"] = attachments
        raw = await model_call(work, prompt, name, harness_id, timeout, **options)
        check_images()
        if fingerprint(json.loads((work / "request.json").read_text())) != material_hash:
            raise ValueError("frozen authoring request changed during model call")
        for sample, path in zip(image_samples, attachments):
            if hashlib.sha256(path.read_bytes()).hexdigest() != sample.sha256:
                raise ValueError("attached discovery image changed during model call")
        write_json(work / "response.json", raw)
        return schema.model_validate(raw)

    # Public authoring never sees evidence, candidate IDs, model identities or outcomes.
    public_input = {k: original[k] for k in ["task_id", "rounds", "capabilities"]}
    # Reuse an expensive authoring response after a protocol fix, never its approval.
    # Exact source binding prevents reusing a draft from a different prompt or cohort.
    seed = None
    reuse_record = None
    if reuse_public is not None:
        source = Path(reuse_public).resolve()
        prior_input = json.loads((source.parents[1] / "input.json").read_text())
        prior_request = json.loads((source / "request.json").read_text())
        if fingerprint(input_with_discovery_default(prior_input)) != fingerprint(original):
            raise ValueError("reused public input differs from the current design input")
        if (set(prior_request) - set(public_input) - {"previous_candidate", "review_feedback", "base_sha256"} or
                any(prior_request.get(key) != value for key, value in public_input.items())):
            raise ValueError("reused public request is not the exact artifact-free public input")
        response = json.loads((source / "response.json").read_text())
        if "base_sha256" in prior_request and prior_request["base_sha256"] != fingerprint(prior_request["previous_candidate"]):
            raise ValueError("reused public revision request changed its base binding")
        seed = (apply_public_revision(prior_request["previous_candidate"], response)
                if "base_sha256" in prior_request else PublicDraft.model_validate(response))
        reuse_record = {"source": str(source),
            "input_sha256": fingerprint(original), "request_sha256": fingerprint(prior_request),
            "source_input_sha256": fingerprint(prior_input),
            "absent_discovery_default_normalized": "discovery_mode" not in prior_input,
            "transport_request_sha256": (hashlib.sha256((source / "public-request.json").read_bytes()).hexdigest()
                                         if (source / "public-request.json").exists() else None),
            "draft_sha256": fingerprint(seed.model_dump(mode="json")),
            "previous_approval_reused": False, "known_rejection_reused": False}
        review_source = source.parent / "public-review"
        if all((review_source / name).exists() for name in ["response.json", "request.json", "review-request.json"]):
            old_review = DesignReview.model_validate(json.loads((review_source / "response.json").read_text()))
            review_input = json.loads((review_source / "request.json").read_text())
            invocation = json.loads((review_source / "review-request.json").read_text())
            expected_checks = {"original_audit", "public_coverage", "no_added_requirements", "testability", "no_duplicates"}
            if (not old_review.approved and old_review.issues and set(old_review.checks) == expected_checks
                    and len(old_review.checks) == len(expected_checks)
                    and invocation.get("prompt", "").startswith(REVIEW_PROMPT)):
                if (set(review_input) != set(public_input) | {"public_draft"} or
                        any(review_input.get(k) != v for k, v in public_input.items()) or
                        review_input["public_draft"] != seed.model_dump(mode="json")):
                    raise ValueError("reused public review does not match the exact artifact-free draft input")
                # Carry a known rejection straight to a model-authored repair, rather
                # than pay to review the identical rejected draft again. The edited
                # full draft still gets a fresh independent review below.
                previous_public = seed.model_dump(mode="json")
                feedback_public = [{"source": str(review_source), "review": old_review.model_dump(mode="json")}]
                seed = None
                reuse_record.update(known_rejection_reused=True,
                    rejection_sha256=fingerprint(old_review.model_dump(mode="json")),
                    rejection_transport_sha256=hashlib.sha256((review_source / "review-request.json").read_bytes()).hexdigest())
        write_json(destination / "reused-public.json", reuse_record)
    evidence = [{k: v for k, v in e.model_dump(mode="json").items() if k != "image_file"}
                for e in request.evidence]
    for index, sample in enumerate([e for e in evidence if e["kind"] == "image"]):
        sample["attachment"] = f"images/{index:03d}.png"
    public_attempts, hidden_attempts = 0, 0
    scope = discovery_scope(request)
    # Each stage gets its own bounded repair budget. A difficult public draft must
    # not silently consume hidden's repair opportunities after public is frozen.
    for number in range(1, 2 * max_attempts):
        work = destination / f"attempt-{number:02d}"
        work.mkdir()
        stage = "public"
        try:
            if public_review is None:
                public_attempts += 1
                if number == 1 and seed is not None:
                    public = seed
                    (work / "public").mkdir()
                    write_json(work / "public" / "response.json", public.model_dump(mode="json"))
                else:
                    payload = {**public_input, "previous_candidate": previous_public,
                               "review_feedback": feedback_public}
                    if previous_public is not None:
                        payload["base_sha256"] = fingerprint(previous_public)
                        revision = await call(work / "public", payload, PublicRevision,
                                              PUBLIC_REVISION_PROMPT, "public")
                        public = apply_public_revision(previous_public, revision)
                    else:
                        public = await call(work / "public", payload, PublicDraft, PUBLIC_PROMPT, "public")
                previous_public = public.model_dump(mode="json")
                write_json(work / "public" / "draft.json", previous_public)
                validate_public(public, request)
                public_checks = {"original_audit", "public_coverage", "no_added_requirements", "testability", "no_duplicates"}
                checked = await call(work / "public-review", {**public_input, "public_draft": previous_public},
                    DesignReview, REVIEW_PROMPT + "\n本次仅复核原始体检和public，checks只返回：" +
                    json.dumps(sorted(public_checks)), "review")
                if not checked.approved or checked.issues or set(checked.checks) != public_checks or len(checked.checks) != len(public_checks):
                    raise ValueError("public review rejected or incomplete: " + json.dumps(checked.model_dump(), ensure_ascii=False))
                public_review = checked
                write_json(destination / "public-approved.json", {"draft": previous_public,
                    "review": checked.model_dump(mode="json"), "draft_sha256": fingerprint(previous_public)})
            stage = "hidden"
            hidden_attempts += 1
            hidden = await call(work / "hidden", {**public_input, "public_rubrics": previous_public["public_rubrics"],
                "evidence": evidence, "candidate_pool": request.expected_candidates,
                "discovery_scope": scope,
                "previous_candidate": previous_hidden, "review_feedback": feedback_hidden},
                HiddenDraft, HIDDEN_PROMPT, "hidden", images=True)
            previous_hidden = hidden.model_dump(mode="json")
            validate_hidden(hidden, public, request)
            hidden_checks = {"hidden_fairness", "testability", "no_duplicates", "final_applicability"}
            review = await call(work / "hidden-review", {**public_input, "evidence": evidence,
                "candidate_pool": request.expected_candidates,
                "discovery_scope": scope,
                "public_draft": previous_public, "hidden_draft": previous_hidden},
                DesignReview, REVIEW_PROMPT + "\npublic已在不看产物的独立复核中冻结。本次仅复核hidden；"
                "不得因产物改变public。checks只返回：" + json.dumps(sorted(hidden_checks)), "review", images=True)
            if (not review.approved or review.issues or
                    set(review.checks) != hidden_checks or len(review.checks) != len(hidden_checks)):
                raise ValueError("independent design review rejected or incomplete: " +
                                 json.dumps(review.model_dump(), ensure_ascii=False))
            artifact = {"module": "rubric_design", "version": "1.5.0", "harness": harness_id,
                "status": "REVIEWED_CALIBRATION_DESIGN", "attempt": number,
                "attempts_used": {"public": public_attempts, "hidden": hidden_attempts},
                "input_sha256": fingerprint(original), "task_id": request.task_id,
                "discovery_scope": scope,
                "public_authoring": {"reused_initial_draft": reuse_public is not None,
                    "reuse_provenance": "reused-public.json" if reuse_public is not None else None,
                    "prompt_hashes_describe": "Current templates; original reused invocation is archived at its provenance source."},
                "final_checkpoint": len(request.rounds), **previous_public, **previous_hidden,
                "independent_review": {"public": public_review.model_dump(mode="json"),
                                       "hidden": review.model_dump(mode="json")},
                "policy": {"public_input": "prompts and original-rubric audit only; no candidate artifacts",
                    "hidden_evaluation": "final checkpoint only; identical criteria for every candidate",
                    "weights": "equal within each track; report public and hidden separately",
                    "discovery_condition": "same_cohort_exploratory" if request.evidence else "prompt_only",
                    "not_a_held_out_test": bool(request.evidence),
                    "original_scores_modified": False},
                "prompt_sha256": {k: hashlib.sha256(v.encode()).hexdigest() for k, v in
                    [("public", PUBLIC_PROMPT), ("public_revision", PUBLIC_REVISION_PROMPT),
                     ("hidden", HIDDEN_PROMPT), ("review", REVIEW_PROMPT)]}}
            exports = export_requests(public, hidden, request)
            artifact["decomposition_request_sha256"] = {name: fingerprint(value) for name, value in exports.items()}
            artifact["readiness"] = {
                "blocked_original_ids": [f"CP{r.checkpoint:02d}/{r.criterion_id}" for r in public.original_audit if r.disposition == "block"],
                "revised_original_ids": [f"CP{r.checkpoint:02d}/{r.criterion_id}" for r in public.original_audit if r.disposition == "revise"],
                "capability_gap_ids": [r.id for r in [*public.public_rubrics, *hidden.hidden_rubrics]
                                       if r.testability.status == "capability_gap"],
                "unresolved_prompt_requirements": sum(r.disposition == "unresolved" for r in public.coverage),
                "formal_ranking_ready": False,
                "discovery_scope": scope,
                "reason": "Design review is not empirical measurability calibration. Declared candidates require the same calibrated criteria; three-candidate exploration cannot establish five-model validation or formal ranking."}
            artifact["design_sha256"] = fingerprint(artifact)
            (destination / "decomposition-requests").mkdir()
            for filename, payload in exports.items():
                write_json(destination / "decomposition-requests" / filename, payload)
            write_json(destination / "design.json", artifact)
            return artifact
        except Exception as error:
            detail = {"attempt": number, "error": f"{type(error).__name__}: {error}"}
            write_json(work / "invalid.json", detail)
            if stage == "public":
                feedback_public = [detail]
                if public_attempts >= max_attempts:
                    break
            else:
                feedback_hidden = [detail]
                if hidden_attempts >= max_attempts:
                    break
    write_json(destination / "failure.json", {"status": "DESIGN_NOT_PUBLISHED",
        "attempts_used": {"public": public_attempts, "hidden": hidden_attempts},
        "feedback": {"public": feedback_public, "hidden": feedback_hidden}})
    raise ValueError(f"No reviewed rubric design published after at most {max_attempts} attempts per stage; see {destination}")

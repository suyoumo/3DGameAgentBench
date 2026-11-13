"""Caller-frozen, historical saturated-parent exclusions for a hard subset."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

SCHEMA = "golden20-combined-five-model-parent-scope/v1"
HARD_BENCH_SCHEMA = "hardbench-three-model-saturated-parent-scope/v1"
MODELS = {"gpt5.6", "gpt6astra", "opus5.5", "opus5", "kimik3"}
HARD_BENCH_MODELS = {"gpt6astra", "opus5.5", "opus5"}
TREATMENT = "EXCLUDED_FROM_PRE_FROZEN_HARD_SUBSET_NOT_AUTO_PASS"


def file_sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_saturated_parent_scope(manifest_path, manifest):
    configured = manifest.get("saturated_parent_scope")
    if configured is None:
        return {"parents": {}}
    if not isinstance(configured, str) or not configured:
        raise ValueError("saturated_parent_scope must be a JSON file path")
    path = (Path(manifest_path).parent / configured).resolve()
    document = json.loads(path.read_text())
    policy = document.get("policy", {})
    schema = document.get("schema")
    if schema not in {SCHEMA, HARD_BENCH_SCHEMA}:
        raise ValueError("Saturated parent scope has an unsafe schema or scoring policy")
    expected_models = MODELS if schema == SCHEMA else HARD_BENCH_MODELS
    if (set(document.get("required_models", [])) != expected_models
            or len(document.get("required_models", [])) != len(expected_models)
            or policy.get("purpose") != "pre-frozen common hard subset only"
            or policy.get("auto_pass") is not False
            or policy.get("unknown_or_missing_is_full") is not False
            or policy.get("unknown_or_missing_is_nonfull") is not False
            or policy.get("any_fail_or_partial_retains_parent") is not True
            or policy.get("contract_review_required") is not True
            or policy.get("full_original_score_must_be_reported_separately") is not True):
        raise ValueError("Saturated parent scope has an unsafe schema or scoring policy")
    parents = {}
    for row in document.get("parents", []):
        key = row.get("task"), row.get("parent_id")
        verdicts = row.get("model_verdicts", {})
        review = row.get("contract_review", {})
        if (not all(key) or key in parents or row.get("skip_eligible") is not True
                or row.get("reviewed_for_skip") is not True
                or review.get("current_standard_text_equal") is not True
                or review.get("current_standard_atom_ids_equal") is not True
                or row.get("score_treatment") != TREATMENT
                or set(verdicts) != expected_models
                or any(not values or any(v != "PASS" for v in values)
                       for values in verdicts.values())
                or not isinstance(row.get("specification_sha256"), str)
                or len(row["specification_sha256"]) != 64):
            raise ValueError(f"Invalid saturated parent exclusion: {key!r}")
        parents[key] = row
    return {"path": str(path), "sha256": file_sha256(path), "parents": parents}


def validate_saturated_parent_tasks(scope, tasks):
    for task in tasks:
        published = {p["criterion_id"]: p for p in
                     json.loads(Path(task["specification"]).read_text())["detailed_rubrics"]["rubrics"]}
        for parent_id in task["parent_ids"]:
            row = scope["parents"].get((task["id"], parent_id))
            if row is not None and row["specification_sha256"] != file_sha256(task["specification"]):
                raise ValueError(f"Saturated parent specification changed: {task['id']} / {parent_id}")
    declared = {(task["id"], parent_id) for task in tasks for parent_id in task["parent_ids"]}
    unknown = set(scope["parents"]) - declared
    if unknown:
        raise ValueError(f"Saturated parent exclusions are absent from the manifest: {sorted(unknown)!r}")

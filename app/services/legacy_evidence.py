"""Import historical verdicts as diagnostic rubric-authoring hints, never as new scores."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from app.services.evidence_contract import canonical_hash

LEGACY_SCHEMA = "legacy-evidence/v1"
REUSE_SCOPE = "rubric_authoring_hints_only"


def _source_protocol(document, rows):
    if document.get("protocol_version"):
        return document["protocol_version"]
    if document.get("judging_protocol"):
        return document["judging_protocol"]
    if document.get("schema") in {"functional-judge-results/v1", "task-functional-review/v1"}:
        return "functional-judge/v1"
    if document.get("rubric_specification_sha256") or document.get("spec_sha256"):
        return "rubric_cp_v1"
    evidence_types = {row.get("evidence_type") for row in rows}
    if "checkpoint_judge" in evidence_types:
        return "checkpoint_judge"
    if evidence_types & {"scene_harness", "adapter_withheld"}:
        return "rubric_cp_v1"
    return "legacy"


def _result_rows(document):
    for key in ("results", "parents", "judge_results"):
        if isinstance(document.get(key), list):
            return document[key]
    runs = document.get("runs")
    if isinstance(runs, list) and runs and isinstance(runs[0].get("judge_results"), list):
        return runs[0]["judge_results"]
    raise ValueError("Unsupported historical result shape: expected results, parents or judge_results")


def _verdict(row):
    if (row.get("evidence_type") == "adapter_withheld" or row.get("scene_status") == "EVALUATION_BLOCKED"
            or (row.get("fusion") or {}).get("scene_status") == "EVALUATION_BLOCKED"):
        return "BLOCKED_ADAPTER"
    if row.get("evidence_type") == "spec_unavailable":
        return "SPEC_UNAVAILABLE"
    if row.get("scene_status") in {"PASS", "FAIL", "UNKNOWN", "BLOCKED_ADAPTER", "SPEC_UNAVAILABLE"}:
        return row["scene_status"]
    if row.get("status") in {"PASS", "FAIL", "UNKNOWN", "BLOCKED_ADAPTER", "SPEC_UNAVAILABLE"}:
        return row["status"]
    if row.get("verdict") in {"PASS", "FAIL", "UNKNOWN", "BLOCKED_ADAPTER", "SPEC_UNAVAILABLE"}:
        return row["verdict"]
    if row.get("verdict") == "UNVERIFIABLE":
        return "UNKNOWN"
    if type(row.get("passed")) is bool:
        return "PASS" if row["passed"] else "FAIL"
    return "UNKNOWN"


def _hint(diagnostic):
    return {
        "atom_id": diagnostic.get("atom_id") or diagnostic.get("id"),
        "case_id": diagnostic.get("case_id"),
        "observed_verdict": _verdict(diagnostic),
        "reasoning": (diagnostic.get("reasoning") or diagnostic.get("judge_reasoning")
                      or diagnostic.get("reason") or diagnostic.get("evidence")),
        "unknown_reason": diagnostic.get("unknown_reason") or diagnostic.get("unknown_cause"),
        "contract": diagnostic.get("contract"),
        "source_quote": diagnostic.get("source_quote"),
        "source_evidence_method": diagnostic.get("how") or diagnostic.get("evidence_basis"),
        "evidence_refs": diagnostic.get("evidence_refs") or [],
        **({"source_evidence_contract": diagnostic["evidence_contract"]}
           if diagnostic.get("evidence_contract") else {}),
    }


def validate_legacy_bundle(bundle: dict) -> None:
    if not isinstance(bundle, dict) or bundle.get("schema") != LEGACY_SCHEMA:
        raise ValueError("Expected legacy-evidence/v1")
    if bundle.get("admission_status") != "diagnostic" or bundle.get("reuse_scope") != REUSE_SCOPE:
        raise ValueError("Historical evidence must remain diagnostic and limited to rubric authoring")
    digest = bundle.get("source_result_sha256")
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("Historical evidence requires the original result file SHA256")
    if not isinstance(bundle.get("source_protocol"), str) or not bundle["source_protocol"]:
        raise ValueError("Historical evidence requires a source protocol")
    if not isinstance(bundle.get("provenance_gaps"), list):
        raise ValueError("Historical evidence requires explicit provenance_gaps")
    parents = bundle.get("parents")
    if not isinstance(parents, list):
        raise ValueError("Historical evidence parents must be a list")
    ids = [(row.get("candidate_id"), row.get("criterion_id")) for row in parents]
    if any(not isinstance(cid, str) or not cid for _, cid in ids) or len(ids) != len(set(ids)):
        raise ValueError("Historical evidence candidate/parent IDs must be unique and nonempty")
    for parent in parents:
        if not isinstance(parent.get("hints"), list) or not parent["hints"]:
            raise ValueError("Every historical parent needs at least one diagnostic hint")


def _candidate_parents(document):
    parents = []
    for candidate_id, candidate in document["candidates"].items():
        atoms = candidate.get("atoms") or []
        for criterion in candidate.get("criteria") or []:
            criterion_id = criterion.get("id") or criterion.get("criterion_id")
            short_id = criterion_id.rsplit(".", 1)[-1]
            selected = [atom for atom in atoms
                        if isinstance(atom.get("id"), str) and atom["id"].startswith(short_id + ".")]
            hints = [_hint(atom) for atom in selected] or [_hint(criterion)]
            parents.append({"candidate_id": candidate_id, "criterion_id": criterion_id,
                            "original_verdict": _verdict(criterion), "hints": hints,
                            "uncovered_defects": candidate.get("uncovered_defects") or []})
    if not parents:
        raise ValueError("Historical candidates contain no criteria")
    return parents


def import_legacy_evidence(document: dict, source_result_sha256: str) -> dict:
    if isinstance(document.get("candidates"), dict):
        rows = [atom for candidate in document["candidates"].values() for atom in candidate.get("atoms") or []]
        parents = _candidate_parents(document)
        source_protocol = document.get("judging_protocol") or "legacy-review/v1"
    else:
        rows = _result_rows(document)
        source_protocol = _source_protocol(document, rows)
        parents = []
        for row in rows:
            criterion_id = row.get("criterion_id") or row.get("id") or row.get("parent_id")
            diagnostics = row.get("diagnostics") or []
            hints = [_hint(diagnostic) for diagnostic in diagnostics]
            if not hints:
                hints = [_hint({**row, "atom_id": None, "case_id": None})]
            parents.append({"criterion_id": criterion_id, "original_verdict": _verdict(row), "hints": hints})
    source_hashes = document.get("source_fingerprint_sha256", document.get("source_sha256"))
    if isinstance(source_hashes, dict):
        source_hashes = canonical_hash(source_hashes)
    inputs = document.get("evidence_inputs") or {}
    spec_sha256 = (document.get("spec_sha256") or document.get("rubric_specification_sha256")
                   or (inputs.get("spec") or {}).get("sha256"))
    plan_sha256 = document.get("plan_sha256") or (inputs.get("capture_plan") or {}).get("sha256")
    runtime_sha256 = document.get("runtime_sha256") or (inputs.get("native_input") or {}).get("sha256")
    source_document_schema = document.get("schema") or document.get("schema_version")
    source_candidate_model = None
    model = document.get("model")
    if source_document_schema == "game-judge-parent-results/v1" and isinstance(document.get("parents"), list):
        # In this parent-review schema, model identifies the evaluated candidate.
        source_candidate_model, model = model, None
    judge_model = document.get("judge_model") or model or document.get("judge")
    gaps = []
    for label, value in (("spec_sha256", spec_sha256), ("source_sha256", source_hashes),
                         ("plan_sha256", plan_sha256),
                         ("runtime_sha256", runtime_sha256),
                         ("judge_model", judge_model),
                         ("reasoning_effort", document.get("reasoning_effort"))):
        if not value:
            gaps.append(label)
    bundle = {
        "schema": LEGACY_SCHEMA,
        "source_result_sha256": source_result_sha256,
        "source_protocol": source_protocol,
        "source_document_schema": source_document_schema,
        "source_spec_sha256": spec_sha256,
        "source_sha256": source_hashes,
        "source_manifest_sha256": (inputs.get("source_manifest") or {}).get("sha256"),
        "plan_sha256": plan_sha256,
        "runtime_sha256": runtime_sha256,
        "judge_model": judge_model,
        "judge_harness": document.get("judge_harness"),
        "reasoning_effort": document.get("reasoning_effort"),
        "task_key": document.get("task_key") or document.get("key"),
        "checkpoint": document.get("checkpoint"),
        "admission_status": "diagnostic",
        "reuse_scope": REUSE_SCOPE,
        "provenance_gaps": gaps,
        "parents": parents,
    }
    if source_candidate_model:
        bundle["source_candidate_model"] = source_candidate_model
    if isinstance(document.get("rubric_quality"), dict):
        bundle["rubric_quality"] = document["rubric_quality"]
    validate_legacy_bundle(bundle)
    return bundle


def load_legacy_evidence(path: Path) -> dict:
    path = Path(path).resolve()
    raw = path.read_bytes()
    bundle = import_legacy_evidence(json.loads(raw), hashlib.sha256(raw).hexdigest())
    bundle["source_result_file"] = str(path)
    return bundle

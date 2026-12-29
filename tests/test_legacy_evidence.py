import asyncio
import copy

import pytest

from app.services.evidence_contract import canonical_hash
from app.services.legacy_evidence import import_legacy_evidence, validate_legacy_bundle
from app.services.rubric_decomposition import decompose_rubrics
from test_rubric_decomposition import request_data, response_data, review_data


def test_scene_result_import_preserves_protocol_and_diagnostic_boundary():
    document = {
        "rubric_specification_sha256": "b" * 64,
        "source_sha256": {"index.html": "a" * 64},
        "plan_sha256": "c" * 64,
        "runtime_sha256": "d" * 64,
        "judge_model": "gpt-test",
        "results": [{"criterion_id": "r1", "scene_status": "PASS", "passed": True,
                     "diagnostics": [{"atom_id": "r1.a1", "case_id": "default", "status": "PASS",
                                      "reasoning": "native observation", "contract": {"expected": "one"},
                                      "evidence_refs": [{"kind": "state", "event_index": 1}]}]}],
    }
    bundle = import_legacy_evidence(document, "e" * 64)
    assert bundle["source_protocol"] == "rubric_cp_v1"
    assert bundle["source_sha256"] == canonical_hash(document["source_sha256"])
    assert bundle["admission_status"] == "diagnostic"
    assert bundle["reuse_scope"] == "rubric_authoring_hints_only"
    assert bundle["parents"][0]["hints"][0]["contract"] == {"expected": "one"}
    assert bundle["provenance_gaps"] == ["reasoning_effort"]


def test_functional_parent_review_maps_unverifiable_to_unknown():
    document = {"schema": "task-functional-review/v1", "judging_protocol": "source/state-first functional review",
                "model": "example-model", "parents": [{"parent_id": "demo-8.cp6.r2", "verdict": "UNVERIFIABLE",
                                                "evidence_basis": "scope_undefined", "reason": "scope missing"}]}
    bundle = import_legacy_evidence(document, "f" * 64)
    assert bundle["source_protocol"] == "source/state-first functional review"
    assert bundle["judge_model"] == "example-model"
    assert bundle["parents"][0]["criterion_id"] == "demo-8.cp6.r2"
    assert bundle["parents"][0]["original_verdict"] == "UNKNOWN"
    assert bundle["parents"][0]["hints"][0]["source_evidence_method"] == "scope_undefined"


@pytest.mark.parametrize("schema_field", ["schema", "schema_version"])
@pytest.mark.parametrize("judge_fields,expected_judge", [
    ({}, None),
    ({"judge": "reviewer-test"}, "reviewer-test"),
    ({"judge_model": "reviewer-test", "judge": "other-reviewer"}, "reviewer-test"),
])
def test_game_parent_review_keeps_candidate_separate_from_judge(schema_field, judge_fields, expected_judge):
    document = {
        schema_field: "game-judge-parent-results/v1", "model": "example-model",
        "protocol_version": "functional-judge/v1", **judge_fields,
        "parents": [{"parent_id": "demo-5.cp6.r3", "status": "FAIL", "reason": "tool intersects arm"}],
    }
    original = copy.deepcopy(document)
    bundle = import_legacy_evidence(document, "f" * 64)
    assert bundle["judge_model"] == expected_judge
    assert bundle["source_candidate_model"] == "example-model"
    assert ("judge_model" in bundle["provenance_gaps"]) == (expected_judge is None)
    assert bundle["reasoning_effort"] is None
    assert "reasoning_effort" in bundle["provenance_gaps"]
    assert bundle["parents"][0]["original_verdict"] == "FAIL"
    assert bundle["admission_status"] == "diagnostic"
    assert document == original


@pytest.mark.parametrize("schema,rows_key", [
    ("task-functional-review/v1", "parents"),
    ("game-judge-parent-results/v2", "parents"),
    ("game-judge-parent-results/v1", "results"),
])
def test_other_historical_shapes_keep_the_existing_model_fallback(schema, rows_key):
    document = {"schema": schema, "model": "historical-model",
                rows_key: [{"parent_id": "r1", "status": "PASS"}]}
    bundle = import_legacy_evidence(document, "f" * 64)
    assert bundle["judge_model"] == "historical-model"
    assert "judge_model" not in bundle["provenance_gaps"]
    assert "source_candidate_model" not in bundle


def test_source_state_parent_review_candidate_does_not_fill_missing_judge():
    document = {"schema": "task-source-state-functional-review/v1", "candidate": "example-model",
                "parents": [{"parent_id": "demo-7.cp6.r1", "status": "UNKNOWN"}]}
    bundle = import_legacy_evidence(document, "f" * 64)
    assert bundle["judge_model"] is None
    assert "judge_model" in bundle["provenance_gaps"]
    assert bundle["parents"][0]["original_verdict"] == "UNKNOWN"


def test_golden_candidate_atoms_keep_original_how_and_quality_findings():
    document = {
        "key": "demo-8", "checkpoint": 3, "judge": "example-judge",
        "rubric_quality": {"weak_atoms": [{"id": "r1.a1", "issue": "threshold missing"}]},
        "candidates": {"A": {
            "model": "candidate-test",
            "atoms": [{"id": "r1.a1", "verdict": "PASS", "evidence": "constant", "how": "code"},
                      {"id": "r1.a2", "verdict": "FAIL", "evidence": "runtime counterexample", "how": "both"}],
            "criteria": [{"id": "demo-8.cp3.r1", "verdict": "FAIL", "evidence": "runtime counterexample"}],
            "uncovered_defects": ["runtime timed out"],
        }},
    }
    bundle = import_legacy_evidence(document, "0" * 64)
    assert bundle["source_protocol"] == "legacy-review/v1"
    assert bundle["judge_model"] == "example-judge"
    assert bundle["task_key"] == "demo-8" and bundle["checkpoint"] == 3
    parent = bundle["parents"][0]
    assert parent["candidate_id"] == "A"
    assert parent["uncovered_defects"] == ["runtime timed out"]
    assert [hint["source_evidence_method"] for hint in parent["hints"]] == ["code", "both"]
    assert bundle["rubric_quality"]["weak_atoms"][0]["issue"] == "threshold missing"
    assert {"spec_sha256", "source_sha256", "reasoning_effort"} <= set(bundle["provenance_gaps"])


def test_decomposition_reuses_old_atoms_only_as_authoring_hints(tmp_path):
    old = import_legacy_evidence({
        "rubric_specification_sha256": "b" * 64,
        "source_sha256": {"index.html": "a" * 64},
        "results": [{"criterion_id": "r1", "scene_status": "PASS", "passed": True,
                     "diagnostics": [{"atom_id": "r1.old", "status": "PASS", "reasoning": "old pass",
                                      "contract": {"expected": "old contract"}, "evidence_refs": []}]}],
    }, "e" * 64)
    calls = []

    async def model(work, prompt, name, *args, **kwargs):
        calls.append((name, prompt))
        return response_data() if name == "decomposition" else review_data()

    artifact = asyncio.run(decompose_rubrics(request_data(), tmp_path / "out", model_call=model,
                                             legacy_evidence=old))
    assert artifact["legacy_evidence"]["admission_status"] == "diagnostic"
    assert artifact["legacy_evidence_sha256"] == canonical_hash(old)
    assert artifact["detailed_rubrics"] == response_data()
    assert all("历史诊断输入" in prompt for _, prompt in calls)
    assert not any("current verdict" in atom for atom in artifact["detailed_rubrics"]["rubrics"][0]["atoms"])
    changed = copy.deepcopy(old)
    changed["source_result_sha256"] = "f" * 64
    with pytest.raises(ValueError, match="same legacy evidence bundle"):
        asyncio.run(decompose_rubrics(request_data(), tmp_path / "resume", model_call=model,
                                      resume_specification=artifact, legacy_evidence=changed))


def test_legacy_bundle_cannot_claim_formal_admission():
    bundle = import_legacy_evidence({"results": [{"criterion_id": "r1", "passed": True}]}, "e" * 64)
    bundle["admission_status"] = "accepted"
    with pytest.raises(ValueError, match="must remain diagnostic"):
        validate_legacy_bundle(bundle)

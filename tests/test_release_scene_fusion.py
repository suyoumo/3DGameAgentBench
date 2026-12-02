"""Feed production scene fusion into the practical release reader."""
import copy
import json

import pytest

from app.services.evidence_contract import attach_evidence_contracts, canonical_hash
from app.services.release_artifacts import ArtifactError, _verify_run
from app.services.scene_harness import Plan
from app.services.scene_repeat import fusion_repeat_judgments
from scripts.plan_evaluation import plan_specification, verified_plan_rows
from scripts.release_readiness import evaluate
from test_atomic_scene import criteria, failure_evidence
from test_release_practical import candidate_run, document, save_result
from test_release_readiness import _fixture_batches, _replace_fixture_batches


def fused_release(tmp_path, statuses, *, unknown_refs=False):
    data = document(tmp_path, visual=True)
    run = candidate_run(data)
    work = tmp_path / run["directory"]
    spec = json.loads((tmp_path / "spec.json").read_text())
    raw = _fixture_batches(tmp_path, run)
    for index, status in enumerate(statuses):
        check = raw[index]["scenarios"][0]["checks"][0]
        check.update(status=status, unknown_reason="insufficient_evidence" if status == "UNKNOWN" else None)
        if status == "FAIL":
            check["failure_evidence"] = failure_evidence(spec)
        if status == "UNKNOWN" and not unknown_refs:
            check["evidence_refs"] = []
    _replace_fixture_batches(tmp_path, run, raw)
    before = copy.deepcopy(raw)
    results, _, summary = fusion_repeat_judgments(
        Plan.model_validate(json.loads((work / "plan.json").read_text())),
        raw, criteria(spec), spec, json.loads((work / "runtime.json").read_text()), work)
    assert raw == before
    # Production scene runs identify their accepted judge calls through repeat slots.
    (work / "repeat-slots.json").write_text(json.dumps({"expected_repeats": 2, "slots": [
        {"accepted_attempt": 1, "archive": repeat["process"].rsplit("/", 1)[0]} for repeat in run["repeats"]]}))
    result = json.loads((work / "result.json").read_text())
    result.update(results=results, repeat_summary=summary)
    result.update(attach_evidence_contracts(
        results, work=work, harness_id="codex+gpt-test", spec_sha256=canonical_hash(spec),
        source_hashes=result["source_sha256"], plan_path=work / "plan.json",
        runtime_path=work / "runtime.json"))
    save_result(tmp_path, run, result)
    return data, result, raw


@pytest.mark.parametrize("statuses", [
    ("PASS", "FAIL"), ("FAIL", "PASS"), ("PASS", "UNKNOWN"),
    ("UNKNOWN", "PASS"), ("FAIL", "UNKNOWN"), ("UNKNOWN", "FAIL"),
])
def test_production_fused_disagreement_is_completed_unknown_in_practical_release(tmp_path, statuses):
    data, result, _ = fused_release(tmp_path, statuses)
    diagnostic = result["results"][0]["diagnostics"][0]
    assert diagnostic["status"] == "UNKNOWN"
    assert diagnostic["unknown_reason"] == "repeat_disagreement"
    assert diagnostic["evidence_refs"] == []
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["judgment_completed"] is True
    assert report["repeatability"]["flipped_pairs"] == 1
    assert report["candidate_score"] == 0 and report["candidate_score_available"] is True
    # Enhanced Plan B: 1-parent UNKNOWN gives 0% decisive weight coverage (< 80% floor).
    assert report["formal_ranking"] is False
    assert report["formal_ranking_reason"] == "below_formal_coverage_threshold"
    assert report["candidate_score_exact"] is False


def change_diagnostic(tmp_path, data, result, **changes):
    diagnostic = result["results"][0]["diagnostics"][0]
    diagnostic.update(changes)
    for field in ("evidence_refs", "unknown_reason"):
        if field in changes:
            diagnostic["evidence_contract"][field] = changes[field]
    save_result(tmp_path, candidate_run(data), result)


@pytest.mark.parametrize("status", ["PASS", "FAIL", "UNKNOWN"])
@pytest.mark.parametrize("refs", [[], [{"kind": "state", "event_index": 0}]])
def test_stable_fusion_still_binds_published_evidence_to_first_vote(tmp_path, status, refs):
    data, result, _ = fused_release(tmp_path, (status, status), unknown_refs=True)
    assert evaluate(data, base_dir=tmp_path)["status"] == "READY"
    change_diagnostic(tmp_path, data, result, evidence_refs=refs)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED"
    message = ("accepted PASS/FAIL requires evidence references" if not refs and status != "UNKNOWN"
               else "published references differ")
    assert any(message in reason for reason in report["failed_reasons"]), report["failed_reasons"]


@pytest.mark.parametrize("statuses", [("PASS", "FAIL"), ("UNKNOWN", "PASS")])
@pytest.mark.parametrize("changes,message", [
    ({"unknown_reason": "insufficient_evidence"}, "requires repeat_disagreement"),
    ({"evidence_refs": [{"kind": "state", "event_index": 0}]}, "published references differ"),
    ({"failure_basis": "source_proven_missing"}, "cannot retain failure_basis"),
    ({"missing_feature_evidence": {"scope": "necessary_behavior_absent"}},
     "cannot retain missing_feature_evidence"),
])
def test_empty_fused_evidence_exception_is_narrow(tmp_path, statuses, changes, message):
    data, result, _ = fused_release(tmp_path, statuses)
    change_diagnostic(tmp_path, data, result, **changes)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED"
    assert any(message in reason for reason in report["failed_reasons"]), report["failed_reasons"]


@pytest.mark.parametrize("field,value", [
    ("failure_basis", "source_proven_missing"),
    ("missing_feature_evidence", {"scope": "necessary_behavior_absent"}),
])
def test_stable_fusion_preserves_first_vote_failure_metadata_binding(tmp_path, field, value):
    data, result, _ = fused_release(tmp_path, ("FAIL", "FAIL"))
    change_diagnostic(tmp_path, data, result, **{field: value})
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED"
    assert any(f"published {field} differs" in reason for reason in report["failed_reasons"])


@pytest.mark.parametrize("vote_index", [0, 1])
@pytest.mark.parametrize("refs,message", [
    ([], "raw judgment has no evidence"),
    ([{"kind": "state", "event_index": 999}], "atomic evidence reference is out of range"),
])
def test_fused_unknown_never_bypasses_either_original_votes_evidence(tmp_path, vote_index, refs, message):
    data, _, raw = fused_release(tmp_path, ("PASS", "FAIL"))
    raw[vote_index]["scenarios"][0]["checks"][0]["evidence_refs"] = refs
    _replace_fixture_batches(tmp_path, candidate_run(data), raw)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED"
    assert any(message in reason for reason in report["failed_reasons"]), report["failed_reasons"]


@pytest.mark.parametrize("stable", ["PASS", "FAIL"])
def test_disagreement_must_be_derived_from_original_votes(tmp_path, stable):
    data, _, raw = fused_release(tmp_path, ("PASS", "FAIL"))
    replacement = raw[0 if stable == "PASS" else 1]["scenarios"][0]["checks"][0]
    for batch in raw:
        batch["scenarios"][0]["checks"][0] = copy.deepcopy(replacement)
    _replace_fixture_batches(tmp_path, candidate_run(data), raw)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "REVIEW_REQUIRED"
    assert any("published verdict differs from repeats" in reason for reason in report["failed_reasons"])


def test_legacy_disagreement_with_first_vote_evidence_remains_readable(tmp_path):
    data, result, raw = fused_release(tmp_path, ("PASS", "FAIL"))
    refs = [{"scenario_id": "shot", **ref} for ref in raw[0]["scenarios"][0]["checks"][0]["evidence_refs"]]
    change_diagnostic(tmp_path, data, result, evidence_refs=refs)
    report = evaluate(data, base_dir=tmp_path)
    assert report["status"] == "READY", report["failed_reasons"]
    assert report["repeatability"]["flipped_pairs"] == 1
    assert report["candidate_score"] == 0


def test_strict_certification_still_rejects_fused_disagreement(tmp_path):
    data, _, _ = fused_release(tmp_path, ("PASS", "FAIL"))
    spec = json.loads((tmp_path / "spec.json").read_text())
    bundle = data["artifacts"]["checkpoints"][0]
    routes = verified_plan_rows(spec, plan_specification(spec, bundle["specification"]["sha256"]))
    with pytest.raises(ArtifactError, match="UNKNOWN"):
        _verify_run(candidate_run(data), tmp_path, spec, set(routes), routes, strict_certification=True)

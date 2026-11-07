import copy

import pytest

from app.services.evidence_contract import canonical_hash
from scripts.merge_evidence_scores import merge_round
from scripts.plan_evaluation import plan_specification


def spec(kinds=("image",), dimension="VISUAL"):
    return {"detailed_rubrics": {"rubrics": [{"criterion_id": "C1", "original_text": "x", "weight": 1,
        "unresolved": [], "atoms": [{"id": "T001.cp1.C1.a1", "dimension": dimension,
        "contract": {"expected": "已交付", "input_or_trigger": "查看", "evidence": [{"kind": k} for k in kinds]}}]}]}}


def channel(document, name, verdicts=("PASS", "PASS"), *, plan=None, judge="judge", completed=True):
    spec_sha = canonical_hash(document)
    plan = plan or plan_specification(document, spec_sha)
    identity = {"schema": "evaluation-run-identity/v1", "effective_config": {
        "task": "T001", "checkpoint": 1, "model": "opus5.5", "judge_model": judge, "repeats": len(verdicts)},
        "specification_sha256": spec_sha, "evaluation_plan_sha256": canonical_hash(plan),
        "source_file_hashes": {"index.html": "s" * 64}, "evaluator_code_sha256": "c" * 64,
        "evidence_sha256": None if name == "static" else "e" * 64, "action_plan_sha256": None}
    identity["identity_sha256"] = canonical_hash(identity)
    return {"task": "T001", "checkpoint": 1, "model": "opus5.5", "judge_model": judge,
        "specification_sha256": spec_sha, "evaluation_plan_sha256": canonical_hash(plan),
        "source_file_hashes": identity["source_file_hashes"], "source_sha256": canonical_hash(identity["source_file_hashes"]),
        "evaluator_code_sha256": "c" * 64, "evidence_sha256": identity["evidence_sha256"],
        "run_identity": identity, "run_identity_sha256": identity["identity_sha256"],
        "atoms": [{"atom_id": "T001.cp1.C1.a1", "verdicts": list(verdicts), "judgments_completed": completed,
                   "all_state_agreement": True, "reasoning": "evidence"}]}


def test_visual_and_source_conjunction_cannot_drop_source():
    document = spec(("code", "image"))
    result = merge_round(document, channel(document, "static", ("UNKNOWN", "UNKNOWN")), channel(document, "visual"))
    assert result["counts"] == {"UNKNOWN": 1}
    assert result["merged_atoms"][0]["static_code_required"] is True
    assert set(result["merged_atoms"][0]["raw_verdicts_by_channel"]) == {"static", "visual"}


@pytest.mark.parametrize("values", [("PASS", "FAIL"), ("PASS", "UNKNOWN"), ("FAIL", "UNKNOWN")])
def test_flips_remain_visible_and_never_become_stable_unknown(values):
    document = spec()
    result = merge_round(document, channel(document, "static"), channel(document, "visual", values))
    row = result["merged_atoms"][0]
    assert result["counts"] == {"UNKNOWN": 1}
    assert row["raw_verdicts_by_channel"]["visual"] == list(values)
    assert row["all_state_agreement"] is False
    assert result["all_state_agreement"] is False
    assert result["stability"] == 0


def test_missing_and_failed_judgments_do_not_inflate_stability():
    document = spec()
    missing = merge_round(document, channel(document, "static"), None)
    assert missing["stability"] is None and missing["unjudged_atoms"] == 1
    failed = merge_round(document, channel(document, "static"), channel(document, "visual", ("UNKNOWN", "UNKNOWN"), completed=False))
    assert failed["completed_atoms"] == 0 and failed["stability"] is None


def test_unsupported_atoms_are_isolated():
    document = spec(("audio", "image"))
    result = merge_round(document, channel(document, "static"), None)
    assert result["unsupported_atoms"] == 1 and result["unjudged_atoms"] == 0
    assert result["counts"] == {"UNKNOWN": 1} and result["stability"] is None


def test_runtime_counterexample_can_fail_after_consistent_repeats():
    document = spec(("state",), "LOGIC")
    result = merge_round(document, channel(document, "static"), None, channel(document, "runtime", ("FAIL", "FAIL")))
    assert result["counts"] == {"FAIL": 1}


@pytest.mark.parametrize("field", ["task", "checkpoint", "model", "specification_sha256", "source_sha256", "evidence_sha256", "judge_model", "evaluation_plan_sha256", "evaluator_code_sha256"])
def test_tampered_channel_identity_is_rejected(field):
    document = spec()
    visual = channel(document, "visual")
    visual[field] = "other"
    with pytest.raises(ValueError, match="mismatch"):
        merge_round(document, channel(document, "static"), visual)


def test_valid_but_different_source_identity_is_rejected():
    document = spec()
    visual = channel(document, "visual")
    visual["run_identity"]["source_file_hashes"] = {"index.html": "other"}
    visual["run_identity"]["identity_sha256"] = canonical_hash({k: v for k, v in visual["run_identity"].items() if k != "identity_sha256"})
    visual.update(source_file_hashes=visual["run_identity"]["source_file_hashes"], source_sha256=canonical_hash(visual["run_identity"]["source_file_hashes"]), run_identity_sha256=visual["run_identity"]["identity_sha256"])
    with pytest.raises(ValueError, match="cross-channel source"):
        merge_round(document, channel(document, "static"), visual)


def test_cross_judge_merge_requires_explicit_channel_policy():
    document = spec()
    with pytest.raises(ValueError, match="explicit judge_models_by_channel"):
        merge_round(document, channel(document, "static", judge="deepseek"), channel(document, "visual", judge="step"))
    plan = plan_specification(document, canonical_hash(document))
    plan["judge_models_by_channel"] = {"static": "deepseek", "visual": "step"}
    result = merge_round(document, channel(document, "static", plan=plan, judge="deepseek"),
                         channel(document, "visual", plan=plan, judge="step"), plan=plan)
    assert result["judge_models_by_channel"] == plan["judge_models_by_channel"]


def test_missing_immutable_identity_is_rejected():
    with pytest.raises(ValueError, match="immutable run_identity"):
        merge_round(spec(), {"atoms": []}, None)

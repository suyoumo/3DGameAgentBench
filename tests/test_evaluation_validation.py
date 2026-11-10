import json

from scripts.plan_evaluation import plan_specification
from scripts.validate_evaluation import validate


def complete_spec(expected="实际 HP 减少 10", kinds=("state", "image", "code"),
                  claim_type="quantitative_runtime", numeric_mode="delta"):
    return {"detailed_rubrics": {"rubrics": [{
        "criterion_id": "C1#1", "original_text": "命中扣血", "weight": 1, "unresolved": [],
        "atoms": [{"id": "T001.cp1.C1#1.a01", "dimension": "LOGIC", "claim_type": claim_type,
                   "source_refs": [{"quote": "命中"}],
                   "template": {"numeric_mode": numeric_mode},
                   "contract": {"expected": expected, "input_or_trigger": "按 J",
                   "conditions": ["敌人存活"], "evidence": [{"kind": kind} for kind in kinds],
                   "observation": {}}}]}]}}


def test_plan_assigns_route_and_flags_review_risks_before_scoring():
    plan = plan_specification(complete_spec(), "s" * 64)
    row = plan["atoms"][0]
    assert row["route"] == "runtime_state"
    assert row["static_code_required"] is True
    assert "quantitative_measurement" in row["risks"]
    assert "review_minimal_evidence" in row["warnings"]
    assert plan["ready_for_evaluation"] is True


def test_plan_keeps_capability_gap_without_marking_game_failed():
    plan = plan_specification(complete_spec(kinds=("geometry", "state")), "s" * 64)
    assert plan["atoms"][0]["route"] == "runtime_unsupported"
    assert plan["atoms"][0]["warnings"] == ["capability_gap_runtime_channel_not_captured"]
    assert plan["ready_for_evaluation"] is False


def test_validation_reports_per_task_quality_and_reference_agreement(tmp_path):
    spec_root = tmp_path / "specs"
    spec_root.mkdir()
    (spec_root / "T001-cp01.json").write_text(json.dumps(complete_spec()))
    merged_root = tmp_path / "merged"
    round_dir = merged_root / "T001" / "cp01"
    round_dir.mkdir(parents=True)
    merged = {"task": "T001", "checkpoint": 1,
              "parents": [{"criterion_id": "C1#1", "status": "PASS", "weight": 1}],
              "merged_atoms": [{"criterion_id": "C1#1", "atom_id": "T001.cp1.C1#1.a01",
                                "route": "runtime_state", "verdicts": ["PASS", "PASS"],
                                "all_state_agreement": True, "judgments_completed": True}]}
    (round_dir / "result.json").write_text(json.dumps(merged))
    reference_dir = tmp_path / "reference"
    reference_dir.mkdir()
    reference = {"schema_version": "rubric-scoring/v1", "task_key": "T001",
                 "rounds": [{"round": 1, "models": {"opus5.5": {"parents": [{
                     "parent_id": "C1#1", "verdict": "PASS",
                     "atoms": [{"atom_id": "T001.cp1.C1#1.a01", "verdict": "PASS", "evidence": "play"}]}]}}}]}
    (reference_dir / "T001.score.json").write_text(json.dumps(reference))
    report = validate(merged_root, spec_root, reference_dir, "opus5.5")
    bucket = report["tasks"]["T001"]
    assert bucket["weighted_coverage"] == 1.0
    assert bucket["stability"] == 1.0
    assert bucket["rubric_warnings"] == 1
    assert report["reference_comparison"]["definitive_atom_agreement"] == 1.0
    assert report["reference_comparison"]["false_pass"] == []
    assert report["formal_ranking"] is False


def test_reference_comparison_groups_by_route_and_claim_type_without_accuracy_claims(tmp_path):
    document = complete_spec()
    parent = document["detailed_rubrics"]["rubrics"][0]
    base = parent["atoms"][0]

    def atom(suffix, expected, kinds, claim_type, dimension="LOGIC"):
        row = json.loads(json.dumps(base))
        row["id"] = f"T001.cp1.C1#1.{suffix}"
        row["dimension"] = dimension
        row["claim_type"] = claim_type
        row["template"]["numeric_mode"] = "delta" if claim_type == "quantitative_runtime" else None
        row["contract"]["expected"] = expected
        row["contract"]["evidence"] = [{"kind": kind} for kind in kinds]
        return row

    parent["atoms"] = [
        atom("a01", "实际 HP 减少 10", ("state", "image", "code"), "quantitative_runtime"),
        atom("a02", "交付为单文件 index.html", ("code",), "static_fact"),
        atom("a03", "实际 HP 减少 10", ("geometry",), "quantitative_runtime"),
        atom("a04", "画面显示 HUD", ("image",), "visual_appearance", "VISUAL"),
        atom("a05", "画面显示 HUD", ("image",), "visual_appearance", "VISUAL"),
    ]
    spec_root = tmp_path / "specs"
    spec_root.mkdir()
    (spec_root / "T001-cp01.json").write_text(json.dumps(document))
    merged_root = tmp_path / "merged"
    round_dir = merged_root / "T001" / "cp01"
    round_dir.mkdir(parents=True)
    verdicts = {"a01": "PASS", "a02": "FAIL", "a03": "PASS", "a04": "UNKNOWN", "a05": "UNKNOWN"}
    merged = {"task": "T001", "checkpoint": 1,
              "parents": [{"criterion_id": "C1#1", "status": "PASS", "weight": 1}],
              "merged_atoms": [{"criterion_id": "C1#1", "atom_id": row["id"],
                                "verdicts": [verdicts[row["id"].rsplit(".", 1)[-1]]] * 2,
                                "all_state_agreement": True, "judgments_completed": True} for row in parent["atoms"]]}
    (round_dir / "result.json").write_text(json.dumps(merged))
    reference_dir = tmp_path / "reference"
    reference_dir.mkdir()
    reference_verdicts = {"a01": "PASS", "a02": "PASS", "a03": "FAIL", "a04": "UNVERIFIABLE"}
    reference = {"schema_version": "rubric-scoring/v1", "task_key": "T001",
                 "rounds": [{"round": 1, "models": {"opus5.5": {"parents": [{
                     "parent_id": "C1#1", "verdict": "PASS",
                     "atoms": [{"atom_id": f"T001.cp1.C1#1.{suffix}", "verdict": verdict, "evidence": "review"}
                               for suffix, verdict in reference_verdicts.items()]}]}}}]}
    (reference_dir / "T001.score.json").write_text(json.dumps(reference))

    report = validate(merged_root, spec_root, reference_dir, "opus5.5")
    comparison = report["reference_comparison"]
    assert comparison["definitive_atom_agreement"] == 1 / 3
    assert len(comparison["false_pass"]) == 1
    assert len(comparison["false_fail"]) == 1

    routes = comparison["by_route"]
    assert set(routes) == {"runtime_state", "static_source", "runtime_unsupported", "native_visual"}
    assert routes["runtime_state"] == {
        "total": 1, "sample_count": 1,
        "current_verdicts": {"PASS": 1, "FAIL": 0, "UNKNOWN": 0},
        "reference_verdicts": {"PASS": 1, "FAIL": 0, "UNKNOWN": 0},
        "definitive_sample_count": 1, "definitive_directional_agreement": 1.0,
        "false_pass_count": 0, "false_fail_count": 0, "accuracy_claim_supported": False,
        "reference_support": {"PASS": 1}, "reference_fail_recall": None,
        "reference_pass_precision": 1.0, "reference_fail_abstentions": 0,
    }
    assert routes["static_source"]["current_verdicts"]["FAIL"] == 1
    assert routes["static_source"]["reference_verdicts"]["PASS"] == 1
    assert routes["static_source"]["definitive_directional_agreement"] == 0.0
    assert routes["static_source"]["false_fail_count"] == 1
    assert routes["runtime_unsupported"]["false_pass_count"] == 1
    assert routes["runtime_unsupported"]["definitive_directional_agreement"] == 0.0
    visual = routes["native_visual"]
    assert visual["total"] == 2 and visual["sample_count"] == 1
    assert visual["current_verdicts"]["UNKNOWN"] == 2
    assert visual["reference_verdicts"]["UNVERIFIABLE"] == 1
    assert visual["definitive_sample_count"] == 0
    assert visual["definitive_directional_agreement"] is None

    claims = comparison["by_claim_type"]
    quantitative = claims["quantitative_runtime"]
    assert quantitative["total"] == 2 and quantitative["sample_count"] == 2
    assert quantitative["current_verdicts"] == {"PASS": 2, "FAIL": 0, "UNKNOWN": 0}
    assert quantitative["reference_verdicts"] == {"PASS": 1, "FAIL": 1, "UNKNOWN": 0}
    assert quantitative["definitive_sample_count"] == 2
    assert quantitative["definitive_directional_agreement"] == 0.5
    assert quantitative["false_pass_count"] == 1
    assert quantitative["false_fail_count"] == 0
    assert claims["static_fact"]["false_fail_count"] == 1
    assert claims["visual_appearance"]["sample_count"] == 1
    assert all(not group["accuracy_claim_supported"] for group in [*routes.values(), *claims.values()])
    assert all("accuracy" not in group for group in [*routes.values(), *claims.values()])


def test_plan_route_override_requires_explicit_review():
    import pytest
    from scripts.plan_evaluation import verified_plan_rows
    document = complete_spec()
    plan = plan_specification(document, "s" * 64)
    plan["atoms"][0]["route"] = "static_source"
    with pytest.raises(ValueError, match="requires override_reason"):
        verified_plan_rows(document, plan)
    plan["atoms"][0].update(override_reason="Reviewed code-only fact", reviewed_by="reviewer")
    with pytest.raises(ValueError, match="complete evidence contract"):
        verified_plan_rows(document, plan)


def test_plan_regeneration_preserves_reviewed_route_override(tmp_path):
    from scripts.plan_evaluation import preserve_reviewed_overrides
    document = complete_spec()
    plan = plan_specification(document, "s" * 64)
    plan["atoms"][0].update(route="static_source", override_reason="code-only fact", reviewed_by="reviewer")
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    regenerated = plan_specification(document, "s" * 64)
    preserve_reviewed_overrides(regenerated, path)
    assert regenerated["atoms"][0]["route"] == "static_source"
    assert regenerated["preserved_overrides"] == ["T001.cp1.C1#1.a01"]


def test_claim_type_distinguishes_static_fact_from_runtime_measurement():
    static = plan_specification(complete_spec(expected="交付为单文件 index.html", kinds=("code",),
                                             claim_type="static_fact", numeric_mode=None), "s" * 64)
    assert static["atoms"][0]["claim_type"] == "static_fact"
    assert static["atoms"][0]["route"] == "static_source"
    overdeclared = plan_specification(complete_spec(expected="交付为单文件 index.html",
                                                   claim_type="static_fact", numeric_mode=None), "s" * 64)
    assert overdeclared["atoms"][0]["route"] == "runtime_state"
    assert overdeclared["atoms"][0]["static_code_required"] is True
    runtime = plan_specification(complete_spec(expected="按 J 后 HP 减少 10", kinds=("code",)), "s" * 64)
    assert runtime["atoms"][0]["claim_type"] == "quantitative_runtime"
    assert runtime["atoms"][0]["route"] == "static_source"
    assert "semantic_evidence_mismatch" in runtime["atoms"][0]["errors"]
    assert runtime["ready_for_evaluation"] is False


def test_plan_audit_aggregates_per_task_rubric_readiness(tmp_path):
    from scripts.audit_evaluation_plans import audit_plans
    plan = plan_specification(complete_spec(), "s" * 64)
    (tmp_path / "T001-cp01.plan.json").write_text(json.dumps(plan))
    report = audit_plans(tmp_path, "test")
    bucket = report["tasks"]["T001"]
    assert report["rounds"] == 1
    assert bucket["route_counts"]["runtime_state"] == 1
    assert bucket["claim_type_counts"]["quantitative_runtime"] == 1
    assert bucket["warnings"]["review_minimal_evidence"] == 1


def test_grouping_is_optional_and_conservative():
    document = complete_spec(expected="交付为单文件 index.html", kinds=("code",),
                             claim_type="static_fact", numeric_mode=None)
    parent = document["detailed_rubrics"]["rubrics"][0]
    second = json.loads(json.dumps(parent["atoms"][0]))
    second["id"] = "T001.cp1.C1#1.a02"
    second["contract"]["expected"] = "依赖来自本地文件"
    parent["atoms"].append(second)
    plan = plan_specification(document, "s" * 64)
    assert not any(atom["grouping"]["eligible"] for atom in plan["atoms"])
    assert plan["atoms"][0]["grouping"]["shared_execution_key"] == plan["atoms"][1]["grouping"]["shared_execution_key"]
    assert all(atom["grouping"]["max_group_size"] == 1 for atom in plan["atoms"])
    assert plan["grouping_policy"]["default"] == "single_atom"
    quantitative = plan_specification(complete_spec(), "s" * 64)
    assert quantitative["atoms"][0]["grouping"]["eligible"] is False
    assert quantitative["atoms"][0]["grouping"]["max_group_size"] == 1


def test_exact_geometry_class_does_not_invent_a_separate_evidence_channel():
    document = complete_spec(expected="保留原 local 挂点坐标与邻接拓扑", kinds=("state", "image"),
                             claim_type="exact_geometry", numeric_mode=None)
    document["detailed_rubrics"]["rubrics"][0]["atoms"][0]["dimension"] = "VISUAL"
    plan = plan_specification(document, "s" * 64)
    row = plan["atoms"][0]
    assert row["claim_type"] == "exact_geometry"
    assert row["route"] == "runtime_state"
    assert row["errors"] == []
    assert plan["ready_for_evaluation"] is True
    document["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"].append(
        {"kind": "geometry"})
    row = plan_specification(document, "s" * 64)["atoms"][0]
    assert row["route"] == "runtime_unsupported"
    assert "semantic_evidence_mismatch" not in row["errors"]


def test_channel_integrity_excludes_atoms_routed_away(tmp_path):
    from scripts.validate_evaluation import channel_quality
    root = tmp_path / "visual/T001/cp01"
    root.mkdir(parents=True)
    result = {"task": "T001", "checkpoint": 1, "judge_model": "step-5-preview", "atom_count": 2,
              "atoms": [{"atom_id": "supported", "all_state_agreement": True, "verdicts": ["UNKNOWN", "UNKNOWN"], "completed_repeats": 1, "judgments_completed": False},
                        {"atom_id": "unsupported", "all_state_agreement": True, "verdicts": ["UNKNOWN", "UNKNOWN"]}]}
    (root / "result.json").write_text(json.dumps(result))
    (root / "supported/repeat-01").mkdir(parents=True)
    (root / "supported/repeat-01/judgment.json").write_text("{}")
    plans = {("T001", 1): {"supported": {"route": "native_visual"},
                           "unsupported": {"route": "runtime_unsupported"}}}
    report = channel_quality(tmp_path / "visual", plans, "visual")
    assert report["atoms"] == 1
    assert report["expected_judgments"] == 2
    assert report["successful_judgments"] == 0
    assert report["missing_judgments"] == 2
    assert report["provenance_statuses"] == {"legacy_unverified": 1}
    assert report["first_attempt_validity_rate"] is None


def test_validation_keeps_raw_flips_missing_rounds_and_unsupported_out_of_stability(tmp_path):
    spec_root = tmp_path / "specs"
    spec_root.mkdir()
    document = complete_spec(kinds=("state",))
    parent = document["detailed_rubrics"]["rubrics"][0]
    for suffix, kinds in (("a02", ("state",)), ("a03", ("geometry",)), ("a04", ("state",))):
        value = json.loads(json.dumps(parent["atoms"][0]))
        value["id"] = f"T001.cp1.C1#1.{suffix}"
        value["contract"]["evidence"] = [{"kind": kind} for kind in kinds]
        parent["atoms"].append(value)
    (spec_root / "T001-cp01.json").write_text(json.dumps(document))
    merged_root = tmp_path / "merged/T001/cp01"
    merged_root.mkdir(parents=True)
    rows = []
    for suffix, raw, completed, route in (("a01", ["PASS", "FAIL"], True, "runtime_state"),
                                        ("a02", ["UNKNOWN", "UNKNOWN"], True, "runtime_state"),
                                        ("a03", [], False, "runtime_unsupported")):
        rows.append({"atom_id": f"T001.cp1.C1#1.{suffix}", "verdicts": ["UNKNOWN", "UNKNOWN"],
                     "raw_verdicts_by_channel": {"runtime": raw} if raw else {},
                     "judgments_completed": completed, "all_state_agreement": True, "route": route})
    (merged_root / "result.json").write_text(json.dumps({"task": "T001", "checkpoint": 1,
        "parents": [{"criterion_id": "C1#1", "weight": 1, "status": "UNKNOWN"}], "merged_atoms": rows}))
    reference = tmp_path / "reference"
    reference.mkdir()
    (reference / "T001.score.json").write_text(json.dumps({"schema_version": "rubric-scoring/v1", "task_key": "T001",
        "rounds": [{"round": 1, "models": {"opus5.5": {"parents": [{"parent_id": "C1#1", "verdict": "FAIL", "atoms": [
            {"atom_id": f"T001.cp1.C1#1.{suffix}", "verdict": "FAIL"} for suffix in ("a01", "a04")]}]}}}]}))
    report = validate(tmp_path / "merged", spec_root, reference, "opus5.5")
    bucket = report["tasks"]["T001"]
    assert bucket["expected_atoms"] == 4 and bucket["completed_atoms"] == 2
    assert bucket["unsupported_atoms"] == 1 and bucket["unjudged_atoms"] == 1
    assert bucket["stability"] == .5 and bucket["all_atom_stability"] == .25
    assert bucket["definitive_stability"] == 0 and bucket["evidence_coverage"] == 0
    assert bucket["score_on_measured_parents"] is None
    assert report["reference_comparison"]["reference_support"] == {"FAIL": 2}
    assert report["reference_comparison"]["reference_fail_recall"] == 0
    assert report["reference_comparison"]["reference_fail_abstentions"] == 2
    assert report["reference_comparison"]["accuracy_claim_supported"] is False


def test_all_pass_without_reference_fail_support_is_not_accuracy_certification():
    from scripts.validate_evaluation import calibration_metrics
    result = calibration_metrics({("PASS", "PASS"): 100})
    assert result["reference_pass_precision"] == 1
    assert result["reference_fail_recall"] is None
    assert result["accuracy_claim_supported"] is False


def test_channel_report_keeps_verified_first_attempt_and_final_metrics_separate(tmp_path, monkeypatch):
    from test_merge_evidence_scores import saved_channel
    from scripts.validate_evaluation import channel_quality
    root = tmp_path / "static"
    path = root / "T001" / "cp01"
    path.mkdir(parents=True)
    saved_channel(path, monkeypatch, repair=True)
    atom_id = "T001.cp1.C1.a1"
    plans = {("T001", 1): {atom_id: {"route": "static_source"}},
             ("T002", 1): {"not-run": {"route": "static_source"}}}
    report = channel_quality(root, plans, "static")
    assert report["expected_judgments"] == 4
    assert report["successful_judgments"] == 2
    assert report["final_stability"] == 1
    assert report["first_attempt_recorded_judgments"] == 2
    assert report["first_attempt_valid_judgments"] == 1
    assert report["first_attempt_validity_rate"] is None  # One planned round has no records.
    assert report["first_attempt_fully_judged_atoms"] == 0
    assert report["first_attempt_stability"] is None
    assert report["first_attempt_pair_completion_rate"] == 0
    assert report["repair_assisted_repeats"] == 1
    assert report["repair_assisted_atoms"] == 1

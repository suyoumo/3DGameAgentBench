import ast
import copy
import importlib.util
import json
from pathlib import Path

import pytest

source = Path(__file__).resolve().parents[1] / "scripts/acceptance_report.py"
spec = importlib.util.spec_from_file_location("acceptance_report", source)
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)

JOB = "0f0f0f0f-1111-2222-3333-444444444444"
ATTEMPT = "attempt-1"
MODES = {"legacy": "legacy", "atomic": "scene_harness",
         "atomic_plugin": "scene_harness",
         "checkpoint_fresh": "checkpoint_judge", "checkpoint_bound": "checkpoint_judge"}
CRITERIA = [{"id": "r1", "weight": 3}, {"id": "r2", "weight": 1}]
START_BINDING = {"binding_id": "b1", "plugin_job": JOB, "plugin_attempt": ATTEMPT}


# ---------------------------------------------------------------- fixtures

def diagnostic(item_id, status, *, cause=None, start=None, atomic=False):
    row = {"id": item_id, "status": status}
    if atomic:
        row["atom_id"] = item_id
        row["unknown_reason"] = cause
    else:
        row["unknown_cause"] = cause
    if start is not None:
        row["start"] = start
    return row


def result(criterion_id, *rows):
    return {"criterion_id": criterion_id, "status": "judged", "fusion": {"diagnostics": list(rows)}}


def legacy_result(criterion_id, status):
    return {"criterion_id": criterion_id, "status": status, "fusion": {}}


def published_task(judge_results, *, score=0.75, metrics=None, status="completed",
                   run_status="completed", error=None, spec_hash=None):
    return {"id": "task", "status": status, "rubric_specification_sha256": spec_hash,
            "runs": [{"id": "run", "status": run_status, "score": score, "error": error,
                      "metrics": metrics if metrics is not None else {}, "judge_results": judge_results}]}


def bound_metrics(judge_results):
    """checkpoint_evidence exactly as the server publishes it, tally included."""
    derived = {cause: 0 for cause in report.CHECKPOINT_CAUSES}
    for entry in judge_results:
        for row in entry["fusion"]["diagnostics"]:
            cause = report.row_cause(row, "checkpoint")
            if cause:
                derived[cause] += 1
    return {"scoring_mode": "checkpoint_judge",
            "checkpoint_binding": {"job_id": JOB, "attempt_id": ATTEMPT},
            "checkpoint_evidence": {"start_binding": START_BINDING,
                                    "groups": [{"start": "menu"}], "unknown_causes": derived}}


def variant_data(variant, task_id):
    if variant == "legacy":
        judge = [legacy_result("r1", "pass"), legacy_result("r2", "unknown")]
        metrics, spec_hash = {"scoring_mode": "legacy"}, None
    elif variant == "atomic":
        judge = [result("r1", diagnostic("r1.a1", "PASS", atomic=True)),
                 result("r2", diagnostic("r2.a1", "UNKNOWN", cause="unplannable_adapter_route", atomic=True))]
        metrics = {"scoring_mode": "scene_harness",
                   "scene_evidence": {"rubric_specification_sha256": "s" * 64}}
        spec_hash = "s" * 64
    elif variant == "checkpoint_fresh":
        judge = [result("r1", diagnostic("r1", "PASS")),
                 result("r2", diagnostic("r2", "UNKNOWN", cause="native_reach"))]
        metrics = {"scoring_mode": "checkpoint_judge",
                   "checkpoint_evidence": {"groups": [{"start": None}]}}
        spec_hash = None
    else:
        judge = [result("r1", diagnostic("r1", "UNKNOWN", cause="evidence", start="menu")),
                 result("r2", diagnostic("r2", "PASS", start="menu"))]
        metrics, spec_hash = bound_metrics(judge), None
    return published_task(judge, score=0.75, metrics=metrics, spec_hash=spec_hash)


def sample(variants=("legacy", "atomic", "checkpoint_fresh", "checkpoint_bound"), *, repeats=1):
    """A complete, internally consistent acceptance output for the requested variants."""
    rows, tasks = [], {}
    order = 0
    for repeat in range(1, repeats + 1):
        for variant in variants:
            order += 1
            task_id = f"t{order}"
            tasks[task_id] = variant_data(variant, task_id)
            rows.append({"order": order, "variant": variant, "repeat": repeat, "task_id": task_id,
                         "run_id": "run", "scoring_mode": MODES[variant],
                         "task_status": "completed", "error": None, "elapsed_s": 1.0})
    manifest = {
        "root": "game", "entry": "index.html", "repeats": repeats, "criteria": CRITERIA,
        "variants": list(variants), "judge_harness": "codex+gpt-6-astra",
        "progress_harness": "codex+gpt-6-astra",
        "rubric_specification_sha256": "s" * 64,
        "rubric_specification_harness": "codex+gpt-6-astra",
        "checkpoint_binding": {"job_id": JOB, "attempt_id": ATTEMPT},
        "checkpoint_binding_identity": {"job_id": JOB, "attempt_id": ATTEMPT, "entry": "index.html"},
        "expected_item_ids": {"atoms": ["r1.a1", "r2.a1"], "rubrics": ["r1", "r2"]},
        "unsupported_combinations": [{"name": "atomic_plugin", "legacy_label": "D1P1",
                                      "reason": "checkpoint_judge rejects rubric_specification; "
                                                "rubric_cp_v1 is incompatible"}],
    }
    return manifest, rows, tasks


def built(variants=("legacy", "atomic", "checkpoint_fresh", "checkpoint_bound"), **kwargs):
    manifest, rows, tasks = sample(variants, **kwargs)
    return report.build_report(manifest, rows, tasks, report_id="acc", source="test")


def legacy_items(**statuses):
    return {item_id: report.item_record(item_id, item_id, [], "legacy", status)
            for item_id, status in statuses.items()}


# ---------------------------------------------------------------- the report never re-scores

def test_report_does_not_import_the_scoring_stack():
    imported = set()
    for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imported.add(node.module)
    assert imported == {"__future__", "argparse", "json", "pathlib", "statistics", "sys", "time",
                        "httpx", "app.config", "app.services.evidence_contract"}
    assert not [name for name in imported if name in {
        "app.services.scoring", "app.services.scene_harness", "app.services.atomic_scene",
    }]


def test_published_scores_are_reported_verbatim():
    manifest, rows, tasks = sample(("checkpoint_fresh",))
    tasks["t1"]["runs"][0]["score"] = 0.42  # a PASS/UNKNOWN mix a re-score could not produce
    document = report.build_report(manifest, rows, tasks, report_id="acc", source="test")
    assert document["runs"][0]["score"] == 0.42
    assert document["variants"][0]["score_mean"] == 0.42
    assert document["items"]["1"]["r1"]["status"] == "PASS"


def test_verdict_reads_the_published_scene_status():
    assert report.verdict({"fusion": {"scene_status": "SPEC_UNAVAILABLE"}}) == "SPEC_UNAVAILABLE"
    assert report.verdict({"fusion": {"scene_status": "EVALUATION_BLOCKED"}}) == "EVALUATION_BLOCKED"
    assert report.verdict({"fusion": {"scene_status": "UNDISCOVER"}}) == "UNKNOWN"
    assert report.verdict({"status": "pass"}) == "PASS"
    assert report.verdict({"status": "fail"}) == "FAIL"
    assert report.verdict({"status": "unknown"}) == "UNKNOWN"
    assert report.verdict({}) == "UNKNOWN"


def test_combine_follows_the_published_precedence():
    assert report.combine(["PASS", "FAIL", "UNKNOWN"]) == "FAIL"
    assert report.combine(["PASS", "EVALUATION_BLOCKED", "UNKNOWN"]) == "EVALUATION_BLOCKED"
    assert report.combine(["PASS", "SPEC_UNAVAILABLE", "UNKNOWN"]) == "UNKNOWN"
    assert report.combine(["PASS", "SPEC_UNAVAILABLE"]) == "SPEC_UNAVAILABLE"
    assert report.combine(["PASS", "PASS"]) == "PASS"
    assert report.combine([]) == "UNKNOWN"


# ---------------------------------------------------------------- UNKNOWN causes

def test_checkpoint_causes_come_from_its_own_axis():
    assert report.row_cause({"status": "UNKNOWN", "unknown_cause": "plugin"}, "checkpoint") == "plugin"
    assert report.row_cause({"status": "UNKNOWN", "unknown_cause": "test_design"}, "checkpoint") == "test_design"
    # An unpublished cause is not invented or borrowed from the other vocabulary.
    assert report.row_cause({"status": "UNKNOWN", "unknown_cause": "unplannable_adapter_route"},
                            "checkpoint") == "evidence"
    assert report.row_cause({"status": "UNKNOWN"}, "checkpoint") == "evidence"
    assert report.row_cause({"status": "PASS", "unknown_cause": "plugin"}, "checkpoint") is None


def test_atomic_causes_are_derived_from_its_own_vocabulary():
    assert report.row_cause({"status": "UNKNOWN", "unknown_reason": "unresolved_specification"},
                            "scene") == "specification"
    assert report.row_cause({"status": "UNKNOWN", "unknown_reason": "unplannable_adapter_route"},
                            "scene") == "native_reach"
    assert report.row_cause({"status": "UNKNOWN", "unknown_reason": "unknown_prerequisite"},
                            "scene") == "prerequisite"
    assert report.row_cause({"status": "UNKNOWN", "unknown_reason": "something_new"}, "scene") == "evidence"
    assert report.row_cause({"status": "UNKNOWN", "unknown_cause": "plugin"}, "scene") == "evidence"


def test_atomic_report_counts_capacity_separately_from_infeasible_routes():
    manifest, rows, tasks = sample(("atomic",))
    tasks["t1"]["runs"][0]["judge_results"][0] = result(
        "r1", diagnostic("r1.a1", "UNKNOWN", cause="unplannable_capacity", atomic=True))
    document = report.build_report(manifest, rows, tasks, report_id="atomic", source="test")
    items = document["items"]["1"]
    assert items["r1.a1"]["unknown_causes"] == ["test_design"]
    assert items["r2.a1"]["unknown_causes"] == ["native_reach"]
    counts = document["runs"][0]["coverage"]["unknown_by_cause"]
    assert counts["test_design"] == counts["native_reach"] == 1


def test_legacy_rows_publish_no_cause_axis():
    items = legacy_items(r1="PASS", r2="UNKNOWN")
    assert items["r2"]["status"] == "UNKNOWN"
    assert items["r2"]["unknown_causes"] == [] and items["r2"]["primary_cause"] is None


def test_each_family_keeps_its_cause_vocabulary_apart():
    atomic = report.run_items({"judge_results": [
        result("r1", diagnostic("r1.a1", "UNKNOWN", cause="unplannable_adapter_route", atomic=True))]},
        "atomic")
    checkpoint = report.run_items({"judge_results": [
        result("r1", diagnostic("r1", "UNKNOWN", cause="native_reach"))]}, "checkpoint_fresh")
    assert atomic["r1.a1"]["unknown_causes"] == ["native_reach"]
    assert checkpoint["r1"]["unknown_causes"] == ["native_reach"]
    # Same spelling, different axis: the report counts each one inside its own family.
    assert report.FAMILIES["atomic"] != report.FAMILIES["checkpoint_fresh"]


def test_atomic_items_are_the_atoms_and_checkpoint_items_are_the_parents():
    atomic = report.run_items({"judge_results": [
        result("r1", diagnostic("r1.a1", "PASS", atomic=True),
               diagnostic("r1.a2", "UNKNOWN", cause="unknown_prerequisite", atomic=True))]}, "atomic")
    assert sorted(atomic) == ["r1.a1", "r1.a2"]
    assert atomic["r1.a2"]["primary_cause"] == "prerequisite"
    checkpoint = report.run_items({"judge_results": [
        result("r1", diagnostic("r1", "PASS"))]}, "checkpoint_fresh")
    assert sorted(checkpoint) == ["r1"]


def atomic_plugin_sample():
    manifest, rows, tasks = sample(("atomic",))
    manifest["variants"] = ["atomic", "atomic_plugin"]
    manifest["unsupported_combinations"] = []
    policies = [{"atom_id": "r1.a1", "case_id": "default", "requires_native_transition": True},
                {"atom_id": "r2.a1", "case_id": "default", "allowed_controls": ["near-target"]}]
    manifest["atomic_case_policies"] = policies
    manifest["atomic_case_policies_sha256"] = "p" * 64
    manifest["checkpoint_binding_identity"]["plugin_id"] = "plugin-version"
    judge = [result("r1", {**diagnostic("r1.a1/default", "PASS", atomic=True), "atom_id": "r1.a1",
                           "case_id": "default", "evidence_refs": [{"event": 3}]}),
             result("r2", {**diagnostic("r2.a1/default", "PASS", atomic=True), "atom_id": "r2.a1",
                           "case_id": "default", "evidence_refs": [{"event": 5}]})]
    plugin = {**START_BINDING, "plugin_id": "plugin-version", "policies_sha256": "p" * 64,
              "specification_sha256": "s" * 64,
              "case_starts": [{"atom_id": "r1.a1", "case_id": "default", "start": None},
                              {"atom_id": "r2.a1", "case_id": "default", "start": "near-target"}],
              "captured_scenes": [{"scenario_id": "s1", "start": None, "invoked": False},
                                  {"scenario_id": "s2", "start": "near-target", "invoked": True}]}
    metrics = {"scoring_mode": "scene_harness", "checkpoint_binding": {
        "job_id": JOB, "attempt_id": ATTEMPT, "case_policies": policies},
        "scene_evidence": {"rubric_specification_sha256": "s" * 64, "atomic_plugin": plugin}}
    tasks["t2"] = published_task(judge, score=0.42, metrics=metrics, spec_hash="s" * 64)
    rows.append({**rows[0], "order": 2, "variant": "atomic_plugin", "task_id": "t2"})
    return manifest, rows, tasks


def test_atomic_plugin_reports_original_atoms_cases_and_real_binding():
    manifest, rows, tasks = atomic_plugin_sample()
    document = report.build_report(manifest, rows, tasks, report_id="atomic", source="test")
    assert document["families"] == {"scene": ["atomic", "atomic_plugin"]}
    assert document["comparable_within"] == {"scene": ["atomic", "atomic_plugin"]}
    bound = document["runs"][1]
    assert bound["score"] == 0.42 and bound["binding_id"] == "b1" and bound["binding_applied"]
    assert bound["starts"] == [None, "near-target"] and not bound["integrity_problems"]
    assert bound["coverage"]["items_judged"] == 2
    item = document["items"]["2"]["r2.a1"]
    assert item["cases"][0]["evidence_refs"] == [{"event": 5}]
    assert item["selected_case_starts"] == [{"case_id": "default", "start": "near-target"}]
    assert document["atomic_plugin_effect"]["moved"] == 1
    assert document["plugin_effect"] == {"available": False}
    text = report.render_markdown(document)
    assert "Atomic plugin (frozen atom cases)" in text and "Invoked scenes" in text
    assert "does not prove a jump ran or a rubric passed" in text


def test_atomic_plugin_reports_missing_or_wrong_policies_and_binding():
    manifest, rows, tasks = atomic_plugin_sample()
    metrics = tasks["t2"]["runs"][0]["metrics"]
    metrics["scene_evidence"]["atomic_plugin"]["policies_sha256"] = "wrong"
    metrics["checkpoint_binding"]["case_policies"] = []
    document = report.build_report(manifest, rows, tasks, report_id="atomic", source="test")
    problems = document["runs"][1]["integrity_problems"]
    assert any("policy" in p or "policies" in p for p in problems)
    metrics["scene_evidence"].pop("atomic_plugin")
    document = report.build_report(manifest, rows, tasks, report_id="atomic", source="test")
    assert "the bound run published no start binding" in document["runs"][1]["integrity_problems"]


def test_atomic_plugin_keeps_multiple_case_grades_in_one_atom():
    rows = [{"id": "a/case-1", "atom_id": "a", "case_id": "case-1", "status": "PASS"},
            {"id": "a/case-2", "atom_id": "a", "case_id": "case-2", "status": "UNKNOWN",
             "unknown_reason": "unknown_prerequisite"}]
    items = report.run_items({"judge_results": [result("r1", *rows)]}, "atomic_plugin")
    assert list(items) == ["a"] and items["a"]["status"] == "UNKNOWN"
    assert items["a"]["cases"] == rows


# ---------------------------------------------------------------- coverage

def test_coverage_counts_items_parents_and_weight():
    counts = report.coverage(legacy_items(r1="PASS", r2="UNKNOWN"), {"r1", "r2"},
                             {"r1": 3.0, "r2": 1.0})
    assert (counts["items_total"], counts["items_judged"], counts["item_coverage"]) == (2, 1, 0.5)
    assert (counts["parents_total"], counts["parents_judged"], counts["parent_coverage"]) == (2, 1, 0.5)
    assert (counts["weight_judged"], counts["weight_coverage"]) == (3.0, 0.75)


def test_coverage_separates_spec_unavailable_and_blocked_adapters():
    counts = report.coverage(legacy_items(r1="PASS", r2="SPEC_UNAVAILABLE", r3="EVALUATION_BLOCKED"),
                             {"r1", "r2", "r3"}, {"r1": 3.0, "r2": 1.0, "r3": 4.0})
    assert counts["spec_unavailable_weight"] == 1 / 8
    assert counts["blocked_adapter"] == 1
    assert all(value == 0 for value in counts["unknown_by_cause"].values())


def test_atomic_coverage_keeps_withheld_weight_and_counts_unpublished_parent_without_atoms():
    manifest, rows, tasks = sample(("atomic",))
    blocked = result("r1", diagnostic("r1.a1", "PASS", atomic=True),
                     diagnostic("r1.a1", "BLOCKED_ADAPTER", atomic=True))
    blocked["evidence_type"] = "adapter_withheld"
    missing = result("r2")
    missing["evidence_type"] = "spec_unavailable"
    tasks["t1"]["runs"][0]["judge_results"] = [blocked, missing]
    document = report.build_report(manifest, rows, tasks, report_id="atomic", source="test")
    counts = document["runs"][0]["coverage"]
    assert counts["spec_unavailable_weight"] == 1 / 4
    assert counts["blocked_adapter"] == 1
    assert counts["parents_judged"] == counts["items_judged"] == 0


def test_coverage_counts_unknowns_by_primary_cause():
    items = {"r1": report.item_record("r1", "r1", [], "legacy", "PASS"),
             "r2": report.item_record("r2", "r2", [{"id": "r2", "status": "UNKNOWN",
                                                    "unknown_cause": "native_reach"}], "checkpoint"),
             "r3": report.item_record("r3", "r3", [{"id": "r3", "status": "UNKNOWN",
                                                    "unknown_cause": "native_reach"}], "checkpoint")}
    counts = report.coverage(items, {"r1", "r2", "r3"}, {"r1": 1.0, "r2": 1.0, "r3": 1.0})
    assert counts["unknown_by_cause"]["native_reach"] == 2
    assert sum(counts["unknown_by_cause"].values()) == 2
    assert counts["blocked_adapter"] == 0


def test_coverage_lists_missing_and_unexpected_items():
    counts = report.coverage(legacy_items(r1="PASS", r2="PASS"), {"r1", "r9"},
                             {"r1": 1.0, "r9": 1.0})
    assert counts["missing_items"] == ["r9"]
    assert counts["unexpected_items"] == ["r2"]
    assert counts["items_total"] == 2 and counts["items_judged"] == 1


def test_the_expected_item_set_is_chosen_per_variant():
    manifest, rows, tasks = sample(("legacy", "atomic"))
    manifest["expected_item_ids"]["atoms"] = ["r1.a1", "r2.a1", "r3.a1"]
    document = report.build_report(manifest, rows, tasks, report_id="acc", source="test")
    by_variant = {variant["variant"]: variant["coverage"] for variant in document["runs"]}
    assert by_variant["atomic"]["items_total"] == 3 and by_variant["atomic"]["missing_items"] == ["r3.a1"]
    assert by_variant["legacy"]["items_total"] == 2 and by_variant["legacy"]["missing_items"] == []


# ---------------------------------------------------------------- stability

def test_flip_rate_counts_items_whose_verdict_changed():
    steady = report.stability([{"repeat": 1, "score": 1.0, "items": legacy_items(r1="PASS", r2="PASS")},
                               {"repeat": 2, "score": 0.5, "items": legacy_items(r1="PASS", r2="FAIL")}],
                              {"r1", "r2"})
    assert steady["runs"] == 2 and steady["common"] == 2
    assert steady["flipped"] == [{"id": "r2", "statuses": ["PASS", "FAIL"]}]
    assert steady["flip_rate"] == 0.5
    assert steady["judged_equal"] is True and steady["judged_jaccard"] == 1.0
    assert steady["scores"] == [1.0, 0.5] and steady["score_spread"] == 0.5


def test_stability_reports_differing_sets_and_cause_changes():
    first = legacy_items(r1="PASS", r2="UNKNOWN")
    second = legacy_items(r1="PASS", r3="UNKNOWN")
    steady = report.stability([{"repeat": 1, "score": None, "items": first},
                               {"repeat": 2, "score": None, "items": second}], {"r1", "r2"})
    assert steady["attempted_equal"] is False
    assert steady["differing_ids"] == ["r2", "r3"]
    assert steady["matches_expected"] is False
    assert steady["common"] == 1 and steady["flip_rate"] == 0.0  # the only shared item agreed
    assert steady["score_spread"] is None

    reach = report.item_record("r2", "r2", [{"id": "r2", "status": "UNKNOWN",
                                             "unknown_cause": "native_reach"}], "checkpoint")
    evidence = report.item_record("r2", "r2", [{"id": "r2", "status": "UNKNOWN",
                                                "unknown_cause": "evidence"}], "checkpoint")
    steady = report.stability([{"repeat": 1, "score": None, "items": {"r2": reach}},
                               {"repeat": 2, "score": None, "items": {"r2": evidence}}], {"r2"})
    assert steady["cause_changes"] == [{"id": "r2", "causes": ["native_reach", "evidence"]}]
    assert steady["flip_rate"] == 0.0  # both UNKNOWN: the cause moved, the verdict did not


def test_one_run_reports_no_flip_rate_and_no_spread():
    steady = report.stability([{"repeat": 1, "score": 0.5, "items": legacy_items(r1="PASS")}],
                              {"r1"})
    assert steady["flip_rate"] is None and steady["score_spread"] is None
    assert steady["matches_expected"] is True
    assert report.stability([], {"r1"})["runs"] == 0


def test_repeats_are_compared_inside_one_variant_only():
    document = built(repeats=2)
    for variant in document["variants"]:
        assert variant["stability"]["repeats"] == [1, 2]
        assert variant["stability"]["runs"] == 2


# ---------------------------------------------------------------- plugin-start effect

def stub(items, *, binding_id=None, binding_applied=False):
    return {"items": items, "binding_id": binding_id, "binding_applied": binding_applied}


def test_plugin_effect_counts_moved_still_and_regressed():
    fresh = stub({"a": report.item_record("a", "a", [{"id": "a", "status": "UNKNOWN",
                                                      "unknown_cause": "native_reach"}], "checkpoint"),
                  "b": report.item_record("b", "b", [{"id": "b", "status": "UNKNOWN",
                                                      "unknown_cause": "native_reach"}], "checkpoint"),
                  "c": report.item_record("c", "c", [], "legacy", "PASS")})
    bound = stub({"a": report.item_record("a", "a", [{"id": "a", "status": "PASS", "start": "menu"}],
                                          "checkpoint"),
                  "b": report.item_record("b", "b", [{"id": "b", "status": "UNKNOWN",
                                                      "unknown_cause": "native_reach", "start": "menu"}],
                                          "checkpoint"),
                  "c": report.item_record("c", "c", [{"id": "c", "status": "UNKNOWN",
                                                      "unknown_cause": "evidence", "start": "menu"}],
                                          "checkpoint")},
                 binding_id="b1", binding_applied=True)
    effect = report.plugin_effect([fresh], [bound])
    assert effect["available"] is True
    assert (effect["moved"], effect["still_unknown"], effect["regressed"]) == (1, 1, 1)
    assert effect["binding_consistent"] is True
    assert [(row["id"], row["moved"]) for row in effect["rows"]] == [("a", True), ("b", False)]
    assert effect["rows"][0]["start"] == "menu"


def test_plugin_effect_reports_unbound_items_loaded_fresh():
    bound = stub({"a": report.item_record("a", "a", [{"id": "a", "status": "PASS", "start": "menu"}],
                                          "checkpoint"),
                  "b": report.item_record("b", "b", [], "legacy", "PASS"),
                  "c": report.item_record("c", "c", [], "legacy", "UNKNOWN")},
                 binding_id="b1", binding_applied=True)
    effect = report.plugin_effect([stub({})], [bound])
    assert effect["unbound_items"] == 2
    assert effect["unbound_items_judged"] == 0.5
    assert "从头加载" in report.start_text([None])


def test_plugin_effect_requires_both_checkpoint_variants():
    assert report.plugin_effect([stub({})], [])["available"] is False
    document = built(("checkpoint_fresh",))
    assert document["plugin_effect"] == {"available": False}


def test_inconsistent_bindings_are_not_called_consistent():
    bound_a = stub({}, binding_id="b1", binding_applied=True)
    bound_b = stub({}, binding_id="b2", binding_applied=True)
    assert report.plugin_effect([stub({"a": report.item_record("a", "a", [], "legacy", "PASS")})],
                                [bound_a, bound_b])["binding_consistent"] is False


# ---------------------------------------------------------------- integrity

def test_scoring_mode_mismatch_is_an_integrity_problem():
    manifest, rows, tasks = sample(("legacy",))
    problems, _ = report.integrity(rows[0], tasks["t1"], manifest, {"scoring_mode": "scene_harness"})
    assert any("scoring_mode" in problem for problem in problems)


def test_atomic_run_must_publish_the_frozen_specification():
    manifest, rows, tasks = sample(("atomic",))
    problems, _ = report.integrity(rows[0], tasks["t1"], manifest,
                                   {"scoring_mode": "scene_harness",
                                    "scene_evidence": {"rubric_specification_sha256": "s" * 64}})
    assert problems == []
    wrong = {**tasks["t1"], "rubric_specification_sha256": "x" * 64}
    problems, _ = report.integrity(rows[0], wrong, manifest,
                                   {"scoring_mode": "scene_harness",
                                    "scene_evidence": {"rubric_specification_sha256": "s" * 64}})
    assert any("specification hash" in problem for problem in problems)
    problems, _ = report.integrity(rows[0], tasks["t1"], manifest,
                                   {"scoring_mode": "scene_harness", "scene_evidence": {}})
    assert any("scene evidence" in problem for problem in problems)


def test_a_rubric_level_variant_may_not_freeze_a_specification():
    manifest, rows, tasks = sample(("checkpoint_fresh",))
    wrong = {**tasks["t1"], "rubric_specification_sha256": "x" * 64}
    problems, _ = report.integrity(rows[0], wrong, manifest, {"scoring_mode": "checkpoint_judge"})
    assert any("frozen specification" in problem for problem in problems)


def test_bound_run_binding_must_match_the_plan():
    manifest, rows, tasks = sample(("checkpoint_bound",))
    metrics = tasks["t1"]["runs"][0]["metrics"]
    assert report.integrity(rows[0], tasks["t1"], manifest, metrics) == ([], [])
    for key, value, expected in (("job_id", "another-job", "job"),
                                 ("attempt_id", "attempt-9", "attempt")):
        changed = {**metrics, "checkpoint_binding": {**metrics["checkpoint_binding"], key: value}}
        problems, _ = report.integrity(rows[0], tasks["t1"], manifest, changed)
        assert any(expected in problem for problem in problems)
    without_binding = {key: value for key, value in metrics.items() if key != "checkpoint_binding"}
    problems, _ = report.integrity(rows[0], tasks["t1"], manifest, without_binding)
    assert any("binding" in problem for problem in problems)


def test_bound_run_must_publish_the_start_binding_it_was_given():
    manifest, rows, tasks = sample(("checkpoint_bound",))
    metrics = tasks["t1"]["runs"][0]["metrics"]
    without = {**metrics, "checkpoint_evidence": {"groups": [{"start": "menu"}]}}
    problems, _ = report.integrity(rows[0], tasks["t1"], manifest, without)
    assert any("no start binding" in problem for problem in problems)
    wrong = {**metrics, "checkpoint_evidence": {**metrics["checkpoint_evidence"],
                                                "start_binding": {**START_BINDING, "plugin_job": "x"}}}
    problems, _ = report.integrity(rows[0], tasks["t1"], manifest, wrong)
    assert any("plugin_job" in problem for problem in problems)


def test_bound_run_unknown_tally_must_agree_with_its_own_diagnostics():
    manifest, rows, tasks = sample(("checkpoint_bound",))
    metrics = tasks["t1"]["runs"][0]["metrics"]
    tally = metrics["checkpoint_evidence"]["unknown_causes"]
    assert tally["evidence"] == 1
    wrong = {**metrics, "checkpoint_evidence": {**metrics["checkpoint_evidence"],
                                                "unknown_causes": {**tally, "native_reach": 4}}}
    problems, _ = report.integrity(rows[0], tasks["t1"], manifest, wrong)
    assert any("unknown_causes" in problem for problem in problems)


def test_an_unbound_variant_may_not_record_a_binding():
    manifest, rows, tasks = sample(("checkpoint_fresh",))
    metrics = {"scoring_mode": "checkpoint_judge",
               "checkpoint_binding": {"job_id": JOB, "attempt_id": ATTEMPT}}
    problems, _ = report.integrity(rows[0], tasks["t1"], manifest, metrics)
    assert any("unbound variant" in problem for problem in problems)


def test_legacy_carrying_scene_evidence_is_only_noted():
    manifest, rows, tasks = sample(("legacy",))
    metrics = {"scoring_mode": "legacy", "scene_evidence": {"rubric_specification_sha256": "s" * 64}}
    problems, notes = report.integrity(rows[0], tasks["t1"], manifest, metrics)
    assert problems == [] and any("scene_evidence" in note for note in notes)


def test_integrity_problems_fail_the_report():
    manifest, rows, tasks = sample()
    tasks["t1"]["runs"][0]["metrics"] = {"scoring_mode": "scene_harness"}
    document = report.build_report(manifest, rows, tasks, report_id="acc", source="test")
    assert document["completion"]["integrity_problems"] >= 1
    legacy = next(variant for variant in document["variants"] if variant["variant"] == "legacy")
    assert any("scoring_mode" in problem["problem"] for problem in legacy["integrity_problems"])
    # A problem stays inside the variant that produced it.
    assert all(not variant["integrity_problems"] for variant in document["variants"]
               if variant["variant"] != "legacy")


def test_an_unsubmitted_repeat_is_counted_against_its_own_variant():
    manifest, rows, tasks = sample(("legacy", "checkpoint_bound"), repeats=2)
    manifest["variants"] = ["legacy", "checkpoint_bound"]
    rows[1].pop("task_id")
    document = report.build_report(manifest, rows, tasks, report_id="acc", source="test")
    by_variant = {variant["variant"]: variant for variant in document["variants"]}
    assert (by_variant["legacy"]["planned"], by_variant["legacy"]["completed"]) == (2, 2)
    assert (by_variant["checkpoint_bound"]["planned"], by_variant["checkpoint_bound"]["completed"]) == (2, 1)
    assert by_variant["checkpoint_bound"]["stability"]["runs"] == 1
    assert by_variant["legacy"]["stability"]["runs"] == 2


# ---------------------------------------------------------------- exclusion and completion

def test_unsubmitted_and_incomplete_runs_are_excluded_from_every_denominator():
    assert report.exclusion({"error": None}, None) == "not submitted"
    assert report.exclusion({"task_id": "t", "polling_error": "timed out"}, None) == "timed out"
    failing = {"status": "completed", "runs": [{"id": "run", "status": "failed", "error": "crashed"}]}
    assert report.exclusion({"task_id": "t"}, failing) == "crashed"
    blocked = {"status": "unmeasurable", "runs": [{"id": "run", "status": "unmeasurable",
                                                   "metrics": {"evaluation_attempt": {"error": "quota"}}}]}
    assert report.exclusion({"task_id": "t"}, blocked) == "quota"
    done = {"status": "completed", "runs": [{"id": "run", "status": "completed"}]}
    assert report.exclusion({"task_id": "t"}, done) is None


def test_an_excluded_run_carries_no_denominator():
    manifest, rows, tasks = sample(("legacy",))
    tasks["t1"]["status"] = "failed"
    document = report.build_report(manifest, rows, tasks, report_id="acc", source="test")
    assert document["completed"] == 0 and document["excluded"] == 1
    assert document["runs"][0]["included"] is False
    assert document["runs"][0]["coverage"] is None
    assert document["variants"][0]["completed"] == 0
    assert document["variants"][0]["score_mean"] is None


def test_every_variant_must_complete_at_least_once():
    manifest, rows, tasks = sample()
    document = report.build_report(manifest, rows, tasks, report_id="acc", source="test")
    assert document["completion"]["every_variant_completed"] is True
    tasks["t4"]["status"] = "failed"  # checkpoint_bound
    document = report.build_report(manifest, rows, tasks, report_id="acc", source="test")
    assert document["completion"]["every_variant_completed"] is False


# ---------------------------------------------------------------- families stay apart

def test_report_keeps_trajectory_families_apart():
    document = built()
    assert document["families"] == {"legacy": ["legacy"], "scene": ["atomic"],
                                    "checkpoint": ["checkpoint_fresh", "checkpoint_bound"]}
    assert document["comparable_within"] == {"checkpoint": ["checkpoint_fresh", "checkpoint_bound"]}
    assert "overall_score" not in document and "ranking" not in document
    assert all("score_mean" in variant and "family" in variant for variant in document["variants"])


def test_variants_of_different_families_are_never_pooled():
    assert report.FAMILIES["atomic"] != report.FAMILIES["checkpoint_fresh"]
    assert report.FAMILIES["legacy"] != report.FAMILIES["atomic"]
    document = built(("legacy", "checkpoint_fresh"))
    assert document["comparable_within"] == {}
    text = report.render_markdown(document)
    assert "Comparable within: nothing." in text


# ---------------------------------------------------------------- rendered markdown

def test_rendered_report_has_the_six_sections_in_order():
    text = report.render_markdown(built())
    headings = ["## Unsupported combinations", "## 1. Run completion", "## 2. Integrity",
                "## 3. Stability", "## 4. Coverage", "## 5. Plugin-start effect",
                "## 6. Not directly comparable"]
    positions = [text.index(heading) for heading in headings]
    assert positions == sorted(positions)
    for variant in ("legacy", "atomic", "checkpoint_fresh", "checkpoint_bound"):
        assert f"### {variant}" in text


def test_rendered_report_declares_the_unsupported_combination():
    text = report.render_markdown(built())
    assert "**atomic_plugin** (`D1P1`)" in text
    assert "checkpoint_judge rejects rubric_specification" in text
    assert "refused rather than mapped onto another scoring mode" in text


def test_rendered_report_states_the_families_are_not_comparable():
    text = report.render_markdown(built())
    assert "different formulas" in text
    assert "Nothing here is a ranking" in text
    assert "Comparable within: checkpoint (checkpoint_fresh, checkpoint_bound)." in text
    assert "never re-scores" in text


def test_rendered_report_shows_exclusions_and_effect():
    manifest, rows, tasks = sample()
    tasks["t1"]["status"] = "failed"
    document = report.build_report(manifest, rows, tasks, report_id="acc", source="test")
    text = report.render_markdown(document)
    assert "Excluded runs:" in text and "task failed" in text
    assert "UNKNOWN(native_reach) items that became judged with a bound start: 1" in text
    assert "Items that regressed from judged to unjudged: 1" in text


def test_markdown_cells_cannot_break_the_table():
    assert report.cell("a | b\nc") == "a \\| b c"
    assert report.cell(None) == "—"
    assert report.pct(None) == "n/a" and report.number(None) == "n/a"
    assert report.pct(0.75) == "75.0%" and report.number(3.0) == "3"


# ---------------------------------------------------------------- io and exit status

def write(directory, manifest, rows, tasks):
    (directory / "tasks").mkdir(parents=True)
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (directory / "runs.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    for task_id, task in tasks.items():
        (directory / "tasks" / f"{task_id}.json").write_text(json.dumps(task), encoding="utf-8")
    return directory


def test_main_writes_the_report_and_fails_an_incomplete_run(tmp_path):
    manifest, rows, tasks = sample(("legacy", "checkpoint_fresh"))
    directory = write(tmp_path, manifest, rows, tasks)
    assert report.main(["--id", "acc", "--output", str(directory)]) == 0
    assert (directory / "report.md").is_file() and (directory / "report.json").is_file()
    assert "## 1. Run completion" in (directory / "report.md").read_text(encoding="utf-8")

    (directory / "tasks" / "t2.json").unlink()
    assert report.main(["--id", "acc", "--output", str(directory)]) == 1
    document = json.loads((directory / "report.json").read_text(encoding="utf-8"))
    assert document["completed"] == 1 and document["excluded"] == 1


def test_main_refuses_a_missing_output_directory(tmp_path, capsys):
    assert report.main(["--id", "acc", "--output", str(tmp_path / "absent")]) == 1
    assert "Cannot build report" in capsys.readouterr().err


def contract_sample():
    manifest, rows, tasks = sample(("atomic",))
    spec_sha256 = "b" * 64
    manifest.update(evidence_contract_version="evidence-contract/1", reasoning_effort="medium",
                    source_hashes={"index.html": "a" * 64}, evaluation_code_hashes={},
                    rubric_specification_sha256=spec_sha256)
    source_fingerprint = report.canonical_hash(manifest["source_hashes"])
    evidence = {
        "evidence_contract_version": "evidence-contract/1", "protocol_version": "rubric_cp_v1",
        "rubric_specification_sha256": spec_sha256, "spec_sha256": spec_sha256,
        "source_fingerprint_sha256": source_fingerprint,
        "judge_model": "gpt-6-astra", "judge_harness": manifest["judge_harness"],
        "reasoning_effort": "medium", "execution_status": "completed", "admission_status": "accepted",
        "plan_sha256": "c" * 64, "runtime_sha256": "d" * 64, "evaluator_code_sha256": "e" * 64,
        "evaluator_code_hashes": {}, "reviewed_at": "2026-11-04T00:00:00+00:00",
    }
    task = tasks["t1"]
    task["rubric_specification_sha256"] = spec_sha256
    for entry in task["runs"][0]["judge_results"]:
        for diagnostic in entry["fusion"]["diagnostics"]:
            diagnostic.update(status="PASS", unknown_reason=None)
            diagnostic["evidence_contract"] = {
                "contract_version": "evidence-contract/1", "protocol_version": "rubric_cp_v1",
                "evaluation_mode": "scene", "evidence_method": "native_scene",
                "evidence_protocol": "scene_harness/native_scene-v1",
                "judge_model": "gpt-6-astra", "judge_harness": manifest["judge_harness"],
                "reasoning_effort": "medium", "spec_sha256": spec_sha256,
                "source_sha256": source_fingerprint, "plan_sha256": "c" * 64,
                "runtime_sha256": "d" * 64,
                "evidence_refs": [{"kind": "state", "event_index": 1}],
                "observed_verdict": "PASS", "execution_status": "completed", "coverage": 1.0,
                "admission_status": "accepted", "unknown_reason": None,
                "evaluator_code_sha256": "e" * 64, "reviewed_at": "2026-11-04T00:00:00+00:00",
                "dimension": "LOGIC", "required_evidence": ["state"],
            }
            diagnostic["evidence_refs"] = diagnostic["evidence_contract"]["evidence_refs"]
    task["runs"][0]["metrics"]["scene_evidence"] = evidence
    return manifest, rows, tasks


def test_versioned_contract_passes_and_reports_evaluation_modes():
    manifest, rows, tasks = contract_sample()
    document = report.build_report(manifest, rows, tasks, report_id="acc", source="test")
    assert document["completion"]["integrity_problems"] == 0
    assert document["evaluation_modes"]["counts"] == {"scene": 2}
    assert document["evaluation_modes"]["ratios"] == {"scene": 1.0}
    text = report.render_markdown(document)
    assert "scene=100.0% (2)" in text


@pytest.mark.parametrize("harness_prefix,expected_model,transport", [
    ("deepseek-api", "deepseek-flash", "deepseek-openai-chat"),
    ("stepfun-api", "step-5-preview", "stepfun-openai-chat"),
])
@pytest.mark.parametrize("hard_timeout", [False, True])
@pytest.mark.parametrize("model_matches", [False, True])
def test_api_contract_binds_model_instead_of_transport(
        harness_prefix, expected_model, transport, hard_timeout, model_matches):
    manifest, rows, tasks = contract_sample()
    manifest["judge_harness"] = f"{harness_prefix}+{expected_model}"
    actual_model = expected_model if model_matches else "wrong-model"
    task = tasks["t1"]
    task["runs"][0]["metrics"]["scene_evidence"].update(
        judge_harness=manifest["judge_harness"], judge_model=actual_model,
        judge_transport=transport + ("-hard-timeout" if hard_timeout else ""))
    for entry in task["runs"][0]["judge_results"]:
        for diagnostic in entry["fusion"]["diagnostics"]:
            diagnostic["evidence_contract"].update(
                judge_harness=manifest["judge_harness"], judge_model=actual_model)
    document = report.build_report(manifest, rows, tasks, report_id="acc", source="test")
    problems = [item["problem"] for variant in document["variants"]
                for item in variant["integrity_problems"]]
    if model_matches:
        assert document["completion"]["integrity_problems"] == 0
    else:
        assert any("differs from harness model" in problem for problem in problems)


@pytest.mark.parametrize("mutation,expected", [
    ("missing_admission", "missing fields"),
    ("diagnostic", "non-accepted"),
    ("model", "judge_harness"),
    ("model_value", "judge_model"),
    ("visual", "visual/audio"),
    ("low_coverage", "below 0.60"),
    ("source", "source fingerprint"),
])
def test_contract_gate_rejects_invalid_protocol_evidence(mutation, expected):
    manifest, rows, tasks = contract_sample()
    task = tasks["t1"]
    evidence = task["runs"][0]["metrics"]["scene_evidence"]
    diagnostics = task["runs"][0]["judge_results"][0]["fusion"]["diagnostics"]
    if mutation == "missing_admission":
        diagnostics[0]["evidence_contract"].pop("admission_status")
    elif mutation == "diagnostic":
        diagnostics[0]["evidence_contract"]["admission_status"] = "diagnostic"
    elif mutation == "model":
        evidence["judge_harness"] = "wrong-harness"
    elif mutation == "model_value":
        evidence["judge_model"] = "wrong-model"
    elif mutation == "visual":
        diagnostics[0]["evidence_contract"].update(
            evaluation_mode="code", evidence_method="static_source",
            dimension="VISUAL", required_evidence=["image"])
    elif mutation == "low_coverage":
        diagnostic = task["runs"][0]["judge_results"][1]["fusion"]["diagnostics"][0]
        diagnostic.update(status="UNKNOWN", unknown_reason="insufficient_evidence", evidence_refs=[])
        diagnostic["evidence_contract"].update(
            observed_verdict="UNKNOWN", coverage=0.0, unknown_reason="insufficient_evidence")
    elif mutation == "source":
        evidence["source_fingerprint_sha256"] = "0" * 64
    document = report.build_report(manifest, rows, tasks, report_id="acc", source="test")
    problems = [item["problem"] for variant in document["variants"] for item in variant["integrity_problems"]]
    assert any(expected in problem for problem in problems)
    assert document["completion"]["integrity_problems"] > 0


def test_legacy_report_without_contract_version_stays_read_only_compatible():
    document = built(("atomic",))
    assert document["completion"]["integrity_problems"] == 0
    assert document["evaluation_modes"]["counts"] == {"unreported": 2}
    assert "unreported=100.0% (2)" in report.render_markdown(document)

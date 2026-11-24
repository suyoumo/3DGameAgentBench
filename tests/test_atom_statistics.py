"""Atom-level counts beside the parent score: a report field and an offline recount of old reports."""
import json

import pytest

from app.services.score_statistics import atom_statistics, judge_diagnostics
from app.services.trajectory_eval import summarize
from scripts.hardbench_atom_pass_rate import main as report_main, report_rows


def case(atom, status, **extra):
    return {"atom_id": atom, "case_id": "default", "status": status, **extra}


def parent(weight, *cases):
    return {"weight": weight, "diagnostics": list(cases)}


def test_parents_stay_all_or_nothing_and_their_atoms_are_still_counted():
    # The case the reviewers raised: atoms that passed inside a parent that did not.
    counts = atom_statistics([parent(1, case("a1", "PASS"), case("a2", "PASS"), case("a3", "FAIL"))])
    assert counts["own_evidence"] == {"PASS": 2, "FAIL": 1, "BLOCKED_ADAPTER": 0, "UNKNOWN": 0}
    assert counts["total"] == 3 and counts["parents"] == 1
    assert counts["pass_rate_all"] == pytest.approx(2 / 3)
    assert counts["pass_rate_decisive"] == pytest.approx(2 / 3)
    assert counts["parent_weighted_pass_rate"] == pytest.approx(2 / 3)


def test_an_unmet_prerequisite_excludes_a_score_effect_but_not_the_atoms_own_evidence():
    counts = atom_statistics([parent(1, case("a1", "PASS", score_status="UNKNOWN"))])
    assert counts["own_evidence"]["PASS"] == 1
    assert counts["after_prerequisites"]["UNKNOWN"] == 1
    # Two atoms with the same own verdict but different prerequisites are counted apart.
    both = atom_statistics([parent(1, case("a1", "PASS"), case("a2", "PASS", score_status="UNKNOWN"))])
    assert both["own_evidence"]["PASS"] == 2 and both["after_prerequisites"] == {
        "PASS": 1, "FAIL": 0, "BLOCKED_ADAPTER": 0, "UNKNOWN": 1}


def test_a_withheld_atom_is_an_evaluator_error_and_an_unresolved_requirement_is_not_an_atom():
    counts = atom_statistics([parent(1, case("a1", "PASS"), case("a2", "BLOCKED_ADAPTER", cause="evaluator_error"),
                                     {"atom_id": None, "status": "UNKNOWN",
                                      "unknown_reason": "unresolved_specification"})])
    assert counts["total"] == 2 and counts["withheld_rate"] == pytest.approx(.5)
    assert counts["unresolved_requirements"] == 1
    assert "unresolved_specification" not in counts["unknown_reasons"]


def test_unknown_atoms_are_counted_by_reason_including_repeat_disagreement():
    counts = atom_statistics([parent(1, case("a1", "UNKNOWN", unknown_reason="repeat_disagreement"),
                                     case("a2", "UNKNOWN", unknown_reason="missing_judgment"),
                                     case("a3", "UNKNOWN"))])
    assert counts["own_evidence"]["UNKNOWN"] == 3
    assert counts["unknown_reasons"] == {"repeat_disagreement": 1, "missing_judgment": 1, "unspecified": 1}
    assert counts["pass_rate_decisive"] is None          # nothing decisive: no rate rather than 0 %


def test_an_atom_passed_by_either_of_two_independent_judgments_is_reported_beside_the_consensus():
    passed = [{"verdict": "PASS", "judgment_completed": True}, {"verdict": "PASS", "judgment_completed": True}]
    split = [{"verdict": "PASS", "judgment_completed": True}, {"verdict": "FAIL", "judgment_completed": True}]
    counts = atom_statistics([parent(1, case("a1", "PASS", repeat_judgments=passed),
                                     case("a2", "UNKNOWN", unknown_reason="repeat_disagreement",
                                          repeat_judgments=split))])
    # Consensus score unchanged; the diagnostic says one of the two atoms was ever passed.
    assert counts["own_evidence"] == {"PASS": 1, "FAIL": 0, "BLOCKED_ADAPTER": 0, "UNKNOWN": 1}
    assert counts["any_repeat_pass"] == {"atoms": 2, "of": 2}
    assert atom_statistics([parent(1, case("a1", "PASS"))])["any_repeat_pass"] is None


def test_weights_and_empty_input_never_divide_by_zero():
    counts = atom_statistics([parent(3, case("a1", "PASS")), parent(1, case("b1", "FAIL"))])
    assert counts["parent_weighted_pass_rate"] == pytest.approx(3 / 4)
    empty = atom_statistics([])
    assert (empty["total"], empty["parents"], empty["pass_rate_all"]) == (0, 0, None)
    assert atom_statistics([parent(1)])["total"] == 0


def rubric_rounds_run():
    """One rubric checkpoint whose two parents hold four atoms in total."""
    criteria = [{"id": "a", "description": "A", "weight": 3}, {"id": "b", "description": "B", "weight": 1}]
    diagnostics = {"a": [case("a1", "PASS"), case("a2", "FAIL")],
                   "b": [case("b1", "PASS"), case("b2", "PASS")]}
    return [{"scoring_protocol": "rubric_cp_v1", "round": 1, "checkpoint": 1, "entry": "cp1/index.html",
             "criteria": criteria, "final_checkpoint": 1, "task_status": "completed",
             "run": {"status": "completed", "score": 1, "id": "run",
                     "judge_results": [{"criterion_id": cid, "passed": cid == "b", "evidence_type": "scene_harness",
                                        "diagnostics": diagnostics[cid], "judgments_completed": True}
                                       for cid in ("a", "b")]}}]


def test_the_summary_carries_the_atom_counts_of_the_last_evaluated_checkpoint():
    result = summarize(rubric_rounds_run())
    # The parent score is unchanged by the atom view: parent a fails, parent b passes.
    assert result["final"] == pytest.approx(1 / 4)
    counts = result["atom_statistics"]
    assert counts["total"] == 4 and counts["own_evidence"]["PASS"] == 3
    assert counts["pass_rate_all"] == pytest.approx(3 / 4)
    assert counts["score_use"] == "diagnostic"
    assert result["rounds"][0]["atom_statistics"] == counts


def write_report(path, *, judge_results):
    document = {"rounds": [{"task_id": "T001", "checkpoint": 1, "criteria": [{"id": "a", "weight": 1}],
                            "task_status": "completed",
                            "run": {"status": "completed", "judge_results": judge_results}}],
                "summary": {"evaluation_policy": {"name": "default"}, "complete": True}}
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_the_offline_report_recounts_saved_reports_without_running_anything(tmp_path, capsys):
    report = write_report(tmp_path / "hb5-T001-abc.json", judge_results=[
        {"criterion_id": "a", "passed": False, "evidence_type": "scene_harness",
         "diagnostics": [case("a1", "PASS"), case("a2", "PASS"), case("a3", "FAIL")]},
        {"criterion_id": "a", "passed": True, "evidence_type": "unknown", "diagnostics": []}])
    rows = report_rows(report)
    assert len(rows) == 1 and rows[0]["task"] == "T001" and rows[0]["policy"] == "default"
    assert rows[0]["own_evidence"]["PASS"] == 2 and rows[0]["parents_passed"] == 0
    out = tmp_path / "rows.json"
    assert report_main.__name__ == "main"
    import sys
    argv = sys.argv
    try:
        sys.argv = ["hardbench_atom_pass_rate.py", str(report), "--json", str(out)]
        report_main()
    finally:
        sys.argv = argv
    printed = capsys.readouterr().out
    assert "hb5-T001-abc.json" in printed and "pass/all" in printed
    assert json.loads(out.read_text())[0]["own_evidence"]["PASS"] == 2


def test_a_report_without_evaluated_checkpoints_is_reported_as_empty(tmp_path):
    report = tmp_path / "empty.json"
    report.write_text(json.dumps({"rounds": [{"checkpoint": 1, "criteria": [], "run": {}}]}), encoding="utf-8")
    assert report_rows(report) == []


def test_judge_diagnostics_reads_either_shape_a_row_is_stored_in():
    assert judge_diagnostics({"diagnostics": [1]}) == [1]
    # Saved reports write the top-level key as null; the list is under fusion.
    assert judge_diagnostics({"diagnostics": None, "fusion": {"diagnostics": [2]}}) == [2]
    assert judge_diagnostics({"diagnostics": [], "fusion": {"diagnostics": [3]}}) == [3]
    assert judge_diagnostics({"fusion": [{"status": "PASS"}]}) == []
    assert judge_diagnostics(None) == []


def test_atom_counts_survive_the_saved_report_shape():
    """The report schema nulls the top-level list; counts must still use the fusion copy."""
    rounds = rubric_rounds_run()
    for row in rounds[0]["run"]["judge_results"]:
        row["fusion"] = {"diagnostics": row.pop("diagnostics")}
        row["diagnostics"] = None
    result = summarize(rounds)
    assert result["final"] == pytest.approx(1 / 4)       # parent scoring is unchanged
    counts = result["atom_statistics"]
    assert counts["total"] == 4 and counts["own_evidence"]["PASS"] == 3
    assert counts["pass_rate_all"] == pytest.approx(3 / 4)


def test_the_offline_recount_reads_fusion_diagnostics(tmp_path):
    report = write_report(tmp_path / "hb5-T001-saved.json", judge_results=[
        {"criterion_id": "a", "passed": False, "evidence_type": "scene_harness",
         "diagnostics": None,
         "fusion": {"diagnostics": [case("a1", "PASS"), case("a2", "PASS"), case("a3", "FAIL")]}}])
    rows = report_rows(report)
    assert rows[0]["total"] == 3 and rows[0]["own_evidence"]["PASS"] == 2
    assert rows[0]["parents_passed"] == 0

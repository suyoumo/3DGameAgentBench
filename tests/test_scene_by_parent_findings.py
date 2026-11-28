"""What a second evidence collection of an undecided parent is told: which evidence was missing, never a verdict."""
import copy
import json
from pathlib import Path

import pytest

from app.services import scene_by_parent
from app.services.scene_by_parent import REACQUISITION_NOTE, case_statuses, decided, undecided_findings

ROOT = Path(__file__).resolve().parents[1]
ROWS = json.loads((Path(__file__).with_name("fixtures") / "t149_per_parent_rows_20261125.json").read_text())["rows"]
PILOT = ROOT / "sandbox/805cf392-b251-4f04-8e59-28526f4aa3c6"


def row(number):
    return copy.deepcopy(ROWS[number])


def raw(part, index):
    return part["repeat_judgments"][index]["raw_judgment"]


def finding(part, status, route, codes, reasons):
    return {"parent_id": part["criterion_id"], "atom_id": part["atom_id"], "case_id": part["case_id"],
            "status": status, "route": route, "unknown_reasons": codes, "reasons": reasons,
            "criterion_invalid_inferred": False}


def feedback_text(findings):
    return json.dumps([{"source": "first_evidence_collection", "policy": REACQUISITION_NOTE,
                        "findings": findings}], ensure_ascii=False)


# --- the real pilot rows ------------------------------------------------------------------------

def test_a_case_two_judges_could_not_decide_quotes_both_of_them():
    first = row("001")                                   # PASS case + UNKNOWN (insufficient_evidence) case
    passed, unknown = first["diagnostics"]
    assert (passed["status"], unknown["status"]) == ("PASS", "UNKNOWN")
    assert undecided_findings(first) == [finding(unknown, "UNKNOWN", "evidence_or_contract_diagnosis",
                                                 ["insufficient_evidence"], [raw(unknown, 0)["reasoning"],
                                                                             raw(unknown, 1)["reasoning"]])]
    text = feedback_text(undecided_findings(first))
    # The decided sibling is not mentioned, neither its id nor what its judges observed.
    assert passed["atom_id"] not in text
    assert all(raw(passed, i)["reasoning"] not in text for i in (0, 1))
    assert passed["reasoning"] not in text


def test_a_disagreement_quotes_only_the_judge_who_could_not_decide():
    first = row("003")                                   # one case, repeats PASS vs UNKNOWN
    [part] = first["diagnostics"]
    assert part["repeat_summary"]["verdicts"] == ["PASS", "UNKNOWN"]
    assert part["reasoning"] == "Independent judgments disagree: PASS, UNKNOWN."
    findings = undecided_findings(first)
    assert findings == [finding(part, "UNKNOWN", "evidence_or_contract_diagnosis", ["insufficient_evidence"],
                                [raw(part, 1)["reasoning"]])]
    text = feedback_text(findings)
    assert raw(part, 1)["reasoning"] in text
    for leaked in (raw(part, 0)["reasoning"], raw(part, 0)["temporal_evidence"]["reasoning"],
                   part["reasoning"], first["judge_reasoning"], "PASS", "disagree", "repeat_disagreement"):
        assert leaked not in text


def test_a_failed_parent_is_decided_and_its_findings_never_used():
    first = row("004")                                   # FAIL case + UNKNOWN case: the parent FAILs
    assert first["scene_status"] == "FAIL" and decided(first)
    # The function itself still describes the UNKNOWN case; the scheduler never asks for it.
    [only] = undecided_findings(first)
    assert only["atom_id"] == first["diagnostics"][1]["atom_id"]
    assert raw(first["diagnostics"][0], 0)["reasoning"] not in feedback_text([only])


def test_unknowns_of_several_kinds_keep_every_judge_s_reason_code():
    first = row("008")
    findings = undecided_findings(first)
    assert [f["atom_id"] for f in findings] == [part["atom_id"] for part in first["diagnostics"]]
    assert [f["unknown_reasons"] for f in findings] == [
        ["insufficient_evidence"], ["insufficient_evidence", "unmet_completion_precondition"],
        ["insufficient_evidence", "unmet_completion_precondition_and_ambiguous_specification"],
        ["insufficient_evidence", "unmet_completion_precondition"]]
    assert [f["reasons"] for f in findings] == [[raw(part, 0)["reasoning"], raw(part, 1)["reasoning"]]
                                                for part in first["diagnostics"]]
    assert {f["route"] for f in findings} == {"evidence_or_contract_diagnosis"}


def test_a_passed_parent_has_nothing_to_reacquire():
    first = row("012")
    assert decided(first) and undecided_findings(first) == []
    assert case_statuses(first) == {"T149.cp5.H03.a01/default": "PASS"}


def test_a_withheld_adapter_is_described_by_its_withholding_reason():
    first = row("013")                                   # every case BLOCKED_ADAPTER
    assert first["scene_status"] == "EVALUATION_BLOCKED" and not decided(first)
    findings = undecided_findings(first)
    assert findings == [finding(part, "BLOCKED_ADAPTER", "evaluator_adapter", [], [part["reasoning"]])
                        for part in first["diagnostics"]]
    assert all(f["reasons"][0].startswith("Not executed: unsafe/invalid evaluator adapter was withheld.")
               for f in findings)


def test_case_statuses_and_decided_on_every_fixture():
    assert {number: (decided(rows), case_statuses(rows)) for number, rows in ROWS.items()} == {
        "001": (False, {"T149.cp5.C5#R01.a01/default": "PASS", "T149.cp5.C5#R01.a02/default": "UNKNOWN"}),
        "003": (False, {"T149.cp5.C5#R06.a01/default": "UNKNOWN"}),
        "004": (True, {"T149.cp5.C5#R07.a01/default": "FAIL", "T149.cp5.C5#R07.a02/default": "UNKNOWN"}),
        "008": (False, {f"T149.cp5.C5#R11.a0{i}/default": "UNKNOWN" for i in range(1, 5)}),
        "012": (True, {"T149.cp5.H03.a01/default": "PASS"}),
        "013": (False, {"T149.cp5.H04.a01/default": "BLOCKED_ADAPTER",
                        "T149.cp5.H04.a02/default": "BLOCKED_ADAPTER"}),
    }


# --- shapes the pilot did not show -------------------------------------------------------------------

@pytest.mark.parametrize("code,message", [
    ("unplannable_adapter_route", "The builder declared no native route for this case."),
    ("unplannable_capacity", "The builder could only bind the first route this pass."),
])
def test_an_unjudged_unknown_case_is_described_by_the_host(code, message):
    first = row("001")
    part = first["diagnostics"][1]
    part.pop("repeat_judgments")
    part.update(reasoning=message, unknown_reason=code)
    [only] = undecided_findings(first)
    assert only == finding(part, "UNKNOWN", "evaluator_route", [code], [message])
    part["repeat_judgments"] = []
    assert undecided_findings(first) == [only]


def test_unresolved_requirements_are_not_findings():
    first = row("012")
    first["scene_status"] = "UNKNOWN"
    first["diagnostics"].append({"id": "H03/unresolved-1", "criterion_id": "H03", "atom_id": None, "case_id": None,
                                 "scenario_id": None, "status": "UNKNOWN", "unknown_reason": "unresolved_specification",
                                 "reasoning": "Missing visual definition.", "judgment_completed": False})
    assert not decided(first)
    assert undecided_findings(first) == []
    assert case_statuses(first) == {"T149.cp5.H03.a01/default": "PASS"}


def test_a_pass_fail_disagreement_says_a_case_is_open_but_quotes_no_one():
    first = row("004")
    part = first["diagnostics"][0]
    part.update(status="UNKNOWN", unknown_reason="repeat_disagreement",
                reasoning="Independent judgments disagree: PASS, FAIL.")
    part["repeat_judgments"][0].update(verdict="PASS")
    part["repeat_judgments"][0]["raw_judgment"].update(status="PASS", reasoning="It worked as specified.")
    first["diagnostics"] = [part]
    first["scene_status"] = "UNKNOWN"
    [only] = undecided_findings(first)
    assert only == finding(part, "UNKNOWN", "evidence_or_contract_diagnosis", [], [])
    text = feedback_text([only])
    assert "It worked" not in text and raw(part, 1)["reasoning"] not in text and "disagree" not in text


@pytest.mark.parametrize("lost", ["raw_none", "raw_missing"])
def test_a_lost_judgment_slot_contributes_nothing(lost):
    # scene_repeat._repeat_rows records a lost slot as verdict UNKNOWN, judgment_completed False and
    # raw_judgment None; a hand-written row may omit raw_judgment altogether.
    first = row("003")
    [part] = first["diagnostics"]
    slot = part["repeat_judgments"][1]
    slot.update(verdict="UNKNOWN", judgment_completed=False)
    if lost == "raw_none":
        slot["raw_judgment"] = None
    else:
        del slot["raw_judgment"]
    part.update(unknown_reason="missing_judgment",
                reasoning="Independent judgment is missing; the retained judgment cannot establish consensus.")
    [only] = undecided_findings(first)
    # The remaining judge decided PASS: nobody is quoted, and the case is still reported open.
    assert (only["reasons"], only["unknown_reasons"]) == ([], [])
    assert raw(part, 0)["reasoning"] not in feedback_text([only])


def test_a_verdict_none_slot_is_not_an_undecided_judge():
    first = row("003")
    [part] = first["diagnostics"]
    part["repeat_judgments"][1]["verdict"] = None
    assert undecided_findings(first)[0]["reasons"] == []


def test_findings_neither_mutate_their_input_nor_hold_references_into_it():
    for number in ROWS:
        first = row(number)
        before = copy.deepcopy(first)
        findings = undecided_findings(first)
        assert first == before
        assert json.loads(json.dumps(findings)) == findings
        for item in findings:
            item["reasons"].append("changed")
            item["unknown_reasons"].append("changed")
        assert first == before


def test_the_note_names_no_verdict():
    for word in ("PASS", "FAIL", "disagree"):
        assert word not in REACQUISITION_NOTE
    assert scene_by_parent.REACQUIRE == "reacquire"


@pytest.mark.skipif(not PILOT.is_dir(), reason="the pilot's sandbox is not on this machine")
def test_every_real_outcome_of_the_pilot_yields_findings_that_name_no_decided_case():
    outcomes = sorted(PILOT.glob("judge_*/scene-attempts/parents/*/parent-outcome.json"))
    assert len(outcomes) == 20
    for path in outcomes:
        result = json.loads(path.read_text())["result"]
        findings = undecided_findings(result)
        statuses = case_statuses(result)
        assert all(statuses[f"{f['atom_id']}/{f['case_id']}"] in {"UNKNOWN", "BLOCKED_ADAPTER"} for f in findings)
        assert {f"{f['atom_id']}/{f['case_id']}" for f in findings} == {
            case for case, status in statuses.items() if status in {"UNKNOWN", "BLOCKED_ADAPTER"}}
        text = feedback_text(findings)
        for part in result["diagnostics"]:
            for repeat in part.get("repeat_judgments") or []:
                judgment = repeat.get("raw_judgment") or {}
                if repeat.get("verdict") in {"PASS", "FAIL"} and judgment.get("reasoning"):
                    assert judgment["reasoning"] not in text, path
        assert "disagree" not in text and "PASS" not in text, path
        if decided(result):
            assert result["scene_status"] in {"PASS", "FAIL"}

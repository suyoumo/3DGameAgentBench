"""Three defects that consumed 102 of 218 unmeasurable reports in one batch.

Each was measured from the batch's own artifacts:
  * build/review output truncated at a budget above what the endpoint serves (75 reports)
  * a declared-unplannable case counted BOTH as explained and as an unbound coverage failure (12)
  * an insertion anchor differing only in whitespace rejected as absent (15)
"""
import pytest

from app.services.deepseek_judge import OUTPUT_TOKEN_CEILINGS, output_budget_for
from app.services.scene_harness import Insertion, insert_bytes


# --- 1. output budget must not exceed what the endpoint serves ------------------------------

def test_the_step_endpoint_is_capped_at_what_it_actually_serves():
    # 312 calls stopped exactly at 64,000 with error_kind=truncated while the request said 131,072.
    assert OUTPUT_TOKEN_CEILINGS["step-5-preview"] == 64_000
    assert output_budget_for("step-5-preview", 131_072) == 64_000


def test_a_model_without_a_measured_ceiling_keeps_the_requested_budget():
    assert output_budget_for("MiniMax-M3.1-Flash", 131_072) == 131_072


def test_a_request_below_the_ceiling_is_not_raised():
    assert output_budget_for("step-5-preview", 8_000) == 8_000


# --- 2. a declared-unplannable case is not also an unbound case ----------------------------

def test_a_declared_unplannable_case_is_not_counted_as_unbound():
    from app.services.atomic_scene import unbound_case_rows

    class Check:
        atom_id, case_id = "C1.a1", "default"

    class Scenario:
        atomic_checks = [Check()]

    class Plan:
        scenarios = [Scenario()]

        class _U:
            atom_id, case_id, reason, cause = "C1.a2", "default", "no native route", "infeasible"

        unplannable = [_U()]

    rows = [{"atom_id": "C1.a1", "case_id": "default"},
            {"atom_id": "C1.a2", "case_id": "default"}]
    # a1 is bound, a2 is declared unplannable: nothing is unaccounted for.
    assert unbound_case_rows(Plan(), rows) == []


def test_a_case_neither_bound_nor_declared_is_still_reported():
    from app.services.atomic_scene import unbound_case_rows

    class Plan:
        scenarios = []
        unplannable = []

    rows = [{"atom_id": "C1.a1", "case_id": "default"}]
    assert unbound_case_rows(Plan(), rows) == [("C1.a1", "default")]


# --- 3. an anchor that differs only in whitespace is found, not rejected -------------------

def _edit(before):
    return Insertion(path="index.html", before=before, code="// inserted",
                     rationale="test fixture")


def test_an_anchor_differing_only_in_indentation_is_matched():
    source = b"function tick() {\n    render();\n}\n"
    out = insert_bytes(source, _edit("function tick() {\n  render();"))
    assert b"// inserted" in out
    assert b"render();" in out


def test_an_anchor_differing_only_in_collapsed_spaces_is_matched():
    source = b"if (a === b) {\n  step();\n}\n"
    out = insert_bytes(source, _edit("if (a  ===   b) {"))
    assert b"// inserted" in out


def test_a_genuinely_absent_anchor_is_still_rejected():
    source = b"function tick() { render(); }\n"
    with pytest.raises(Exception, match="anchor must be unique"):
        insert_bytes(source, _edit("function completelyDifferent() {"))


def test_an_anchor_that_appears_twice_is_still_rejected():
    source = b"step();\nstep();\n"
    with pytest.raises(Exception, match="occurs 2 times"):
        insert_bytes(source, _edit("step();"))

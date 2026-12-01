"""Cases the builder never planned must reach the lean channels, and only those cases.

Measured on one 6-task batch (18 runs, all published `unmeasurable`): of 267 original parents,
157 carried `spec_unavailable`, 88 `undiscover`, and only 22 were actually judged. The 157 were
not a missing specification -- every one of those parents is present in the frozen spec, which is
byte-identical across the three models of the task. They were cases whose last build round
returned no scenario: the host withheld them as BLOCKED_ADAPTER, and every channel selector in
``lean_assertion.recovery`` filtered on ``status == "UNKNOWN"``, so the channels could never see
the largest gap in the corpus.

These tests pin the three places that have to agree for a second chance to happen:
the diagnostic that names the gap, the eligibility rule the selectors share, and the merge guard
that must still refuse to overwrite a decided case or re-run a host-refused adapter.
"""
import copy

import pytest

from app.services.lean_assertion import recovery
from app.services.scene_harness import Plan, unplanned_case_ledger
from test_atomic_scene import candidate, criteria, specification


def frozen_spec():
    # The host only withholds a blocked-adapter ledger under the advisory policy; that is the
    # policy every run in the measured batch used.
    return {**specification(), "assurance_mode": "advisory_audit"}


def unplanned_ledger():
    """A ledger for the one frozen case, as the host builds it from an empty plan."""
    spec = frozen_spec()
    plan = Plan.model_validate({"version": 1, "summary": "no plan", "scenarios": [],
                                "unplannable": []})
    return unplanned_case_ledger(plan, criteria(spec), spec)


def test_an_empty_build_plan_names_every_case_as_unplanned():
    """A plan with no scenarios still has to say why each frozen case went unjudged."""
    rows = unplanned_ledger()
    assert [row["atom_id"] for row in rows] == ["C1.a1"]
    # The cause is what tells a channel this case was never planned, rather than refused.
    assert {row["cause"] for row in rows} == {"unplanned_by_builder"}


def test_a_planned_case_is_not_reported_unplanned():
    spec = frozen_spec()
    plan = Plan.model_validate(candidate(spec))
    assert unplanned_case_ledger(plan, criteria(spec), spec) is None


def test_a_builder_declared_case_is_not_reported_unplanned():
    """`unplannable` is the builder's answer; the host must not overwrite it as an omission."""
    spec = frozen_spec()
    raw = {"version": 1, "summary": "plan", "scenarios": [],
           "unplannable": [{"atom_id": "C1.a1", "case_id": "default",
                            "reason": "no native route", "cause": "infeasible"}]}
    assert unplanned_case_ledger(Plan.model_validate(raw), criteria(spec), spec) is None


@pytest.mark.parametrize("part,eligible", [
    ({"status": "UNKNOWN"}, True),
    ({"status": "BLOCKED_ADAPTER", "unknown_reason": "unplanned_by_builder"}, True),
    # A safety refusal is not a planning gap: a channel must not re-run it.
    ({"status": "BLOCKED_ADAPTER", "unknown_reason": None}, False),
    ({"status": "BLOCKED_ADAPTER", "unknown_reason": "adapter_defect"}, False),
    # A decided case must never be re-run.
    ({"status": "PASS"}, False),
    ({"status": "FAIL"}, False),
])
def test_channel_eligibility_admits_the_planning_gap_only(part, eligible):
    assert recovery.channel_eligible(part) is eligible


def _diagnostic(status="BLOCKED_ADAPTER", unknown_reason="unplanned_by_builder"):
    return {"id": "C1.a1/default", "atom_id": "C1.a1", "case_id": "default",
            "criterion_id": "C1", "case_text": "case", "dimension": "FUNCTIONAL",
            "category": "BEHAVIOR", "role": "CORE", "status": status,
            "judgment_completed": False, "unknown_reason": unknown_reason,
            "evidence_refs": []}


def _results(**kwargs):
    return [{"criterion_id": "C1", "diagnostics": [_diagnostic(**kwargs)]}]


def test_state_agent_selector_sees_an_unplanned_state_atom():
    """The measured filter: `status != UNKNOWN` skipped 157 of 267 parents before routing."""
    assert recovery.state_agent_candidates(frozen_spec(), _results())


def test_state_agent_selector_skips_a_host_refused_adapter():
    assert not recovery.state_agent_candidates(frozen_spec(), _results(unknown_reason=None))


def test_visual_selector_sees_an_unplanned_atom():
    assert recovery.visual_candidates(_results())


def test_merge_replaces_an_unplanned_case_and_re_aggregates():
    spec = frozen_spec()
    decided = {"C1.a1": {"atom_id": "C1.a1", "case_id": "default", "status": "PASS",
                         "criterion_id": "C1", "reasoning": "the reading shows it",
                         "judgment_completed": True, "evidence_refs": []}}
    merged, notes = recovery.merge(_results(), decided, criteria=criteria(spec))
    assert merged[0]["evidence_type"] == "scene_harness"
    assert merged[0]["passed"] is True
    assert "C1" in notes  # replaced atoms are reported per criterion


def test_merge_still_refuses_a_host_refused_adapter():
    spec = frozen_spec()
    decided = {"C1.a1": {"atom_id": "C1.a1", "case_id": "default", "status": "PASS",
                         "criterion_id": "C1", "reasoning": "claim", "evidence_refs": []}}
    merged, notes = recovery.merge(_results(unknown_reason=None), decided, criteria=criteria(spec))
    # Refused, so the parent's row comes back exactly as it was: still withheld, still no verdict.
    assert notes["not_replaced"] == ["C1.a1"]
    assert merged[0]["diagnostics"][0]["status"] == "BLOCKED_ADAPTER"
    assert merged[0]["diagnostics"][0]["evidence_refs"] == []


def test_merge_still_refuses_to_overwrite_a_decided_case():
    spec = frozen_spec()
    decided = {"C1.a1": {"atom_id": "C1.a1", "case_id": "default", "status": "PASS",
                         "criterion_id": "C1", "reasoning": "claim", "evidence_refs": []}}
    merged, notes = recovery.merge(_results(status="FAIL", unknown_reason=None), decided,
                                   criteria=criteria(spec))
    assert notes["not_replaced"] == ["C1.a1"]
    assert merged[0]["diagnostics"][0]["status"] == "FAIL"

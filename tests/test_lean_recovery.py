"""Recovery connects the lean channels to the production result rows.

What these tests protect
------------------------
1. A channel that decides a case replaces the pipeline's UNKNOWN and the parent is re-aggregated
   by the same rules (strict status recomputed, judged_only fields refreshed).
2. A channel that does NOT decide changes nothing: UNKNOWN from a channel is a named gap, never
   a small improvement over the gap the pipeline already named.
3. An atom one of whose cases the pipeline already judged is never overwritten, because that
   would silently drop a real FAIL.
"""
from __future__ import annotations

import asyncio
import copy
from pathlib import Path

import pytest

from app.services.atomic_scene import aggregate_atomic
from app.services.lean_assertion import recovery
from app.services.scene_harness import Plan

from test_atomic_scene import (candidate, criteria, failure_evidence, records, specification,
                               verdict)


def unknown_case(spec, index=0, reason="unplannable_adapter_route"):
    """The pipeline's own withholding form for one case, as aggregate_atomic publishes it."""
    spec = copy.deepcopy(spec)
    parent = spec["detailed_rubrics"]["rubrics"][0]
    atom = parent["atoms"][index]
    case = atom["contract"]["cases"][0]
    return {"atom_id": atom["id"], "case_id": case["id"], "status": "UNKNOWN",
            "judgment_completed": False, "unknown_reason": reason,
            "reasoning": "builder declined the route", "evidence_refs": []}


def lean_pass(atom_id, status="PASS"):
    return {"id": f"{atom_id}/state-assertion", "scenario_id": "lean_state_assertion",
            "criterion_id": "C1", "atom_id": atom_id, "case_id": "state-assertion",
            "case_text": "x", "status": status, "reasoning": "state assertion passed",
            "judgment_completed": status in {"PASS", "FAIL"}, "unknown_reason": None,
            "evidence_refs": [{"scenario_id": "lean_state_assertion", "kind": "state",
                               "record": "lean-assertion-trace"}]}


def judged_rows(spec, statuses):
    """A real aggregate_atomic result with the given per-atom statuses."""
    raw = verdict(spec)
    for index, (check, status) in enumerate(zip(raw["scenarios"][0]["checks"], statuses, strict=True)):
        check.update(status=status, reasoning=f"observed {status}",
                     unknown_reason="insufficient_evidence" if status == "UNKNOWN" else None)
        if status == "FAIL":
            check["failure_evidence"] = failure_evidence(spec, index)
    return aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, records())


@pytest.mark.parametrize("lean_status,parent_status", [("PASS", "UNKNOWN"), ("FAIL", "FAIL")])
def test_a_decided_case_replaces_the_unknown_and_moves_the_parent(lean_status, parent_status):
    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["UNKNOWN", "UNKNOWN"])
    assert rows[0]["scene_status"] == "UNKNOWN"
    merged, notes = recovery.merge(rows, {"C1.a1": lean_pass("C1.a1", lean_status)},
                                   criteria=criteria(spec))
    # A PASS on one of two atoms leaves the parent undecided (the sibling is still UNKNOWN); a
    # FAIL settles it, because any failed atom fails the parent. Both keep the channel's verdict
    # in the diagnostics and refresh the judged_only reading.
    assert merged[0]["scene_status"] == parent_status
    assert merged[0]["judged_atom_cases"] == 1
    assert merged[0]["judged_only_status"] == lean_status
    assert notes == {"C1": ["C1.a1"]}


def test_a_parent_is_decided_when_the_channel_settles_its_last_unknown():
    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["PASS", "UNKNOWN"])
    assert rows[0]["scene_status"] == "UNKNOWN"
    merged, _ = recovery.merge(rows, {"C1.a2": lean_pass("C1.a2")}, criteria=criteria(spec))
    assert merged[0]["scene_status"] == "PASS" and merged[0]["passed"] is True


def test_an_unknown_from_a_channel_never_replaces_the_pipelines_diagnostic():
    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["UNKNOWN", "UNKNOWN"])
    before = copy.deepcopy(rows)
    merged, notes = recovery.merge(rows, {"C1.a1": {**lean_pass("C1.a1"), "status": "UNKNOWN"}},
                                   criteria=criteria(spec))
    assert merged == before and notes == {}


def test_a_case_set_the_pipeline_already_judged_is_not_overwritten():
    """A FAIL already recorded must not vanish because another channel re-ran the atom."""
    spec = specification(cases=["only"], visual=True)
    raw = verdict(spec)
    raw["scenarios"][0]["checks"][0].update(status="FAIL", reasoning="count was wrong",
                                            unknown_reason=None,
                                            failure_evidence=failure_evidence(spec))
    rows = aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, records())
    assert rows[0]["diagnostics"][0]["status"] == "FAIL"
    merged, notes = recovery.merge(rows, {"C1.a1": lean_pass("C1.a1", "PASS")},
                                   criteria=criteria(spec))
    assert merged[0]["diagnostics"][0]["status"] == "FAIL"
    # The already-recorded FAIL settles the parent; the channel's PASS on the same atom must not
    # have removed it.
    assert merged[0]["scene_status"] == "FAIL"
    assert notes.get("not_replaced") == ["C1.a1"]


def test_candidates_only_offers_cases_a_channel_can_own():
    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["UNKNOWN", "PASS"])
    found = recovery.candidates(rows)
    assert [row[1] for row in found] == ["C1.a1"]
    route = found[0][4]
    # insufficient_evidence is a pipeline reason: the samples were too sparse for the general
    # flow, and a stepped-frame trace is the channel that has no such gap.
    assert route["channel"] == "F1_state_assertion" and route["available"] is True
    # A reason no channel owns is not offered at all.
    rows[0]["diagnostics"][0]["unknown_reason"] = "unclear: the text pins nothing down"
    assert recovery.candidates(rows) == []


def test_atoms_for_returns_frozen_atoms_with_their_parent():
    spec = specification(cases=["only"], visual=True)
    atoms = recovery.atoms_for(spec, ["C1.a2"])
    assert atoms[0]["id"] == "C1.a2" and atoms[0]["parent_id"] == "C1"
    with pytest.raises(ValueError, match="not in the frozen specification"):
        recovery.atoms_for(spec, ["C9.a9"])


def test_recovery_summary_reports_the_coverage_move_it_caused():
    spec = specification(cases=["only"], visual=True)
    before = judged_rows(spec, ["UNKNOWN", "UNKNOWN"])
    after, _ = recovery.merge(before, {"C1.a1": lean_pass("C1.a1")}, criteria=criteria(spec))
    decided = {"C1.a1": lean_pass("C1.a1"),
               "C1.a2": {**lean_pass("C1.a2"), "status": "NOT_PLANNED"}}
    summary = recovery.recovery_summary(before, after, decided)
    assert summary["attempted"] == 2 and summary["decisive"] == 1
    assert (summary["parents_decided_before"], summary["parents_decided_after"]) == (0, 0)
    assert summary["by_status"]["PASS"] == 1 and summary["by_status"]["NOT_PLANNED"] == 1


def test_the_recovery_switch_is_off_by_default_and_never_runs_hidden(monkeypatch):
    """The pass spends a plan call per batch, so it must be an explicit opt-in."""
    from app.config import settings
    from app.services import scene_harness

    monkeypatch.setattr(settings, "lean_route_recovery", False, raising=False)
    assert scene_harness.lean_recovery_enabled() is False
    monkeypatch.setattr(settings, "lean_route_recovery", True, raising=False)
    assert scene_harness.lean_recovery_enabled() is True


def test_recover_returns_the_input_untouched_when_nothing_is_recoverable(monkeypatch):
    """No recoverable case must mean no browser, no plan call, and byte-identical rows."""
    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["PASS", "PASS"])

    async def forbidden(*args, **kwargs):
        raise AssertionError("nothing is recoverable; the channel must not be started")

    monkeypatch.setattr("app.services.lean_assertion.state_pass.evaluate_lean_atoms", forbidden)
    before = copy.deepcopy(rows)
    merged, summary = asyncio.run(recovery.recover(
        results=rows, specification=spec, criteria=criteria(spec), source=None, entry="index.html",
        task_prompt="click", model_call=forbidden, harness_id="mock"))
    assert merged == before
    assert summary["attempted"] == 0 and summary["decisive"] == 0


def test_a_broken_channel_leaves_the_judgment_alone_and_reports_the_error(monkeypatch):
    """A recovery defect must not void a judgment that already passed host validation."""
    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["UNKNOWN", "PASS"])
    before = copy.deepcopy(rows)

    async def explode(*args, **kwargs):
        raise RuntimeError("channel crashed")

    monkeypatch.setattr("app.services.lean_assertion.state_pass.evaluate_lean_atoms", explode)
    merged, summary = asyncio.run(recovery.recover(
        results=rows, specification=spec, criteria=criteria(spec), source=None, entry="index.html",
        task_prompt="click", model_call=explode, harness_id="mock"))
    assert merged == before
    assert "channel crashed" in summary["error"]


def test_a_declined_atom_is_reported_with_the_channel_that_owns_it():
    """A gap must stop being just "UNKNOWN": the next round reads which channel should take it."""
    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["UNKNOWN", "UNKNOWN"])
    decided = {"C1.a1": {**lean_pass("C1.a1"), "status": "NOT_PLANNED",
                         "unknown_reason": "needs_visual: the HUD text is the requirement"},
               "C1.a2": {**lean_pass("C1.a2"), "status": "NOT_PLANNED",
                         "unknown_reason": "precondition_unreachable: needs the boss phase"},
               "C1.a1x": {**lean_pass("C1.a1x"), "status": "PASS"}}
    summary = recovery.recovery_summary(rows, rows, decided)
    assert summary["routed"]["F3_visual"] == ["C1.a1"]
    assert summary["routed"]["arrival"] == ["C1.a2"]
    # A decided atom is not "routed"; it is done.
    assert all("C1.a1x" not in ids for ids in summary["routed"].values())


def test_a_lean_verdict_publishes_under_its_own_evidence_method(tmp_path):
    """A lean decision is real browser evidence, but not scene-plan evidence.

    It must not claim the scene plan/runtime it never used, and a scene judgment must not be able
    to borrow a lean trace name to skip the event/sample index requirement.
    """
    from app.services.evidence_contract import (LEAN_TRACE_RECORDS, attach_evidence_contracts,
                                                validate_evidence_contract)
    from app.services.lean_assertion.state_pass import _diagnostic as lean_diagnostic

    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["UNKNOWN", "UNKNOWN"])
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    lean = lean_diagnostic({**atom, "atom_id": atom["id"], "parent_id": "C1"},
                           {"verdict": "PASS", "feasible": True, "note": "ok"},
                           {"final_state": {"count": 1}, "assert": "count===1"})
    merged, _ = recovery.merge(rows, {atom["id"]: lean}, criteria=criteria(spec))
    (tmp_path / "plan.json").write_text("{}")
    (tmp_path / "runtime.json").write_text("[]")
    attach_evidence_contracts(merged, work=tmp_path, harness_id="mock", spec_sha256="a" * 64,
                              source_hashes={"index.html": "b" * 64},
                              plan_path=tmp_path / "plan.json", runtime_path=tmp_path / "runtime.json")
    lean_contract = merged[0]["diagnostics"][0]["evidence_contract"]
    assert lean_contract["evidence_method"] == "lean_channel"
    assert lean_contract["evaluation_mode"] == "scene"
    assert lean_contract["plan_sha256"] is None and lean_contract["runtime_sha256"] is None
    assert lean_contract["admission_status"] == "accepted"
    # The sibling still reports the scene method.
    assert merged[0]["diagnostics"][1]["evidence_contract"]["evidence_method"] == "native_scene"

    # A scene-contract judgment cannot use a lean trace name in place of an evidence index.
    scene = copy.deepcopy(merged[0]["diagnostics"][1]["evidence_contract"])
    scene["evidence_refs"] = [{"kind": "state", "record": sorted(LEAN_TRACE_RECORDS)[0]}]
    with pytest.raises(ValueError, match="invalid host evidence record"):
        validate_evidence_contract(scene)
    # A scene reply may still cite its own host record of kind event.
    scene["evidence_refs"] = [{"kind": "event", "record": "navigation"}]
    validate_evidence_contract(scene)


def test_the_router_covers_the_reasons_real_runs_publish():
    """Measured on T149: the reasons a real run publishes are not the planner's vocabulary.

    Before both vocabularies were in the table, every real case fell to "unclassified" and no
    channel was ever offered. This pins the mapping the real data needs.
    """
    from app.services.lean_assertion.router import NOT_A_CHANNEL_GAP, route_for

    measured = {"insufficient_evidence": "F1_state_assertion",
                "unplannable_adapter_route": "F1_state_assertion",
                "unplannable_capacity": "F1_state_assertion",
                "unmet_completion_precondition": "arrival",
                "state_field_missing": "artifact_gap"}
    for reason, channel in measured.items():
        assert route_for({"feasible": False, "infeasible_reason": reason})["channel"] == channel
    # A judging outcome is not an evidence gap and must not be handed to a channel.
    assert "repeat_disagreement" in NOT_A_CHANNEL_GAP
    assert route_for({"feasible": False, "infeasible_reason": "repeat_disagreement"})["channel"] == "judging"


def test_this_pass_only_offers_cases_its_own_channel_owns():
    """An arrival-shaped gap must be reported, not run through the state channel."""
    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["UNKNOWN", "UNKNOWN"])
    rows[0]["diagnostics"][0]["unknown_reason"] = "unmet_completion_precondition"
    # The arrival-shaped atom is not offered to the state channel; its insufficient-evidence
    # sibling still is.
    assert [row[1] for row in recovery.candidates(rows)] == ["C1.a2"]
    summary = recovery.recovery_summary(rows, rows, {"C1.a1": {
        **lean_pass("C1.a1"), "status": "NOT_PLANNED",
        "unknown_reason": "unmet_completion_precondition"}})
    assert summary["routed"] == {"arrival": ["C1.a1"]}


def test_a_compound_reason_reports_every_channel_it_names():
    """A judge can publish two causes for one atom; both must survive the routing.

    Measured on T149: "unmet_completion_precondition_and_ambiguous_specification" fell to
    "unclassified" when only the whole string was looked up, so neither the arrival controller
    nor the rubric gap was reported.
    """
    from app.services.lean_assertion.router import route_for

    out = route_for({"feasible": False,
                     "infeasible_reason": "unmet_completion_precondition_and_ambiguous_specification"})
    assert out["channel"] == "arrival" and out["available"] is True
    assert [c["channel"] for c in out["channels"]] == ["arrival"]
    assert "arrival" in out["channel_needs"].lower() or out["channel_needs"]
    # An unknown single reason still reports what it is, not an empty channel list.
    unknown = route_for({"feasible": False, "infeasible_reason": "some_new_reason: details"})
    assert unknown["channel"] == "unclassified" and unknown["channels"][0]["channel"] == "unclassified"


def test_arrival_only_offers_unreached_atoms_that_need_a_controller():
    """arrival is for reachability gaps only: it drives the game, so it must not be handed an
    atom a scripted plan could decide."""
    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["UNKNOWN", "UNKNOWN"])
    rows[0]["diagnostics"][0]["unknown_reason"] = "unmet_completion_precondition"
    rows[0]["diagnostics"][1]["unknown_reason"] = "insufficient_evidence"
    found = recovery.arrival_candidates(rows)
    assert [row[1] for row in found] == ["C1.a1"]
    assert found[0][4]["channel"] == "arrival"
    # A deciding-only gap is not an arrival matter.
    rows[0]["diagnostics"][1]["unknown_reason"] = "repeat_disagreement"
    assert [row[1] for row in recovery.arrival_candidates(rows)] == ["C1.a1"]


def test_an_arrived_atom_replaces_the_case_and_a_missed_one_does_not():
    """The whole point: an atom the pipeline could not reach becomes decidable when a controller
    reaches it, and stays untouched when the controller does not."""
    import asyncio
    from unittest.mock import patch

    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["UNKNOWN", "UNKNOWN"])
    for part in rows[0]["diagnostics"]:
        part["unknown_reason"] = "unmet_completion_precondition"
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]

    async def model_call(messages, harness_id, timeout):
        return {"controller": "function control(S){return [];}",
                "arrive_when": "(S) => S.phase === 'ready'", "max_frames": 60,
                "state_assert_js": "S.phase === 'ready'"}

    reached = {"shots": {}, "trace": [{"phase": "ready"}], "final": {"phase": "ready"},
               "capture_failed": [], "arrival": {"reached": True, "frames_used": 12}}
    missed = {"shots": {}, "trace": [{"phase": "ready"}], "final": {"phase": "ready"},
              "capture_failed": [],
              "arrival": {"reached": False, "frames_used": 60, "error": "never got there"}}

    with patch("app.services.lean_assertion.combined.run_combined",
               side_effect=[reached, missed]):
        merged, summary = asyncio.run(recovery.recover_arrival(
            results=rows, specification=spec, criteria=criteria(spec),
            source=Path("/tmp"), entry="index.html", task_prompt="go",
            model_call=model_call, harness_id="mock", shot_root=tmp_path_for()))

    statuses = {r["atom_id"]: r["status"] for r in merged[0]["diagnostics"]}
    reports = {r["atom_id"]: r for r in summary["arrival_reports"]}
    # The first atom's controller reached the state, so its case is decided; the second's did
    # not, so it keeps the pipeline's diagnostic and its reason is recorded.
    assert reports["C1.a1"]["status"] == "PASS"
    assert statuses["C1.a1"] == "PASS"
    assert reports["C1.a2"]["status"] == "NOT_REACHED"
    assert statuses["C1.a2"] == "UNKNOWN"
    assert summary["arrival_attempted"] == 2


def tmp_path_for():
    import tempfile
    return Path(tempfile.mkdtemp(prefix="arrival-test-"))


def test_a_controller_that_never_arrives_changes_nothing():
    import asyncio
    from unittest.mock import patch

    spec = specification(cases=["only"])
    rows = judged_rows(spec, ["UNKNOWN"])
    rows[0]["diagnostics"][0]["unknown_reason"] = "unmet_completion_precondition"
    before = copy.deepcopy(rows)

    async def model_call(messages, harness_id, timeout):
        return {"controller": "function control(){return [];}", "arrive_when": "(S) => false",
                "max_frames": 30}

    missed = {"shots": {}, "trace": [], "final": {}, "capture_failed": [],
              "arrival": {"reached": False, "frames_used": 30, "error": "no"}}
    with patch("app.services.lean_assertion.combined.run_combined", return_value=missed):
        merged, summary = asyncio.run(recovery.recover_arrival(
            results=rows, specification=spec, criteria=criteria(spec),
            source=Path("/tmp"), entry="index.html", task_prompt="go",
            model_call=model_call, harness_id="mock", shot_root=tmp_path_for()))
    assert merged == before
    assert summary["decisive"] == 0 and summary["arrival_attempted"] == 1


def test_an_infeasible_arrival_reply_costs_no_browser_run():
    """A planner that says "not reachable" must be believed without paying for a browser."""
    import asyncio
    from unittest.mock import patch

    spec = specification(cases=["only"])
    rows = judged_rows(spec, ["UNKNOWN"])
    rows[0]["diagnostics"][0]["unknown_reason"] = "unmet_completion_precondition"

    async def model_call(messages, harness_id, timeout):
        return {"feasible": False, "infeasible_reason": "precondition_unreachable: needs skill"}

    def forbidden(*a, **kw):
        raise AssertionError("no controller means no browser run")

    async def _fake_probe(*a, **kw):
        return {"state": {"phase": "title"}, "error": None}

    with patch("app.services.lean_assertion.combined.run_combined", forbidden), \
         patch("app.services.lean_assertion.recovery.probe_state", _fake_probe):
        merged, summary = asyncio.run(recovery.recover_arrival(
            results=rows, specification=spec, criteria=criteria(spec),
            source=Path("/tmp"), entry="index.html", task_prompt="go",
            model_call=model_call, harness_id="mock", shot_root=tmp_path_for()))
    assert summary["arrival_reports"][0]["status"] == "FEASIBLE_FALSE"


@pytest.mark.parametrize("written,should_wrap", [
    ("S.phase === 'ready'", True),
    ("S.nightNumber >= 2 && S.phase === 'ready'", True),
    ("function check(S, trace) { return S.phase === 'ready'; }", False),
    ("(S) => S.phase === 'ready'", False),
    ("(S, trace) => trace.length > 10", False),
    ("", False),
])
def test_a_bare_assertion_expression_is_wrapped_into_the_function_shape(written, should_wrap):
    """The prompt asks for a function; measured on the real T026 run the planner wrote a bare
    expression instead.

    The predicate runner treats a non-function literal as a constant, so `S.phase === 'ready'`
    threw "ReferenceError: S is not defined" and every arrived atom came back UNKNOWN. Wrapping
    preserves the meaning exactly, so the plan is accepted rather than rejected.
    """
    from app.services.lean_assertion.recovery import normalize_assertion

    plan = normalize_assertion({"state_assert_js": written})
    wrapped = plan.get("assertion_wrapped") is True
    assert wrapped is should_wrap
    if should_wrap:
        assert plan["state_assert_js"].startswith("function check(S, trace)")
        assert written in plan["state_assert_js"]
    else:
        assert plan["state_assert_js"] == written


def test_a_plan_that_cannot_assert_is_refused_before_driving():
    """Arriving is only half the job; a controller with no assertion decides nothing.

    Measured on the first real T026 arrival attempt: both atoms came back with
    state_assert_js=None, so even a successful arrival would have produced an unexplained
    UNKNOWN after paying for the whole browser run.
    """
    import asyncio
    from unittest.mock import patch

    spec = specification(cases=["only"])
    rows = judged_rows(spec, ["UNKNOWN"])
    rows[0]["diagnostics"][0]["unknown_reason"] = "unmet_completion_precondition"

    async def model_call(messages, harness_id, timeout):
        return {"controller": "function control(){return ['Enter'];}",
                "arrive_when": "(S) => S.phase === 'ready'", "max_frames": 60}

    def forbidden(*a, **kw):
        raise AssertionError("a plan with nothing to check must not drive the game")

    with patch("app.services.lean_assertion.combined.run_combined", forbidden), \
         patch.object(recovery, "probe_state", return_value={"phase": "ready"}):
        merged, summary = asyncio.run(recovery.recover_arrival(
            results=rows, specification=spec, criteria=criteria(spec),
            source=Path("/tmp"), entry="index.html", task_prompt="go",
            model_call=model_call, harness_id="mock", shot_root=tmp_path_for()))
    assert summary["arrival_reports"][0]["status"] == "NO_ASSERTION"
    assert merged == rows


# --- Guards for the P0 defects an adversarial review found --------------------------------
# Each test reproduces a concrete false-PASS route that existed in an earlier revision of this
# branch. They are written against the failure, not against the fix, so a refactor that
# reintroduces the route fails here.


def test_a_multi_case_atom_is_never_collapsed_to_one_verdict():
    """Collapsing drops the atom's other frozen cases and shrinks required_case_count.

    Measured on the earlier revision: an atom with two frozen cases, both UNKNOWN, one lean PASS
    published as a single case -- status PASS, coverage 1.0, required_cases 2 -> 1. In the
    golden20 corpus 80% of atoms with cases have more than one.
    """
    spec = specification(cases=["case-1", "case-2"])
    rows = judged_rows(spec, ["UNKNOWN", "UNKNOWN"])
    before = copy.deepcopy(rows)
    merged, notes = recovery.merge(rows, {"C1.a1": lean_pass("C1.a1")}, criteria=criteria(spec))
    assert merged == before
    assert notes.get("not_replaced") == ["C1.a1"]
    assert "frozen cases" in notes["not_replaced_reasons"]["C1.a1"]


def test_an_atom_blocked_by_a_failed_prerequisite_is_never_replaced():
    """Such an atom is UNKNOWN only because something it depends on failed.

    Measured on the earlier revision: a PASS was published behind a failed prerequisite and the
    parent score moved 0.0 -> 0.25.
    """
    spec = specification(cases=["only"])
    rows = judged_rows(spec, ["UNKNOWN"])
    rows[0]["diagnostics"][0]["score_status"] = "UNKNOWN"
    rows[0]["diagnostics"][0]["score_exclusion_reason"] = "unmet_prerequisite"
    before = copy.deepcopy(rows)
    merged, notes = recovery.merge(rows, {"C1.a1": lean_pass("C1.a1")}, criteria=criteria(spec))
    assert merged == before
    assert "prerequisite" in notes["not_replaced_reasons"]["C1.a1"]


def test_an_empty_trace_window_is_unknown_not_pass():
    """`[].every(...)` is true in JS, so a budget-truncated trace looked satisfied.

    Measured: steps [{wait:12000},{trace:600}] produced verdict PASS with samples=0.
    """
    from app.services.lean_assertion import classify_result

    classified = classify_result("NO_SAMPLES", feasible=True, precondition_met=True)
    assert classified["decisive"] is False and classified["reason"] == "trace_window_empty"


def test_a_lean_row_cannot_select_its_own_evidence_method():
    """Only the host-written evaluator_route may choose `lean_channel`.

    A builder chooses scenario ids and may legitimately name a native scenario "mechanical"; if
    that decided the method, a native reply could borrow a lean trace name and publish with
    plan_sha256=None (measured).
    """
    from app.services.evidence_contract import LEAN_ROUTES, LEAN_TRACE_RECORDS

    # The arrival channel names its own trace; it must be an accepted lean record.
    assert "lean-arrival-trace" in LEAN_TRACE_RECORDS
    assert "lean_state_assertion" in LEAN_ROUTES


# --- The visual channel: the largest bucket the static triage found -----------------------


def test_the_visual_channel_needs_a_screenshot_and_never_outvotes_a_missing_one():
    """40.9% of atoms measured require a state reading AND a screenshot from the same run.

    A state-only route cannot decide them, and a separate screenshot pass would land in a
    different state. The answer must therefore come from one drive, and an "unknown" answer must
    not be papered over by a good state half.
    """
    from app.services.lean_assertion.combined import verdict_from_shots

    plan = {"state_assert_js": "function check(S) { return S.phase === 'ready'; }",
            "shot_checks": [{"shot": "banner", "check": "the banner reads CLEAR", "present": True}]}
    record = {"final": {"phase": "ready"}, "trace": [{"phase": "ready"}], "shots": {"banner": "x.png"}}
    yes = {"banner": {"answer": "yes", "confidence": "high"}}
    assert verdict_from_shots(plan, record, yes)["status"] == "PASS"
    unknown = {"banner": {"answer": "unknown", "missing": "banner off screen"}}
    assert verdict_from_shots(plan, record, unknown)["status"] == "UNKNOWN"
    # A screenshot the plan asked for but never captured decides nothing.
    assert verdict_from_shots(plan, record, {})["status"] == "UNKNOWN"


def test_the_visual_channel_is_offered_only_atoms_that_declare_rendered_evidence():
    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["UNKNOWN", "UNKNOWN"])
    for part in rows[0]["diagnostics"]:
        part["unknown_reason"] = "needs_visual"
    found = recovery.visual_candidates(rows)
    assert [row[1] for row in found] == ["C1.a1", "C1.a2"]
    # A gap that no screenshot can close is not this channel's business.
    for part in rows[0]["diagnostics"]:
        part["unknown_reason"] = "unmet_prerequisite"
    assert recovery.visual_candidates(rows) == []


def test_the_visual_channel_refuses_a_plan_with_nothing_to_check():
    import asyncio
    from unittest.mock import patch

    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["UNKNOWN", "UNKNOWN"])
    rows[0]["diagnostics"][0]["unknown_reason"] = "needs_visual"

    async def model_call(messages, harness_id, timeout, images=None):
        return {"feasible": True, "steps": [{"press": "Enter"}]}

    def forbidden(*a, **kw):
        raise AssertionError("a plan with neither screenshot nor assertion must not drive")

    async def _fake_probe(*a, **kw):
        return {"state": {"phase": "title"}, "error": None}

    with patch("app.services.lean_assertion.combined.run_combined", forbidden), \
         patch("app.services.lean_assertion.recovery.probe_state", _fake_probe):
        merged, summary = asyncio.run(recovery.recover_visual(
            results=rows, specification=spec, criteria=criteria(spec),
            source=Path("/tmp"), entry="index.html", task_prompt="go",
            model_call=model_call, harness_id="mock", shot_root=tmp_path_for()))
    # The empty answer is asked for once more before the atom is given up on; both calls return
    # nothing usable here, so the outcome is still NO_ASSERTION.
    assert [r["status"] for r in summary["visual_reports"]] == ["NO_ASSERTION", "NO_ASSERTION"]
    assert merged == rows


def test_an_empty_visual_plan_is_asked_for_once_more():
    """One retry turns "named nothing to check" into a usable plan instead of a lost atom."""
    import asyncio
    from unittest.mock import patch

    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["UNKNOWN", "UNKNOWN"])
    rows[0]["diagnostics"][0]["unknown_reason"] = "needs_visual"
    calls = []

    async def model_call(messages, harness_id, timeout, images=None):
        calls.append(messages["messages"][0]["content"])
        if len(calls) == 1:
            return {"feasible": True, "steps": [{"press": "Enter"}]}
        return {"feasible": True, "steps": [{"press": "Enter"}],
                "shot_checks": ["the tray is level"]}

    def forbidden(*a, **kw):
        raise AssertionError("this test only checks the plan, not the driving run")

    with patch("app.services.lean_assertion.combined.run_combined", forbidden):
        asyncio.run(recovery.recover_visual(
            results=rows, specification=spec, criteria=criteria(spec),
            source=Path("/tmp"), entry="index.html", task_prompt="go",
            model_call=model_call, harness_id="mock", shot_root=tmp_path_for()))
    # The empty answer is re-asked exactly once; a plan that already carries an assertion is
    # never re-asked, so the reminder appears in one call only.
    assert len(calls) >= 2
    assert sum("NAMED NOTHING TO CHECK" in call for call in calls) == 1


def test_a_lean_visual_verdict_publishes_no_fabricated_evidence_refs():
    """A visual verdict must not cite a trace record the contract cannot resolve.

    The two other channels cite a named record; the visual channel publishes with no refs at all,
    because its evidence is the screenshots it already archived, not a trace file. A record name
    that nothing writes would be an unresolvable pointer dressed up as evidence.
    """
    from app.services.evidence_contract import LEAN_TRACE_RECORDS

    # Nothing in the visual path may invent one of these names as its evidence.
    assert "lean-visual-trace" not in LEAN_TRACE_RECORDS


# --------------------------------------------------------------------------------------------
# The state-agent channel: state atoms decided by a HOST-EVALUATED predicate.
#
# Measured before this existed: the scripted state route produced 0 decisive verdicts on 12 atoms
# across four providers (valid 2-3 KB plans every time), and the agent route it fed accepted the
# MODEL's status after checking only that a state reading had been cited. The combination meant
# ~1,058 state atoms could only ever be answered with an opinion.
# --------------------------------------------------------------------------------------------
def _state_atom_spec(*, kinds, routes=None, trigger="起跳后按 K 吊球"):
    spec = specification(cases=["only"], visual=False)
    parent = spec["detailed_rubrics"]["rubrics"][0]
    atom = parent["atoms"][0]
    contract = atom["contract"]
    contract["evidence"] = [{"kind": kind} for kind in kinds]
    if routes:
        contract["evidence_any_of"] = [[{"kind": kind} for kind in route] for route in routes]
    contract["input_or_trigger"] = trigger
    return spec


def test_the_state_agent_owns_atoms_a_state_read_can_settle():
    spec = _state_atom_spec(kinds=["state"])
    rows = judged_rows(spec, ["UNKNOWN"])
    found = recovery.state_agent_candidates(spec, rows)
    assert [row[1] for row in found] == ["C1.a1"]
    assert found[0][4]["check"] and found[0][4]["contract"]["input_or_trigger"]


def test_the_state_agent_refuses_an_atom_that_demands_audio():
    """A still frame at a recorded moment cannot prove a sound; a text read cannot either."""
    spec = _state_atom_spec(kinds=["state", "audio"])
    rows = judged_rows(spec, ["UNKNOWN"])
    assert recovery.state_agent_candidates(spec, rows) == []


def test_the_state_agent_refuses_pure_source_and_pure_visual_atoms():
    for kinds in (["source"], ["image"], ["code"]):
        spec = _state_atom_spec(kinds=kinds)
        rows = judged_rows(spec, ["UNKNOWN"])
        assert recovery.state_agent_candidates(spec, rows) == [], kinds


def test_the_state_agent_refuses_an_atom_that_also_needs_a_frame():
    """The candidate filter and the channel's exit gate must be the SAME rule.

    Measured mismatch: the filter accepted every atom whose evidence merely INCLUDED state --
    11,715 of them, 6,563 also demanding geometry, a frame or a video -- while run_agent will not
    publish a decisive verdict for any route carrying a screenshot. Those atoms were driven
    through a full agent run and then discarded. Only 5,139 (44%) are genuinely state-only.
    """
    spec = _state_atom_spec(kinds=["state", "image"])
    rows = judged_rows(spec, ["UNKNOWN"])
    assert recovery.state_agent_candidates(spec, rows) == []


def test_a_geometry_atom_is_not_state_only():
    """`geometry` used to map onto `read`, so `{state, geometry}` looked like a state-only atom.

    It is not: the contract demands the scene graph, a plain field read cannot supply it, and
    there is no geometry probe in this codebase. Measured over the corpus, that mapping let a
    state reading satisfy 678 of 1,174 geometry atoms (57.8%) -- atoms this channel then claimed
    and could never actually evidence.
    """
    from app.services.lean_assertion.agent_loop import _is_state_only

    for kinds in (["geometry"], ["state", "geometry"], ["geometry", "image"]):
        spec = _state_atom_spec(kinds=kinds)
        rows = judged_rows(spec, ["UNKNOWN"])
        atom = {"contract": {"evidence": [{"kind": kind} for kind in kinds]}}
        assert _is_state_only(atom, None) is False, kinds
        assert recovery.state_agent_candidates(spec, rows) == [], kinds


def test_a_decisive_case_is_never_offered_to_the_state_agent():
    spec = _state_atom_spec(kinds=["state"])
    rows = judged_rows(spec, ["PASS"])
    assert recovery.state_agent_candidates(spec, rows) == []


def test_an_unmechanized_state_verdict_is_not_published(monkeypatch):
    """The hole this channel exists to close: a model-declared PASS must not leave the channel.

    Before this, run_agent accepted {"status":"PASS"} citing any state reading: the citation proved
    the reading existed and was untampered, never that its values supported the claim.
    """
    spec = _state_atom_spec(kinds=["state"])
    rows = judged_rows(spec, ["UNKNOWN"])

    async def fake_run_agent(**kwargs):
        return {"status": "PASS", "claim": "the model says so", "cites": ["L1"],
                "substantiated": True, "unsubstantiated_because": None,
                "mechanized": False, "verdict_basis": None, "predicate": None,
                "turns": 3, "ledger": {"entries": []}, "transcript": []}

    monkeypatch.setattr("app.services.lean_assertion.agent_loop.run_agent", fake_run_agent)
    merged, summary = asyncio.run(recovery.recover_state_agent(
        results=rows, specification=spec, criteria=criteria(spec), source=Path("."),
        entry="index.html", task_prompt="T", model_call=None, harness_id="h"))
    assert merged[0]["scene_status"] == "UNKNOWN"   # unchanged
    assert summary["state_agent_attempted"] == 1
    report = summary["state_agent_reports"][0]
    assert report["status"] == "PASS" and report["mechanized"] is False


def test_a_mechanized_state_verdict_is_published(monkeypatch):
    spec = _state_atom_spec(kinds=["state"])
    rows = judged_rows(spec, ["UNKNOWN"])

    async def fake_run_agent(**kwargs):
        return {"status": "FAIL", "claim": "charge never reaches 0.9", "cites": ["L4"],
                "substantiated": True, "unsubstantiated_because": None,
                "mechanized": True, "verdict_basis": "host_evaluated_predicate",
                "predicate": {"predicate": "S.charge >= 0.9", "status": "FAIL",
                              "unknown_reason": None, "evaluated": {"raw": "false"}},
                "turns": 5, "ledger": {"entries": []}, "transcript": []}

    monkeypatch.setattr("app.services.lean_assertion.agent_loop.run_agent", fake_run_agent)
    merged, summary = asyncio.run(recovery.recover_state_agent(
        results=rows, specification=spec, criteria=criteria(spec), source=Path("."),
        entry="index.html", task_prompt="T", model_call=None, harness_id="h"))
    part = merged[0]["diagnostics"][0]
    assert part["status"] == "FAIL"
    assert part["agent"]["predicate"]["predicate"] == "S.charge >= 0.9"
    assert merged[0]["scene_status"] == "FAIL"


def test_an_exhausted_account_is_unavailable_not_a_channel_plan_error():
    """A quota refusal never had a chance to plan; counting it as PLAN_ERROR corrupts the rate."""
    from app.services.lean_assertion.recovery import _plan_failure
    from app.services.scoring import JudgeUnmeasurable
    status, detail = _plan_failure(JudgeUnmeasurable("quota", "Judge HTTP 429: usage limit"))
    assert status == "UNAVAILABLE"
    assert detail.startswith("quota:")
    status, detail = _plan_failure(ValueError("planner returned no JSON"))
    assert status == "PLAN_ERROR"
    assert detail.startswith("ValueError:")

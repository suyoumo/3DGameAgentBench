"""The evaluator must not stop: every failure shape gets a terminal outcome, never a blank.

Each test reproduces one measured way the flow used to fail, and asserts the failure is now
contained and named. These are the regression tests for "the evaluator is too fragile".
"""
import asyncio

import pytest

from app.services.lean_assertion import dispatch


def row(criterion_id, atoms):
    return {"criterion_id": criterion_id, "diagnostics": atoms}


def part(atom_id, status="UNKNOWN", reason=None, **extra):
    return {"id": f"{atom_id}/c", "atom_id": atom_id, "case_id": "c", "status": status,
            "judgment_completed": status in {"PASS", "FAIL"},
            "unknown_reason": reason, "dimension": "LOGIC", "category": "MECHANICS",
            "role": None, "case_text": "x", **extra}


# --- the invariant -------------------------------------------------------------------------


def test_every_atom_must_have_a_terminal_outcome():
    results = [row("C1", [part("C1.a1", "PASS"), part("C1.a2", "UNKNOWN", "insufficient_evidence")])]
    verdict = dispatch.verify_terminal(results, ["C1.a1", "C1.a2"])
    assert verdict["ok"] is True
    assert verdict["counts"] == {"PASS": 1, "UNKNOWN": 1}


def test_an_atom_that_appears_nowhere_is_reported_missing():
    """Measured: a channel skipped by limits=0 left its atoms with neither verdict nor reason."""
    results = [row("C1", [part("C1.a1", "PASS")])]
    verdict = dispatch.verify_terminal(results, ["C1.a1", "C1.a2"])
    assert verdict["ok"] is False and verdict["missing"] == ["C1.a2"]


def test_an_unknown_without_a_reason_is_not_a_result():
    """An UNKNOWN with no reason is indistinguishable from a swallowed error."""
    results = [row("C1", [part("C1.a1", "UNKNOWN", None), part("C1.a2", "UNKNOWN", "   ")])]
    verdict = dispatch.verify_terminal(results, ["C1.a1", "C1.a2"])
    assert verdict["ok"] is False
    assert sorted(verdict["reasonless"]) == ["C1.a1", "C1.a2"]


def test_a_non_terminal_status_counts_as_missing():
    results = [row("C1", [part("C1.a1", "BLOCKED_ADAPTER")])]
    verdict = dispatch.verify_terminal(results, ["C1.a1"])
    assert verdict["ok"] is False and verdict["missing"] == ["C1.a1"]


# --- containment ---------------------------------------------------------------------------


def test_a_crashed_channel_marks_its_atoms_unreached_instead_of_leaving_them_blank():
    """Measured: a channel raised TypeError on every call and reported decided=0 -- which reads as
    "nothing to decide" when in truth nothing was tried."""
    results = [row("C1", [part("C1.a1", "UNKNOWN", "seeded")])]
    dispatch.mark_unreached(results, ["C1.a1"], status_reason="channel_failed_visual_agent",
                            reason="the visual_agent channel raised TypeError: boom")
    merged = results[0]["diagnostics"][0]
    assert merged["unknown_reason"] == "channel_failed_visual_agent"
    assert "TypeError" in merged["reasoning"]


def test_mark_unreached_never_overwrites_a_real_verdict():
    results = [row("C1", [part("C1.a1", "PASS"), part("C1.a2", "FAIL")])]
    dispatch.mark_unreached(results, ["C1.a1", "C1.a2"], status_reason="x", reason="y")
    assert [p["status"] for p in results[0]["diagnostics"]] == ["PASS", "FAIL"]


def test_a_channel_that_raises_does_not_stop_the_dispatch():
    """One channel's crash must leave the others runnable and the atoms marked."""
    plan = dispatch.Plan(task="T", buckets={"visual_agent": ["C1.a1"], "state": ["C1.a2"]})
    results = [row("C1", [part("C1.a1", "UNKNOWN", "needs_visual"),
                          part("C1.a2", "UNKNOWN", "insufficient_evidence")])]
    seen = []

    async def boom(**kwargs):
        raise TypeError("recover_visual_agent() got an unexpected keyword argument")

    async def ok(**kwargs):
        # The channel contract is (results, summary); a mock returning one value makes run_plan
        # raise on unpack, which is a bad test rather than a code defect.
        seen.append("state ran")
        return kwargs["results"], {"attempted": 1, "decisive": 0}

    specification = {"detailed_rubrics": {"rubrics": [
        {"criterion_id": "C1", "original_text": "", "weight": 1, "atoms": []}]}}
    criteria = [{"id": "C1", "description": "", "weight": 1}]
    from app.services.lean_assertion import recovery
    real = (recovery.recover_visual_agent, recovery.recover)
    recovery.recover_visual_agent, recovery.recover = boom, ok
    try:
        merged, report = asyncio.run(dispatch.run_plan(
            plan=plan, specification=specification, results=results, criteria=criteria,
            source="/tmp", entry="index.html", task_prompt="", model_call=None, harness_id="t"))
    finally:
        recovery.recover_visual_agent, recovery.recover = real
    assert "state ran" in seen, "the second channel never got a chance to run"
    visual = next(r for r in report["channels"] if r["channel"] == "visual_agent")
    assert visual["error"] and visual["marked_unreached"] == 1
    # and the invariant reports the crash as a named outcome, not as a silent gap
    assert report["terminal"]["ok"] is True
    assert merged[0]["diagnostics"][0]["unknown_reason"] == "channel_failed_visual_agent"


def test_a_skipped_channel_says_it_was_skipped():
    plan = dispatch.Plan(task="T", buckets={"visual_agent": ["C1.a1"]})
    results = [row("C1", [part("C1.a1", "UNKNOWN", "seeded_reason")])]
    specification = {"detailed_rubrics": {"rubrics": [
        {"criterion_id": "C1", "original_text": "", "weight": 1, "atoms": []}]}}
    merged, report = asyncio.run(dispatch.run_plan(
        plan=plan, specification=specification, results=results,
        criteria=[{"id": "C1", "description": "", "weight": 1}],
        source="/tmp", entry="index.html", task_prompt="", model_call=None, harness_id="t",
        limits={"visual_agent": 0}))
    assert merged[0]["diagnostics"][0]["unknown_reason"] == "channel_skipped_by_policy"
    skipped = next(r for r in report["channels"] if r["channel"] == "visual_agent")
    assert skipped["skipped"] is True
    assert report["terminal"]["ok"] is True


# --- fusion ---------------------------------------------------------------------------------


@pytest.mark.parametrize("verdicts,expected", [
    (["PASS", "PASS", "PASS"], "PASS"),
    (["PASS", "PASS", "UNKNOWN"], "PASS"),
    (["FAIL", "FAIL"], "FAIL"),
    (["PASS", "FAIL"], "UNKNOWN"),
    (["UNKNOWN", "UNKNOWN"], "UNKNOWN"),
    (["PASS", "UNKNOWN"], "UNKNOWN"),
])
def test_repeated_runs_fuse_without_inventing_agreement(verdicts, expected):
    assert dispatch.fuse(verdicts)["status"] == expected


def test_a_disagreement_is_named_not_averaged():
    fused = dispatch.fuse(["PASS", "FAIL", "PASS"])
    assert fused["status"] == "PASS"          # a real majority
    tie = dispatch.fuse(["PASS", "FAIL"])
    assert tie["status"] == "UNKNOWN" and tie["unknown_reason"] == "repeat_disagreement"

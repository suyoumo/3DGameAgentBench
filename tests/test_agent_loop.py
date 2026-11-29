"""The observing agent may decide what to do; it may not decide what counts as evidence.

These tests pin the half of the design that protects the benchmark: a claim is accepted only when
host-recorded, content-fixed evidence of the kind the atom's own contract demands is cited.
"""
import json

import pytest

from app.services.lean_assertion.agent_loop import (Ledger, check_citations, normalise_key,
                                                    required_evidence_routes, render_observation)


def test_the_atoms_own_contract_decides_what_evidence_is_required():
    state_only = {"contract": {"evidence": [{"kind": "state"}]}}
    both = {"contract": {"evidence": [{"kind": "state"}, {"kind": "image"}]}}
    with_alternatives = {"contract": {"evidence": [{"kind": "state"}],
                                      "evidence_any_of": [[{"kind": "image"}], [{"kind": "geometry"}]]}}
    assert required_evidence_routes(state_only) == [{"read"}]
    assert required_evidence_routes(both) == [{"read", "screenshot"}]
    # Common evidence is mandatory in every route; the alternatives choose the rest.
    assert required_evidence_routes(with_alternatives) == [{"read", "screenshot"}, {"read"}]


def test_a_state_read_cannot_answer_an_atom_that_also_demands_a_screenshot(tmp_path):
    """The same false-PASS shape fixed in recovery.merge(), in the agent's own gate.

    Verified before this gate existed: an atom declaring {state, image} passed on a state read
    alone, because the check asked for an INTERSECTION with the required kinds rather than a
    complete route.
    """
    ledger = Ledger()
    read = ledger.add("read", 20, {"phase": "point"})
    shot_path = tmp_path / "s.png"
    shot_path.write_bytes(b"png")
    shot = ledger.add("screenshot", 20, str(shot_path))
    both = {"contract": {"evidence": [{"kind": "state"}, {"kind": "image"}]}}

    assert check_citations(ledger, [read.id], atom=both)["ok"] is False
    assert check_citations(ledger, [shot.id], atom=both)["ok"] is False
    assert check_citations(ledger, [read.id, shot.id], atom=both)["ok"] is True


def test_an_answer_with_no_citation_is_refused():
    ledger = Ledger()
    ledger.add("read", 20, {"phase": "ready"})
    for cites in ([], None, "L1", {}):
        assert check_citations(ledger, cites, atom={"contract": {"evidence": [{"kind": "state"}]}})["ok"] is False


def test_an_unknown_citation_id_is_refused():
    ledger = Ledger()
    ledger.add("read", 20, {"phase": "ready"})
    verdict = check_citations(ledger, ["L99"], atom={"contract": {"evidence": [{"kind": "state"}]}})
    assert verdict["ok"] is False and "does not exist" in verdict["why"]


def test_evidence_that_changed_after_recording_is_refused(tmp_path):
    """A citation must point at fixed bytes, or it points at nothing checkable."""
    ledger = Ledger()
    shot_path = tmp_path / "s.png"
    shot_path.write_bytes(b"original")
    shot = ledger.add("screenshot", 20, str(shot_path))
    atom = {"contract": {"evidence": [{"kind": "image"}]}}
    assert check_citations(ledger, [shot.id], atom=atom)["ok"] is True
    shot_path.write_bytes(b"replaced")
    verdict = check_citations(ledger, [shot.id], atom=atom)
    assert verdict["ok"] is False and "changed after it was recorded" in verdict["why"]


def test_a_read_entry_is_hashed_by_content_not_by_identity():
    ledger = Ledger()
    first = ledger.add("read", 20, {"phase": "ready"})
    second = ledger.add("read", 21, {"phase": "ready"})
    assert first.sha256 == second.sha256      # same content, same digest
    third = ledger.add("read", 22, {"phase": "point"})
    assert third.sha256 != first.sha256


def test_the_agent_is_told_whether_the_goal_is_reached():
    """Measured failure: without host-evaluated feedback an agent answered from a stale
    impression after pressing Enter twenty times and never reading the goal field."""
    ledger = Ledger()
    ledger.add("read", 20, {"rally_number": 0})
    prompt = render_observation({"atom_id": "a", "check": "rally"}, "S.rally_number >= 1",
                                ledger, {"turns": 5, "target_reached": False}, [])
    assert "target_reached" in prompt and "BUDGET LEFT" in prompt


@pytest.mark.parametrize("written,expected", [("ENTER", "Enter"), ("Return", "Enter"),
                                              ("SPACE", " "), (" ", " "), ("KeyK", "k")])
def test_key_spellings_are_normalised(written, expected):
    assert normalise_key(written) == expected


def test_an_action_entry_is_not_evidence():
    """"I pressed a key" says nothing about the game, so it cannot stand in for an observation."""
    ledger = Ledger()
    action = ledger.add("action", 40, {"keys": ["k"], "frames": 45})
    assert check_citations(ledger, [action.id], atom=None)["ok"] is False
    read = ledger.add("read", 40, {"phase": "point"})
    assert check_citations(ledger, [read.id], atom=None)["ok"] is True


# --- Freeze and replay: the mechanism that makes an uncertain search repeatable -----------


def test_a_transcript_freezes_into_actions_only():
    """Observations are dropped, because a replay takes its own.

    Keeping a read's payload would let a stale measurement stand in for a fresh one, which is how
    a replay could inherit the original run's conclusion instead of re-deriving it.
    """
    from app.services.lean_assertion.agent_loop import freeze

    transcript = [
        {"turn": 1, "action": {"tool": "hints"}},
        {"turn": 2, "action": {"tool": "look", "label": "a"}},
        {"turn": 3, "action": {"tool": "keys", "keys": ["Enter"], "frames": 3}},
        {"turn": 4, "action": {"tool": "read", "fields": ["phase"]}},
        {"turn": 5, "action": {"tool": "hold", "keys": ["k"]}},
        {"turn": 6, "action": {"tool": "step", "frames": 60}},
        {"turn": 7, "action": {"tool": "unhold", "keys": ["k"]}},
        {"turn": 8, "action": {"tool": "answer", "status": "PASS", "cites": ["L1"]}},
    ]
    plan = freeze(transcript, meta={"target": "S.x > 0"})
    assert [s["tool"] for s in plan["steps"]] == ["keys", "hold", "step", "unhold"]
    assert plan["steps"][0] == {"tool": "keys", "keys": ["Enter"], "frames": 3}
    assert plan["target"] == "S.x > 0"
    # No observation survives into the plan.
    assert "read" not in json.dumps(plan) and "answer" not in json.dumps(plan)


def test_freezing_is_stable_so_the_same_transcript_always_plans_the_same_way():
    from app.services.lean_assertion.agent_loop import freeze

    transcript = [{"action": {"tool": "step", "frames": 5}},
                  {"action": {"tool": "keys", "keys": ["k"], "frames": 30}}]
    first, second = freeze(transcript), freeze(transcript)
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def test_an_unclear_unknown_is_not_final_while_turns_remain():
    """An agent that says "the frame does not clearly confirm X" has not finished.

    Measured on T023: it arrived at the right spot, described the frame as unclear, and stopped
    with two of ten turns unused. The retry rule turns that into another attempt.
    """
    import inspect

    from app.services.lean_assertion import agent_loop

    source = inspect.getsource(agent_loop.run_agent)
    assert "unclear_unknown" in source
    for phrase in ("not clearly", "unclear", "cannot see", "does not show", "not visible"):
        assert phrase in source, phrase
    # it must only fire while turns remain
    assert "used[\"turns\"] < budget[\"max_turns\"]" in source


def test_a_claim_cannot_cite_a_frame_the_agent_never_looked_at(tmp_path):
    """Measured by an independent review: every PASS this channel produced contradicted its own
    cited frame, because the answer path never showed the deciding model the image.

    The cheapest half of the fix is mechanical: a screenshot that was saved but never captioned
    (i.e. `screenshot`, not `look`) cannot support a claim, so it is refused with no model call.
    """
    import asyncio

    from app.services.lean_assertion.agent_loop import Ledger, _audit_submission

    shot = tmp_path / "a.png"
    shot.write_bytes(b"png")
    ledger = Ledger()
    unseen = ledger.add("screenshot", 100, str(shot))          # saved, never inspected

    async def never_called(*args, **kwargs):
        raise AssertionError("a frame the agent never looked at must be refused mechanically")

    verdict = asyncio.run(_audit_submission(
        model_call=never_called, harness_id="m", timeout=10,
        atom={"check": "the stone glows"}, ledger=ledger,
        answer={"status": "PASS", "claim": "it glows", "cites": [unseen.id]}))
    assert verdict["ok"] is False
    assert "never looked" in verdict["why"]


def test_an_audit_that_cannot_run_refuses_the_claim(tmp_path):
    """Fail closed: an audit that breaks must not let the claim through."""
    import asyncio

    from app.services.lean_assertion.agent_loop import Ledger, _audit_submission

    shot = tmp_path / "a.png"
    shot.write_bytes(b"png")
    ledger = Ledger()
    looked = ledger.add("screenshot", 100, {"path": str(shot), "caption": "a stone"})

    async def broken(*args, **kwargs):
        raise RuntimeError("endpoint down")

    verdict = asyncio.run(_audit_submission(
        model_call=broken, harness_id="m", timeout=10,
        atom={"check": "the stone glows"}, ledger=ledger,
        answer={"status": "PASS", "claim": "it glows", "cites": [looked.id]}))
    assert verdict["ok"] is False and "could not run" in verdict["why"]


def test_an_audit_that_disagrees_refuses_the_claim(tmp_path):
    import asyncio

    from app.services.lean_assertion.agent_loop import Ledger, _audit_submission

    shot = tmp_path / "a.png"
    shot.write_bytes(b"png")
    ledger = Ledger()
    looked = ledger.add("screenshot", 100, {"path": str(shot), "caption": "a start gate"})

    async def disagree(*args, **kwargs):
        return '{"supported": "no", "what_is_visible": "a start gate", "why": "no glowing stone"}'

    verdict = asyncio.run(_audit_submission(
        model_call=disagree, harness_id="m", timeout=10,
        atom={"check": "the stone glows"}, ledger=ledger,
        answer={"status": "PASS", "claim": "it glows", "cites": [looked.id]}))
    assert verdict["ok"] is False and "do not support" in verdict["why"]


def test_an_audit_that_agrees_accepts_the_claim(tmp_path):
    import asyncio

    from app.services.lean_assertion.agent_loop import Ledger, _audit_submission

    shot = tmp_path / "a.png"
    shot.write_bytes(b"png")
    ledger = Ledger()
    looked = ledger.add("screenshot", 100, {"path": str(shot), "caption": "a glowing stone"})

    async def agree(*args, **kwargs):
        return '{"supported": "yes", "what_is_visible": "a glowing stone", "why": "it glows"}'

    verdict = asyncio.run(_audit_submission(
        model_call=agree, harness_id="m", timeout=10,
        atom={"check": "the stone glows"}, ledger=ledger,
        answer={"status": "PASS", "claim": "it glows", "cites": [looked.id]}))
    assert verdict["ok"] is True

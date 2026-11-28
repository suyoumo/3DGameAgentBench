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

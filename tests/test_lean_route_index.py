import pytest

from app.services.lean_assertion.agent_loop import route_index_for
from scripts.evidence_routing import selected_evidence_requirements


def atom(*, common=(), alternatives=()):
    return {"contract": {
        "evidence": [{"kind": kind} for kind in common],
        "evidence_any_of": [[{"kind": kind} for kind in route] for route in alternatives],
    }}


def test_a_state_read_selects_the_state_route():
    assert route_index_for(atom(alternatives=[["state"], ["image"]]), {"read"}) == 0


def test_a_screenshot_selects_the_image_route():
    assert route_index_for(atom(alternatives=[["state"], ["image"]]), {"screenshot"}) == 1


def test_common_evidence_is_required_by_every_route():
    assert route_index_for(atom(common=["state"], alternatives=[["image"]]), {"read"}) is None
    assert route_index_for(atom(common=["state"], alternatives=[["image"]]),
                           {"read", "screenshot"}) == 0


def test_no_declared_route_returns_none():
    assert route_index_for(atom(common=["state"]), {"read"}) is None


def test_an_uncovered_alternative_stays_none():
    assert route_index_for(atom(alternatives=[["source"]]), {"screenshot"}) is None


@pytest.mark.parametrize("common,alternatives,provided,route", [
    (["state"], [["state"], ["image"]], {"read"}, 0),
    ([], [["image"], ["state"]], {"screenshot"}, 0),
    ([], [["image"], ["state"]], {"read"}, 1),
    (["state"], [["image"], ["event"]], {"read", "screenshot"}, 0),
    (["state"], [["image"], ["event"]], {"read"}, 1),
])
def test_the_chosen_route_satisfies_the_production_contract(common, alternatives, provided, route):
    """The production failure is selected_evidence_requirements(atom, None); the route must clear it."""
    value = atom(common=common, alternatives=alternatives)
    with pytest.raises(ValueError, match="explicit valid selected_evidence_route"):
        selected_evidence_requirements(value)
    selected = route_index_for(value, provided)
    assert selected == route
    assert selected_evidence_requirements(value, selected)


@pytest.mark.parametrize("common,alternatives,provided", [
    (["state"], [["state"], ["image"]], {"screenshot"}),
    (["state"], [["image"], ["event"]], {"screenshot"}),
])
def test_a_route_stays_unselected_when_the_common_obligation_is_unmet(common, alternatives, provided):
    """A screenshot cannot discharge a shared state read, so no route may be claimed."""
    value = atom(common=common, alternatives=alternatives)
    assert route_index_for(value, provided) is None

# --- the corpus shape that actually lost a verdict (T003/C9#10) -----------------------------
#
# common evidence asks for state + image + geometry, and the branches are event or state. No lean
# channel produces a geometry_probe, so there is no route to name. The earlier reading of this
# case ("just name a route") is wrong: selected_obligations requires common ∪ branch, and
# geometry is common. The correct behaviour is to leave the atom UNKNOWN -- and, critically, to
# refuse it in merge() so contract attachment never fails for the whole attempt.

GEOMETRY_ATOM = {"contract": {
    "evidence": [{"kind": "state"}, {"kind": "image"}, {"kind": "geometry"}],
    "evidence_any_of": [[{"kind": "event"}], [{"kind": "state"}]],
}}


def test_geometry_common_evidence_cannot_be_covered_by_a_state_read():
    assert route_index_for(GEOMETRY_ATOM, {"read"}) is None
    assert route_index_for(GEOMETRY_ATOM, {"read", "screenshot"}) is None
    assert route_index_for(GEOMETRY_ATOM, {"read", "screenshot", "geometry_probe"}) == 0


def test_a_contract_the_channel_cannot_cover_is_refused_by_name():
    from app.services.lean_assertion.recovery import contract_covered

    reason = contract_covered(GEOMETRY_ATOM, {"status": "PASS", "evidence_route": None})
    assert reason and "common evidence" in reason
    # A row that DID name a route is describable and must not be refused.
    assert contract_covered(GEOMETRY_ATOM, {"status": "PASS", "evidence_route": 0}) is None
    # A contract without alternatives never needs a route at all.
    assert contract_covered({"contract": {"evidence": [{"kind": "state"}]}},
                            {"status": "PASS"}) is None


def test_an_uncoverable_atom_does_not_discard_its_siblings():
    """One atom the contract cannot describe must not take the channel's other verdicts with it."""
    from app.services.lean_assertion import recovery

    spec = {"detailed_rubrics": {"rubrics": [{
        "criterion_id": "C1", "original_text": "c1", "unresolved": [],
        "atoms": [
            {**{k: v for k, v in GEOMETRY_ATOM.items()}, "id": "C1.a1", "dimension": "FUNCTIONAL",
             "category": "BEHAVIOR", "role": "CORE"},
            {"id": "C1.a2", "dimension": "FUNCTIONAL", "category": "BEHAVIOR", "role": "CORE",
             "contract": {"evidence": [{"kind": "state"}],
                          "evidence_any_of": [[{"kind": "state"}]]}},
        ]}]},
        "input": {"rubrics": [{"id": "C1", "text": "c1", "weight": 1}]}}
    criteria = [{"id": "C1", "text": "c1", "weight": 1}]

    def diag(atom_id):
        return {"id": f"{atom_id}/default", "atom_id": atom_id, "case_id": "default",
                "criterion_id": "C1", "case_text": "case", "dimension": "FUNCTIONAL",
                "category": "BEHAVIOR", "role": "CORE", "status": "UNKNOWN",
                "judgment_completed": False, "unknown_reason": "unplannable_adapter_route",
                "reasoning": "the builder declined the route", "evidence_refs": []}

    results = [{"criterion_id": "C1", "diagnostics": [diag("C1.a1"), diag("C1.a2")]}]
    decided = {
        # No route can be named: geometry is common evidence and no channel reads it.
        "C1.a1": {"id": "C1.a1/state-assertion", "atom_id": "C1.a1", "case_id": "default",
                  "criterion_id": "C1", "status": "PASS", "evidence_route": None,
                  "reasoning": "the reading shows it",
                  "judgment_completed": True, "evidence_refs": []},
        # Ordinary state-only atom: must still be published as PASS.
        "C1.a2": {"id": "C1.a2/state-assertion", "atom_id": "C1.a2", "case_id": "default",
                  "criterion_id": "C1", "status": "PASS", "evidence_route": 0,
                  "reasoning": "the reading shows it",
                  "judgment_completed": True, "evidence_refs": []},
    }
    merged, notes = recovery.merge(results, decided, criteria=criteria, specification=spec)
    reasons = notes["not_replaced_reasons"]
    assert "C1.a1" in reasons and "common evidence" in reasons["C1.a1"]
    assert "C1.a2" not in reasons
    statuses = {p["atom_id"]: p["status"] for p in merged[0]["diagnostics"]}
    assert statuses["C1.a1"] == "UNKNOWN", "the uncoverable atom keeps its original diagnostic"
    assert statuses["C1.a2"] == "PASS", "the sibling verdict must still be published"

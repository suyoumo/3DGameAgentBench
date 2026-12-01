from app.services.lean_assertion.agent_loop import route_index_for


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

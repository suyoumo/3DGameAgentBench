"""A host-bound fresh case retains the original page's native evidence rules."""
from copy import deepcopy

import pytest

from app.services.atomic_scene import (
    _navigation_upper_bound, _pre_input_window_gap, _required_phase_gap,
)
from app.services.scene_harness import InvalidAttempt
from test_initial_view_evidence import initial_view, validate
from test_navigation_deadline import aggregate, wait_case
from test_pre_input_window import observations
from test_action_response_binding import fixture as response_fixture, gap as response_gap


FRESH = {"start": None, "invoked": False}


def native_guard(kind, receipt):
    binding, runtime = observations()
    binding.required_phase = "ready"
    runtime["atomic_checks"] = [binding.model_dump()]
    runtime["navigation"]["page_clock"]["now_ms"] = 10
    event = runtime["events"][0]
    event.update(action_index=0, action=runtime["actions"][0]["action"])
    if receipt is not ...:
        runtime["plugin_preparation"] = deepcopy(receipt)
    if kind == "pre_input":
        return _pre_input_window_gap([({"kind": "image", "event_index": 0}, event)], binding, runtime)
    if kind == "phase":
        return _required_phase_gap([({"kind": "state", "event_index": 0}, event)], binding, runtime)
    return _navigation_upper_bound([({"kind": "image", "event_index": 0}, event)],
                                   binding, runtime["navigation"], runtime)


@pytest.mark.parametrize("kind", ["pre_input", "phase", "navigation"])
def test_explicit_uninvoked_fresh_start_keeps_native_evidence(kind):
    original = native_guard(kind, ...)
    assert original if kind == "navigation" else original is None
    assert native_guard(kind, FRESH) == original


@pytest.mark.parametrize("kind", ["pre_input", "phase", "navigation"])
@pytest.mark.parametrize("receipt", [
    {"start": "phase2", "invoked": False},
    {"start": None, "invoked": True},
    {"start": None, "invoked": 0},
    {"start": None},
    {"invoked": False},
    {},
    None,
    {**FRESH, "invocation_attempted": True},
    {**FRESH, "status": "prepared"},
    {**FRESH, "arrival": {"ready": True}},
    {**FRESH, "resume_settled": True},
])
def test_incomplete_or_prepared_plugin_receipts_cannot_claim_a_fresh_page(kind, receipt):
    result = native_guard(kind, receipt)
    if kind == "navigation":
        assert result == []
    else:
        assert "unprepared original page" in result


def test_fresh_case_can_score_its_original_pre_input_image_and_phase(initial_view):
    _, _, runtime, check, _ = initial_view
    validate(initial_view)
    runtime["plugin_preparation"] = deepcopy(FRESH)
    before = deepcopy(initial_view[:-1])
    validate(initial_view)
    assert initial_view[:-1] == before
    assert check["status"] == "PASS"


def test_fresh_case_can_score_its_native_wait_completion_before_navigation_deadline():
    case = wait_case()
    assert aggregate(case)["scene_status"] == "PASS"
    case[3][0]["plugin_preparation"] = deepcopy(FRESH)
    assert aggregate(case)["scene_status"] == "PASS"


def test_fresh_case_keeps_native_action_response_timing():
    values = response_fixture()
    assert response_gap(values, "PASS") is None
    values[3]["plugin_preparation"] = deepcopy(FRESH)
    assert response_gap(values, "PASS") is None


@pytest.mark.parametrize("receipt", [
    None, {}, {"invoked": False}, {"start": None}, {"start": "phase2", "invoked": False},
    {"start": None, "invoked": True}, {**FRESH, "status": "prepared"},
])
def test_action_response_rejects_incomplete_or_prepared_receipts(receipt):
    values = response_fixture()
    values[3]["plugin_preparation"] = deepcopy(receipt)
    assert "unprepared original page" in response_gap(values, "PASS")


@pytest.mark.parametrize("defect,match", [
    ("prepared_event", "No evidence"),
    ("wrong_phase", "Required phase"),
    ("post_input", "outside"),
    ("state_write", "unprepared original page"),
])
def test_fresh_receipt_does_not_relax_other_original_page_requirements(initial_view, defect, match):
    _, _, runtime, _, _ = initial_view
    runtime["plugin_preparation"] = deepcopy(FRESH)
    event = runtime["events"][0]
    if defect == "prepared_event":
        event["stage"] = "prepared"
    elif defect == "wrong_phase":
        event["state"]["phase"] = "running"
    elif defect == "post_input":
        event["capture"]["screenshot"]["host_end"]["monotonic_ms"] = 100
    else:
        runtime["preparation"]["expression"] = "window.game.reset()"
    with pytest.raises(InvalidAttempt, match=match):
        validate(initial_view)

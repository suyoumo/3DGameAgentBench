"""Initial-view evidence admissibility, not image semantics or judge accuracy.

The tiny PNG only exercises archived image references. No browser or model runs.
"""
import base64
from copy import deepcopy

import pytest

from app.services.atomic_scene import _runtime_refs, validate_atomic_evidence
from app.services.scene_harness import InvalidAttempt
from test_pre_input_window import observations


@pytest.fixture
def initial_view(tmp_path):
    binding, runtime = observations()
    binding.required_phase = "ready"
    runtime["atomic_checks"] = [binding.model_dump()]
    runtime["events"][0]["stage"] = "original"
    image = tmp_path / "screenshots" / "fixture.png"
    image.parent.mkdir()
    image.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
        "+A8AAQUBAScY42YAAAAASUVORK5CYII="))
    for event in runtime["events"]:
        event["screenshot"] = "screenshots/fixture.png"
    atom = {
        "template": {"throughout": False, "temporal_mode": None},
        "contract": {
            "expected": "A readable title appears on the Ready page before Enter.",
            "evidence": [{"kind": "image", "requirement": "Rendered Ready title"}],
        },
    }
    check = {
        "status": "PASS",
        "evidence_refs": [{"kind": kind, "event_index": 0} for kind in ("image", "state")],
    }
    return atom, binding, runtime, check, tmp_path


def validate(data):
    atom, binding, runtime, check, work = data
    resolved = _runtime_refs(check["evidence_refs"], runtime, work)
    validate_atomic_evidence(atom, check, resolved, binding=binding, runtime=runtime, work=work)


@pytest.mark.parametrize("event_index", [0, 1], ids=["original", "after-wait"])
@pytest.mark.parametrize("status", ["PASS", "FAIL"])
def test_native_ready_point_evidence_does_not_require_prior_input(initial_view, event_index, status):
    atom, _, runtime, check, _ = initial_view
    check["status"] = status
    for ref in check["evidence_refs"]:
        ref["event_index"] = event_index
    if status == "FAIL":
        check["failure_evidence"] = {
            "basis": "observed_counterexample",
            "contract_quote": atom["contract"]["expected"],
            "observed_violation": "The title is absent from the cited Ready image.",
            "preconditions": "The native page is Ready before Enter.",
            "why_not_pending": "This is an initial-view obligation at this captured point.",
        }
    before = deepcopy((atom, runtime, check))
    validate(initial_view)
    assert (atom, runtime, check) == before


@pytest.mark.parametrize("defect, message", [
    ("prepared_only", "No evidence"),
    ("post_input", "outside"),
    ("no_image", "No evidence|Image/video obligations"),
    ("no_phase_state", "Required phase"),
    ("different_document", "original document"),
    ("changed_preparation", "unprepared original page"),
    ("plugin_preparation", "unprepared original page"),
    ("missing_input_receipt", "native input receipt"),
    ("earlier_input", "only waits"),
    ("missing_pre_input_binding", "No evidence"),
    ("missing_phase_binding", "No evidence"),
    ("throughout", "No evidence"),
    ("temporal_response", "No evidence"),
    ("video", "No evidence"),
    ("context_only_image", "No evidence"),
    ("missing_screenshot_pointer", "no rendered screenshot"),
    ("screenshot_at_input_edge", "outside"),
    ("missing_image_file", "referenced screenshot is missing"),
])
def test_initial_view_keeps_phase_window_image_and_temporal_requirements(initial_view, defect, message):
    atom, binding, runtime, check, work = initial_view
    original = runtime["events"][0]
    if defect == "prepared_only":
        original["stage"] = "prepared"
    elif defect == "post_input":
        for ref in check["evidence_refs"]:
            ref["event_index"] = 2
    elif defect in {"no_image", "no_phase_state"}:
        omitted = "image" if defect == "no_image" else "state"
        check["evidence_refs"] = [ref for ref in check["evidence_refs"] if ref["kind"] != omitted]
    elif defect == "different_document":
        original["capture"]["screenshot"]["page_clock_after"]["time_origin_ms"] += 1
    elif defect == "changed_preparation":
        runtime["preparation"]["expression"] = "window.game.reset()"
    elif defect == "plugin_preparation":
        runtime["plugin_preparation"] = {"invoked": True}
    elif defect == "missing_input_receipt":
        runtime["actions"][1]["input_edges"] = []
    elif defect == "earlier_input":
        runtime["actions"][0]["action"]["kind"] = "press"
    elif defect == "missing_pre_input_binding":
        binding.observe_before_action = None
    elif defect == "missing_phase_binding":
        binding.required_phase = None
    elif defect == "throughout":
        atom["template"]["throughout"] = True
    elif defect == "temporal_response":
        atom["template"]["temporal_mode"] = "response_delay"
    elif defect == "video":
        atom["contract"]["evidence"][0]["kind"] = "video"
    elif defect == "context_only_image":
        atom["contract"]["evidence"][0]["temporal_role"] = "context"
    elif defect == "missing_screenshot_pointer":
        original.pop("screenshot")
    elif defect == "screenshot_at_input_edge":
        original["capture"]["screenshot"]["host_end"]["monotonic_ms"] = (
            runtime["actions"][1]["input_edges"][0]["host_start"]["monotonic_ms"])
    elif defect == "missing_image_file":
        (work / original["screenshot"]).unlink()
    with pytest.raises(InvalidAttempt, match=message):
        validate(initial_view)

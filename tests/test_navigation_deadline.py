"""A frozen navigation deadline applies beyond the single-original-frame shortcut."""
from copy import deepcopy

import pytest

from app.services.atomic_scene import aggregate_atomic
from app.services.scene_harness import InvalidAttempt, Plan
from test_atomic_scene import criteria, navigation_case


def wait_case():
    spec, plan, raw, runtime = navigation_case()
    scene = plan["scenarios"][0]
    scene["actions"] = [{"kind": "wait", "ms": 100}, {"kind": "wait", "ms": 100}]
    row = runtime[0]
    row["preparation"] = {"validated": True, "expression": "null"}
    row["actions"] = [
        {"action_index": index, "action": action, "input_edges": []}
        for index, action in enumerate(scene["actions"])
    ]
    prepared = deepcopy(row["events"][0])
    prepared.update(stage="prepared", screenshot="screenshots/prepared.png")
    row["events"].append(prepared)
    for index, end in enumerate([500, 1200]):
        row["events"].append({
            "stage": "action", "action_index": index, "action": scene["actions"][index],
            "t_ms": end, "screenshot": f"screenshots/wait-{index}.png",
            "capture": {"screenshot": {
                "page_clock_before": {"time_origin_ms": 10000, "now_ms": end - 20},
                "page_clock_after": {"time_origin_ms": 10000, "now_ms": end},
            }},
        })
    check = raw["scenarios"][0]["checks"][0]
    check["evidence_refs"] = [{"kind": "image", "event_index": 2}, {"kind": "image", "event_index": 3}]
    check["temporal_evidence"]["completion_ref"] = {"kind": "image", "event_index": 2}
    return spec, plan, raw, runtime


def aggregate(case):
    spec, plan, raw, runtime = case
    return aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)[0]


def test_two_late_frames_cannot_bypass_navigation_deadline():
    case = wait_case()
    _, _, raw, runtime = case
    event = runtime[0]["events"][2]
    event["capture"]["screenshot"]["page_clock_after"]["now_ms"] = 1100
    event["t_ms"] = 1100
    with pytest.raises(InvalidAttempt, match="unsupported PASS"):
        aggregate(case)
    # The failed proof is not silently converted into a game failure.
    assert raw["scenarios"][0]["checks"][0]["status"] == "PASS"


@pytest.mark.parametrize("defect", ["different_origin", "missing_clock", "reversed", "before_navigation",
                                   "nonfinite", "late"])
def test_completion_clock_must_support_the_bound_even_with_extra_frames(defect):
    case = wait_case()
    capture = case[3][0]["events"][2]["capture"]["screenshot"]
    if defect == "different_origin":
        capture["page_clock_after"]["time_origin_ms"] = 20000
    elif defect == "missing_clock":
        del capture["page_clock_before"]
    elif defect == "reversed":
        capture["page_clock_before"]["now_ms"] = 501
    elif defect == "before_navigation":
        capture["page_clock_before"]["now_ms"] = 99
    elif defect == "nonfinite":
        capture["page_clock_after"]["now_ms"] = float("nan")
    else:
        capture["page_clock_after"]["now_ms"] = 1000.001
    with pytest.raises(InvalidAttempt, match="unsupported PASS"):
        aggregate(case)


@pytest.mark.parametrize("completion", [None, {"kind": "image", "event_index": 0},
                                      {"kind": "image", "event_index": 3},
                                      {"kind": "image", "event_index": True},
                                      {"kind": "state", "event_index": 2},
                                      {"kind": "image", "sample_index": 2},
                                      {"kind": "image", "event_index": 2, "claim": "visible"}])
def test_multiple_images_need_an_exact_cited_completion_reference(completion):
    case = wait_case()
    temporal = case[2]["scenarios"][0]["checks"][0]["temporal_evidence"]
    if completion is None:
        temporal.pop("completion_ref")
    else:
        temporal["completion_ref"] = completion
    with pytest.raises(InvalidAttempt, match="unsupported PASS"):
        aggregate(case)


def test_single_wait_frame_before_deadline_can_prove_upper_bound():
    case = wait_case()
    check = case[2]["scenarios"][0]["checks"][0]
    check["evidence_refs"] = [{"kind": "image", "event_index": 2}]
    check["temporal_evidence"].pop("completion_ref")
    assert aggregate(case)["scene_status"] == "PASS"


@pytest.mark.parametrize("defect", ["preparation", "plugin", "input", "prior_input", "reload", "missing_receipt"])
def test_wait_completion_cannot_include_preparation_input_or_reload(defect):
    case = wait_case()
    row = case[3][0]
    if defect == "preparation":
        row["preparation"]["expression"] = "window.forceReady()"
    elif defect == "plugin":
        row["plugin_preparation"] = {"status": "prepared"}
    elif defect == "missing_receipt":
        row["actions"][0].pop("input_edges")
    elif defect == "prior_input":
        # Select the second wait frame, now within the deadline, after an input.
        case[2]["scenarios"][0]["checks"][0]["temporal_evidence"]["completion_ref"]["event_index"] = 3
        row["events"][3]["capture"]["screenshot"]["page_clock_before"]["now_ms"] = 600
        row["events"][3]["capture"]["screenshot"]["page_clock_after"]["now_ms"] = 700
        row["actions"][0]["action"] = {"kind": "press", "key": "Enter"}
    else:
        row["actions"][0]["action"] = {"kind": "reload" if defect == "reload" else "press"}
    with pytest.raises(InvalidAttempt, match="unsupported PASS"):
        aggregate(case)


def test_early_completion_keeps_late_context_and_original_single_frame_compatibility():
    assert aggregate(navigation_case())["scene_status"] == "PASS"
    case = wait_case()
    check = case[2]["scenarios"][0]["checks"][0]
    check["evidence_refs"].append({"kind": "image", "event_index": 0})
    check["temporal_evidence"]["completion_ref"] = {"kind": "image", "event_index": 0}
    # Later inputs do not erase an earlier independently valid launch witness.
    case[3][0]["actions"][1]["action"] = {"kind": "press", "key": "Enter"}
    assert aggregate(case)["scene_status"] == "PASS"


def test_wait_completion_exactly_at_deadline_is_inclusive():
    case = wait_case()
    case[3][0]["events"][2]["capture"]["screenshot"]["page_clock_after"]["now_ms"] = 1000
    assert aggregate(case)["scene_status"] == "PASS"


def test_no_deadline_and_unknown_keep_existing_behavior():
    case = wait_case()
    case[1]["scenarios"][0]["atomic_checks"][0]["navigation_deadline_ms"] = None
    check = case[2]["scenarios"][0]["checks"][0]
    check["temporal_evidence"].pop("completion_ref")
    assert aggregate(case)["scene_status"] == "PASS"
    case = wait_case()
    check = case[2]["scenarios"][0]["checks"][0]
    check.update(status="UNKNOWN", unknown_reason="No trusted deadline witness.")
    check.pop("temporal_evidence")
    assert aggregate(case)["scene_status"] == "UNKNOWN"


def test_throughout_does_not_bypass_a_declared_response_deadline():
    case = wait_case()
    case[0]["detailed_rubrics"]["rubrics"][0]["atoms"][0]["template"]["throughout"] = True
    row = case[3][0]
    extra = deepcopy(row["events"][-1])
    extra["t_ms"] = 1400
    extra["capture"]["screenshot"]["page_clock_after"]["now_ms"] = 1400
    row["events"].append(extra)
    check = case[2]["scenarios"][0]["checks"][0]
    check["evidence_refs"].append({"kind": "image", "event_index": 4})
    check["temporal_evidence"]["completion_ref"] = {"kind": "image", "event_index": 3}
    with pytest.raises(InvalidAttempt, match="unsupported PASS"):
        aggregate(case)


@pytest.mark.parametrize("route", ["state_only", "context_image", "state_alternative",
                                 "common_proof", "selected_proof"])
def test_navigation_deadline_uses_selected_temporal_proof_requirements(route):
    case = wait_case()
    atom = case[0]["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom.update(dimension="LOGIC", category="MECHANICS")
    state = {"kind": "state", "requirement": "native response observed within 1000 ms"}
    context = {"kind": "image", "requirement": "same-session context", "temporal_role": "context"}
    proof = {"kind": "image", "requirement": "visible before the deadline", "temporal_role": "proof"}
    contract = atom["contract"]
    contract["evidence"] = [state]
    check = case[2]["scenarios"][0]["checks"][0]
    check["evidence_refs"] = [{"kind": "state", "event_index": 2},
                              {"kind": "state", "event_index": 3}]
    check["temporal_evidence"] = {
        "basis": "sampled_state",
        "reasoning": "The native state is already ready in the two observations completed before 1000 ms."}
    for index, end in [(2, 500), (3, 800)]:
        event = case[3][0]["events"][index]
        event.update(state={"ready": True}, t_ms=end)
        event["capture"]["screenshot"]["page_clock_before"]["now_ms"] = end - 20
        event["capture"]["screenshot"]["page_clock_after"]["now_ms"] = end
    if route != "state_only":
        check["evidence_refs"].append({"kind": "image", "event_index": 2})
        contract["evidence"].append(proof if route == "common_proof" else context)
    if route in {"state_alternative", "common_proof", "selected_proof"}:
        contract["evidence_any_of"] = [[proof], [state]]
        check["evidence_route"] = 0 if route == "selected_proof" else 1
    if route in {"common_proof", "selected_proof"}:
        with pytest.raises(InvalidAttempt, match="unsupported PASS"):
            aggregate(case)
    else:
        assert aggregate(case)["scene_status"] == "PASS"

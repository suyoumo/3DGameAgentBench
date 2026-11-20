"""Measured input boundaries, not requested wait time, select a short-input case."""
from copy import deepcopy

import pytest
from pydantic import ValidationError

from app.services.atomic_scene import aggregate_atomic
from app.services.input_timing import frozen_duration_matches
from app.services.scene_harness import AtomicCheck, InvalidAttempt, Plan
from test_atomic_scene import candidate, criteria, failure_evidence, specification, verdict


QUOTE = "Release J within 150 ms."


def fixture(up_start=182, up_end=184, status="PASS"):
    spec = specification()
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["contract"]["input_or_trigger"] = QUOTE
    raw_plan = candidate(spec)
    scene = raw_plan["scenarios"][0]
    scene["actions"] = [{"kind": "hold", "key": "j", "ms": 80}]
    scene["atomic_checks"][0]["input_duration"] = {
        "action_index": 0, "maximum_ms": 150, "contract_quote": QUOTE,
    }
    action = {"kind": "hold", "key": "j", "ms": 80}
    edge = lambda kind, a, b: {
        "kind": kind, "key": "j", "host_start": {"monotonic_ms": a},
        "host_end": {"monotonic_ms": b},
    }
    runtime = [{
        "id": "shot", "criterion_id": "C1", "errors": [],
        "actions": [{"action_index": 0, "action": action, "input_edges": [
            edge("key_down", 100, 102), edge("key_up", up_start, up_end)]}],
        "events": [{"stage": "action", "action_index": 0, "action": action,
                    "t_ms": 999, "state": {"count": 1}}],
    }]
    raw = verdict(spec)
    check = raw["scenarios"][0]["checks"][0]
    check["evidence_refs"] = [
        {"kind": "state", "event_index": 0}, {"kind": "event", "event_index": 0}]
    check["status"] = status
    if status == "FAIL":
        check["failure_evidence"] = failure_evidence(spec)
    if status == "UNKNOWN":
        check["unknown_reason"] = "Input duration crosses the threshold; acquire again."
    return spec, raw_plan, raw, runtime


def run(parts):
    spec, raw_plan, raw, runtime = parts
    return aggregate_atomic(Plan.model_validate(raw_plan), raw, criteria(spec), spec, runtime)


@pytest.mark.parametrize("status", ["PASS", "FAIL"])
def test_measured_short_input_supports_either_observed_outcome(status):
    parts = fixture(status=status)
    before = deepcopy(parts)
    assert run(parts)[0]["diagnostics"][0]["status"] == status
    assert parts == before


@pytest.mark.parametrize("up_start,up_end", [(253, 255), (249, 252), (248, 250)])
@pytest.mark.parametrize("status", ["PASS", "FAIL"])
def test_long_crossing_or_quantized_boundary_is_not_a_short_input(up_start, up_end, status):
    with pytest.raises(InvalidAttempt, match="Input duration.*UNKNOWN"):
        run(fixture(up_start, up_end, status))


def test_boundary_unknown_is_retained():
    assert run(fixture(249, 252, "UNKNOWN"))[0]["diagnostics"][0]["status"] == "UNKNOWN"


@pytest.mark.parametrize("defect", ["no_event", "wrong_event", "reversed", "missing_edge", "key_mismatch"])
def test_input_binding_cannot_be_bypassed_by_omitting_or_substituting_measurement(defect):
    parts = fixture()
    _, _, raw, runtime = parts
    check = raw["scenarios"][0]["checks"][0]
    edges = runtime[0]["actions"][0]["input_edges"]
    if defect == "no_event":
        check["evidence_refs"].pop()
    elif defect == "wrong_event":
        runtime[0]["events"][0]["action_index"] = 1
    elif defect == "reversed":
        edges[1]["host_end"]["monotonic_ms"] = 90
    elif defect == "missing_edge":
        edges.pop()
    else:
        edges[1]["key"] = "k"
    with pytest.raises(InvalidAttempt, match="Input duration"):
        run(parts)


def test_binding_quote_must_be_part_of_frozen_contract():
    parts = fixture()
    parts[1]["scenarios"][0]["atomic_checks"][0]["input_duration"]["contract_quote"] = "invented"
    with pytest.raises(InvalidAttempt, match="contract_quote"):
        run(parts)


def test_threshold_cannot_exceed_the_quoted_original_limit():
    parts = fixture(253, 255)
    parts[1]["scenarios"][0]["atomic_checks"][0]["input_duration"]["maximum_ms"] = 200
    with pytest.raises(InvalidAttempt, match="maximum_ms.*contract_quote"):
        run(parts)


@pytest.mark.parametrize("quote", ["within 150 ms", "0.15 seconds", "0.15秒", "在150毫秒内", "`0.15` seconds"])
def test_unambiguous_explicit_units_match(quote):
    assert frozen_duration_matches(150, quote)


@pytest.mark.parametrize("quote", ["0.15 s or 200 ms", "around a short moment", "150 fps"])
def test_ambiguous_or_absent_duration_is_not_inferred(quote):
    assert not frozen_duration_matches(150, quote)


@pytest.mark.parametrize("release", [None, "key_up", "hold", "press", "blur"])
def test_an_earlier_held_key_must_be_released_before_measuring_a_new_hold(release):
    parts = fixture()
    _, plan, _, runtime = parts
    actions = [{"kind": "key_down", "key": "j"}]
    if release:
        actions.append({"kind": release, "key": "j"})
    offset = len(actions)
    scene = plan["scenarios"][0]
    scene["actions"] = actions + scene["actions"]
    scene["atomic_checks"][0]["input_duration"]["action_index"] = offset
    runtime[0]["actions"][0]["action_index"] = offset
    runtime[0]["actions"] = [
        {"action_index": i, "action": action} for i, action in enumerate(actions)
    ] + runtime[0]["actions"]
    if release == "blur":
        runtime[0]["actions"][1]["input_edges"] = [{
            "kind": "blur", "key": "j",
            "host_start": {"monotonic_ms": 40}, "host_end": {"monotonic_ms": 80},
        }]
    runtime[0]["events"][0]["action_index"] = offset
    if release:
        assert run(parts)[0]["diagnostics"][0]["status"] == "PASS"
    else:
        with pytest.raises(InvalidAttempt, match="fresh native hold"):
            run(parts)


@pytest.mark.parametrize("blur_key,edge_key", [("j", None), ("j", "k"), ("k", "k")])
def test_blur_does_not_clear_a_held_key_without_a_matching_release(blur_key, edge_key):
    parts = fixture()
    _, plan, _, runtime = parts
    actions = [{"kind": "key_down", "key": "j"}, {"kind": "blur", "key": blur_key}]
    scene = plan["scenarios"][0]
    scene["actions"] = actions + scene["actions"]
    scene["atomic_checks"][0]["input_duration"]["action_index"] = 2
    capture = runtime[0]
    hold = capture["actions"][0]
    hold["action_index"] = capture["events"][0]["action_index"] = 2
    capture["actions"] = [
        {"action_index": 0, "action": actions[0]},
        {"action_index": 1, "action": actions[1], "input_edges": [] if edge_key is None else [{
            "kind": "blur", "key": edge_key,
            "host_start": {"monotonic_ms": 40}, "host_end": {"monotonic_ms": 80},
        }]},
        hold,
    ]
    with pytest.raises(InvalidAttempt, match="fresh native hold"):
        run(parts)


@pytest.mark.parametrize("maximum", [True, 0, -1, float("nan"), float("inf"), "150"])
def test_invalid_maximum_is_rejected(maximum):
    parts = fixture()
    parts[1]["scenarios"][0]["atomic_checks"][0]["input_duration"]["maximum_ms"] = maximum
    with pytest.raises(ValidationError):
        run(parts)


def test_unbound_checks_keep_historical_serialized_shape():
    check = AtomicCheck(atom_id="C.a1", case_id="default")
    assert "input_duration" not in check.model_dump()
    assert "action_response" not in check.model_dump()
    assert AtomicCheck.model_validate(check.model_dump()).model_dump() == check.model_dump()


def test_binding_requires_a_real_hold_in_the_plan():
    parts = fixture()
    parts[1]["scenarios"][0]["actions"][0]["kind"] = "press"
    with pytest.raises(ValidationError, match="input_duration"):
        run(parts)

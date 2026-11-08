"""Response deadlines use native input/observation bounds, not late screenshots."""
from copy import deepcopy

import pytest
from pydantic import ValidationError

from app.services.action_timing import (
    ActionResponse, action_response_contract_gap, action_response_gap,
    derive_action_timing_bounds,
)


SOURCE = {"kind": "source", "path": "index.html", "sha256": "a" * 64,
          "quote": "publish({phase, tick}); // reviewed same-snapshot monotonic fixture"}


def stamp(ms):
    return {"monotonic_ms": ms, "wall_time_ms": 1000000 + ms}


def interval(start, end):
    return {"host_start": stamp(start), "host_end": stamp(end)}


def action(kind="press", key="Enter"):
    return {"kind": kind, "key": key, "button": "left", "ms": 0}


def observed(stage, start, end, phase, tick, *, owner=None, command=None):
    value = {
        "stage": stage, "state": {"phase": phase, "tick": tick},
        "t_ms": end + 70, "action": command,
        "capture": {"observation": interval(start, end),
                    "screenshot": {**interval(end + 1, end + 70),
                                   "page_clock_before": {"time_origin_ms": 9999, "now_ms": end + 1},
                                   "page_clock_after": {"time_origin_ms": 9999, "now_ms": end + 70}}},
    }
    if owner is not None:
        value["action_index"] = owner
    return value


def fixture(*, later=((350, 352, "done", 2),), pending=False):
    """One fresh page, one Enter, then waits. Source semantics are fixture-reviewed."""
    atom = {"template": {"temporal_mode": "response_delay"},
            "contract": {"expected": "After Enter, phase reaches done within 400 ms.",
                         "evidence": [{"kind": kind} for kind in ("state", "event", "source")]}}
    binding = {"deadline_ms": 400, "contract_quote": "within 400 ms",
               "action_index": 0, "input_edge_index": 0,
               "completion": {"path": "phase", "value": "done"}}
    if pending:
        binding["pending_snapshot"] = {
            "pending": {"path": "phase", "value": "pending"}, "tick_path": "tick",
            "monotonicity_reviewed": True, "snapshot_freshness_reviewed": True,
            "monotonicity_source_refs": [deepcopy(SOURCE)],
            "snapshot_source_refs": [deepcopy(SOURCE)],
        }
    command = action()
    edge = {"kind": "press", "key": "Enter", "button": "left", **interval(100, 102)}
    runtime = {
        "navigation": {"host_before": stamp(0), "host_after": stamp(1),
                       "page_clock": {"time_origin_ms": 9999, "now_ms": 2}},
        "preparation": {"validated": True, "expression": "null"},
        "actions": [{"action_index": 0, "action": command, "input_edges": [edge],
                     **interval(99, 103)}],
        "events": [observed("original", 20, 21, "pending", 0),
                   observed("prepared", 25, 26, "pending", 0),
                   observed("action", 105, 106, "pending", 1, owner=0, command=command)],
        "samples": [],
    }
    previous_end = 176
    for index, (start, end, phase, tick) in enumerate(later, 1):
        command = action("wait", "")
        runtime["actions"].append({"action_index": index, "action": command, "input_edges": [],
                                   **interval(previous_end + 1, start - 1)})
        runtime["events"].append(observed("action", start, end, phase, tick, owner=index, command=command))
        previous_end = end + 70
    refs = [({"kind": "event", "event_index": 2}, runtime["events"][2])]
    refs += [({"kind": "state", "event_index": i}, event) for i, event in enumerate(runtime["events"])]
    refs.append((deepcopy(SOURCE), {"stage": "source", "source_quote": SOURCE["quote"]}))
    return ActionResponse.model_validate(binding), atom, refs, runtime


def gap(values, status):
    binding, atom, refs, runtime = values
    return action_response_gap(binding, atom, refs, runtime, status)


def test_timely_state_is_pass_even_when_later_screenshot_misses_deadline():
    values = fixture(later=((480, 482, "done", 2),))
    before = deepcopy(values)
    assert gap(values, "PASS") is None
    bounds = derive_action_timing_bounds(*values)
    assert bounds["upper_bound_ms"] == pytest.approx(382.001)
    assert values[3]["events"][-1]["t_ms"] - 100 > 400
    assert bounds["completion_ref"] == {"kind": "state", "event_index": 3}
    assert bounds["lower_bound_ms"] is None
    assert values == before


def test_late_first_success_is_neither_timely_pass_nor_timeout_fail():
    values = fixture(later=((600, 602, "done", 2),))
    assert "upper bound exceeds" in gap(values, "PASS")
    assert "only an upper bound" in gap(values, "FAIL")
    assert gap(values, "UNKNOWN") is None


def test_true_late_pending_can_fail_without_a_completed_observation():
    values = fixture(later=((550, 552, "pending", 2), (700, 702, "pending", 3)), pending=True)
    assert gap(values, "FAIL") is None
    bounds = derive_action_timing_bounds(*values)
    # The lower bound belongs to P1, not the later P2 read.
    assert bounds["lower_bound_ms"] == pytest.approx(447.999)
    assert bounds["pending_refs"] == [{"kind": "state", "event_index": 3},
                                     {"kind": "state", "event_index": 4}]
    assert bounds["upper_bound_ms"] is None
    assert gap(values, "PASS") is not None


def test_true_late_pending_remains_fail_when_later_completion_is_captured():
    values = fixture(later=((550, 552, "pending", 2), (700, 702, "pending", 3),
                            (850, 852, "done", 4)), pending=True)
    assert gap(values, "FAIL") is None
    bounds = derive_action_timing_bounds(*values)
    assert bounds["lower_bound_ms"] == pytest.approx(447.999)
    assert bounds["upper_bound_ms"] == pytest.approx(752.001)


def test_second_late_pending_cannot_supply_the_first_reads_lower_bound():
    values = fixture(later=((450, 452, "pending", 2), (700, 702, "pending", 3)), pending=True)
    assert "lower bound does not exceed" in gap(values, "FAIL")
    assert derive_action_timing_bounds(*values)["lower_bound_ms"] == pytest.approx(347.999)


@pytest.mark.parametrize("ticks", [(2, 2), (2, 1)])
def test_unchanged_or_reversed_snapshot_tick_does_not_prove_timeout(ticks):
    values = fixture(later=((550, 552, "pending", ticks[0]), (700, 702, "pending", ticks[1])), pending=True)
    assert gap(values, "FAIL") is not None


def test_uncited_completion_prevents_cherry_picking_a_later_pending_pair():
    values = fixture(later=((350, 352, "done", 2), (550, 552, "pending", 3),
                            (700, 702, "pending", 4)), pending=True)
    values[2][:] = [(ref, event) for ref, event in values[2]
                    if ref != {"kind": "state", "event_index": 3}]
    assert "contradicts" in gap(values, "FAIL")


def test_uncited_tick_reset_prevents_cherry_picking_a_fresh_pair():
    values = fixture(later=((350, 352, "pending", 8), (550, 552, "pending", 2),
                            (700, 702, "pending", 3)), pending=True)
    values[2][:] = [(ref, event) for ref, event in values[2]
                    if ref != {"kind": "state", "event_index": 3}]
    assert "reversed/reset" in gap(values, "FAIL")


def test_success_already_present_before_input_is_not_a_response_to_it():
    values = fixture()
    values[3]["events"][1]["state"]["phase"] = "done"
    assert "already observed before" in gap(values, "PASS")


@pytest.mark.parametrize("mutation,expected", [
    (lambda b, a, r, rt: rt["preparation"].update(expression="seedState()"), "unprepared"),
    (lambda b, a, r, rt: rt.update(plugin_preparation={"invoked": True}), "unprepared"),
    (lambda b, a, r, rt: rt["actions"][1]["action"].update(kind="reload"), "reloads"),
    (lambda b, a, r, rt: rt["actions"][1]["action"].update(kind="press"), "only waits"),
    (lambda b, a, r, rt: rt["actions"][0]["input_edges"][0].update(kind="wait"), "native input edge"),
    (lambda b, a, r, rt: rt["actions"][0]["input_edges"][0].update(key="Space"), "disagrees"),
    (lambda b, a, r, rt: rt["actions"][0]["input_edges"][0]["host_end"].update(monotonic_ms=999), "disagrees"),
    (lambda b, a, r, rt: rt["events"][-1]["capture"]["screenshot"]["page_clock_after"].update(time_origin_ms=8), "document"),
    (lambda b, a, r, rt: rt["events"][-1]["capture"]["observation"]["host_end"].update(monotonic_ms=float("nan")), "bounds"),
])
def test_invalid_native_context_is_a_gap(mutation, expected):
    values = fixture()
    mutation(*values)
    assert expected in gap(values, "PASS")


def test_trigger_cannot_be_inferred_when_event_ref_is_omitted():
    values = fixture()
    values[2][:] = [(ref, event) for ref, event in values[2] if ref["kind"] != "event"]
    assert "cited event" in gap(values, "PASS")


def test_uncited_completion_cannot_be_silently_scored():
    values = fixture()
    values[2][:] = [(ref, event) for ref, event in values[2]
                    if ref != {"kind": "state", "event_index": 3}]
    assert "cited completed" in gap(values, "PASS")


@pytest.mark.parametrize("change", ["missing", "hash", "quote", "unresolved"])
def test_pending_lower_bound_requires_every_exact_frozen_source_reference(change):
    values = fixture(later=((550, 552, "pending", 2), (700, 702, "pending", 3)), pending=True)
    ref, event = values[2][-1]
    if change == "missing":
        values[2].pop()
    elif change == "unresolved":
        event["stage"] = "unvalidated_source"
    else:
        ref["sha256" if change == "hash" else "quote"] += "x"
    assert "every frozen exact source" in gap(values, "FAIL")


@pytest.mark.parametrize("mode", [None, "duration", "interval", "sequence"])
def test_binding_does_not_apply_to_untimed_or_other_temporal_modes(mode):
    values = fixture()
    values[1]["template"]["temporal_mode"] = mode
    assert "response_delay" in action_response_contract_gap(values[0], values[1])


def test_state_timing_cannot_certify_an_image_only_contract():
    values = fixture()
    values[1]["contract"]["evidence"] = [{"kind": "image"}]
    assert "state and input event" in action_response_contract_gap(values[0], values[1])


def test_pending_proof_cannot_borrow_source_authorization_from_an_unselected_route():
    values = fixture(later=((550, 552, "pending", 2), (700, 702, "pending", 3)), pending=True)
    binding, atom, refs, runtime = values
    atom["contract"]["evidence"] = [{"kind": "state"}, {"kind": "event"}]
    atom["contract"]["evidence_any_of"] = [
        [{"kind": "source"}], [{"kind": "image", "temporal_role": "context"}]]
    assert action_response_contract_gap(binding, atom) is None
    assert action_response_gap(binding, atom, refs, runtime, "FAIL", evidence_route=0) is None
    assert "selected frozen evidence route" in action_response_gap(
        binding, atom, refs, runtime, "FAIL", evidence_route=1)
    assert action_response_gap(binding, atom, refs, runtime, "FAIL") is not None


def test_completion_state_must_belong_to_the_selected_route():
    binding, atom, refs, runtime = fixture()
    atom["contract"]["evidence"] = [{"kind": "event"}]
    atom["contract"]["evidence_any_of"] = [[{"kind": "state"}], [{"kind": "image"}]]
    assert action_response_gap(binding, atom, refs, runtime, "PASS", evidence_route=0) is None
    assert "selected frozen route" in action_response_gap(
        binding, atom, refs, runtime, "PASS", evidence_route=1)


@pytest.mark.parametrize("entry", [{"kind": "video"}, {"kind": "image"},
                                  {"kind": "image", "temporal_role": "proof"}])
def test_state_deadline_cannot_stand_in_for_required_rendered_timing(entry):
    values = fixture()
    values[1]["contract"]["evidence"].append(entry)
    assert "cannot prove a rendered deadline" in gap(values, "PASS")


def test_context_image_remains_allowed_without_becoming_a_timing_oracle():
    values = fixture()
    values[1]["contract"]["evidence"].append({"kind": "image", "temporal_role": "context"})
    assert gap(values, "PASS") is None


def test_unselected_rendered_route_does_not_block_state_timing_route():
    binding, atom, refs, runtime = fixture()
    atom["contract"]["evidence_any_of"] = [
        [{"kind": "image", "temporal_role": "context"}], [{"kind": "video"}]]
    assert action_response_gap(binding, atom, refs, runtime, "PASS", evidence_route=0) is None
    assert "rendered deadline" in action_response_gap(
        binding, atom, refs, runtime, "PASS", evidence_route=1)


def test_contract_quote_must_be_an_exact_frozen_excerpt():
    values = fixture()
    values[0].contract_quote = "within 200 ms"
    assert "exact frozen contract quote" in action_response_contract_gap(values[0], values[1])


def test_numeric_deadline_cannot_be_relaxed_while_preserving_the_correct_quote():
    values = fixture(later=((600, 602, "done", 2),))
    values[0].deadline_ms = 600
    assert "single explicit duration" in gap(values, "PASS")


@pytest.mark.parametrize("quote", ["within 0.4 seconds", "400毫秒内", "0.4 秒以内"])
def test_deadline_value_is_bound_to_an_equivalent_explicit_unit(quote):
    values = fixture()
    values[0].contract_quote = quote
    values[1]["contract"]["expected"] = quote
    assert gap(values, "PASS") is None


def test_ambiguous_multi_duration_quote_needs_a_narrower_source_excerpt():
    values = fixture()
    values[0].contract_quote = "Wait 1 second, then respond within 400 ms"
    values[1]["contract"]["expected"] = values[0].contract_quote
    assert "single explicit duration" in gap(values, "PASS")


def test_malformed_interval_is_a_gap_instead_of_crashing_the_whole_judgment():
    values = fixture()
    values[3]["events"][-1]["capture"]["observation"] = None
    assert "missing or invalid" in gap(values, "PASS")


@pytest.mark.parametrize("field,value", [
    ("deadline_ms", True), ("deadline_ms", "400"), ("deadline_ms", 0),
    ("deadline_ms", float("nan")), ("deadline_ms", float("inf")),
    ("action_index", True), ("action_index", -1), ("input_edge_index", "0"),
    ("contract_quote", "  "),
])
def test_binding_rejects_coerced_or_invalid_numbers_and_blank_source(field, value):
    data = fixture()[0].model_dump()
    data[field] = value
    with pytest.raises(ValidationError):
        ActionResponse.model_validate(data)


@pytest.mark.parametrize("field,value", [
    ("monotonicity_reviewed", False), ("monotonicity_reviewed", 1),
    ("snapshot_freshness_reviewed", False), ("snapshot_freshness_reviewed", "true"),
])
def test_pending_review_flags_cannot_be_false_or_coerced(field, value):
    data = fixture(pending=True)[0].model_dump()
    data["pending_snapshot"][field] = value
    with pytest.raises(ValidationError):
        ActionResponse.model_validate(data)


def test_quantization_expands_measurement_bounds_without_relaxing_deadline():
    pass_values = fixture(later=((498, 500, "done", 2),))
    assert derive_action_timing_bounds(*pass_values)["upper_bound_ms"] == pytest.approx(400.001)
    assert gap(pass_values, "PASS") is not None
    fail_values = fixture(later=((502, 504, "pending", 2), (700, 702, "pending", 3)), pending=True)
    assert derive_action_timing_bounds(*fail_values)["lower_bound_ms"] == pytest.approx(399.999)
    assert gap(fail_values, "FAIL") is not None


def test_boolean_completion_is_distinct_from_numeric_one():
    values = fixture()
    values[0].completion.value = True
    values[3]["events"][-1]["state"]["phase"] = 1
    assert "cited completed" in gap(values, "PASS")


def test_real_host_sample_is_accepted_but_raf_collection_bounds_are_not():
    values = fixture(later=((600, 602, "done", 2),))
    sample = {"stage": "sample", "action_index": 1, "state": {"phase": "done", "tick": 2},
              "capture": {"observation": interval(450, 452)}, "t_ms": 999}
    values[3]["samples"].append(sample)
    values[2].append(({"kind": "state", "sample_index": 0}, sample))
    assert gap(values, "PASS") is None
    assert derive_action_timing_bounds(*values)["upper_bound_ms"] == pytest.approx(352.001)
    sample["capture"]["host_bounds_scope"] = "whole_collection_not_individual_frame"
    assert "per-frame" in gap(values, "PASS")


def test_sample_document_and_owner_must_match():
    values = fixture(later=((600, 602, "done", 2),))
    sample = {"stage": "sample", "action_index": 1, "state": {"phase": "done", "tick": 2},
              "capture": {"observation": interval(450, 452)},
              "page_clock": {"time_origin_ms": 8, "now_ms": 450}}
    values[3]["samples"].append(sample)
    values[2].append(({"kind": "state", "sample_index": 0}, sample))
    assert "original document" in gap(values, "PASS")


def test_forged_state_value_cannot_replace_the_archived_observation():
    values = fixture(later=((600, 602, "pending", 2),))
    for index, (ref, event) in enumerate(values[2]):
        if ref == {"kind": "state", "event_index": 3}:
            fake = deepcopy(event)
            fake["state"]["phase"] = "done"
            values[2][index] = (ref, fake)
    assert "archive" in gap(values, "PASS")


def test_hold_can_bind_release_edge_instead_of_silently_using_press():
    values = fixture(later=((600, 602, "done", 2),))
    command = values[3]["actions"][0]
    command["action"].update(kind="hold")
    command["input_edges"] = [
        {"kind": "key_down", "key": "Enter", "button": "left", **interval(100, 102)},
        {"kind": "key_up", "key": "Enter", "button": "left", **interval(300, 302)},
    ]
    command.update(interval(99, 303))
    event = values[3]["events"][2]
    event["capture"]["observation"] = interval(305, 306)
    event["capture"]["screenshot"] = observed("action", 305, 306, "pending", 1)["capture"]["screenshot"]
    values[3]["actions"][1].update(interval(377, 599))
    assert "upper bound exceeds" in gap(values, "PASS")
    values[0].input_edge_index = 1
    assert gap(values, "PASS") is None
    assert derive_action_timing_bounds(*values)["upper_bound_ms"] == pytest.approx(302.001)


def test_no_binding_does_not_change_ordinary_fail_or_require_new_fields():
    for status in ("PASS", "FAIL", "UNKNOWN"):
        assert action_response_gap(None, {}, [], {}, status) is None
    assert action_response_contract_gap(None, {}) is None
    assert derive_action_timing_bounds(None, {}, [], {}) is None


@pytest.mark.parametrize("status,late,accepted", [
    ("PASS", False, True), ("FAIL", False, False), ("PASS", True, False),
    ("FAIL", True, False), ("UNKNOWN", True, True),
])
def test_live_aggregation_enforces_binding_without_judge_measurement_fields(status, late, accepted):
    from app.services.atomic_scene import aggregate_atomic
    from app.services.scene_harness import InvalidAttempt, Plan
    from test_atomic_scene import candidate, criteria, failure_evidence, specification, verdict

    binding, timed_atom, _, runtime = fixture(later=((600 if late else 350, 602 if late else 352, "done", 2),))
    spec = specification()
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["template"]["temporal_mode"] = "response_delay"
    atom["contract"]["expected"] = timed_atom["contract"]["expected"]
    atom["contract"]["evidence"] = [{"kind": kind, "requirement": kind} for kind in ("state", "event")]
    raw_plan = candidate(spec)
    scene = raw_plan["scenarios"][0]
    scene["actions"] = [row["action"] for row in runtime["actions"]]
    scene["atomic_checks"][0]["action_response"] = binding.model_dump()
    runtime.update(id="shot", criterion_id="C1", errors=[])
    raw = verdict(spec)
    check = raw["scenarios"][0]["checks"][0]
    check.update(status=status, evidence_refs=[
        {"kind": "event", "event_index": 2}, {"kind": "state", "event_index": 3}],
        temporal_evidence={"basis": "sampled_state", "reasoning": "Point response upper bound only."})
    if status == "FAIL":
        check["failure_evidence"] = failure_evidence(spec)
    if status == "UNKNOWN":
        check["unknown_reason"] = "Earlier observation needed."
    args = (Plan.model_validate(raw_plan), raw, criteria(spec), spec, [runtime])
    if accepted:
        assert aggregate_atomic(*args)[0]["diagnostics"][0]["status"] == status
    else:
        with pytest.raises(InvalidAttempt):
            aggregate_atomic(*args)

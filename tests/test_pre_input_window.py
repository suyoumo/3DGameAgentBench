from copy import deepcopy

import pytest

from app.services.atomic_scene import _pre_input_window_gap
from app.services.scene_harness import AtomicCheck


def observations():
    def stamp(value):
        return {"monotonic_ms": value, "wall_time_ms": 1000 + value}

    def image(start, end):
        return {"stage": "action", "state": {"phase": "ready"}, "capture": {
            "observation": {"host_start": stamp(start - 2), "host_end": stamp(start - 1)},
            "screenshot": {"host_start": stamp(start), "host_end": stamp(end),
                "page_clock_before": {"time_origin_ms": 1000, "now_ms": start},
                "page_clock_after": {"time_origin_ms": 1000, "now_ms": end}}}}

    runtime = {
        "navigation": {"host_after": stamp(10), "page_clock": {"time_origin_ms": 1000}},
        "preparation": {"validated": True, "expression": "null"},
        "actions": [
            {"action_index": 0, "action": {"kind": "wait"}, "input_edges": []},
            {"action_index": 1, "action": {"kind": "press", "key": "Enter"},
             "input_edges": [{"kind": "press", "host_start": stamp(100), "host_end": stamp(105)}]}],
        "events": [image(30, 40), image(80, 90), image(110, 120)],
    }
    binding = AtomicCheck(atom_id="a", case_id="default", observe_before_action=1)
    return binding, runtime


def test_window_admits_pre_input_images_and_native_boundary_event():
    binding, runtime = observations()
    refs = [({"kind": "image", "event_index": i}, runtime["events"][i]) for i in (0, 1)]
    refs.append(({"kind": "event", "event_index": 2}, runtime["events"][2]))
    assert _pre_input_window_gap(refs, binding, runtime) is None


@pytest.mark.parametrize("kind", ["image", "state"])
def test_post_input_still_ready_cannot_support_pre_input_claim(kind):
    binding, runtime = observations()
    assert "outside" in _pre_input_window_gap([
        ({"kind": kind, "event_index": 2}, runtime["events"][2])], binding, runtime)


@pytest.mark.parametrize("end", [100, 101, float("nan"), True, None])
def test_entire_screenshot_capture_must_precede_conservative_dispatch_start(end):
    binding, runtime = observations()
    event = runtime["events"][1]
    event["capture"]["screenshot"]["host_end"]["monotonic_ms"] = end
    assert "outside" in _pre_input_window_gap([({"kind": "image"}, event)], binding, runtime)


@pytest.mark.parametrize("defect", ["preparation", "plugin", "reload", "prior_input", "no_edges",
                                  "unknown_boundary", "bad_document", "reversed_page_clock"])
def test_pre_input_window_fails_closed_on_ambiguous_capture(defect):
    binding, runtime = observations()
    event = runtime["events"][1]
    if defect == "preparation":
        runtime["preparation"]["expression"] = "window.game.reset()"
    elif defect == "plugin":
        runtime["plugin_preparation"] = {"invoked": True}
    elif defect in {"reload", "prior_input"}:
        runtime["actions"][0]["action"]["kind"] = "reload" if defect == "reload" else "press"
    elif defect == "no_edges":
        runtime["actions"][1]["input_edges"] = []
    elif defect == "unknown_boundary":
        binding.observe_before_action = 2
    elif defect == "bad_document":
        event["capture"]["screenshot"]["page_clock_after"]["time_origin_ms"] += 1
    else:
        event["capture"]["screenshot"]["page_clock_after"]["now_ms"] = 1
    assert _pre_input_window_gap([({"kind": "image"}, event)], binding, runtime)


def test_absent_binding_preserves_existing_evidence_policy():
    assert _pre_input_window_gap([], AtomicCheck(atom_id="a", case_id="default"), None) is None


@pytest.mark.parametrize("index", [-1, True, 1.0, "1"])
def test_boundary_is_a_nonnegative_integer(index):
    with pytest.raises(ValueError):
        AtomicCheck(atom_id="a", case_id="default", observe_before_action=index)


def test_native_prompt_removes_post_boundary_support_and_preserves_indices():
    from scripts.run_parent_completeness_pilot import build_native_prompt
    binding, runtime = observations()
    runtime["id"] = "start"
    runtime["samples"] = []
    for index, event in enumerate(runtime["events"]):
        event["screenshot"] = f"screenshots/{index}.png"
    plan = {"scenarios": [{"id": "start", "atomic_checks": [binding.model_dump()]}]}
    original = deepcopy(runtime)
    prompt, images, legal = build_native_prompt({"id": "a"}, "still before Enter", plan, [runtime])
    assert [index for index, _ in images] == [0, 1]
    assert {"kind": "state", "event_index": 2} not in legal
    assert {"kind": "image", "event_index": 2} not in legal
    assert "observe_before_action" in prompt
    assert runtime == original


def _fixed_plan(actions, **binding):
    from app.services.scene_harness import Plan
    return Plan.model_validate({"summary": "Pre-input fixture", "scenarios": [{
        "id": "start", "criterion_id": "C1", "goal": "Read the initial HUD",
        "tests": "Observe the HUD, then press Enter", "forbidden": ["change state"],
        "source_evidence": ["index.html"], "observe_js": "window.__arena_state",
        "boot_js": "!!window.__arena_state", "actions": actions,
        "atomic_checks": [{"atom_id": "a", "case_id": "default", **binding}]}]})


def test_boundary_without_prior_wait_or_phase_is_rejected_at_plan_time():
    # Only the original capture precedes action 0. Evidence validation admits that
    # capture solely through required_phase, so this binding would reject every
    # PASS/FAIL and exhaust all judgment repairs (T149 cp1 on three models).
    with pytest.raises(ValueError, match="wait before the input or bind required_phase"):
        _fixed_plan([{"kind": "press", "key": "Enter"}], observe_before_action=0)


@pytest.mark.parametrize("actions,binding", [
    ([{"kind": "wait", "ms": 500}, {"kind": "press", "key": "Enter"}], {"observe_before_action": 1}),
    ([{"kind": "press", "key": "Enter"}], {"observe_before_action": 0, "required_phase": "title"}),
])
def test_satisfiable_pre_input_bindings_remain_valid(actions, binding):
    check = _fixed_plan(actions, **binding).scenarios[0].atomic_checks[0]
    assert check.observe_before_action == binding["observe_before_action"]

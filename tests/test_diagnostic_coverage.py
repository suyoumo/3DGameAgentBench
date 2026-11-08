from copy import deepcopy

import pytest

from app.services.diagnostic_coverage import validate_coverage


def observed(verdict="PASS", expected="显示红旗"):
    return {"verdict": verdict, "reasoning": "The required branch is visible.",
            "failure_evidence": {"basis": "observed_counterexample", "contract_quote": expected,
                                 "observed_violation": "A blue flag is visible.",
                                 "preconditions": "Q was pressed in the required branch.",
                                 "why_not_pending": "The displayed flag has a contradictory color."},
            "evidence_snapshots": ["after"], "coverage": {
                "trigger": "observed", "branch": "observed", "window": "not_required",
                "witness": "observed_fact" if verdict == "PASS" else "observed_counterexample",
                "input_indices": [0], "snapshot_labels": ["after"], "missing": []}}


def capture():
    return {"inputs": [{"kind": "press", "key": "Q"}], "snapshots": [
        {"label": "after", "path": "after.jpg", "state": {"hits": 1}, "after_input_index": 0}],
        "capture_capabilities": {"continuous_visual": False, "continuous_state": False}}


@pytest.mark.parametrize("verdict", ["PASS", "FAIL"])
@pytest.mark.parametrize("reason", ["没有按Q，所需分支未触发，因此判失败", "证据不足，无法确认",
                                    "The required branch was not captured but the title looks correct"])
def test_admitted_coverage_gap_blocks_both_directions_and_languages(verdict, reason):
    result = observed(verdict)
    result["reasoning"] = reason
    with pytest.raises(ValueError, match="untriggered or uncovered"):
        validate_coverage(trigger_atom(), result, capture(), ["image"])


@pytest.mark.parametrize("verdict", ["PASS", "FAIL"])
def test_decisive_requires_structured_coverage(verdict):
    result = observed(verdict)
    del result["coverage"]
    with pytest.raises(ValueError, match="structured coverage"):
        validate_coverage(trigger_atom(), result, capture(), ["image"])


@pytest.mark.parametrize("field,value,reason", [
    ("branch", "missing", "branch"), ("trigger", "missing", "trigger"),
    ("input_indices", [2], "not recorded"), ("input_indices", [0, 0], "order"),
    ("snapshot_labels", ["before"], "differ"), ("missing", ["branch"], "missing evidence")])
def test_structured_gaps_and_unbound_references_are_rejected(field, value, reason):
    result = observed()
    result["coverage"][field] = value
    with pytest.raises(ValueError, match=reason):
        validate_coverage(trigger_atom(), result, capture(), ["state"])


def test_snapshot_cannot_precede_the_claimed_action():
    evidence = capture()
    evidence["snapshots"][0]["after_input_index"] = -1
    with pytest.raises(ValueError, match="precedes"):
        validate_coverage(trigger_atom(), observed(), evidence, ["image"])


@pytest.mark.parametrize("kind", ["state", "event", "console", "hud", "audio", "geometry"])
def test_missing_actual_channel_cannot_be_replaced_by_snapshot_label(kind):
    evidence = capture()
    evidence["snapshots"][0]["state"] = None
    with pytest.raises(ValueError, match="not captured"):
        validate_coverage(trigger_atom(), observed(), evidence, [kind])


@pytest.mark.parametrize("kind", ["image", "state"])
def test_sparse_endpoints_do_not_prove_a_complete_window(kind):
    result = observed()
    result["coverage"]["window"] = "complete"
    with pytest.raises(ValueError, match="sparse"):
        validate_coverage(trigger_atom(), result, capture(), [kind], ["temporal_coverage"])
    # A concrete observed counterexample does not require proving every instant.
    result["verdict"] = "FAIL"
    result["coverage"]["witness"] = "observed_counterexample"
    validate_coverage(trigger_atom(), result, capture(), [kind], ["temporal_coverage"])


def test_unknown_does_not_require_invented_coverage():
    validate_coverage(trigger_atom(), {"verdict": "UNKNOWN"}, {}, ["audio"], ["window_coverage"])


def test_valid_observed_endpoints_and_exact_console_record():
    validate_coverage(trigger_atom(), observed(), capture(), ["state", "image"])
    evidence = capture()
    evidence["console"] = [{"at_ms": 20, "text": "ready"}]
    result = observed()
    result["coverage"]["record_indices"] = {"console": [0]}
    validate_coverage(trigger_atom(), result, evidence, ["console"])
    wrong = deepcopy(result)
    wrong["coverage"]["record_indices"]["console"] = [1]
    with pytest.raises(ValueError, match="not captured"):
        validate_coverage(trigger_atom(), wrong, evidence, ["console"])


def test_existential_occurrence_is_sufficient_but_short_absence_is_not():
    atom = trigger_atom(expected="至少出现一次闪光")
    validate_coverage(atom, observed(), capture(), ["image"], ["window_coverage"])
    with pytest.raises(ValueError, match="complete required"):
        validate_coverage(atom, observed("FAIL", expected=atom["contract"]["expected"]), capture(), ["image"], ["window_coverage"])


def test_absence_based_fail_needs_complete_window_even_for_plain_claim():
    result = observed("FAIL")
    result["coverage"]["witness"] = "complete_absence"
    with pytest.raises(ValueError, match="complete required"):
        validate_coverage(trigger_atom(), result, capture(), ["image"])


def trigger_atom(trigger="按Q", expected="显示红旗"):
    return {"id": "a1", "contract": {"input_or_trigger": trigger, "expected": expected}}


def sequence_capture(actions):
    return {"inputs": actions, "snapshots": [
        {"label": "after", "path": "after.jpg", "state": {"score": 1},
         "after_input_index": len(actions) - 1}],
        "capture_capabilities": {"continuous_visual": False, "continuous_state": False}}


def sequence_result(count, verdict="PASS"):
    result = observed(verdict)
    result["coverage"]["input_indices"] = list(range(count))
    return result


@pytest.mark.parametrize("verdict", ["PASS", "FAIL"])
def test_explicit_trigger_cannot_be_declared_unnecessary(verdict):
    result = observed(verdict)
    result["coverage"].update(trigger="not_required", input_indices=[])
    with pytest.raises(ValueError, match="explicit trigger"):
        validate_coverage(trigger_atom(), result, capture(), ["image"])


@pytest.mark.parametrize("trigger,actions", [
    ("按Q", [{"kind": "press", "key": "R"}]),
    ("按Q两次", [{"kind": "press", "key": "Q"}]),
    ("press Q twice", [{"kind": "press", "key": "Q"}]),
    ("按R，再按Q", [{"kind": "press", "key": "Q"}, {"kind": "press", "key": "R"}]),
    ("按Q，等待1秒，再按Q", [{"kind": "press", "key": "Q"}, {"kind": "wait", "ms": 500},
                          {"kind": "press", "key": "Q"}]),
    ("按住W 2秒", [{"kind": "hold", "key": "W", "ms": 600}]),
])
def test_wrong_or_incomplete_actual_trigger_sequence_is_rejected(trigger, actions):
    with pytest.raises(ValueError, match="required trigger order"):
        validate_coverage(trigger_atom(trigger), sequence_result(len(actions)), sequence_capture(actions), ["image"])


@pytest.mark.parametrize("trigger,actions", [
    ("按Q两次", [{"kind": "press", "key": "Q"}, {"kind": "press", "key": "Q"}]),
    ("press Q twice", [{"kind": "press", "key": "q"}, {"kind": "press", "key": "q"}]),
    ("按R，再按Q", [{"kind": "press", "key": "R"}, {"kind": "press", "key": "Q"}]),
    ("按Q，等待1秒，再按Q", [{"kind": "press", "key": "Q"}, {"kind": "wait", "ms": 1000},
                          {"kind": "press", "key": "Q"}]),
    ("按住W 2秒", [{"kind": "hold", "key": "W", "ms": 2000}]),
    ("打开页面，按Enter开始", [{"kind": "navigation"}, {"kind": "press", "key": "Enter"}]),
    ("等待1秒并观察", [{"kind": "wait", "ms": 1000}]),
])
def test_complete_recorded_trigger_sequence_allows_decisive_observation(trigger, actions):
    validate_coverage(trigger_atom(trigger), sequence_result(len(actions)), sequence_capture(actions), ["image"])


@pytest.mark.parametrize("actions,indices", [
    ([{"kind": "press", "key": "Q"}, {"kind": "press", "key": "R"},
      {"kind": "press", "key": "Q"}], [0, 2]),
    ([{"kind": "press", "key": "Q"}, {"kind": "press", "key": "Q"},
      {"kind": "press", "key": "Q"}], [0, 1]),
])
def test_uncited_state_changing_input_cannot_be_hidden_from_sequence(actions, indices):
    result = observed()
    result["coverage"]["input_indices"] = indices
    with pytest.raises(ValueError, match="uncited intervening input"):
        validate_coverage(trigger_atom("按Q两次"), result, sequence_capture(actions), ["image"])


@pytest.mark.parametrize("after", [None, True, 99])
def test_required_actions_need_host_snapshot_order_metadata(after):
    evidence = capture()
    evidence["snapshots"][0]["after_input_index"] = after
    with pytest.raises(ValueError, match="input order metadata"):
        validate_coverage(trigger_atom(), observed(), evidence, ["image"])


@pytest.mark.parametrize("trigger", ["", "达成胜利后进入隐藏区域", "点击按钮", "按Q并点击菜单", "按住W，同时按Q",
                                     "反复按Q直到胜利", "不按Q，只观察", "按R后重新加载页面"])
def test_unknown_or_unsupported_trigger_is_unknown_not_a_self_reported_pass(trigger):
    with pytest.raises(ValueError, match="trigger mapping unavailable"):
        validate_coverage(trigger_atom(trigger), observed(), capture(), ["image"])


def test_known_passive_observation_does_not_require_fake_inputs():
    result = observed()
    result["coverage"].update(trigger="not_required", input_indices=[])
    evidence = {"inputs": [], "snapshots": [{"label": "after", "path": "after.jpg"}]}
    validate_coverage(trigger_atom("仅观察标题画面"), result, evidence, ["image"])


@pytest.mark.parametrize("reason", [
    "No native input was required; the single supplied image fully covers the narrow endpoint obligation.",
    "No native inputs were required for this visual inspection.",
])
def test_real_passive_wording_is_not_missing_required_input(reason):
    result = observed()
    result.update(reasoning=reason)
    result["coverage"].update(trigger="not_required", input_indices=[])
    evidence = {"inputs": [], "snapshots": [{"label": "after", "path": "after.jpg"}]}
    validate_coverage(trigger_atom("仅观察标题画面"), result, evidence, ["image"])
    with pytest.raises(ValueError):
        validate_coverage(trigger_atom("按Q"), result, evidence, ["image"])


def test_passive_observation_cannot_claim_incidental_input_as_trigger():
    with pytest.raises(ValueError, match="passive observation"):
        validate_coverage(trigger_atom("仅观察标题画面"), observed(), capture(), ["image"])


def test_empty_state_is_not_a_measured_state_obligation():
    evidence = capture()
    evidence["snapshots"][0]["state"] = {}
    with pytest.raises(ValueError, match="state evidence was not captured"):
        validate_coverage(trigger_atom(), observed(), evidence, ["state"])
    # False/zero values remain legitimate measurements inside a nonempty state map.
    evidence["snapshots"][0]["state"] = {"count": 0, "visible": False}
    validate_coverage(trigger_atom(), observed(), evidence, ["state"])


@pytest.mark.parametrize("expected", ["The effect never appears during the game", "No flash occurs after pressing Q",
                                     "The effect does not appear", "从未出现红色闪光", "不出现红色闪光", "无报错"])
def test_negative_existence_pass_requires_complete_window_even_without_planner_risk(expected):
    with pytest.raises(ValueError, match="complete required observation window"):
        validate_coverage(trigger_atom(expected=expected), observed(), capture(), ["image"])
    result = observed()
    result["coverage"]["window"] = "complete"
    with pytest.raises(ValueError, match="sparse"):
        validate_coverage(trigger_atom(expected=expected), result, capture(), ["image"])
    # An actual occurrence disproves absence without observing the whole window.
    validate_coverage(trigger_atom(expected=expected), observed("FAIL", expected=expected), capture(), ["image"])


def test_absence_is_not_a_counterexample_to_absence_claim():
    result = observed("FAIL")
    result["coverage"].update(witness="complete_absence", window="complete")
    with pytest.raises(ValueError, match="absence cannot falsify"):
        validate_coverage(trigger_atom(expected="The effect never appears"), result, capture(), ["image"])


def test_displayed_negative_text_is_a_positive_visual_fact():
    validate_coverage(trigger_atom(expected='The label displays "No errors"'), observed(), capture(), ["image"])


def test_short_absence_cannot_be_self_reported_as_counterexample_without_proof():
    result = observed("FAIL")
    result.pop("failure_evidence")
    result["reasoning"] = "The phase is still ready in the last frame at 700 ms."
    result["coverage"]["window"] = "partial"
    with pytest.raises(ValueError, match="failure_evidence"):
        validate_coverage(trigger_atom("按Q", expected="phase becomes running"), result, capture(), ["state"])


def test_self_declared_continuous_capture_does_not_invent_an_absence_deadline():
    result = observed("FAIL")
    result["coverage"].update(witness="complete_absence", window="complete")
    evidence = capture()
    evidence["capture_capabilities"]["continuous_state"] = True
    with pytest.raises(ValueError, match="verified required window"):
        validate_coverage(trigger_atom(expected="phase becomes running"), result, evidence, ["state"])

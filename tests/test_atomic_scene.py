import asyncio
import copy
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.services.atomic_scene import _evidence_gap, aggregate_atomic, atomic_cases
from app.services.scene_harness import InvalidAttempt, Plan, evaluate_scenes, execute_plan
from scripts.evidence_routing import NATIVE_EVENT_LOG_REQUIREMENT
from scripts.prepare_hardbench_v5 import EVIDENCE_REQUIREMENTS


def specification(*, cases=None, visual=False, unresolved=False):
    text = "Click creates one projectile and displays it."
    atom = {
        "id": "C1.a1", "requirement_id": "C1.q1", "dimension": "LOGIC", "category": "MECHANICS",
        "template": {"property": "count", "observable": "projectile count", "numeric_mode": "absolute",
                     "temporal_mode": None, "throughout": False},
        "role": None, "role_reason": "No earlier checkpoint supplied.",
        "source_refs": [{"kind": "rubric", "checkpoint": 1, "criterion_id": "C1",
                         "quote": "creates one projectile", "purpose": "requirement", "supports": "projectile count"}],
        "shared_execution_id": "shot", "open_questions": ["Role is unknown."],
        "contract": {"target": {"description": "projectile", "identity_rule": "new projectile after input"},
                     "conditions": ["weapon ready"], "input_or_trigger": "click",
                     "expected": "one projectile", "evidence": [{"kind": "state", "requirement": "count"}],
                     "observation": {"start": "click", "end": "spawn", "clock": None, "sampling": None},
                     "tolerance": {"value": "0", "basis": "exact count"}, "cases": cases or []}}
    atoms = [atom]
    requirements = [{"id": "C1.q1", "source_quote": "creates one projectile", "observable": "projectile count"}]
    if visual:
        image_atom = copy.deepcopy(atom)
        image_atom.update(id="C1.a2", requirement_id="C1.q2", dimension="VISUAL", category="ENTITY")
        image_atom["template"]["observable"] = "projectile visibility"
        image_atom["contract"]["evidence"] = [{"kind": "image", "requirement": "rendered projectile"}]
        image_atom["contract"]["expected"] = "projectile visible"
        atoms.append(image_atom)
        requirements.append({"id": "C1.q2", "source_quote": "displays it", "observable": "projectile visibility"})
    parent = {"criterion_id": "C1", "original_text": text, "weight": 3,
              "requirements": requirements, "atoms": atoms,
              "unresolved": [{"source_quote": "displays it", "reason": "Missing visual definition."}] if unresolved else []}
    return {"module": "rubric_decomposition", "version": "2.0.0", "status": "SPECIFICATION_ONLY",
            "harness": "codex+gpt-6-astra", "attempt": 1, "prompt_sha256": "0" * 64,
            "review_prompt_sha256": "1" * 64,
            "semantic_review": {"rubrics": [{"criterion_id": "C1", "issues": []}]},
            "input": {"checkpoint": 1, "task_prompt": "Click to shoot", "history": [],
                      "rubrics": [{"id": "C1", "text": text, "weight": 3}]},
            "detailed_rubrics": {"checkpoint": 1, "rubrics": [parent]}}


def criteria(spec):
    return [{"id": row["id"], "description": row["text"], "weight": row["weight"]}
            for row in spec["input"]["rubrics"]]


def candidate(spec):
    return {"summary": "native shot", "scenarios": [
        {"id": "shot", "criterion_id": "C1", "goal": "ready weapon", "tests": "shoot",
         "forbidden": ["assign projectile count"], "source_evidence": ["index.html:1"],
         "actions": [{"kind": "click"}],
         "atomic_checks": [{"atom_id": row["atom_id"], "case_id": row["case_id"]}
                           for row in atomic_cases(spec)]}]}


def records():
    return [{"id": "shot", "criterion_id": "C1", "errors": [], "events": [
        {"stage": "prepared", "t_ms": 0, "state": {"count": 0}, "screenshot": "screenshots/before.png"},
        {"stage": "action", "t_ms": 100, "state": {"count": 1}, "screenshot": "screenshots/after.png"}]}]


def verdict(spec):
    return {"valid": True, "issues": [], "scenarios": [{"id": "shot", "checks": [
        {"atom_id": row["atom_id"], "case_id": row["case_id"], "status": "PASS",
         "reasoning": "native input creates and renders the projectile", "unknown_reason": None,
         "evidence_refs": [{"kind": "image" if row["atom"]["dimension"] == "VISUAL" else "state",
                            "event_index": 1}]}
        for row in atomic_cases(spec)]}]}


def failure_evidence(spec, index=0):
    return {"basis": "observed_counterexample",
            "contract_quote": atomic_cases(spec)[index]["atom"]["contract"]["expected"],
            "observed_violation": "The observed outcome contradicts the specified property.",
            "preconditions": "The supplied native action and observations establish the tested branch.",
            "why_not_pending": "An actual contrary result is present, rather than merely no result yet."}


@pytest.mark.parametrize("defect", ["missing_case", "unknown_atom", "duplicate", "wrong_parent"])
def test_plan_must_bind_exact_frozen_cases(defect):
    spec = specification(cases=["standing", "moving"])
    raw = candidate(spec)
    checks = raw["scenarios"][0]["atomic_checks"]
    if defect == "missing_case":
        checks.pop()
    elif defect == "unknown_atom":
        checks[0]["atom_id"] = "invented"
    elif defect == "duplicate":
        checks.append(copy.deepcopy(checks[0]))
    else:
        raw["scenarios"][0]["criterion_id"] = "C2"
    with pytest.raises(InvalidAttempt):
        Plan.model_validate(raw).check_coverage(criteria(spec), spec)


@pytest.mark.parametrize('statuses,parent_status', [
    (['PASS', 'PASS'], 'PASS'),
    (['PASS', 'FAIL'], 'FAIL'),
    (['FAIL', 'UNKNOWN'], 'FAIL'),
    (['UNKNOWN', 'FAIL'], 'FAIL'),
    (['PASS', 'UNKNOWN'], 'UNKNOWN'),
])
def test_shared_scene_has_independent_atom_results_and_preserves_metadata(statuses, parent_status):
    spec = specification(visual=True)
    raw = verdict(spec)
    for check, status in zip(raw['scenarios'][0]['checks'], statuses, strict=True):
        check.update(status=status, reasoning=f'Observed child result: {status}',
                     unknown_reason='Insufficient observation coverage' if status == 'UNKNOWN' else None)
        if status == "FAIL":
            check["failure_evidence"] = failure_evidence(spec, statuses.index(status))
    result = aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, records())[0]
    assert result["scene_status"] == parent_status
    assert result['passed'] is (parent_status == 'PASS')
    assert [atom["status"] for atom in result["atoms"]] == statuses
    assert [part["dimension"] for part in result["diagnostics"]] == ["LOGIC", "VISUAL"]
    assert all(part["role"] is None for part in result["diagnostics"])
    assert result["diagnostics"][1]["evidence_refs"] == [
        {"scenario_id": "shot", "kind": "image", "event_index": 1}]


@pytest.mark.parametrize("statuses,strict,judged_only,judged_count", [
    (["PASS", "PASS"], "PASS", "PASS", 2),
    (["PASS", "UNKNOWN"], "UNKNOWN", "PASS", 1),
    (["FAIL", "UNKNOWN"], "FAIL", "FAIL", 1),
    (["FAIL", "PASS"], "FAIL", "FAIL", 2),
    (["UNKNOWN", "UNKNOWN"], "UNKNOWN", None, 0),
])
def test_judged_only_reads_judged_cases_beside_the_strict_status(statuses, strict, judged_only, judged_count):
    """The parallel reading exists so a 166-atom regression parent is not silently "no result".

    It must never manufacture a PASS: no judged case yields None, not PASS, and every row keeps
    the strict status it would have had.
    """
    spec = specification(visual=True)
    raw = verdict(spec)
    for check, status in zip(raw['scenarios'][0]['checks'], statuses, strict=True):
        check.update(status=status, reasoning=f'Observed child result: {status}',
                     unknown_reason='Insufficient observation coverage' if status == 'UNKNOWN' else None)
        if status == "FAIL":
            check["failure_evidence"] = failure_evidence(spec, statuses.index(status))
    result = aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, records())[0]
    assert result["scene_status"] == strict
    assert result["judged_only_status"] == judged_only
    assert result["judged_atom_cases"] == judged_count
    assert result["undecided_atom_cases"] == 2 - judged_count
@pytest.mark.parametrize("causes", [("capacity",), ("infeasible",), ("capacity", "infeasible")])
def test_unplannable_causes_preserve_the_gap_beside_a_required_failure(causes):
    spec = specification(cases=["standing", "moving", "airborne"][:1 + len(causes)])
    plan = candidate(spec)
    judged, *unplanned = plan["scenarios"][0]["atomic_checks"]
    plan["scenarios"][0]["atomic_checks"] = [judged]
    details = {"capacity": "Only the standing route was bound this pass.",
               "infeasible": "The driver lacks the required controller input."}
    plan["unplannable"] = [{**check, "cause": cause, "reason": details[cause]}
                           for check, cause in zip(unplanned, causes, strict=True)]
    raw = verdict(spec)
    failed = raw["scenarios"][0]["checks"][0]
    failed.update(status="FAIL", reasoning="The observed count was wrong.", failure_evidence=failure_evidence(spec))
    raw["scenarios"][0]["checks"] = [failed]

    [parent] = aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, records())
    assert parent["scene_status"] == "FAIL"
    assert parent["decided_by_required_failure"] is False
    assert parent["completed_case_count"] == 1
    messages = {"capacity": "Builder-declared case not covered by this planning pass (arbitration pending): ",
                "infeasible": "Builder-declared infeasible native route (arbitration pending): "}
    codes = {"capacity": "unplannable_capacity", "infeasible": "unplannable_adapter_route"}
    for row, cause in zip(parent["diagnostics"][1:], causes, strict=True):
        assert (row["status"], row["judgment_completed"], row["unknown_reason"]) == ("UNKNOWN", False, codes[cause])
        assert row["reasoning"] == messages[cause] + details[cause]
        assert row["reasoning"] in parent["judge_reasoning"]


@pytest.mark.parametrize("defect", ["missing", "duplicate", "unknown_case"])
def test_judge_must_return_each_atomic_case_once(defect):
    spec = specification(cases=["standing", "moving"])
    raw = verdict(spec)
    checks = raw["scenarios"][0]["checks"]
    if defect == "missing":
        checks.pop()
    elif defect == "duplicate":
        checks[1] = copy.deepcopy(checks[0])
    else:
        checks[1]["case_id"] = "made-up-case"
    with pytest.raises(InvalidAttempt):
        aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, records())


def test_visual_state_only_cannot_pass_and_explicit_unknown_needs_a_reason():
    spec = specification(visual=True)
    raw = verdict(spec)
    raw["scenarios"][0]["checks"][1]["evidence_refs"] = [{"kind": "state", "event_index": 1}]
    with pytest.raises(InvalidAttempt, match="Image/video obligations require rendered"):
        aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, records())
    raw["scenarios"][0]["checks"][1]["status"] = "UNKNOWN"
    with pytest.raises(InvalidAttempt, match="unknown_reason"):
        aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, records())
    raw["scenarios"][0]["checks"][1]["unknown_reason"] = "insufficient_evidence"
    result = aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, records())[0]
    assert result["scene_status"] == "UNKNOWN" and result["evidence_type"] == "undiscover"
    assert result["diagnostics"][1]["unknown_reason"] == "insufficient_evidence"


def test_throughout_visual_cannot_pass_with_only_state_samples_and_endpoint_images():
    spec = specification(visual=True)
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][1]["template"]["throughout"] = True
    raw = verdict(spec)
    raw["scenarios"][0]["checks"][1]["evidence_refs"] = [
        {"kind": "image", "event_index": 0}, {"kind": "image", "event_index": 1},
        {"kind": "state", "sample_index": 0}]
    raw["scenarios"][0]["checks"][1]["temporal_evidence"] = {
        "basis": "rendered_sequence", "reasoning": "The endpoints show the projectile."}
    runtime = records()
    runtime[0]["samples"] = [{"stage": "sample", "t_ms": 50, "state": {"count": 1}}]
    with pytest.raises(InvalidAttempt, match="intermediate"):
        aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, runtime)
    raw["scenarios"][0]["checks"][1].update(status="UNKNOWN", unknown_reason="insufficient_evidence",
                                            reasoning="Rendered frames do not span the interval.")
    result = aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, runtime)[0]
    assert result["diagnostics"][1]["status"] == "UNKNOWN"


@pytest.mark.parametrize("temporal_mode", ["duration", "sequence"])
def test_native_complete_event_log_does_not_require_repeated_snapshots(temporal_mode):
    spec = specification()
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["template"].update(temporal_mode=temporal_mode, throughout=True)
    atom["contract"]["evidence"] = [{"kind": "event", "requirement": "native timestamped event log"}]
    raw = verdict(spec)
    check = raw["scenarios"][0]["checks"][0]
    check["evidence_refs"] = [{"kind": "event", "event_index": 1}]
    check["temporal_evidence"] = {
        "basis": "native_log", "reasoning": "Original game log records start/end game-clock timestamps and every transition."}
    runtime = records()
    runtime[0]["events"][1]["state"] = {"events": [{"kind": "start", "at": 10},
                                                   {"kind": "end", "at": 210}],
                                        "tracked_from": 10, "tracked_until": 210}
    result = aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, runtime)[0]
    assert result["scene_status"] == "PASS"
    assert result["diagnostics"][0]["temporal_evidence"] == check["temporal_evidence"]


def native_event_case(action_kind, event_requirement="native game recovery event"):
    spec = specification()
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom.update(id="a04", category="AI")
    atom["contract"].update(expected="The actor recovers after its attack.",
                            evidence=[{"kind": "state", "requirement": "native actor phase"},
                                      {"kind": "event", "requirement": event_requirement}])
    plan = candidate(spec)
    command = {"kind": "wait", "ms": 100} if action_kind == "wait" else {"kind": "press", "key": "e"}
    plan["scenarios"][0]["actions"] = [command]
    runtime = records()
    edges = [] if action_kind == "wait" else [{"kind": "press", "key": "e"}]
    runtime[0]["actions"] = [{"action_index": 0, "action": command, "input_edges": edges}]
    runtime[0]["events"][1].update(action_index=0, action=command,
                                   state={"phase": "recovered", "actor": "H01"})
    raw = verdict(spec)
    raw["scenarios"][0]["checks"][0]["evidence_refs"] = [
        {"kind": "state", "event_index": 1}, {"kind": "event", "event_index": 1}]
    return spec, plan, raw, runtime


@pytest.mark.parametrize("action_kind", ["wait", "press"])
def test_driver_action_cannot_satisfy_native_game_event_evidence(action_kind):
    spec, plan, raw, runtime = native_event_case(action_kind)
    with pytest.raises(InvalidAttempt, match="Native game event evidence"):
        aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)
    raw["scenarios"][0]["checks"][0].update(
        status="UNKNOWN", unknown_reason="insufficient_evidence",
        reasoning="The driver action and state do not contain the required native game event.")
    result = aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)[0]
    assert result["scene_status"] == "UNKNOWN"


@pytest.mark.parametrize("event_evidence", [
    {"kind": "event", "requirement": "native game recovery event caused by keyboard input"},
    {"kind": "event", "requirement": "native input event", "event_source": "native_game"},
], ids=["legacy-mixed-result", "structured-native-result"])
def test_driver_input_cannot_satisfy_native_game_result_event(event_evidence):
    spec, plan, raw, runtime = native_event_case("press")
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"][1] = event_evidence
    with pytest.raises(InvalidAttempt, match="Native game event evidence"):
        aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)


@pytest.mark.parametrize("event_evidence", [
    {"kind": "event", "requirement": "recorded native driver Enter input receipt and dispatch bounds"},
    {"kind": "event", "requirement": "真实浏览器 Enter 输入及其原生分发边界；不能调用 startMatch 或改写游戏状态。"},
    {"kind": "event", "requirement": "control receipt", "event_source": "driver_input"},
], ids=["driver-receipt", "legacy-input", "structured-input"])
def test_driver_action_can_satisfy_pure_driver_input_event_evidence(event_evidence):
    spec, plan, raw, runtime = native_event_case("press")
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"][1] = event_evidence
    result = aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)[0]
    assert result["scene_status"] == "PASS"


@pytest.mark.parametrize("timing_binding", ["input_duration", "action_response"])
def test_timing_binding_cannot_exempt_mixed_native_game_result(timing_binding):
    spec, plan, _, runtime = native_event_case(
        "press", "native game recovery event caused by keyboard input")
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    event = runtime[0]["events"][1]
    resolved = [({"kind": "state", "event_index": 1}, event),
                ({"kind": "event", "event_index": 1}, event)]
    binding = Plan.model_validate(plan).scenarios[0].atomic_checks[0].model_copy(
        update={timing_binding: object()})
    gap = _evidence_gap(atom, resolved, "PASS", binding=binding, runtime=runtime[0])
    assert gap is not None and "Native game event evidence" in gap


def test_native_game_event_log_on_an_action_observation_can_pass():
    spec, plan, raw, runtime = native_event_case("wait")
    runtime[0]["events"][1]["state"]["events"] = [
        {"kind": "recovery", "actor": "H01", "game_time_ms": 1250}]
    result = aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)[0]
    assert result["scene_status"] == "PASS"


def test_temporal_pass_without_coverage_explanation_is_invalid():
    spec = specification()
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["template"]["temporal_mode"] = "duration"
    with pytest.raises(InvalidAttempt, match="temporal_evidence"):
        aggregate_atomic(Plan.model_validate(candidate(spec)), verdict(spec), criteria(spec), spec, records())


def navigation_case():
    spec = specification()
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom.update(dimension="VISUAL", category="ENTITY")
    atom["template"].update(temporal_mode="response_delay")
    atom["contract"].update(input_or_trigger="open page", expected="visible within 1000 ms",
                            evidence=[{"kind": "video", "requirement": "visible by the launch deadline"}])
    plan = candidate(spec)
    plan["scenarios"][0]["atomic_checks"][0].update(trigger_phase="navigation", navigation_deadline_ms=1000)
    raw = verdict(spec)
    check = raw["scenarios"][0]["checks"][0]
    check.update(evidence_refs=[{"kind": "image", "event_index": 0}],
                 temporal_evidence={"basis": "rendered_sequence",
                                    "reasoning": "Target is visible in the native launch image completed at 300 ms, before 1000 ms."})
    runtime = records()
    runtime[0]["navigation"] = {"page_clock": {"time_origin_ms": 10000, "now_ms": 100}}
    runtime[0]["events"] = [{"stage": "original", "t_ms": 200,
                              "screenshot": "screenshots/original.png", "capture": {"screenshot": {
                                  "page_clock_before": {"time_origin_ms": 10000, "now_ms": 200},
                                  "page_clock_after": {"time_origin_ms": 10000, "now_ms": 300}}}}]
    return spec, plan, raw, runtime


def test_native_navigation_image_proves_response_upper_bound_without_two_frames():
    spec, plan, raw, runtime = navigation_case()
    result = aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)[0]
    assert result["scene_status"] == "PASS"
    assert result["diagnostics"][0]["temporal_evidence"]["basis"] == "rendered_sequence"


@pytest.mark.parametrize("defect", [None, "missing", "reversed", "mixed_pointer", "action_binding"])
def test_navigation_trigger_has_a_referenceable_host_event(defect):
    spec, plan, raw, runtime = navigation_case()
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"].append(
        {"kind": "event", "requirement": "the actual page-opening trigger"})
    nav = runtime[0]["navigation"]
    nav.update(host_before={"monotonic_ms": 0, "wall_time_ms": 10000},
               host_after={"monotonic_ms": 100, "wall_time_ms": 10100})
    ref = {"kind": "event", "record": "navigation"}
    raw["scenarios"][0]["checks"][0]["evidence_refs"].append(ref)
    if defect == "missing":
        nav.pop("host_before")
    elif defect == "reversed":
        nav["host_after"]["monotonic_ms"] = -1
    elif defect == "mixed_pointer":
        ref["event_index"] = 0
    elif defect == "action_binding":
        plan["scenarios"][0]["atomic_checks"][0].update(trigger_phase="action", navigation_deadline_ms=None)
    if defect:
        with pytest.raises(InvalidAttempt):
            aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)
    else:
        result = aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)[0]
        assert result["scene_status"] == "PASS"
        assert result["diagnostics"][0]["evidence_refs"][-1] == {"scenario_id": "shot", **ref}


HOST_ERROR_RECORDS = [
    ("pageerror_collection", "error_collection", "playwright.pageerror", "error_events"),
    ("console_error_collection", "console_error_collection", "playwright.console.error", "console_errors"),
]


def add_host_error_collection(row, key, source, event_key):
    row[key] = {"completed": True, "source": source,
                "start": {"monotonic_ms": 0, "wall_time_ms": 10000},
                "end": {"monotonic_ms": 200, "wall_time_ms": 10200}}
    row[event_key] = []


@pytest.mark.parametrize(("name,key,source,event_key,requirement"), [
    *[(*record, "complete errors") for record in HOST_ERROR_RECORDS],
    (*HOST_ERROR_RECORDS[0], "uncaught page exceptions"),
    (*HOST_ERROR_RECORDS[1], EVIDENCE_REQUIREMENTS["console"]),
    (*HOST_ERROR_RECORDS[1], "完整的控制台报错收集"),
])
def test_completed_host_error_collection_is_scoped_native_log_evidence(name, key, source, event_key, requirement):
    spec = specification()
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["template"].update(observable="runtime errors", throughout=True)
    atom["contract"].update(expected="no recorded errors", evidence=[{"kind": "event", "requirement": requirement}])
    runtime = records()
    add_host_error_collection(runtime[0], key, source, event_key)
    raw = verdict(spec)
    check = raw["scenarios"][0]["checks"][0]
    check.update(evidence_refs=[{"kind": "event", "record": name}],
                 temporal_evidence={"basis": "native_log", "reasoning": "Completed empty host collector covers this input interval, within its stated scope."})
    assert aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, runtime)[0]["scene_status"] == "PASS"
    runtime[0][key]["completed"] = False
    with pytest.raises(InvalidAttempt, match="missing or incomplete"):
        aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, runtime)


@pytest.mark.parametrize("name,key,source,event_key", HOST_ERROR_RECORDS)
@pytest.mark.parametrize("event_requirement", ["native game recovery event", NATIVE_EVENT_LOG_REQUIREMENT])
def test_host_error_collection_cannot_prove_native_game_event(name, key, source, event_key, event_requirement):
    spec, plan, raw, runtime = native_event_case("wait", event_requirement)
    add_host_error_collection(runtime[0], key, source, event_key)
    raw["scenarios"][0]["checks"][0]["evidence_refs"] = [
        {"kind": "state", "event_index": 1}, {"kind": "event", "record": name}]
    with pytest.raises(InvalidAttempt, match="Native game event evidence.*host error collections"):
        aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)
    # A console requirement alongside the native one does not let the error record prove both.
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"].append(
        {"kind": "event", "requirement": EVIDENCE_REQUIREMENTS["console"]})
    with pytest.raises(InvalidAttempt, match="event evidence"):
        aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)
    runtime[0]["events"][1]["state"]["native_history"] = [{"kind": "recovery"}]
    raw["scenarios"][0]["checks"][0]["evidence_refs"].append({"kind": "event", "event_index": 1})
    if name != "console_error_collection":
        with pytest.raises(InvalidAttempt, match="declared error collection"):
            aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)
    else:
        assert aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)[0]["passed"]


@pytest.mark.parametrize("record,requirement", [
    (HOST_ERROR_RECORDS[0], NATIVE_EVENT_LOG_REQUIREMENT),
    (HOST_ERROR_RECORDS[1], "native game error recovery event"),
    (HOST_ERROR_RECORDS[0], EVIDENCE_REQUIREMENTS["console"]),
    (HOST_ERROR_RECORDS[1], "uncaught page exceptions"),
])
@pytest.mark.parametrize("status", ["PASS", "FAIL"])
def test_nonempty_wrong_collector_is_not_event_evidence(record, requirement, status):
    spec, plan, raw, runtime = native_event_case("wait", requirement)
    name, key, source, event_key = record
    row = runtime[0]
    add_host_error_collection(row, key, source, event_key)
    row[event_key] = [{"index": 0, "message": "unrelated diagnostic"}]
    if event_key == "error_events":
        row["errors"] = ["unrelated diagnostic"]
    scenario = raw["scenarios"][0]
    channel = "runtime_errors" if event_key == "error_events" else "console_error_attributions"
    scenario[channel] = [{"index": 0, "origin": "game", "reasoning": "Unrelated game diagnostic",
                          "source_evidence": ["index.html:1"]}]
    check = scenario["checks"][0]
    check.update(status=status, evidence_refs=[{"kind": "state", "event_index": 1},
                                                {"kind": "event", "record": name}])
    if status == "FAIL":
        check["failure_evidence"] = failure_evidence(spec)
    with pytest.raises(InvalidAttempt, match="event evidence"):
        aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)


@pytest.mark.parametrize("origin", ["game", "adapter", None])
def test_console_errors_need_source_attribution_without_failing_unrelated_checks(origin):
    spec, runtime = specification(), records()
    runtime[0]["console_errors"] = [{"index": 0, "text": "native diagnostic"}]
    raw = verdict(spec)
    if origin:
        raw["scenarios"][0]["console_error_attributions"] = [{"index": 0, "origin": origin,
            "reasoning": "The diagnostic comes from the identified call site.",
            "source_evidence": ["index.html: original or inserted console.error call"]}]
    if origin == "game":
        result = aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, runtime)[0]
        assert result["scene_status"] == "PASS"
        assert result["diagnostics"][0]["console_error_attributions"][0]["origin"] == "game"
    else:
        with pytest.raises(InvalidAttempt, match="generated adapter console error" if origin else "complete source attribution"):
            aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, runtime)


@pytest.mark.parametrize("defect", ["late", "different_origin", "missing_clock", "nonfinite",
                                   "clock_reversed", "before_navigation", "prepared", "action_trigger",
                                   "missing_deadline", "throughout", "trajectory", "no_temporal_reason"])
def test_navigation_image_requires_original_trigger_and_verified_capture_bounds(defect):
    spec, plan, raw, runtime = navigation_case()
    event = runtime[0]["events"][0]
    capture = event["capture"]["screenshot"]
    binding = plan["scenarios"][0]["atomic_checks"][0]
    template = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["template"]
    if defect == "late":
        capture["page_clock_after"]["now_ms"] = 1001
    elif defect == "different_origin":
        capture["page_clock_after"]["time_origin_ms"] = 9999
    elif defect == "missing_clock":
        del capture["page_clock_before"]
    elif defect == "nonfinite":
        capture["page_clock_after"]["now_ms"] = float("nan")
    elif defect == "clock_reversed":
        capture["page_clock_before"]["now_ms"] = 350
    elif defect == "before_navigation":
        runtime[0]["navigation"]["page_clock"]["now_ms"] = 400
    elif defect == "prepared":
        event["stage"] = "prepared"
    elif defect == "action_trigger":
        binding.update(trigger_phase="action", navigation_deadline_ms=None)
    elif defect == "missing_deadline":
        binding["navigation_deadline_ms"] = None
    elif defect == "throughout":
        template["throughout"] = True
    elif defect == "trajectory":
        template["temporal_mode"] = "sequence"
    else:
        del raw["scenarios"][0]["checks"][0]["temporal_evidence"]
    with pytest.raises(InvalidAttempt, match="unsupported PASS"):
        aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)


@pytest.mark.parametrize("basis", ["sampled_state", "native_log"])
def test_navigation_image_does_not_relax_unrelated_state_video_evidence(basis):
    spec, plan, raw, runtime = navigation_case()
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["dimension"] = "LOGIC"
    atom["contract"]["evidence"].append({"kind": "state", "requirement": "state within deadline"})
    runtime[0]["events"].append({"stage": "action", "t_ms": 2000, "state": {"count": 1}})
    check = raw["scenarios"][0]["checks"][0]
    check["evidence_refs"].append({"kind": "state", "event_index": 1})
    check["temporal_evidence"]["basis"] = basis
    with pytest.raises(InvalidAttempt, match="Image/video obligations require rendered evidence|Video contract requires"):
        aggregate_atomic(Plan.model_validate(plan), raw, criteria(spec), spec, runtime)


def test_runtime_errors_require_source_attribution_and_adapter_errors_invalidate():
    spec = specification()
    runtime = records()
    runtime[0]["errors"] = ["TypeError: missing telemetry field"]
    raw = verdict(spec)
    plan = Plan.model_validate(candidate(spec))
    with pytest.raises(InvalidAttempt, match="source attribution"):
        aggregate_atomic(plan, raw, criteria(spec), spec, runtime)
    attribution = {"index": 0, "origin": "adapter", "reasoning": "Inserted bridge reads absent field",
                   "source_evidence": ["index.html:1 bridge insertion"]}
    raw["scenarios"][0]["runtime_errors"] = [attribution]
    with pytest.raises(InvalidAttempt, match="adapter runtime error"):
        aggregate_atomic(plan, raw, criteria(spec), spec, runtime)
    attribution.update(origin="game", reasoning="Original unrelated audio handler references missing field",
                       source_evidence=["index.html:1 original audio handler"])
    result = aggregate_atomic(plan, raw, criteria(spec), spec, runtime)[0]
    assert result["scene_status"] == "PASS"
    assert result["diagnostics"][0]["runtime_errors"] == [attribution]


def test_fabricated_or_missing_image_pointer_invalidates_attempt(tmp_path):
    spec = specification(visual=True)
    raw = verdict(spec)
    with pytest.raises(InvalidAttempt, match="screenshot is missing"):
        aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, records(), tmp_path)
    raw["scenarios"][0]["checks"][1]["evidence_refs"][0]["event_index"] = 99
    with pytest.raises(InvalidAttempt, match="out of range"):
        aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, records())


def test_unresolved_requirement_is_preserved_and_fail_still_dominates():
    spec = specification(unresolved=True)
    raw = verdict(spec)
    result = aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, records())[0]
    assert result["scene_status"] == "UNKNOWN"
    assert result["diagnostics"][-1]["unknown_reason"] == "unresolved_specification"
    assert result["diagnostics"][-1]["source_quote"] == "displays it"
    raw["scenarios"][0]["checks"][0]["status"] = "FAIL"
    raw["scenarios"][0]["checks"][0]["failure_evidence"] = failure_evidence(spec)
    result = aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, records())[0]
    assert result["scene_status"] == "FAIL"


def test_missing_hint_cannot_turn_unexecuted_checks_into_failures():
    spec = specification(visual=True)
    raw = candidate(spec)
    raw["scenarios"][0].update(missing_reason="Rendering mesh is absent; count state exists.")
    judgment = verdict(spec)
    for check in judgment["scenarios"][0]["checks"]:
        check.update(status="UNKNOWN", unknown_reason="no_runtime_capture",
                     reasoning="No runtime capture exists for this check.", evidence_refs=[])
    runtime = [{"id": "shot", "criterion_id": "C1", "errors": [], "events": []}]
    result = aggregate_atomic(Plan.model_validate(raw), judgment, criteria(spec), spec, runtime)[0]
    assert [d["status"] for d in result["diagnostics"]] == ["UNKNOWN", "UNKNOWN"]
    assert all(d["unknown_reason"] == "no_runtime_capture" for d in result["diagnostics"])


def missing_feature_case(tmp_path):
    import hashlib
    source = tmp_path / "source"
    source.mkdir()
    text = "<html><body>Empty scene, with no scripts or projectile implementation.</body></html>"
    (source / "index.html").write_text(text)
    (tmp_path / "request.json").write_text(json.dumps({"entry": "index.html"}))
    spec = specification(visual=True)
    raw = candidate(spec)
    raw["scenarios"][0].update(missing_reason="No projectile implementation.", actions=[])
    judgment = verdict(spec)
    checks = judgment["scenarios"][0]["checks"]
    for check in checks:
        check.update(status="UNKNOWN", unknown_reason="no_runtime_capture",
                     reasoning="No runtime capture exists for this check.", evidence_refs=[])
    checks[0].update(status="FAIL", unknown_reason=None, failure_basis="source_proven_missing",
        reasoning="The complete original document has no projectile construction or input paths.",
        missing_feature_evidence={"scope": "necessary_behavior_absent",
            "target_identity": "The projectile created by the native click in this document.",
            "missing_behavior": "No scripts, handlers or projectile construction exist.",
            "checked_source_paths": ["index.html"],
            "complete_path_analysis": "This is the entire document: only a body, no scripts, imports, callbacks or alternate projectile paths."},
        evidence_refs=[{"kind": "source", "path": "index.html",
            "sha256": hashlib.sha256(text.encode()).hexdigest(), "quote": text}])
    runtime = [{"id": "shot", "criterion_id": "C1", "errors": [], "events": []}]
    return spec, Plan.model_validate(raw), judgment, runtime


def test_original_source_can_prove_one_missing_behavior_without_failing_other_checks(tmp_path):
    spec, plan, judgment, runtime = missing_feature_case(tmp_path)
    result = aggregate_atomic(plan, judgment, criteria(spec), spec, runtime, tmp_path)[0]
    assert [d["status"] for d in result["diagnostics"]] == ["FAIL", "UNKNOWN"]
    assert result["diagnostics"][0]["failure_basis"] == "source_proven_missing"
    assert result["diagnostics"][0]["missing_feature_evidence"]["checked_source_paths"] == ["index.html"]
    assert result["diagnostics"][1]["evidence_refs"] == []


@pytest.mark.parametrize("claim_type", ["runtime_behavior", "visual_appearance", "audio_behavior"])
def test_source_missing_proof_cannot_bypass_explicit_semantic_contract_conflict(tmp_path, claim_type):
    spec, plan, judgment, runtime = missing_feature_case(tmp_path)
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["claim_type"] = claim_type
    atom["contract"]["evidence"] = [{"kind": "source", "requirement": "Original source"}]
    with pytest.raises(InvalidAttempt, match="Source-only evidence cannot establish"):
        aggregate_atomic(plan, judgment, criteria(spec), spec, runtime, tmp_path)


@pytest.mark.parametrize("alternatives", [False, True])
def test_source_missing_proof_preserves_valid_declared_runtime_contract(tmp_path, alternatives):
    spec, plan, judgment, runtime = missing_feature_case(tmp_path)
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["claim_type"] = "runtime_behavior"
    if alternatives:
        atom["contract"]["evidence_any_of"] = [
            [{"kind": "image", "requirement": "Rendered projectile"}]]
    result = aggregate_atomic(plan, judgment, criteria(spec), spec, runtime, tmp_path)[0]
    assert result["diagnostics"][0]["status"] == "FAIL"
    assert result["diagnostics"][0]["failure_basis"] == "source_proven_missing"


@pytest.mark.parametrize("nested_proof", [False, True])
def test_misplaced_source_failure_route_has_actionable_feedback_without_auto_acceptance(tmp_path, nested_proof):
    spec, plan, judgment, runtime = missing_feature_case(tmp_path)
    check = judgment["scenarios"][0]["checks"][0]
    check["failure_evidence"] = {"basis": check.pop("failure_basis")}
    if nested_proof:
        check["failure_evidence"]["missing_feature_evidence"] = check.pop("missing_feature_evidence")
    before = copy.deepcopy(judgment)
    with pytest.raises(InvalidAttempt, match=r"check\.failure_basis.*check\.missing_feature_evidence"):
        aggregate_atomic(plan, judgment, criteria(spec), spec, runtime, tmp_path)
    assert judgment == before


def test_correct_source_failure_route_keeps_existing_acceptance_with_redundant_nested_label(tmp_path):
    spec, plan, judgment, runtime = missing_feature_case(tmp_path)
    check = judgment["scenarios"][0]["checks"][0]
    check["failure_evidence"] = {"basis": "source_proven_missing"}
    assert aggregate_atomic(plan, judgment, criteria(spec), spec, runtime, tmp_path)[0]["scene_status"] == "FAIL"


def test_absent_visual_target_can_fail_from_verified_source_without_inventing_images(tmp_path):
    spec, plan, judgment, runtime = missing_feature_case(tmp_path)
    first, second = judgment["scenarios"][0]["checks"]
    first["atom_id"], second["atom_id"] = second["atom_id"], first["atom_id"]
    first["missing_feature_evidence"]["scope"] = "target_absent"
    result = aggregate_atomic(plan, judgment, criteria(spec), spec, runtime, tmp_path)[0]
    visual = next(row for row in result["diagnostics"] if row["dimension"] == "VISUAL")
    assert visual["status"] == "FAIL"
    assert all(ref["kind"] == "source" for ref in visual["evidence_refs"])


@pytest.mark.parametrize("defect", ["no_source", "hash", "quote", "unchecked_path", "analysis",
                                    "appearance", "pass", "unknown", "missing_basis"])
def test_source_proven_missing_has_a_narrow_verified_evidence_boundary(tmp_path, defect):
    spec, plan, judgment, runtime = missing_feature_case(tmp_path)
    check = judgment["scenarios"][0]["checks"][0]
    proof = check["missing_feature_evidence"]
    if defect == "no_source":
        check["evidence_refs"] = []
    elif defect == "hash":
        check["evidence_refs"][0]["sha256"] = "0" * 64
    elif defect == "quote":
        check["evidence_refs"][0]["quote"] = "fabricated absent-feature proof"
    elif defect == "unchecked_path":
        proof["checked_source_paths"].append("game.js")
    elif defect == "analysis":
        proof["complete_path_analysis"] = ""
    elif defect == "appearance":
        proof["scope"] = "appearance_quality"
    elif defect in {"pass", "unknown"}:
        check["status"] = defect.upper()
        check["unknown_reason"] = "no_runtime_capture" if defect == "unknown" else None
    else:
        del check["failure_basis"]
    with pytest.raises(InvalidAttempt):
        aggregate_atomic(plan, judgment, criteria(spec), spec, runtime, tmp_path)


def test_missing_hint_does_not_authorize_unproved_fail(tmp_path):
    spec, plan, judgment, runtime = missing_feature_case(tmp_path)
    check = judgment["scenarios"][0]["checks"][0]
    del check["failure_basis"], check["missing_feature_evidence"]
    check["evidence_refs"] = []
    with pytest.raises(InvalidAttempt, match="failure_evidence"):
        aggregate_atomic(plan, judgment, criteria(spec), spec, runtime, tmp_path)


@pytest.mark.parametrize("prerequisite_status", ["FAIL", "UNKNOWN"])
def test_atomic_dependencies_quarantine_scores_without_overwriting_cases(prerequisite_status):
    spec = specification(cases=["normal", "dependent"])
    raw = candidate(spec)
    first = raw["scenarios"][0]
    second = copy.deepcopy(first)
    first["atomic_checks"] = first["atomic_checks"][:1]
    second.update(id="dependent", depends_on=["shot"], atomic_checks=second["atomic_checks"][1:])
    raw["scenarios"].append(second)
    judgment = verdict(spec)
    checks = judgment["scenarios"][0]["checks"]
    checks[0].update(status=prerequisite_status,
                     unknown_reason="unreachable_target" if prerequisite_status == "UNKNOWN" else None)
    if prerequisite_status == "FAIL":
        checks[0]["failure_evidence"] = failure_evidence(spec)
    judgment["scenarios"] = [{"id": "shot", "checks": checks[:1]},
                             {"id": "dependent", "checks": checks[1:]}]
    runtime = records()
    runtime.append({**copy.deepcopy(runtime[0]), "id": "dependent"})
    result = aggregate_atomic(Plan.model_validate(raw), judgment, criteria(spec), spec, runtime)[0]
    assert result["scene_status"] == prerequisite_status
    assert [part["status"] for part in result["diagnostics"]] == [prerequisite_status, "PASS"]
    assert result["diagnostics"][1]["score_status"] == "UNKNOWN"
    assert len(result["atoms"][0]["cases"]) == 2


@pytest.mark.parametrize("prerequisite_status", ["PASS", "FAIL", "UNKNOWN"])
def test_case_prerequisite_ignores_unrelated_unknown_in_shared_scene(prerequisite_status):
    spec = specification(cases=["necessary mechanism", "unrelated sound", "later sequence"])
    raw = candidate(spec)
    first = raw["scenarios"][0]
    second = copy.deepcopy(first)
    first["atomic_checks"] = first["atomic_checks"][:2]
    second.update(id="dependent", atomic_checks=second["atomic_checks"][2:])
    reference = {"atom_id": "C1.a1", "case_id": "case-1"}
    second["atomic_checks"][0]["prerequisites"] = [reference]
    raw["scenarios"].append(second)
    plan = Plan.model_validate(raw)
    plan.check_coverage(criteria(spec), spec)
    judgment = verdict(spec)
    checks = judgment["scenarios"][0]["checks"]
    checks[0].update(status=prerequisite_status,
                     unknown_reason="insufficient_evidence" if prerequisite_status == "UNKNOWN" else None)
    if prerequisite_status == "FAIL":
        checks[0]["failure_evidence"] = failure_evidence(spec)
    checks[1].update(status="UNKNOWN", unknown_reason="audio_unavailable")
    judgment["scenarios"] = [{"id": "shot", "checks": checks[:2]},
                             {"id": "dependent", "checks": checks[2:]}]
    runtime = records()
    runtime.append({**copy.deepcopy(runtime[0]), "id": "dependent"})
    result = aggregate_atomic(plan, judgment, criteria(spec), spec, runtime)[0]
    downstream = result["diagnostics"][2]
    assert downstream["status"] == "PASS"
    assert downstream["score_status"] == ("PASS" if prerequisite_status == "PASS" else "UNKNOWN")
    assert downstream["observed_status"] == "PASS"
    assert downstream["prerequisite_cases"] == [{**reference, "status": prerequisite_status}]
    assert downstream["prerequisite_scenarios"] == []
    assert result["diagnostics"][1]["status"] == "UNKNOWN"


@pytest.mark.parametrize("defect", ["unknown", "self", "same_scene", "forward", "duplicate"])
def test_case_prerequisites_require_distinct_cases_in_earlier_scenes(defect):
    spec = specification(cases=["mechanism", "sound", "sequence"])
    raw = candidate(spec)
    first = raw["scenarios"][0]
    second = copy.deepcopy(first)
    first["atomic_checks"] = first["atomic_checks"][:2]
    second.update(id="dependent", atomic_checks=second["atomic_checks"][2:])
    raw["scenarios"].append(second)
    target = second["atomic_checks"][0]
    refs = [{"atom_id": "C1.a1", "case_id": "case-1"}]
    if defect == "unknown":
        refs[0]["atom_id"] = "invented"
    elif defect == "self":
        refs[0]["case_id"] = "case-3"
    elif defect == "same_scene":
        target = first["atomic_checks"][1]
    elif defect == "forward":
        target = first["atomic_checks"][0]
        refs[0]["case_id"] = "case-3"
    else:
        refs *= 2
    target["prerequisites"] = refs
    with pytest.raises(InvalidAttempt, match="prerequisites must reference distinct"):
        Plan.model_validate(raw).check_coverage(criteria(spec), spec)


@pytest.mark.parametrize('earlier_status', ['FAIL', 'UNKNOWN'])
@pytest.mark.parametrize('own_status', ['PASS', 'FAIL', 'UNKNOWN'])
@pytest.mark.parametrize('dependency', ['case', 'scenario'])
@pytest.mark.parametrize('assurance_mode', ['independent_review', 'advisory_audit'])
def test_all_modes_keep_their_own_evidence_judgment(earlier_status, own_status, dependency, assurance_mode):
    # Reaching Game Over and observing a reset value need not prove the earlier
    # exact transition-time contract. Conversely, missing own evidence stays unknown.
    spec = specification(cases=['exact transition timing', 'reset value'])
    spec['assurance_mode'] = assurance_mode
    raw = candidate(spec)
    first = raw['scenarios'][0]
    second = copy.deepcopy(first)
    first['atomic_checks'] = first['atomic_checks'][:1]
    second.update(id='reset', atomic_checks=second['atomic_checks'][1:])
    if dependency == 'scenario':
        second['depends_on'] = ['shot']
    else:
        second['atomic_checks'][0]['prerequisites'] = [{'atom_id': 'C1.a1', 'case_id': 'case-1'}]
    raw['scenarios'].append(second)
    judgment = verdict(spec)
    checks = judgment['scenarios'][0]['checks']
    for check, status in zip(checks, [earlier_status, own_status]):
        check.update(status=status, unknown_reason='insufficient_evidence' if status == 'UNKNOWN' else None)
        if status == "FAIL":
            check["failure_evidence"] = failure_evidence(spec)
    judgment['scenarios'] = [{'id': 'shot', 'checks': checks[:1]}, {'id': 'reset', 'checks': checks[1:]}]
    runtime = records()
    runtime.append({**copy.deepcopy(runtime[0]), 'id': 'reset'})
    rows = aggregate_atomic(Plan.model_validate(raw), judgment, criteria(spec), spec, runtime)
    observed = rows[0]['diagnostics'][1]
    assert observed['status'] == own_status
    assert observed['score_status'] == 'UNKNOWN'
    assert observed['dependency_policy'] == 'own_evidence'
    assert observed['prerequisite_cases'] or observed['prerequisite_scenarios']


def test_atomic_prompt_and_checks_survive_image_batching(tmp_path, monkeypatch):
    from app.services.atomic_scene import JUDGE_PROMPT
    from app.services.scene_harness import invoke_json
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>game</html>")
    (tmp_path / "request.json").write_text(json.dumps({"entry": "index.html", "rubric_specification": specification()}))
    (tmp_path / "screenshots").mkdir()
    runtime = []
    for name, count in [("first", 48), ("second", 48), ("third", 17)]:
        events = []
        for index in range(count):
            filename = f"screenshots/{name}-{index}.png"
            (tmp_path / filename).write_bytes(b"image")
            events.append({"screenshot": filename})
        runtime.append({"id": name, "events": events})
    (tmp_path / "runtime.json").write_text(json.dumps(runtime))
    calls = []

    async def launch(*args, **kwargs):
        output = Path(args[args.index("--output-last-message") + 1])

        class Process:
            pid = 1234
            returncode = 0

            async def communicate(self, payload):
                prompt = payload.decode()
                assert "Judge exactly the" in prompt and "scenario.atomic_checks" in prompt
                assert "PASS|FAIL|UNKNOWN" in prompt
                data = json.loads('{"request.json":' + prompt.split('{"request.json":', 1)[1])
                calls.append(data["judgment_scope"])
                output.write_text(json.dumps({"valid": True, "scenarios": [
                    {"id": name, "checks": [{"atom_id": name, "case_id": "default", "status": "PASS"}]}
                    for name in data["judgment_scope"]]}))
                return b"", b""

        return Process()

    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", launch)
    monkeypatch.setattr("app.services.scene_harness.reap_model_process",
                        AsyncMock(return_value={"status": "termination_sent_and_leader_reaped"}))
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    result = asyncio.run(invoke_json(tmp_path, JUDGE_PROMPT, "judgment", "codex+gpt-6-astra", 60))
    assert calls == [["first"], ["second"], ["third"]]
    assert [row["checks"][0]["atom_id"] for row in result["scenarios"]] == ["first", "second", "third"]


def test_frozen_specification_is_supplied_to_all_stages_and_all_retries(tmp_path, monkeypatch):
    from app.services.atomic_scene import EVIDENCE_CAPABILITIES
    from app.services.rubric_specification import specification_hash
    spec = specification()
    original = copy.deepcopy(spec)
    source = tmp_path / "game"
    source.mkdir()
    (source / "index.html").write_text("original")
    seen = []

    async def model(work, prompt, name, harness, timeout):
        request = json.loads((work / "request.json").read_text())
        seen.append((name, request["rubric_specification"]))
        assert request["rubric_specification_sha256"] == specification_hash(original)
        assert request["atomic_cases"] == [{"criterion_id": "C1", "atom_id": "C1.a1",
                                             "case_id": "default", "case_text": None}]
        assert "frozen" in prompt.lower()
        assert EVIDENCE_CAPABILITIES in prompt
        if name == "build":
            # A caller editing the original object during a retry must not change the frozen copy.
            spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["expected"] = "ten"
            return candidate(original)
        if name == "review":
            return {"approved": not work.name.startswith("attempt-1-"), "issues": ["bad binding"]}
        return verdict(original)

    async def run(*args, judge_harness=None):
        assert judge_harness == "mock"
        return records()

    monkeypatch.setattr("app.services.scene_harness.execute_plan", run)
    results, proof = asyncio.run(evaluate_scenes(
        source=source, entry="index.html", criteria=criteria(original), prompt="Click to shoot",
        destination=tmp_path / "attempts", harness_id="mock", model_call=model,
        rubric_specification=spec))
    assert results[0]["passed"] and proof["attempt"] == 2
    assert proof["rubric_specification_sha256"] == specification_hash(original)
    assert [name for name, _ in seen] == ["build", "review", "build", "review", "judgment", "judgment"]
    assert all(value == original for _, value in seen)


def test_truncated_judgment_retries_once_with_a_compact_reply(tmp_path, monkeypatch):
    from app.services.scoring import JudgeUnmeasurable
    spec = specification()
    source = tmp_path / "game"
    source.mkdir()
    (source / "index.html").write_text("original")
    prompts = []

    async def model(work, prompt, name, harness, timeout):
        if name == "build":
            return candidate(spec)
        if name == "review":
            return {"approved": True, "issues": []}
        prompts.append(prompt)
        if len(prompts) == 1:
            raise JudgeUnmeasurable("truncated", "Judge output reached its token limit")
        return verdict(spec)

    async def run(*args, judge_harness=None):
        assert judge_harness == "mock"
        return records()

    monkeypatch.setattr("app.services.scene_harness.execute_plan", run)
    results, proof = asyncio.run(evaluate_scenes(
        source=source, entry="index.html", criteria=criteria(spec), prompt="Click to shoot",
        destination=tmp_path / "attempts", harness_id="mock", model_call=model,
        rubric_specification=spec))
    assert results[0]["passed"]
    assert len(prompts) == 3  # slot 1: truncated + compact retry; slot 2: first attempt
    assert "cut off by the provider's output token limit" not in prompts[0]
    assert "cut off by the provider's output token limit" in prompts[1]
    assert any((tmp_path / "attempts").glob("*/judgment-attempts/*/compact-retry.json"))
    assert proof["independent_judgments"] == 2


def test_all_model_stages_receive_identical_actual_acquisition_limits(tmp_path, monkeypatch):
    from app.services.atomic_scene import BUILD_RULES, REVIEW_RULES, JUDGE_PROMPT
    from app.services.scene_harness import BUILD_PROMPT, REVIEW_PROMPT, invoke_json
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>game</html>")
    (tmp_path / "request.json").write_text(json.dumps({"entry": "index.html"}))
    captured = {}

    async def launch(*args, **kwargs):
        output = Path(args[args.index("--output-last-message") + 1])

        class Process:
            pid = 1234
            returncode = 0

            async def communicate(self, payload):
                text = payload.decode()
                material = json.loads('{"request.json":' + text.split('{"request.json":', 1)[1])
                captured[output.stem] = material["driver_contract"]
                assert "Raw whole-scenario" in text and "NOT attached, decoded or viewable" in text
                assert "Source must substantiate this limitation" in text
                assert "reject/retry them, never relabel them UNKNOWN" in text
                if output.stem == "review":
                    assert "identify a feasible repair" in text
                    assert "approve an otherwise valid plan" in text
                    assert "Still reject fixable observation mistakes" in text
                output.write_text("{}")
                return b"", b""

        return Process()

    async def stages():
        for name, prompt in [("build", BUILD_PROMPT + BUILD_RULES),
                             ("review", REVIEW_PROMPT + REVIEW_RULES), ("judgment", JUDGE_PROMPT)]:
            await invoke_json(tmp_path, prompt, name, "codex+gpt-6-astra", 60)

    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", launch)
    monkeypatch.setattr("app.services.scene_harness.reap_model_process",
                        AsyncMock(return_value={"status": "termination_sent_and_leader_reaped"}))
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    asyncio.run(stages())
    assert captured["build"] == captured["review"] == captured["judgment"]
    assert "Raw video is NOT attached" in captured["review"]["video"]
    assert "Samples contain no images" in captured["review"]["sampling"]
    assert "cannot cover every update" in captured["review"]["sampling"]


def test_request_tampering_invalidates_attempt_before_publication(tmp_path):
    spec = specification()
    source = tmp_path / "game"
    source.mkdir()
    (source / "index.html").write_text("original")

    async def model(work, *args):
        (work / "request.json").write_text("{}")
        return candidate(spec)

    with pytest.raises(InvalidAttempt, match="frozen rubric request changed"):
        asyncio.run(evaluate_scenes(
            source=source, entry="index.html", criteria=criteria(spec), prompt="Click to shoot",
            destination=tmp_path / "attempts", harness_id="mock", model_call=model,
            rubric_specification=spec, max_attempts=1))
    assert not list((tmp_path / "attempts").glob("*/result.json"))


def test_only_unresolved_needs_no_model_or_browser(tmp_path, monkeypatch):
    spec = specification(unresolved=True)
    parent = spec["detailed_rubrics"]["rubrics"][0]
    parent.update(atoms=[], requirements=[])
    source = tmp_path / "game"
    source.mkdir()
    (source / "index.html").write_text("original")

    async def forbidden(*args, **kwargs):
        raise AssertionError("unresolved-only specification has no executable tests")

    monkeypatch.setattr("app.services.scene_harness.execute_plan", forbidden)
    results, proof = asyncio.run(evaluate_scenes(
        source=source, entry="index.html", criteria=criteria(spec), prompt="Click to shoot",
        destination=tmp_path / "attempts", harness_id="mock", model_call=forbidden,
        rubric_specification=spec))
    assert results[0]["scene_status"] == "UNKNOWN" and proof["attempt"] == 1
    work = tmp_path / "attempts" / proof["directory"]
    assert json.loads((work / "runtime.json").read_text()) == []
    assert json.loads((work / "result.json").read_text())["results"] == results


def test_browser_samples_real_state_during_hold_without_inventing_frames(tmp_path):
    source = tmp_path / "game"
    source.mkdir()
    (source / "index.html").write_text(
        '<html><script>window.count=0;window.down=false;'
        'addEventListener("keydown",()=>window.down=true);'
        'addEventListener("keyup",()=>window.down=false);'
        'setInterval(()=>{if(window.down)window.count++},20);</script></html>')
    spec = specification()
    raw = candidate(spec)
    raw["scenarios"][0].update(observe_js="({count:window.count,down:window.down})",
                                sample_interval_ms=50,
                                actions=[{"kind": "hold", "key": "Space", "ms": 250}])
    work = tmp_path / "evidence"
    work.mkdir()
    runtime = asyncio.run(execute_plan(source, "index.html", Plan.model_validate(raw), work, record_video=False))
    row = runtime[0]
    assert len(row["events"]) == 3
    assert len(row["samples"]) >= 2
    assert all(sample["state"]["down"] for sample in row["samples"])
    assert row["samples"][-1]["state"]["count"] > row["samples"][0]["state"]["count"]
    assert row["events"][-1]["state"]["down"] is False
    assert all("screenshot" not in sample for sample in row["samples"])


def temporal_context_case():
    spec = specification()
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["template"]["temporal_mode"] = "sequence"
    atom["contract"]["evidence"].append({
        "kind": "image", "requirement": "Original rendering in the observation window",
        "temporal_role": "context"})
    plan = candidate(spec)
    plan["scenarios"][0]["actions"].append({"kind": "wait", "ms": 100})
    runtime = records()
    runtime[0]["events"][1]["state"] = {"count": 0}
    runtime[0]["events"].append({"stage": "action", "t_ms": 200,
        "state": {"count": 1}, "screenshot": "screenshots/later.png"})
    raw = verdict(spec)
    check = raw["scenarios"][0]["checks"][0]
    check["evidence_refs"] = [{"kind": "state", "event_index": 1},
        {"kind": "state", "event_index": 2}, {"kind": "image", "event_index": 2}]
    check["temporal_evidence"] = {"basis": "sampled_state",
        "reasoning": "The two timed native state observations show the count change; the image supplies context."}
    return spec, Plan.model_validate(plan), runtime, raw


@pytest.mark.parametrize("role", [None, "proof", "context"])
def test_only_explicit_context_image_allows_sampled_state_temporal_proof(role):
    spec, plan, runtime, raw = temporal_context_case()
    entry = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"][1]
    if role is None:
        entry.pop("temporal_role")
    else:
        entry["temporal_role"] = role
    if role == "context":
        result = aggregate_atomic(plan, raw, criteria(spec), spec, runtime)[0]
        assert result["scene_status"] == "PASS"
        assert result["diagnostics"][0]["temporal_evidence"]["basis"] == "sampled_state"
    else:
        with pytest.raises(InvalidAttempt, match="requires rendered_sequence"):
            aggregate_atomic(plan, raw, criteria(spec), spec, runtime)


def test_context_image_remains_mandatory_and_state_samples_remain_required():
    spec, plan, runtime, raw = temporal_context_case()
    refs = raw["scenarios"][0]["checks"][0]["evidence_refs"]
    image = refs.pop()
    with pytest.raises(InvalidAttempt, match="Image/video obligations require rendered"):
        aggregate_atomic(plan, raw, criteria(spec), spec, runtime)
    refs.append(image)
    refs.pop(0)
    with pytest.raises(InvalidAttempt, match="two distinct timed actual state"):
        aggregate_atomic(plan, raw, criteria(spec), spec, runtime)


@pytest.mark.parametrize("common_role,branch_roles,selected", [
    ("context", ["proof", "context"], 0),
    ("proof", ["context", "context"], 1),
    ("context", ["proof", "context"], 1),
])
def test_temporal_roles_cannot_drop_common_proof_or_import_unselected_branch(common_role, branch_roles, selected):
    spec, plan, runtime, raw = temporal_context_case()
    contract = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]
    contract["evidence"][1]["temporal_role"] = common_role
    contract["evidence_any_of"] = [[{"kind": "image", "requirement": "Rendered requirement",
                                    "temporal_role": role}] for role in branch_roles]
    raw["scenarios"][0]["checks"][0]["evidence_route"] = selected
    if common_role == "context" and branch_roles[selected] == "context":
        assert aggregate_atomic(plan, raw, criteria(spec), spec, runtime)[0]["scene_status"] == "PASS"
    else:
        with pytest.raises(InvalidAttempt, match="requires rendered_sequence"):
            aggregate_atomic(plan, raw, criteria(spec), spec, runtime)


def test_judge_response_cannot_relabel_a_frozen_image_as_temporal_context():
    spec, plan, runtime, raw = temporal_context_case()
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"][1].pop("temporal_role")
    check = raw["scenarios"][0]["checks"][0]
    check["temporal_role"] = "context"
    check["temporal_evidence"]["image_role"] = "context"
    with pytest.raises(InvalidAttempt, match="requires rendered_sequence"):
        aggregate_atomic(plan, raw, criteria(spec), spec, runtime)


def test_video_still_requires_rendered_sequence_with_context_image():
    spec, plan, runtime, raw = temporal_context_case()
    contract = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]
    contract["evidence"].append({"kind": "video", "requirement": "Rendered sequence of the observed change"})
    check = raw["scenarios"][0]["checks"][0]
    check["evidence_refs"].append({"kind": "image", "event_index": 1})
    with pytest.raises(InvalidAttempt, match="requires rendered_sequence"):
        aggregate_atomic(plan, raw, criteria(spec), spec, runtime)
    check["temporal_evidence"]["basis"] = "rendered_sequence"
    assert aggregate_atomic(plan, raw, criteria(spec), spec, runtime)[0]["scene_status"] == "PASS"


@pytest.mark.parametrize("missing", ["image", "counterexample"])
def test_context_image_fail_keeps_image_and_counterexample_requirements(missing):
    spec, plan, runtime, raw = temporal_context_case()
    check = raw["scenarios"][0]["checks"][0]
    runtime[0]["events"][2]["state"] = {"count": 2}
    check.update(status="FAIL", failure_evidence={**failure_evidence(spec),
        "observed_violation": "The native post-click state reports count=2, contradicting one projectile."})
    check.pop("temporal_evidence")
    assert aggregate_atomic(plan, raw, criteria(spec), spec, runtime)[0]["scene_status"] == "FAIL"
    if missing == "image":
        check["evidence_refs"] = [ref for ref in check["evidence_refs"] if ref["kind"] != "image"]
        error = "Image/video obligations require rendered"
    else:
        check.pop("failure_evidence")
        error = "FAIL requires failure_evidence"
    with pytest.raises(InvalidAttempt, match=error):
        aggregate_atomic(plan, raw, criteria(spec), spec, runtime)


def test_readonly_baseline_selection_and_source_citation_requires_current_checkpoint_evidence(tmp_path):
    import hashlib
    from app.services.atomic_scene import _evidence_gap, _runtime_refs
    from app.services.scene_harness import _selected_readonly_baselines

    source_dir = tmp_path / "source"
    source_dir.mkdir()
    current_html = "<html><script>const LIMIT = 120;</script></html>\n"
    prior_html = "<html><script>const LIMIT = 120; // C4</script></html>\n"
    (source_dir / "index.html").write_text(current_html, encoding="utf-8")
    for label, text in (("cp03", "<html>cp3</html>\n"), ("cp04", prior_html)):
        sub = source_dir / ".readonly_baseline" / label
        sub.mkdir(parents=True)
        (sub / "index.html").write_text(text, encoding="utf-8")
    (source_dir / ".readonly_baseline" / "manifest.json").write_text(
        json.dumps({"schema": "arena-readonly-baseline/v1",
                    "baselines": {"cp03": {"entry": "index.html"}, "cp04": {"entry": "index.html"}}}),
        encoding="utf-8",
    )

    spec = specification()
    spec["input"]["checkpoint"] = 5
    assert _selected_readonly_baselines(source_dir, spec) == []

    spec["detailed_rubrics"]["rubrics"][0]["original_text"] = "C4 回归：任务时限保留原 C4 时长"
    assert _selected_readonly_baselines(source_dir, spec) == [("cp04", "index.html")]
    assert _selected_readonly_baselines(source_dir, spec, {"other.atom"}) == []

    (tmp_path / "request.json").write_text(json.dumps({"entry": "index.html"}), encoding="utf-8")
    current_sha = hashlib.sha256(current_html.encode("utf-8")).hexdigest()
    prior_sha = hashlib.sha256(prior_html.encode("utf-8")).hexdigest()
    baseline_ref = {
        "kind": "source",
        "path": "readonly_baseline/cp04/index.html",
        "sha256": prior_sha,
        "quote": "const LIMIT = 120; // C4",
    }
    current_ref = {
        "kind": "source",
        "path": "index.html",
        "sha256": current_sha,
        "quote": "const LIMIT = 120;",
    }
    resolved_only_baseline = _runtime_refs([baseline_ref], {}, tmp_path)
    assert resolved_only_baseline[0][1]["readonly_baseline"] is True

    with pytest.raises(InvalidAttempt, match="cannot use line ranges"):
        _runtime_refs([{
            "kind": "source",
            "path": "readonly_baseline/cp04/index.html",
            "sha256": prior_sha,
            "line_start": 1,
            "line_end": 1,
        }], {}, tmp_path)

    static_atom = copy.deepcopy(spec["detailed_rubrics"]["rubrics"][0]["atoms"][0])
    static_atom["claim_type"] = "static_fact"
    static_atom["template"].update(throughout=False, temporal_mode=None)
    static_atom["contract"].update(evidence=[{"kind": "source", "requirement": "Compare C5 with C4"}],
                                   evidence_any_of=[])
    assert _evidence_gap(static_atom, resolved_only_baseline, "PASS") is not None
    resolved_both = _runtime_refs([current_ref, baseline_ref], {}, tmp_path)
    assert _evidence_gap(static_atom, resolved_both, "PASS") is None

    from app.services.scene_harness import _attach_readonly_baselines
    base_material = {
        "request.json": {"entry": "index.html", "rubric_specification": spec},
        "source_files": {"index.html": current_html},
        "source_file_sha256": {"index.html": current_sha},
    }
    attached = _attach_readonly_baselines(base_material, source_dir, prefix_len=1000, limit=950_000)
    assert "readonly_baseline/cp04/index.html" in attached["readonly_baseline_sources"]
    assert attached["source_file_sha256"]["readonly_baseline/cp04/index.html"] == prior_sha
    # When non-baseline material nearly fills the 950k budget, baseline is omitted rather than overflowing.
    tight = _attach_readonly_baselines(base_material, source_dir, prefix_len=935_000, limit=950_000)
    assert "readonly_baseline_sources" not in tight


def test_broken_sibling_check_is_isolated_when_requested():
    """One check with unusable evidence no longer voids its siblings' verdicts."""
    spec = specification(visual=True)
    raw = verdict(spec)
    # The VISUAL check cites an out-of-range event index: host validation rejects it.
    raw["scenarios"][0]["checks"][1]["evidence_refs"] = [{"kind": "image", "event_index": 99}]
    plan = Plan.model_validate(candidate(spec))

    with pytest.raises(InvalidAttempt):
        aggregate_atomic(plan, raw, criteria(spec), spec, records())

    result = aggregate_atomic(plan, raw, criteria(spec), spec, records(),
                              isolate_check_failures=True)[0]
    statuses = {part["atom_id"]: part["status"] for part in result["diagnostics"]}
    reasons = {part["atom_id"]: part["unknown_reason"] for part in result["diagnostics"]}
    assert statuses == {"C1.a1": "PASS", "C1.a2": "UNKNOWN"}
    assert reasons["C1.a2"] == "host_validation_rejected"
    rejected = next(part for part in result["diagnostics"] if part["atom_id"] == "C1.a2")
    assert rejected["judgment_completed"] is False
    assert "Host validation rejected this judgment" in rejected["reasoning"]
    assert result["scene_status"] == "UNKNOWN"


def test_isolation_does_not_rescue_a_missing_check_list():
    """Structural defects still invalidate the whole reply even with isolation on."""
    spec = specification(visual=True)
    raw = verdict(spec)
    raw["scenarios"][0]["checks"] = raw["scenarios"][0]["checks"][:1]
    with pytest.raises(InvalidAttempt):
        aggregate_atomic(Plan.model_validate(candidate(spec)), raw, criteria(spec), spec, records(),
                         isolate_check_failures=True)


def test_host_flags_mutating_reads_and_writes_in_evidence_expressions():
    """Purity is checked by the host, not left to the reviewer's memory of three.js internals."""
    from app.services.scene_syntax import readonly_violations
    spec = specification()
    raw = candidate(spec)
    raw["scenarios"][0]["observe_js"] = "({ count: camera.getWorldDirection(new THREE.Vector3()) })"
    # until_js is only legal on hold/wait; keep the action legal and put the write in the hold.
    raw["scenarios"][0]["actions"] = [{"kind": "hold", "key": "KeyA", "ms": 200,
                                       "until_js": "window.localStorage.getItem('x')"}]
    findings = readonly_violations(Plan.model_validate(raw))
    tokens = {(f["field"], f["token"]) for f in findings}
    assert ("observe_js", "getWorldDirection") in tokens
    assert any(f["kind"] == "write" and f["field"].startswith("actions[0]") for f in findings)
    clean = readonly_violations(Plan.model_validate(candidate(spec)))
    assert clean == []


def test_isolation_never_swallows_a_protocol_violation():
    """Per-check isolation exists to save sibling verdicts from a formatting defect.

    It must not rescue a PASS whose support comes from a prepared page: that is the fake-PASS
    shape the guard exists to stop. Measured: with isolation swallowing every validation error,
    test_atomic_plugin_runtime::test_prepared_state_cannot_supply_atomic_PASS_evidence went from
    raising to returning a result.
    """
    from app.services.atomic_scene import isolatable_validation_error
    from app.services.scene_harness import InvalidAttempt

    def reject(detail):
        return InvalidAttempt(detail)

    # A per-check formatting defect is isolatable.
    assert isolatable_validation_error(reject("atomic evidence reference is out of range"))
    assert isolatable_validation_error(
        reject("evidence reference needs exactly one event_index or sample_index"))
    # A protocol violation is not, however it is phrased.
    for detail in ("No evidence from the original game after an actual input/time action.",
                   "Image/video obligations require rendered evidence after input/time; state alone is insufficient.",
                   "Runtime obligations require genuine observations or contract-required rendered measurements.",
                   "prepared state failed validation"):
        assert not isolatable_validation_error(reject(detail)), detail
    # An unrecognized error is not isolatable either: silence is not a default.
    assert not isolatable_validation_error(reject("something nobody has seen before"))

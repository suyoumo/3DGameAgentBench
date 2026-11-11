"""Offline source/native boundary tests; no provider calls or archived mutations."""
import asyncio
import builtins
from copy import deepcopy
import json

import pytest

from app.services import scene_harness as harness
from app.services.atomic_scene import aggregate_atomic, atomic_cases
from app.services.scene_checkpoint import ContinuationRefused, SceneCheckpointStore, file_sha256
from app.services.scene_harness import InvalidAttempt, Plan
from app.services.scene_source_acquisition import (
    source_runtime_record,
    validate_source_runtime_record,
    validate_source_scenario,
)
from test_atomic_source_evidence import fixtures, source_case


def source_fixture(tmp_path):
    spec, verdict = source_case(tmp_path)
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["claim_type"] = "static_fact"
    raw = fixtures["candidate"](spec)
    raw["scenarios"][0].update(
        acquisition_mode="source", actions=[], boot_js="true", prepare_js="null",
        ready_js="true", observe_js="null")
    plan = Plan.model_validate(raw)
    cases = {(row["atom_id"], row["case_id"]): row for row in atomic_cases(spec)}
    return plan, cases, spec, verdict


def test_verified_original_source_can_score_with_no_runtime_observation(tmp_path):
    plan, cases, spec, verdict = source_fixture(tmp_path)
    row = source_runtime_record(plan.scenarios[0], cases)
    validate_source_runtime_record(plan.scenarios[0], row)

    result = aggregate_atomic(plan, verdict, fixtures["criteria"](spec), spec, [row], tmp_path)

    assert result[0]["passed"]
    assert row["browser_executed"] is False
    assert row["events"] == row["actions"] == []
    assert not {"navigation", "preparation", "error_collection", "video"} & row.keys()


@pytest.mark.parametrize("field,value", [
    ("actions", [{"kind": "wait", "ms": 100}]),
    ("observe_js", "window.__arena_state.countsBySong"),
    ("boot_js", "!!window.__arena_state"),
    ("ready_js", "window.__arena_state.total === 171"),
    ("prepare_js", "window.__evalHarness.prepare()"),
    ("sample_observe_js", "window.__arena_state"),
    ("sample_interval_ms", 50),
    ("frame_state_paths", ["count"]),
    ("adaptive_policy", {"max_actions": 1}),
    ("missing_reason", "This feature may be absent"),
])
def test_source_mode_rejects_runtime_work_instead_of_discarding_it(tmp_path, field, value):
    plan, cases, _, _ = source_fixture(tmp_path)
    setattr(plan.scenarios[0], field, value)
    with pytest.raises(ValueError, match="source acquisition"):
        source_runtime_record(plan.scenarios[0], cases)


@pytest.mark.parametrize("field,value", [
    ("trigger_phase", "navigation"),
    ("navigation_deadline_ms", 200),
    ("observe_before_action", 0),
    ("required_phase", "ready"),
    ("input_duration", {"action_index": 0}),
    ("action_response", {"action_index": 0}),
])
def test_native_prerequisites_cannot_be_declared_source_only(tmp_path, field, value):
    plan, cases, _, _ = source_fixture(tmp_path)
    binding = plan.scenarios[0].atomic_checks[0]
    plan.scenarios[0].atomic_checks[0] = binding.model_copy(update={field: value})
    with pytest.raises(ValueError, match="native"):
        validate_source_scenario(plan.scenarios[0], cases)


@pytest.mark.parametrize("kind", ["state", "event", "geometry", "image", "video", "audio"])
def test_common_runtime_requirements_cannot_be_skipped(tmp_path, kind):
    plan, cases, spec, _ = source_fixture(tmp_path)
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["contract"]["evidence"].append({"kind": kind, "requirement": "Actual runtime fact"})
    with pytest.raises(ValueError, match="source-only evidence route"):
        source_runtime_record(plan.scenarios[0], cases)


def test_source_alternative_uses_existing_complete_route_selection(tmp_path):
    plan, cases, spec, _ = source_fixture(tmp_path)
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["contract"]["evidence_any_of"] = [
        [{"kind": "state", "requirement": "Actual value"}],
        [{"kind": "source", "requirement": "Original implementation"}],
    ]
    validate_source_scenario(plan.scenarios[0], cases)
    atom["contract"]["evidence"].append({"kind": "image", "requirement": "Mandatory rendering"})
    with pytest.raises(ValueError, match="source-only evidence route"):
        validate_source_scenario(plan.scenarios[0], cases)


@pytest.mark.parametrize("claim", [
    "runtime_behavior", "visual_appearance", "quantitative_runtime", "exact_geometry", "audio_behavior",
])
def test_runtime_claim_metadata_cannot_be_bypassed_by_source_evidence(tmp_path, claim):
    plan, cases, spec, _ = source_fixture(tmp_path)
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["claim_type"] = claim
    with pytest.raises(ValueError, match="Source-only evidence cannot establish"):
        source_runtime_record(plan.scenarios[0], cases)


def test_existing_static_temporal_rule_and_legacy_boundary_are_preserved(tmp_path):
    plan, cases, spec, _ = source_fixture(tmp_path)
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom["template"].update(throughout=True, temporal_mode="duration")
    validate_source_scenario(plan.scenarios[0], cases)
    atom.pop("claim_type")
    with pytest.raises(ValueError, match="Source-only evidence cannot establish"):
        validate_source_scenario(plan.scenarios[0], cases)
    atom["template"].update(throughout=False, temporal_mode=None)
    validate_source_scenario(plan.scenarios[0], cases)


@pytest.mark.parametrize("change", ["mode", "no_cases", "unknown", "wrong_parent"])
def test_source_mode_requires_explicit_and_frozen_case_bindings(tmp_path, change):
    plan, cases, _, _ = source_fixture(tmp_path)
    scene = plan.scenarios[0]
    if change == "mode":
        scene.acquisition_mode = "fixed"
    elif change == "no_cases":
        scene.atomic_checks = []
    elif change == "unknown":
        cases.clear()
    else:
        next(iter(cases.values()))["criterion_id"] = "other"
    with pytest.raises(ValueError):
        source_runtime_record(scene, cases)


@pytest.mark.parametrize("field,value", [
    ("events", [{"stage": "action", "state": {"total": 171}}]),
    ("actions", [{"action": {"kind": "wait"}}]),
    ("navigation", {}),
    ("preparation", {"validated": True}),
    ("error_collection", {"completed": True}),
    ("console_error_collection", {"completed": True}),
    ("video", "invented.webm"),
    ("samples", []),
    ("capture_status", "complete"),
    ("browser_executed", True),
    ("browser_executed", 0),
    ("atomic_checks", []),
])
def test_source_row_cannot_claim_a_runtime_capture_or_changed_binding(tmp_path, field, value):
    plan, cases, _, _ = source_fixture(tmp_path)
    scene = plan.scenarios[0]
    row = source_runtime_record(scene, cases)
    row[field] = value
    with pytest.raises(ValueError, match="source acquisition record"):
        validate_source_runtime_record(scene, row)


@pytest.mark.parametrize("defect", ["hash", "state_ref", "missing_source"])
def test_existing_source_proof_validation_still_rejects_fabrication(tmp_path, defect):
    plan, cases, spec, verdict = source_fixture(tmp_path)
    row = source_runtime_record(plan.scenarios[0], cases)
    check = verdict["scenarios"][0]["checks"][0]
    if defect == "hash":
        check["evidence_refs"][0]["sha256"] = "0" * 64
    elif defect == "state_ref":
        check["evidence_refs"] = [{"kind": "state", "event_index": 0}]
    else:
        check["evidence_refs"] = []
    with pytest.raises(InvalidAttempt):
        aggregate_atomic(plan, verdict, fixtures["criteria"](spec), spec, [row], tmp_path)


def test_source_counterexample_still_needs_original_refs_and_failure_proof(tmp_path):
    plan, cases, spec, verdict = source_fixture(tmp_path)
    row = source_runtime_record(plan.scenarios[0], cases)
    check = verdict["scenarios"][0]["checks"][0]
    check.update(status="FAIL", failure_evidence={
        "basis": "observed_counterexample",
        "contract_quote": spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["expected"],
        "observed_violation": "The inspected tag loads a different implementation.",
        "preconditions": "The original source is the inspected target.",
        "why_not_pending": "This is a static source property.",
    })
    result = aggregate_atomic(plan, verdict, fixtures["criteria"](spec), spec, [row], tmp_path)
    assert result[0]["scene_status"] == "FAIL"
    check.pop("failure_evidence")
    with pytest.raises(InvalidAttempt, match="observed_counterexample"):
        aggregate_atomic(plan, verdict, fixtures["criteria"](spec), spec, [row], tmp_path)


def test_record_creation_does_not_mutate_the_plan_or_frozen_contract(tmp_path):
    plan, cases, spec, _ = source_fixture(tmp_path)
    before_spec, before_scene = deepcopy(spec), deepcopy(vars(plan.scenarios[0]))
    record = source_runtime_record(plan.scenarios[0], cases)
    record["forbidden"].append("changed output")
    assert spec == before_spec
    assert vars(plan.scenarios[0]) == before_scene


def capture_fixture(work, *, mixed=False):
    """A tiny local game and synthetic review provenance, never a provider approval."""
    work.mkdir()
    spec = fixtures["specification"]()
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    atom.update(claim_type="static_fact")
    atom["contract"]["evidence"] = [{"kind": "source", "requirement": "Original declaration"}]
    atom["contract"]["expected"] = "The original source declares a zero initial count"
    atom["contract"]["conditions"] = []
    atom["contract"]["input_or_trigger"] = "Inspect original source"
    atom["contract"]["observation"].update(start="source", end="source")
    raw = fixtures["candidate"](spec)
    source_scene = raw["scenarios"][0]
    source_scene.update(
        id="source-before", acquisition_mode="source", actions=[],
        boot_js="true", ready_js="true", prepare_js="null", observe_js="null")
    if mixed:
        native_atom = deepcopy(atom)
        native_atom.update(id="C1.a2", claim_type="runtime_behavior")
        native_atom["contract"].update(
            input_or_trigger="press a", expected="The native count increases",
            evidence=[{"kind": "state", "requirement": "Actual count after native input"}])
        after_atom = deepcopy(atom)
        after_atom["id"] = "C1.a3"
        spec["detailed_rubrics"]["rubrics"][0]["atoms"].extend([native_atom, after_atom])
        native_scene = deepcopy(source_scene)
        native_scene.update(
            id="native", acquisition_mode="fixed",
            boot_js="!!window.__arena_state", observe_js="window.__arena_state",
            actions=[{"kind": "press", "key": "a"}],
            atomic_checks=[{"atom_id": "C1.a2", "case_id": "default"}])
        after_scene = deepcopy(source_scene)
        after_scene.update(
            id="source-after", atomic_checks=[{"atom_id": "C1.a3", "case_id": "default"}])
        raw["scenarios"] += [native_scene, after_scene]
    else:
        atom2 = deepcopy(atom)
        atom2["id"] = "C1.a2"
        spec["detailed_rubrics"]["rubrics"][0]["atoms"].append(atom2)
        second = deepcopy(source_scene)
        second.update(id="source-after", atomic_checks=[{"atom_id": "C1.a2", "case_id": "default"}])
        raw["scenarios"].append(second)
    plan = Plan.model_validate(raw)
    plan.check_coverage(fixtures["criteria"](spec), spec)
    html = """<!doctype html><link rel="icon" href="data:,"><script>
window.__arena_state={count:0};
addEventListener('keydown', e => { if (e.key === 'a') window.__arena_state.count++; });
</script>"""
    for directory in ("source", "game"):
        (work / directory).mkdir()
        (work / directory / "index.html").write_text(html)
    for name, value in {
        "request": {"entry": "index.html", "rubric_specification": spec,
                    "criteria": fixtures["criteria"](spec)},
        "plan": plan.model_dump(mode="json"),
        "review": {"fixture_only": True, "approved": True},
        "interventions": [], "adapter-syntax": {"fixture_only": True},
    }.items():
        harness.write_json(work / f"{name}.json", value)
    return plan, spec


def checkpoint_store(work):
    return SceneCheckpointStore(work, identity=lambda: {
        "fixture_only": True, "review_sha256": file_sha256(work / "review.json")})


def forbid_browser(monkeypatch):
    original_import = builtins.__import__

    def checked_import(name, *args, **kwargs):
        if name.startswith("playwright"):
            pytest.fail("Source-only acquisition imported Playwright")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", checked_import)
    monkeypatch.setattr(harness, "ThreadingHTTPServer",
                        lambda *a, **k: pytest.fail("Source-only acquisition started HTTP serving"))


@pytest.mark.parametrize("checkpoints", [False, True])
def test_all_source_capture_does_not_import_browser_or_start_server(tmp_path, monkeypatch, checkpoints):
    work = tmp_path / "capture"
    plan, _ = capture_fixture(work)
    before = {p.relative_to(work).as_posix(): p.read_bytes()
              for p in work.rglob("*") if p.is_file()}
    forbid_browser(monkeypatch)
    runtime = asyncio.run(harness.execute_plan(
        work / "game", "index.html", plan, work, record_video=True,
        scene_checkpoints=checkpoint_store(work) if checkpoints else None))
    harness.validate_captured_runtime(plan, runtime, work, record_video=True)
    assert [row["id"] for row in runtime] == ["source-before", "source-after"]
    assert all(row["browser_executed"] is False for row in runtime)
    assert not list(work.rglob("asset-serving.json"))
    assert not list(work.rglob("*.png")) and not list(work.rglob("*.webm"))
    assert all((work / name).read_bytes() == data for name, data in before.items())
    if checkpoints:
        resumed = asyncio.run(harness.execute_plan(
            work / "game", "index.html", plan, work, record_video=True,
            scene_checkpoints=checkpoint_store(work)))
        assert resumed == runtime
        assert len(list(work.glob("capture-runs/*/completed/*.json"))) == 2


def test_source_checkpoint_resumes_only_uncommitted_rows_without_browser(tmp_path, monkeypatch):
    work = tmp_path / "capture"
    plan, _ = capture_fixture(work)
    forbid_browser(monkeypatch)
    original = SceneCheckpointStore.commit

    def interrupt_after_commit(store, scene, row):
        original(store, scene, row)
        raise asyncio.CancelledError("controlled interruption after source receipt")

    with monkeypatch.context() as patch:
        patch.setattr(SceneCheckpointStore, "commit", interrupt_after_commit)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(harness.execute_plan(
                work / "game", "index.html", plan, work, scene_checkpoints=checkpoint_store(work)))
    completed = list(work.glob("capture-runs/*/completed/*.json"))
    assert len(completed) == 1
    first_bytes = completed[0].read_bytes()
    runtime = asyncio.run(harness.execute_plan(
        work / "game", "index.html", plan, work, scene_checkpoints=checkpoint_store(work)))
    assert len(runtime) == 2
    assert completed[0].read_bytes() == first_bytes
    assert len(list(work.glob("capture-runs/*/completed/*.json"))) == 2


@pytest.mark.parametrize("tamper", ["source", "source_row"])
def test_source_checkpoint_refuses_mutated_original_or_record(tmp_path, monkeypatch, tamper):
    work = tmp_path / "capture"
    plan, _ = capture_fixture(work)
    forbid_browser(monkeypatch)
    asyncio.run(harness.execute_plan(
        work / "game", "index.html", plan, work, scene_checkpoints=checkpoint_store(work)))
    if tamper == "source":
        (work / "source/index.html").write_text("Changed original")
    else:
        row = next(work.glob("capture-runs/*/rows/*.json"))
        value = json.loads(row.read_text())
        value["events"] = [{"state": {"count": 1}}]
        harness.write_json(row, value)
    with pytest.raises(ContinuationRefused):
        asyncio.run(harness.execute_plan(
            work / "game", "index.html", plan, work, scene_checkpoints=checkpoint_store(work)))


def test_source_mode_requires_frozen_atomic_contract_before_capture(tmp_path, monkeypatch):
    work = tmp_path / "capture"
    plan, spec = capture_fixture(work)
    with pytest.raises(InvalidAttempt, match="frozen atomic"):
        plan.check_coverage(fixtures["criteria"](spec))
    harness.write_json(work / "request.json", {"entry": "index.html"})
    forbid_browser(monkeypatch)
    with pytest.raises(InvalidAttempt, match="frozen atomic"):
        asyncio.run(harness.execute_plan(work / "game", "index.html", plan, work))
    assert not (work / "runtime.json").exists()


def test_source_mode_rejects_plugin_starts_before_capture(tmp_path, monkeypatch):
    work = tmp_path / "capture"
    plan, _ = capture_fixture(work)
    forbid_browser(monkeypatch)
    with pytest.raises(InvalidAttempt, match="source.*plugin|plugin.*source"):
        asyncio.run(harness.execute_plan(
            work / "game", "index.html", plan, work, atomic_plugin_context=object()))
    assert not (work / "runtime.json").exists()


def test_plan_coverage_rejects_source_mode_for_common_runtime_obligation(tmp_path):
    work = tmp_path / "capture"
    plan, spec = capture_fixture(work)
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"].append(
        {"kind": "state", "requirement": "Actual counter after input"})
    with pytest.raises(InvalidAttempt, match="source-only evidence route"):
        plan.check_coverage(fixtures["criteria"](spec), spec)


def test_source_mode_does_not_alias_or_discard_old_source_only_input(tmp_path):
    work = tmp_path / "capture"
    plan, _ = capture_fixture(work)
    raw = plan.model_dump(mode="json")
    raw["scenarios"][0]["source_only"] = True
    with pytest.raises(ValueError, match="source_only"):
        Plan.model_validate(raw)
    raw["scenarios"][0].pop("source_only")
    raw["scenarios"][0]["observe_js"] = "window.__arena_state.countsBySong"
    with pytest.raises(ValueError, match="null preparation/observation"):
        Plan.model_validate(raw)


def test_source_mode_contributes_no_images_and_retains_explicit_mode(tmp_path, monkeypatch):
    work = tmp_path / "capture"
    plan, _ = capture_fixture(work)
    monkeypatch.setattr(harness, "judgment_image_limit", lambda _: 1)
    harness.validate_plan_image_budget(plan)
    serialized = plan.model_dump(mode="json")
    assert all(row["acquisition_mode"] == "source" for row in serialized["scenarios"])
    assert not any("source_only" in row for row in serialized["scenarios"])


def test_atomic_planning_rules_share_source_mode_and_current_driver_limits():
    from app.services.atomic_scene import BUILD_RULES, REVIEW_RULES
    from app.services.scene_source_acquisition import SOURCE_ACQUISITION_RULES

    assert BUILD_RULES.count(SOURCE_ACQUISITION_RULES) == 1
    assert REVIEW_RULES.count(SOURCE_ACQUISITION_RULES) == 1
    assert "driver_contract.image_budget" in BUILD_RULES
    assert "10,000 ms per hold/wait" not in BUILD_RULES
    assert "within 46 actions" not in BUILD_RULES
    assert "Adaptive fragments use the stricter bounds" in BUILD_RULES


def test_mixed_capture_preserves_order_and_resumes_remaining_source_without_browser(tmp_path, monkeypatch):
    from playwright.async_api import Browser

    work = tmp_path / "capture"
    plan, _ = capture_fixture(work, mixed=True)
    context_calls = []
    new_context, commit = Browser.new_context, SceneCheckpointStore.commit

    async def counted_context(browser, **kwargs):
        context_calls.append(kwargs)
        return await new_context(browser, **kwargs)

    def stop_after_native(store, scene, row):
        commit(store, scene, row)
        if scene.id == "native":
            raise asyncio.CancelledError("controlled interruption after native scene")

    with monkeypatch.context() as patch:
        patch.setattr(Browser, "new_context", counted_context)
        patch.setattr(SceneCheckpointStore, "commit", stop_after_native)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(harness.execute_plan(
                work / "game", "index.html", plan, work, record_video=False,
                scene_checkpoints=checkpoint_store(work)))
    assert len(context_calls) == 1
    assert len(list(work.glob("capture-runs/*/completed/*.json"))) == 2
    forbid_browser(monkeypatch)
    runtime = asyncio.run(harness.execute_plan(
        work / "game", "index.html", plan, work, record_video=False,
        scene_checkpoints=checkpoint_store(work)))
    harness.validate_captured_runtime(plan, runtime, work)
    assert [row["id"] for row in runtime] == ["source-before", "native", "source-after"]
    assert runtime[1]["events"][-1]["state"]["count"] == 1
    assert len(runtime[1]["events"]) == 3
    assert runtime[0]["events"] == runtime[2]["events"] == []
    assert len(list((work / "screenshots").glob("*.png"))) == 3
    receipts = [json.loads(p.read_text()) for p in work.glob("capture-runs/*/completed/*.json")]
    assert all(not row["evidence"] for row in receipts if row["scenario_id"].startswith("source"))

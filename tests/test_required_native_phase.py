import asyncio
from copy import deepcopy
import json

import pytest

from app.services.atomic_scene import _evidence_gap, _runtime_refs, aggregate_atomic
from app.services.scene_harness import AtomicCheck, InvalidAttempt, Plan, execute_plan, validate_captured_runtime
from test_atomic_scene import candidate, criteria, failure_evidence, specification, verdict


@pytest.fixture(scope="module")
def native_captures(tmp_path_factory):
    root = tmp_path_factory.mktemp("native-phase")
    spec = specification()
    raw = candidate(spec)
    raw["scenarios"][0].update(
        sample_interval_ms=50, actions=[{"kind": "click"}, {"kind": "wait", "ms": 150}])
    raw["scenarios"][0]["atomic_checks"][0]["required_phase"] = "running"
    plan = Plan.model_validate(raw)
    captures = {}
    for phase in ("ready", "running"):
        game, work = root / phase / "game", root / phase / "evidence"
        game.mkdir(parents=True)
        work.mkdir()
        (game / "index.html").write_text(
            "<html><body><h1>Native phase fixture</h1><script>"
            "window.__arena_state={phase:'ready',count:0};"
            "addEventListener('click',()=>{"
            f"window.__arena_state.phase='{phase}';window.__arena_state.count={int(phase == 'running')}"
            "});</script></body></html>")
        runtime = asyncio.run(execute_plan(game, "index.html", plan, work, record_video=False))
        validate_captured_runtime(plan, runtime, work)
        captures[phase] = (runtime, work)
    return spec, plan, captures


def judgment(spec, status, refs=None):
    raw = verdict(spec)
    check = raw["scenarios"][0]["checks"][0]
    check.update(status=status, evidence_refs=refs if refs is not None else [{"kind": "state", "event_index": 2}],
                 unknown_reason="required_phase_not_reached" if status == "UNKNOWN" else None)
    if status == "FAIL":
        check["failure_evidence"] = failure_evidence(spec)
    return raw


@pytest.mark.parametrize("status", ["PASS", "FAIL"])
def test_missing_native_phase_rejects_decisive_verdict(native_captures, status):
    spec, plan, captures = native_captures
    runtime, work = captures["ready"]
    with pytest.raises(InvalidAttempt, match="Required phase.*not established"):
        aggregate_atomic(plan, judgment(spec, status), criteria(spec), spec, runtime, work)


def test_missing_phase_is_completed_unknown_not_missing_judgment(native_captures):
    spec, plan, captures = native_captures
    runtime, work = captures["ready"]
    result = aggregate_atomic(plan, judgment(spec, "UNKNOWN", []), criteria(spec), spec, runtime, work)
    diagnostic = result[0]["diagnostics"][0]
    assert diagnostic["status"] == "UNKNOWN"
    assert diagnostic["judgment_completed"] is True
    assert diagnostic["unknown_reason"] == "required_phase_not_reached"


@pytest.mark.parametrize("status", ["PASS", "FAIL"])
@pytest.mark.parametrize("ref", [{"kind": "state", "event_index": 2},
                                {"kind": "state", "sample_index": 0}])
def test_actual_running_phase_allows_own_decisive_evidence(native_captures, status, ref):
    spec, plan, captures = native_captures
    runtime, work = captures["running"]
    assert runtime[0]["events"][0]["state"]["phase"] == "ready"
    assert runtime[0]["events"][2]["state"]["phase"] == "running"
    result = aggregate_atomic(plan, judgment(spec, status, [ref]), criteria(spec), spec, runtime, work)
    assert result[0]["diagnostics"][0]["status"] == status


@pytest.mark.parametrize("refs", [
    [{"kind": "image", "event_index": 2}],
    [{"kind": "event", "event_index": 2}],
    [{"kind": "state", "event_index": 0}],
])
def test_uncited_or_nonstate_running_phase_cannot_satisfy_guard(native_captures, refs):
    spec, plan, captures = native_captures
    runtime, work = captures["running"]
    with pytest.raises(InvalidAttempt, match="Required phase.*not established"):
        aggregate_atomic(plan, judgment(spec, "PASS", refs), criteria(spec), spec, runtime, work)


@pytest.mark.parametrize("defect", ["missing", "changed", "duplicate"])
def test_required_phase_cannot_be_added_or_changed_after_capture(native_captures, defect):
    spec, plan, captures = native_captures
    original, work = captures["running"]
    runtime = deepcopy(original)
    checks = runtime[0]["atomic_checks"]
    if defect == "missing":
        checks[0].pop("required_phase")
    elif defect == "changed":
        checks[0]["required_phase"] = "ready"
    else:
        checks.append(deepcopy(checks[0]))
    with pytest.raises(InvalidAttempt, match="captured atom/case bindings changed"):
        validate_captured_runtime(plan, runtime, work)
    with pytest.raises(InvalidAttempt, match="captured atom/case binding"):
        aggregate_atomic(plan, judgment(spec, "PASS"), criteria(spec), spec, runtime, work)


def test_legacy_capture_without_field_keeps_existing_behavior(native_captures):
    spec, original_plan, captures = native_captures
    original, work = captures["ready"]
    raw_plan, runtime = original_plan.model_dump(), deepcopy(original)
    raw_plan["scenarios"][0]["atomic_checks"][0].pop("required_phase")
    runtime[0]["atomic_checks"][0].pop("required_phase")
    plan = Plan.model_validate(raw_plan)
    validate_captured_runtime(plan, runtime, work)
    result = aggregate_atomic(plan, judgment(spec, "PASS"), criteria(spec), spec, runtime, work)
    assert result[0]["diagnostics"][0]["status"] == "PASS"


@pytest.mark.parametrize("defect", ["preparation", "plugin", "other_document", "sample_document"])
def test_injected_or_other_document_phase_cannot_be_a_native_witness(native_captures, defect):
    spec, plan, captures = native_captures
    original, work = captures["running"]
    runtime = deepcopy(original)
    refs = [{"kind": "state", "event_index": 2}]
    if defect == "preparation":
        runtime[0]["preparation"]["expression"] = "window.__arena_state.phase='running'"
    elif defect == "plugin":
        runtime[0]["plugin_preparation"] = {"invoked": True}
    elif defect == "other_document":
        runtime[0]["events"][2]["capture"]["screenshot"]["page_clock_after"]["time_origin_ms"] += 1
    else:
        refs = [{"kind": "state", "sample_index": 0}]
        runtime[0]["samples"][0]["page_clock"] = {"time_origin_ms": -1, "now_ms": 0}
    with pytest.raises(InvalidAttempt, match="Required phase"):
        aggregate_atomic(plan, judgment(spec, "PASS", refs), criteria(spec), spec, runtime, work)


def test_other_atom_can_fail_while_phase_dependent_atom_is_unknown(native_captures):
    _, original_plan, captures = native_captures
    original, work = captures["ready"]
    spec = specification(visual=True)
    raw_plan, runtime = original_plan.model_dump(), deepcopy(original)
    checks = candidate(spec)["scenarios"][0]["atomic_checks"]
    checks[1]["required_phase"] = "running"
    raw_plan["scenarios"][0]["atomic_checks"] = checks
    plan = Plan.model_validate(raw_plan)
    runtime[0]["atomic_checks"] = [check.model_dump() for check in plan.scenarios[0].atomic_checks]
    raw = verdict(spec)
    first, dependent = raw["scenarios"][0]["checks"]
    first.update(status="FAIL", reasoning="The native start action did not enter running.",
                 failure_evidence=failure_evidence(spec),
                 evidence_refs=[{"kind": "state", "event_index": 2}])
    dependent.update(status="UNKNOWN", reasoning="Increment is inapplicable before running.",
                     unknown_reason="required_phase_not_reached", evidence_refs=[])
    result = aggregate_atomic(plan, raw, criteria(spec), spec, runtime, work)
    assert [row["status"] for row in result[0]["diagnostics"]] == ["FAIL", "UNKNOWN"]
    assert result[0]["scene_status"] == "FAIL"


def test_release_evidence_checker_uses_the_same_phase_guard(native_captures):
    spec, plan, captures = native_captures
    runtime, work = captures["ready"]
    resolved = _runtime_refs([{"kind": "state", "event_index": 2}], runtime[0], work)
    atom = spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]
    assert "Required phase" in _evidence_gap(
        atom, resolved, "FAIL", binding=plan.scenarios[0].atomic_checks[0],
        runtime=runtime[0], failure_evidence=failure_evidence(spec))


def test_source_missing_shortcut_cannot_bypass_phase_prerequisite(native_captures):
    spec, plan, captures = native_captures
    runtime, work = captures["ready"]
    raw = judgment(spec, "FAIL", [])
    raw["scenarios"][0]["checks"][0]["failure_basis"] = "source_proven_missing"
    with pytest.raises(InvalidAttempt, match="Required phase.*not established"):
        aggregate_atomic(plan, raw, criteria(spec), spec, runtime, work)


def test_formal_reader_validates_capture_for_phase_only_plan(tmp_path, monkeypatch):
    from app.services import release_artifacts
    from app.services.evidence_contract import file_sha256
    from test_release_readiness import archived_release, _verify_fixture_run

    document = archived_release(tmp_path)
    run = document["artifacts"]["checkpoints"][0]["candidate"]
    plan_path = tmp_path / run["directory"] / "plan.json"
    plan = json.loads(plan_path.read_text())
    plan["scenarios"][0]["atomic_checks"][0]["required_phase"] = "running"
    plan_path.write_text(json.dumps(plan))
    run["files"]["plan.json"] = file_sha256(plan_path)

    def check_capture(*args):
        raise InvalidAttempt("required phase capture checked")

    monkeypatch.setattr(release_artifacts, "validate_captured_runtime", check_capture)
    with pytest.raises(InvalidAttempt, match="required phase capture checked"):
        _verify_fixture_run(tmp_path, document)


@pytest.mark.parametrize("phase", ["", True, 1, [], {}])
def test_required_phase_is_a_nonempty_string(phase):
    with pytest.raises(ValueError):
        AtomicCheck(atom_id="a", case_id="default", required_phase=phase)


def test_required_phase_cannot_use_a_prepared_plan():
    raw = candidate(specification())
    raw["scenarios"][0]["atomic_checks"][0]["required_phase"] = "running"
    raw["scenarios"][0]["prepare_js"] = "window.__arena_state.phase='running'"
    with pytest.raises(ValueError, match="unprepared original page"):
        Plan.model_validate(raw)

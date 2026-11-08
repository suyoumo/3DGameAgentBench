"""Saved evidence recovery uses the ordinary atomic judge without another execution."""
import asyncio
import copy
import hashlib
import json
import shutil

import pytest

from app.services.atomic_scene import atomic_cases
from app.services.rubric_specification import specification_hash
from app.services.scene_harness import (
    InvalidAttempt, Plan, apply_insertions, evaluate_scenes, source_bundle, write_json,
)
from app.services.scene_recovery import _file_hashes, prepare_recovery, validate_recovery
from test_atomic_scene import candidate, criteria, specification, verdict


@pytest.fixture
def captured(tmp_path):
    source, work = tmp_path / "current-game", tmp_path / "old-attempt"
    source.mkdir()
    (source / "index.html").write_bytes(b"<html><script>let count=0;/*bridge*/</script></html>")
    work.mkdir()
    shutil.copytree(source, work / "source")
    shutil.copytree(source, work / "game")
    spec = specification()
    raw = candidate(spec)
    raw["scenarios"][0]["sample_interval_ms"] = 50
    raw["insertions"] = [{"path": "index.html", "before": "/*bridge*/",
                          "code": "window.read=()=>count;", "rationale": "read native count"}]
    plan = Plan.model_validate(raw)
    write_json(work / "plan.json", plan.model_dump())
    write_json(work / "interventions.json", apply_insertions(work / "game", plan))
    options = {"source": source, "entry": "index.html", "criteria": criteria(spec),
               "prompt": spec["input"]["task_prompt"], "rubric_specification": spec,
               "harness_id": "mock", "progress_harness": "mock", "record_video": False}
    request = {"entry": options["entry"], "criteria": options["criteria"],
               "task_prompt": options["prompt"], "repair_feedback": [],
               "progress_harness": "mock", "judge_harness": "mock", "rubric_specification": spec,
               "rubric_specification_sha256": specification_hash(spec),
               "atomic_cases": [{k: v for k, v in row.items() if k != "atom"} for row in atomic_cases(spec)]}
    write_json(work / "request.json", request)
    sources, omitted = source_bundle(work / "source", "index.html")
    reviewed = {"request.json": request, "plan.json": plan.model_dump(),
                "source_files": sources, "omitted_source_files": omitted}
    write_json(work / "review-request.json", {"prompt": "Review frozen materials.\n" + json.dumps(reviewed)})
    write_json(work / "review.json", {"approved": True, "issues": []})
    cleanup = [{"operation": "browser.close", "error": "TimeoutError: cleanup did not finish within 10 seconds"},
               {"operation": "playwright.stop", "error": "TimeoutError: cleanup did not finish within 10 seconds"}]
    write_json(work / "cleanup.json", {"cleanup_errors": cleanup})
    write_json(work / "invalid.json", {"error": "invalid_scene_attempt: browser cleanup failed: timeout",
                                       "result_updated": False})
    def stamp(t):
        return {"monotonic_ms": t, "wall_time_ms": 100000 + t}

    def interval(t):
        return {"host_start": stamp(t), "host_end": stamp(t + 1)}

    action = plan.scenarios[0].actions[0].model_dump()
    (work / "screenshots").mkdir()
    events = []
    for index, stage in enumerate(["original", "prepared", "action"]):
        t = 100 + index * 100
        screenshot = f"screenshots/{index}.png"
        (work / screenshot).write_bytes(b"saved image " + bytes([index]))
        event = {"stage": stage, "t_ms": t + 3, "state": {"count": int(stage == "action")},
                 "action": action if stage == "action" else None, "screenshot": screenshot,
                 "capture": {"observation": interval(t), "screenshot": {
                     **interval(t + 2), "page_clock_before": {"time_origin_ms": 100000, "now_ms": t + 2},
                     "page_clock_after": {"time_origin_ms": 100000, "now_ms": t + 3}}}}
        if stage == "action":
            event["action_index"] = 0
        events.append(event)
    runtime = [{"id": "shot", "criterion_id": "C1", "atomic_checks": [c.model_dump() for c in plan.scenarios[0].atomic_checks],
                "navigation": {"host_before": stamp(0), "host_after": stamp(10),
                               "page_clock": {"time_origin_ms": 100000, "now_ms": 10}},
                "preparation": {"expression": plan.scenarios[0].prepare_js, "validated": True, **interval(150)},
                "actions": [{"action_index": 0, "action": action, **interval(250),
                             "input_edges": [{"kind": "click", "key": "", "button": "left", **interval(250)}]}],
                "events": events, "samples": [], "errors": [], "error_events": [], "cleanup_errors": cleanup,
                "error_collection": {"source": "playwright.pageerror", "completed": True,
                                     "start": stamp(0), "end": stamp(400)}}]
    write_json(work / "runtime.json", runtime)
    return work, options


def test_recovery_copies_exact_reviewed_evidence_and_keeps_original_unchanged(captured, tmp_path):
    old, options = captured
    hashes = _file_hashes(old)
    work, plan = prepare_recovery(old, destination=tmp_path / "new-attempts", **options)
    proof = json.loads((work / "recovery.json").read_text())
    assert proof["source_attempt"] == str(old)
    assert proof["source_file_sha256"] == hashes
    assert _file_hashes(old) == hashes
    assert (work / "recovery-source-invalid.json").read_bytes() == (old / "invalid.json").read_bytes()
    assert not (work / "invalid.json").exists()
    assert plan.scenarios[0].id == "shot"
    assert (work / "screenshots/2.png").read_bytes() == (old / "screenshots/2.png").read_bytes()


@pytest.mark.parametrize('defect', [None, 'changed', 'unknown', 'non_engine', 'missing_review'])
def test_legacy_reviewed_engine_requires_exact_full_bytes_and_verified_omission(captured, monkeypatch, defect):
    old, options = captured
    name, content = 'assets/engine.js', '/* complete verified engine */\r\n'
    for directory in (options['source'], old / 'source', old / 'game'):
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode('utf-8'))
    wrapped = json.loads((old / 'review-request.json').read_text())
    material = json.loads(wrapped['prompt'].split('\n', 1)[1])
    if defect != 'missing_review':
        material['source_files'][name] = content + ('changed' if defect == 'changed' else '')
    write_json(old / 'review-request.json', {'prompt': json.dumps(material)})
    original_bundle = source_bundle
    def bundle(directory, entry):
        sources, omitted = original_bundle(directory, entry)
        sources.pop(name, None)
        omitted[name] = {'unknown': 'unknown', 'non_engine': 'file_too_large'}.get(defect, 'engine_library')
        return sources, omitted
    monkeypatch.setattr('app.services.scene_recovery.source_bundle', bundle)
    before = _file_hashes(old)
    if defect is None:
        validate_recovery(old, **options)
    else:
        with pytest.raises(InvalidAttempt, match='material actually reviewed'):
            validate_recovery(old, **options)
    assert _file_hashes(old) == before


def test_legacy_missing_short_circuit_is_admitted_only_as_unexecuted_evidence(captured):
    from app.services.scene_harness import validate_captured_runtime
    old, _ = captured
    raw = json.loads((old / "plan.json").read_text())
    raw["scenarios"][0]["missing_reason"] = "Legacy builder suspected an absent projectile."
    plan = Plan.model_validate(raw)
    runtime = [{"id": "shot", "criterion_id": "C1", "events": [], "actions": [],
        "errors": [], "error_events": [], "samples": [],
        "missing_reason": plan.scenarios[0].missing_reason,
        "atomic_checks": [c.model_dump() for c in plan.scenarios[0].atomic_checks]}]
    for screenshot in (old / "screenshots").glob("*.png"):
        screenshot.unlink()
    # Older plans declared actions which the old executor silently skipped.
    validate_captured_runtime(plan, runtime, old)
    assert runtime[0]["events"] == [] and "navigation" not in runtime[0]
    runtime[0]["samples"] = [{"stage": "sample", "state": {"count": 1}}]
    with pytest.raises(InvalidAttempt, match="missing-feature runtime changed"):
        validate_captured_runtime(plan, runtime, old)
    runtime[0]["samples"] = []
    runtime[0]["capture_status"] = "not_executed_missing_feature_hint"
    with pytest.raises(InvalidAttempt, match="skipped declared actions"):
        validate_captured_runtime(plan, runtime, old)


@pytest.mark.parametrize('defect', [None, 'adapter', 'unsafe', 'scope'])
def test_advisory_recovery_preserves_open_findings_without_approval_vote(captured, tmp_path, defect, monkeypatch):
    old, options = captured
    spec = options['rubric_specification']
    semantic = spec.pop('semantic_review')
    spec.update(assurance_mode='advisory_audit', semantic_audit=semantic,
                joint_audit={'checked_original_ids': ['C1'], 'checked_parent_ids': ['C1'],
                             'issues': [], 'semantic_audit': semantic})
    request = json.loads((old / 'request.json').read_text())
    request.update(rubric_specification=spec, rubric_specification_sha256=specification_hash(spec))
    write_json(old / 'request.json', request)
    wrapped = json.loads((old / 'review-request.json').read_text())['prompt']
    material = json.loads(wrapped[wrapped.index('{"request.json":'):])
    material['request.json'] = request
    write_json(old / 'review-request.json', {'prompt': json.dumps(material)})
    audit = {'checked_scenario_ids': ['wrong' if defect == 'scope' else 'shot'],
             'bridge_safety': 'unsafe' if defect == 'unsafe' else 'inert',
             'bridge_reason': 'Full source and bridge inspected.',
             'issues': [{'kind': 'adapter' if defect == 'adapter' else 'measurement',
                         'scenario_ids': ['shot'], 'reason': 'Retained concrete finding.'}]}
    write_json(old / 'review.json', audit)
    if defect:
        with pytest.raises(InvalidAttempt, match='advisory audit'):
            validate_recovery(old, **options)
        return
    hashes = _file_hashes(old)
    async def no_browser(*args, **kwargs):
        raise AssertionError('Recovery must not rebuild or execute a browser')
    monkeypatch.setattr('app.services.scene_harness.execute_plan', no_browser)
    async def model(work, prompt, name, *args):
        assert name == 'judgment'
        assert 'Retained concrete finding.' in prompt
        assert json.loads((work / 'review.json').read_text()) == audit
        result = verdict(spec)
        for check in result['scenarios'][0]['checks']:
            for ref in check['evidence_refs']:
                ref['event_index'] = 2
        return result
    results, metadata = asyncio.run(evaluate_scenes(**options, destination=tmp_path / 'advisory-recovery',
                                                    recovery_from=old, model_call=model))
    assert results and metadata['recovered_from'] == str(old)
    assert _file_hashes(old) == hashes


def test_recovery_accepts_absent_legacy_empty_case_dependencies_but_rejects_changes(captured):
    old, options = captured
    plan = json.loads((old / "plan.json").read_text())
    for check in plan["scenarios"][0]["atomic_checks"]:
        check.pop("prerequisites")
    write_json(old / "plan.json", plan)
    reviewed = json.loads((old / "review-request.json").read_text())
    materials = json.loads(reviewed["prompt"].split("\n", 1)[1])
    materials["plan.json"] = plan
    reviewed["prompt"] = "Review frozen materials.\n" + json.dumps(materials)
    write_json(old / "review-request.json", reviewed)
    runtime = json.loads((old / "runtime.json").read_text())
    check = runtime[0]["atomic_checks"][0]
    check.pop("prerequisites")
    write_json(old / "runtime.json", runtime)
    validate_recovery(old, **options)
    check["prerequisites"] = [{"atom_id": "invented", "case_id": "default"}]
    write_json(old / "runtime.json", runtime)
    with pytest.raises(InvalidAttempt, match="bindings changed"):
        validate_recovery(old, **options)


def test_recovery_accepts_absent_legacy_parent_owner_but_rejects_rebinding(captured):
    old, options = captured
    plan = json.loads((old / 'plan.json').read_text())
    for check in plan['scenarios'][0]['atomic_checks']:
        check.pop('criterion_id')
    write_json(old / 'plan.json', plan)
    prompt = json.loads((old / 'review-request.json').read_text())['prompt']
    material = json.loads(prompt.split('\n', 1)[1])
    material['plan.json'] = plan
    write_json(old / 'review-request.json', {'prompt': json.dumps(material)})
    runtime = json.loads((old / 'runtime.json').read_text())
    for check in runtime[0]['atomic_checks']:
        check.pop('criterion_id')
    write_json(old / 'runtime.json', runtime)
    validate_recovery(old, **options)
    runtime[0]['atomic_checks'][0]['criterion_id'] = 'another-parent'
    write_json(old / 'runtime.json', runtime)
    with pytest.raises(InvalidAttempt, match='bindings changed'):
        validate_recovery(old, **options)


def test_judgment_capacity_recovery_requires_complete_capture_and_never_reexecutes(captured, tmp_path, monkeypatch):
    old, options = captured
    (old / "cleanup.json").unlink()
    runtime = json.loads((old / "runtime.json").read_text())
    runtime[0].pop("cleanup_errors")
    write_json(old / "runtime.json", runtime)
    write_json(old / "invalid.json", {"error": "invalid_scene_attempt: source/evidence bundle exceeds the model input character budget",
                                       "result_updated": False})
    (old / "judgment-attempts/001").mkdir(parents=True)
    write_json(old / "judgment-attempts/001/host-request.json", {"prompt": "preserved partial batch history"})
    hashes = _file_hashes(old)
    async def never_execute(*args, **kwargs):
        pytest.fail("Complete capture must not be executed again after a capacity failure")
    async def model(work, prompt, name, *args):
        assert name == "judgment" and "judgment input exceeded the character budget" in prompt
        value = verdict(options["rubric_specification"])
        value["scenarios"][0]["checks"][0]["evidence_refs"][0]["event_index"] = 2
        return value
    monkeypatch.setattr("app.services.scene_harness.execute_plan", never_execute)
    results, meta = asyncio.run(evaluate_scenes(**options, destination=tmp_path / "recovered",
                                              recovery_from=old, model_call=model))
    assert results[0]["scene_status"] == "PASS"
    assert meta["recovered_from"] == str(old)
    assert meta["independent_judgments"] == meta["judgment_attempts"] == 2
    assert meta["repeatability_verified"] is True and meta["formal_ranking"] is False
    recovered = tmp_path / "recovered" / meta["directory"]
    assert (recovered / "recovery-source-judgment-attempts/001/host-request.json").is_file()
    assert (recovered / "judgment-attempts/001/parsed-verdict.json").is_file()
    assert _file_hashes(old) == hashes
    runtime[0]["events"].pop()
    write_json(old / "runtime.json", runtime)
    with pytest.raises(InvalidAttempt, match="incomplete"):
        validate_recovery(old, **options)


@pytest.mark.parametrize("detail", [
    "invalid_scene_attempt: shot: one scenario exceeds the judgment image budget",
    "invalid_scene_attempt: split evaluation: more than 48 judgment images",
])
def test_judgment_image_budget_recovery_has_distinct_reason(captured, detail):
    old, options = captured
    (old / "cleanup.json").unlink()
    runtime = json.loads((old / "runtime.json").read_text())
    runtime[0]["cleanup_errors"] = []
    write_json(old / "runtime.json", runtime)
    write_json(old / "invalid.json", {"error": detail, "result_updated": False})
    _, proof = validate_recovery(old, **options)
    assert proof["reason"] == "complete capture; judgment input exceeded the image budget"


@pytest.mark.parametrize("defect", ["execution", "cleanup"])
def test_recovery_rejects_execution_errors_and_image_budget_with_cleanup_errors(captured, defect):
    old, options = captured
    detail = ("invalid_scene_attempt: shot failed during execution" if defect == "execution" else
              "invalid_scene_attempt: shot: one scenario exceeds the judgment image budget")
    if defect == "execution":
        (old / "cleanup.json").unlink()
        runtime = json.loads((old / "runtime.json").read_text())
        runtime[0]["cleanup_errors"] = []
        write_json(old / "runtime.json", runtime)
    else:
        cleanup = [{"operation": "context.close", "error": "RuntimeError: cleanup failed"}]
        write_json(old / "cleanup.json", {"cleanup_errors": cleanup})
        runtime = json.loads((old / "runtime.json").read_text())
        runtime[0]["cleanup_errors"] = cleanup
        write_json(old / "runtime.json", runtime)
    write_json(old / "invalid.json", {"error": detail, "result_updated": False})
    with pytest.raises(InvalidAttempt, match="recovery requires only post-capture"):
        validate_recovery(old, **options)


@pytest.mark.parametrize("defect", [None, "receipt", "running", "missing_image", "incomplete", "review", "rejected"])
def test_interrupted_judgment_requires_receipt_and_complete_reviewed_capture(captured, tmp_path, monkeypatch, defect):
    old, options = captured
    (old / "invalid.json").unlink()
    (old / "cleanup.json").unlink()
    runtime = json.loads((old / "runtime.json").read_text())
    runtime[0]["cleanup_errors"] = []
    if defect == "incomplete":
        runtime[0]["events"].pop()
    write_json(old / "runtime.json", runtime)
    write_json(old / "judgment-001-request.json", {"prompt": "interrupted batch"})
    write_json(old / "judgment-001.json", {"unvalidated_partial": True})
    if defect == "missing_image":
        (old / "screenshots/2.png").unlink()
    elif defect == "review":
        write_json(old / "review.json", {"approved": False, "issues": ["bad plan"]})
    elif defect == "rejected":
        write_json(old / "invalid.json", {"error": "adapter rejected", "result_updated": False})
    receipt = tmp_path / "interruption.json"
    hashes = _file_hashes(old)
    write_json(receipt, {"status": "interrupted_during_judgment", "worker_stopped": defect != "running",
                         "source_attempt": str(old), "source_file_sha256": {} if defect == "receipt" else hashes,
                         "reason": "Host disk exhausted; worker no longer exists."})
    with pytest.raises(InvalidAttempt):
        validate_recovery(old, **options)
    if defect is not None:
        with pytest.raises(InvalidAttempt):
            validate_recovery(old, **options, interruption_record=receipt)
        return

    async def never_execute(*args, **kwargs):
        pytest.fail("A complete interrupted capture must not execute the game again")

    async def model(work, prompt, name, *args):
        assert name == "judgment" and "judging worker stopped" in prompt
        assert not list(work.glob("judgment*.json"))
        assert not (work / "recovery-source-judgment-files").exists()
        value = verdict(options["rubric_specification"])
        value["scenarios"][0]["checks"][0]["evidence_refs"][0]["event_index"] = 2
        return value

    monkeypatch.setattr("app.services.scene_harness.execute_plan", never_execute)
    results, meta = asyncio.run(evaluate_scenes(**options, destination=tmp_path / "recovered-interruption",
        recovery_from=old, recovery_interruption_record=receipt, model_call=model))
    assert results[0]["scene_status"] == "PASS"
    assert _file_hashes(old) == hashes
    proof = json.loads((tmp_path / "recovered-interruption" / meta["directory"] / "recovery.json").read_text())
    assert proof["interruption_record_sha256"] == hashlib.sha256(receipt.read_bytes()).hexdigest()


@pytest.mark.parametrize("defect", [
    "task", "criteria", "spec_hash", "review", "reviewed_plan", "reviewed_source", "current_source",
    "game", "audit", "image", "actions", "events", "incomplete", "integrity", "context_cleanup", "already_judged",
    "navigation", "native_edges", "state", "samples",
])
def test_recovery_rejects_unverified_or_incomplete_material(captured, defect):
    old, options = captured
    options = copy.deepcopy(options)
    def edit(name, mutate):
        value = json.loads((old / name).read_text())
        mutate(value)
        write_json(old / name, value)

    if defect == "task":
        options["prompt"] = "different task"
    elif defect == "criteria":
        options["criteria"][0]["weight"] = 99
    elif defect == "spec_hash":
        edit("request.json", lambda value: value.update(rubric_specification_sha256="a" * 64))
    elif defect == "review":
        edit("review.json", lambda value: value.update(approved=False))
    elif defect == "reviewed_plan":
        edit("plan.json", lambda value: value.update(summary="unreviewed change"))
    elif defect == "reviewed_source":
        (old / "source/index.html").write_text("unreviewed source")
    elif defect == "current_source":
        (options["source"] / "index.html").write_text("changed game")
    elif defect == "game":
        (old / "game/index.html").write_text("changed insertion")
    elif defect == "audit":
        edit("interventions.json", lambda value: value[0].update(after_sha256="0" * 64))
    elif defect == "image":
        (old / "screenshots/2.png").unlink()
    elif defect == "actions":
        edit("runtime.json", lambda value: value[0]["actions"].clear())
    elif defect == "events":
        edit("runtime.json", lambda value: value[0]["events"].pop())
    elif defect == "incomplete":
        edit("runtime.json", lambda value: value[0]["error_collection"].update(completed=False))
    elif defect == "integrity":
        edit("runtime.json", lambda value: value[0].update(integrity_error={"reason": "host paused"}))
    elif defect == "context_cleanup":
        edit("cleanup.json", lambda value: value["cleanup_errors"][0].update(operation="context.close"))
    elif defect == "already_judged":
        write_json(old / "judgment.json", {"valid": False})
    elif defect == "navigation":
        edit("runtime.json", lambda value: value[0].pop("navigation"))
    elif defect == "native_edges":
        edit("runtime.json", lambda value: value[0]["actions"][0]["input_edges"].clear())
    elif defect == "state":
        edit("runtime.json", lambda value: value[0]["events"][0].pop("state"))
    elif defect == "samples":
        edit("runtime.json", lambda value: value[0].pop("samples"))
    with pytest.raises((InvalidAttempt, ValueError)):
        validate_recovery(old, **options)


def test_recovery_runs_only_existing_atomic_judgment_and_preserves_scoring(captured, tmp_path, monkeypatch):
    old, options = captured
    hashes, calls = _file_hashes(old), []
    async def never_execute(*args, **kwargs):
        raise AssertionError("recovery must not execute another browser")

    async def model(work, prompt, name, *args):
        calls.append(name)
        assert name == "judgment" and "verified evidence recovery" in prompt
        assert "cleanup_errors are host teardown diagnostics" in prompt
        value = verdict(options["rubric_specification"])
        value["scenarios"][0]["checks"][0]["evidence_refs"][0]["event_index"] = 2
        return value

    monkeypatch.setattr("app.services.scene_harness.execute_plan", never_execute)
    results, meta = asyncio.run(evaluate_scenes(**options, destination=tmp_path / "new-attempts",
                                                recovery_from=old, model_call=model))
    assert calls == ["judgment", "judgment"]
    assert results[0]["scene_status"] == "PASS"
    assert meta["recovered_from"] == str(old)
    work = tmp_path / "new-attempts" / meta["directory"]
    assert (work / "result.json").exists() and not (work / "invalid.json").exists()
    assert _file_hashes(old) == hashes


def test_recovery_judge_cannot_modify_saved_evidence(captured, tmp_path):
    old, options = captured
    hashes, calls = _file_hashes(old), []
    async def model(work, *args):
        calls.append(work)
        (work / "screenshots/2.png").write_bytes(b"changed")
        value = verdict(options["rubric_specification"])
        # Even a repairable verdict error must not hide evidence modification.
        value["scenarios"][0]["checks"][0]["evidence_refs"] = []
        return value
    destination = tmp_path / "new-attempts"
    with pytest.raises(InvalidAttempt, match="frozen judgment input changed"):
        asyncio.run(evaluate_scenes(**options, destination=destination, recovery_from=old, model_call=model))
    assert not list(destination.glob("*/result.json"))
    assert len(list(destination.glob("*/invalid.json"))) == 1
    assert len(calls) == 1
    assert _file_hashes(old) == hashes


def require_event_contract(captured):
    """Freeze an event evidence requirement into both current and reviewed inputs."""
    old, options = captured
    spec = options["rubric_specification"]
    spec["detailed_rubrics"]["rubrics"][0]["atoms"][0]["contract"]["evidence"].append(
        {"kind": "event", "requirement": "native input result"})
    request = json.loads((old / "request.json").read_text())
    request.update(rubric_specification=spec, rubric_specification_sha256=specification_hash(spec))
    write_json(old / "request.json", request)
    review_request = json.loads((old / "review-request.json").read_text())
    material = json.loads(review_request["prompt"].split("\n", 1)[1])
    material["request.json"] = request
    review_request["prompt"] = "Review frozen materials.\n" + json.dumps(material)
    write_json(old / "review-request.json", review_request)


@pytest.mark.parametrize("correction", ["PASS", "UNKNOWN", "invalid", "exhausted", "model_failure"])
def test_atomic_judgment_repairs_only_verdict_and_archives_each_call(captured, tmp_path, monkeypatch, correction):
    require_event_contract(captured)
    old, options = captured
    hashes, calls, prior_verdicts = _file_hashes(old), [], []
    async def never_execute(*args, **kwargs):
        raise AssertionError("verdict repair must not re-execute or rebuild")

    async def model(work, prompt, name, *args):
        call = len(calls) + 1
        calls.append(name)
        assert name == "judgment"
        assert not [path for path in work.glob("judgment*") if path.is_file()]
        if call == 2 and correction != "model_failure":
            assert "Missing contract evidence kinds: event" in prompt
            assert '"previous_judgment"' not in prompt and "not a request for PASS" in prompt
            feedback = json.loads(prompt.splitlines()[-1])
            assert feedback['previous_judgment_sha256'] == hashlib.sha256(json.dumps(
                prior_verdicts[-1], sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
            # Schema instructions can grow; the large original verdict must not be echoed.
            assert len(prompt) < len(json.dumps(prior_verdicts[0])) // 2
            assert 'retained-verdict-marker-' not in prompt
        value = verdict(options["rubric_specification"])
        check = value["scenarios"][0]["checks"][0]
        check["evidence_refs"] = [{"kind": "state", "event_index": 2}]
        if call == 1:
            check["reasoning"] = 'retained-verdict-marker-' * 5000
        if call > 1 and correction == "PASS":
            check["evidence_refs"].append({"kind": "event", "event_index": 2})
        elif call > 1 and correction == "UNKNOWN":
            check.update(status="UNKNOWN", unknown_reason="insufficient_evidence",
                         reasoning="The saved observation does not establish the required native event.")
        elif correction == "invalid":
            value = {"valid": False, "issues": ["adapter invalid"], "scenarios": []}
        prior_verdicts.append(copy.deepcopy(value))
        write_json(work / "judgment-request.json", {"prompt": prompt})
        # Include an unnormalized reply and a batch output to verify byte preservation.
        (work / "judgment.json").write_text("```json\n" + json.dumps(value) + "\n```", encoding="utf-8")
        (work / "judgment.log").write_text(f"raw invocation {call}", encoding="utf-8")
        write_json(work / "judgment-001.json", {"call": call})
        if call == 1:
            write_json(work / "judgment-002.json", {"first_call_only": True})
        if correction == "model_failure":
            raise TimeoutError("model timeout")
        return value

    monkeypatch.setattr("app.services.scene_harness.execute_plan", never_execute)
    destination = tmp_path / "new-attempts"
    evaluate = evaluate_scenes(**options, destination=destination, recovery_from=old, model_call=model)
    if correction in {"invalid", "exhausted", "model_failure"}:
        with pytest.raises(TimeoutError if correction == "model_failure" else InvalidAttempt):
            asyncio.run(evaluate)
        work = next(destination.glob("attempt-recovery-*"))
        assert not (work / "result.json").exists()
    else:
        results, meta = asyncio.run(evaluate)
        assert results[0]["scene_status"] == correction
        assert meta["independent_judgments"] == 2 and meta["judgment_attempts"] == 3
        assert meta["repeatability_verified"] is True and meta["score_use"] == "diagnostic"
        work = destination / meta["directory"]
        assert json.loads((work / "judgment.json").read_text())["valid"] is True
    expected_calls = 6 if correction in {"exhausted", "model_failure"} else 1 if correction == "invalid" else 3
    assert calls == ["judgment"] * expected_calls
    archives = sorted((work / "judgment-attempts").iterdir())
    assert len(archives) == expected_calls
    for index, archive in enumerate(archives, 1):
        assert (archive / "judgment.json").read_text().startswith("```json")
        assert (archive / "judgment.log").read_text() == f"raw invocation {index}"
        assert json.loads((archive / "judgment-001.json").read_text()) == {"call": index}
        assert (archive / "judgment-002.json").exists() is (index == 1)
    if expected_calls > 1 and correction != "model_failure":
        error = json.loads((archives[0] / "validation-error.json").read_text())["error"]
        assert "Missing contract evidence kinds: event" in error
    assert _file_hashes(old) == hashes

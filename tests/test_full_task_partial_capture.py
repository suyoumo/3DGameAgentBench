"""A failed capture must not discard independent completed scenes or hide gaps."""
import asyncio
from contextvars import ContextVar
from copy import deepcopy
from io import BytesIO
import json
from uuid import uuid4

import pytest

from app.services.scene_harness import Plan, execute_plan
from scripts import run_full_task_evaluation as driver
from test_atomic_scene import candidate, verdict
from test_full_task_evaluation import checkpoint


def captured_checkpoint(tmp_path):
    work, spec, frozen, _ = checkpoint(tmp_path)
    source = work / "source/index.html"
    source.write_text(
        "<html><body onclick='window.__arena_state.count=1'>"
        "<script>window.__arena_state={count:0}</script>Click to shoot</body></html>")
    (work / "game/index.html").write_bytes(source.read_bytes())
    raw = candidate(spec)
    first = raw["scenarios"][0]
    second = deepcopy(first)
    first["atomic_checks"] = [first["atomic_checks"][0]]
    second.update(id="second", atomic_checks=[second["atomic_checks"][1]])
    raw["scenarios"].append(second)
    plan = Plan.model_validate(raw)
    runtime = asyncio.run(execute_plan(work / "game", "index.html", plan, work, record_video=False))
    driver.write(work / "plan.json", raw)
    driver.write(work / "runtime.json", runtime)
    frozen["sources"]["1"] = driver.files(work / "source")
    return work, spec, frozen, plan, runtime


def network(monkeypatch, spec):
    calls = []
    active = ContextVar("partial_capture_invocation")
    original = driver.invoke_json
    monkeypatch.setenv("JUDGE_API_KEY", "offline-fixture")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://offline.invalid/v1")

    async def invoke(work, prompt, name, *args, **kwargs):
        token = active.set((name, kwargs["scenario_ids"][0], kwargs["atomic_scope"]))
        try:
            return await original(work, prompt, name, *args, **kwargs)
        finally:
            active.reset(token)

    def reply(request, **kwargs):
        name, scene, key = active.get()
        calls.append(name)
        raw = verdict(spec)
        check, = [c for c in raw["scenarios"][0]["checks"]
                  if (c["atom_id"], c["case_id"]) == key]
        check["evidence_refs"][0]["event_index"] = 2
        raw["scenarios"] = [{"id": scene, "checks": [check]}]
        return BytesIO(json.dumps({
            "id": "chatcmpl-" + uuid4().hex, "model": "gpt-test",
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(raw)}}],
        }).encode())

    monkeypatch.setattr(driver, "invoke_json", invoke)
    monkeypatch.setattr("urllib.request.urlopen", reply)
    return calls


def judge(work, frozen):
    return asyncio.run(driver.judge_checkpoint(
        work, frozen, asyncio.Semaphore(2), partial_capture=True))


@pytest.mark.parametrize("missing_row", [False, True])
def test_independent_scene_is_scored_and_resumed_without_repeating_capture(
        tmp_path, monkeypatch, missing_row):
    work, spec, frozen, _, runtime = captured_checkpoint(tmp_path)
    if missing_row:
        runtime.pop()
    else:
        runtime[1]["error_collection"]["completed"] = False
    driver.write(work / "runtime.json", runtime)
    original = {name: driver.files(work / name) for name in ("source", "game", "screenshots")}
    raw_runtime = (work / "runtime.json").read_bytes()
    calls = network(monkeypatch, spec)
    slots = judge(work, frozen)
    assert calls == ["judgment-0001-r1-a1", "judgment-0001-r2-a1"]
    assert [s["judgment_completed"] for s in slots] == [True, True, False, False]
    assert not (work / "slots/0002-r1.json").exists()
    parent = driver.read(work / "result.json")["results"][0]
    assert (parent["required_case_count"], parent["completed_case_count"]) == (2, 1)
    assert parent["judgments_completed"] is False
    assert parent["diagnostics"][0]["status"] == "PASS"
    missing = parent["diagnostics"][1]
    assert missing["unknown_reason"] == "missing_judgment" and missing["capture_error"]
    assert missing["evidence_contract"]["admission_status"] == "diagnostic"
    status = driver.read(work / "resume-status.json")
    assert status["status"] == "NEEDS_ATTENTION"
    assert status["planned_slots"] == 4 and status["completed_slots"] == 2
    assert status["unsent_slots"] == ["0002-r1.json", "0002-r2.json"]
    receipts = driver.files(work / "invocations")
    assert judge(work, frozen) == slots and len(calls) == 2
    assert driver.files(work / "invocations") == receipts
    assert (work / "runtime.json").read_bytes() == raw_runtime
    assert original == {name: driver.files(work / name) for name in original}
    with pytest.raises(ValueError, match="Resume inputs"):
        asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert len(calls) == 2


@pytest.mark.parametrize("dependency", ["none", "scenario", "case"])
def test_failed_first_scene_keeps_later_independent_work_and_necessary_dependencies(
        tmp_path, monkeypatch, dependency):
    work, spec, frozen, plan, runtime = captured_checkpoint(tmp_path)
    runtime[0]["error_collection"]["completed"] = False
    raw = plan.model_dump(mode="json")
    if dependency == "scenario":
        raw["scenarios"][1]["depends_on"] = ["shot"]
    elif dependency == "case":
        raw["scenarios"][1]["atomic_checks"][0]["prerequisites"] = [
            {"atom_id": "C1.a1", "case_id": "default"}]
    runtime[1]["atomic_checks"] = raw["scenarios"][1]["atomic_checks"]
    driver.write(work / "plan.json", raw)
    driver.write(work / "runtime.json", runtime)
    calls = network(monkeypatch, spec)
    slots = judge(work, frozen)
    if dependency == "none":
        assert calls == ["judgment-0002-r1-a1", "judgment-0002-r2-a1"]
        assert [s["judgment_completed"] for s in slots] == [False, False, True, True]
    else:
        assert not calls and all(not s["judgment_completed"] for s in slots)
    assert driver.read(work / "resume-status.json")["planned_slots"] == 4


def test_partial_capture_rejects_duplicate_or_unknown_runtime_rows(tmp_path):
    work, _, _, plan, runtime = captured_checkpoint(tmp_path)
    for rows in ([runtime[0], runtime[0]], [{"id": "invented"}]):
        with pytest.raises(driver.InvalidAttempt, match="duplicate or unknown"):
            driver.partial_capture_scope(plan, rows, work)

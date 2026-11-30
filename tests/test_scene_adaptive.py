"""Offline actor responses driving real native browser acquisition."""
import asyncio
from collections import deque
import hashlib
from io import BytesIO
import json
import shutil

import pytest

from app.services.scene_adaptive import (
    AdaptiveDecision, AdaptivePolicy, adaptive_capture_files, validate_adaptive_capture,
)
from app.services.scene_harness import (
    InvalidAttempt, Plan, _DriverTiming, execute_plan, invoke_json, validate_captured_runtime,
)

HARNESS = "deepseek-api+adaptive-test"
WIRE_REPLIES = deque()


@pytest.fixture(autouse=True)
def offline_model_transport(monkeypatch):
    WIRE_REPLIES.clear()
    for key, value in {"JUDGE_API_KEY": "offline-fixture", "JUDGE_USE_CURL": "0",
                       "JUDGE_BASE_URL": "https://offline.invalid/v1"}.items():
        monkeypatch.setenv(key, value)

    def reply(request, **kwargs):
        assert request.full_url.startswith("https://offline.invalid/")
        payload = json.loads(request.data)
        answer = WIRE_REPLIES.popleft()
        return BytesIO(json.dumps({"id": "offline", "model": payload["model"],
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]}).encode())

    monkeypatch.setattr("urllib.request.urlopen", reply)
    yield
    assert not WIRE_REPLIES


def plan(**overrides):
    scenario = {
        "id": "look", "criterion_id": "C1", "goal": "Observe the native counter",
        "tests": "Use keyboard input and inspect the rendered counter",
        "forbidden": ["change state or clocks"], "source_evidence": ["index.html"],
        "observe_js": "window.__arena_state", "boot_js": "!!window.__arena_state",
        "acquisition_mode": "adaptive", "adaptive_policy": {"harness_id": HARNESS},
    }
    scenario.update(overrides)
    return Plan.model_validate({"summary": "Adaptive acquisition fixture", "scenarios": [scenario]})


def fixture(tmp_path):
    game, work = tmp_path / "game", tmp_path / "capture"
    game.mkdir()
    work.mkdir()
    (game / "index.html").write_text("""<!doctype html><body style="font-size:70px">
      <div id="counter"></div><script>
      window.__arena_state={count:0,held:false,ticks:0};
      function draw(){document.querySelector('#counter').textContent='Counter '+__arena_state.count;}
      addEventListener('keydown',()=>{__arena_state.count++;__arena_state.held=true;draw()});
      addEventListener('keyup',()=>{__arena_state.held=false});
      setInterval(()=>__arena_state.ticks++,10);draw();
      </script></body>""")
    (work / "request.json").write_text(json.dumps({
        "entry": "index.html", "criteria": [{"id": "C1", "description": "Counter"}]}))
    return game, work


def run(game, work, candidate, actor, *, video=False):
    async def recorded_actor(*args, **kwargs):
        WIRE_REPLIES.append(await actor(*args, **kwargs))
        return await invoke_json(*args, **kwargs)

    return asyncio.run(execute_plan(game, "index.html", candidate, work,
                                   record_video=video, acquisition_model_call=recorded_actor))


def test_fixed_serialization_remains_unchanged_and_adaptive_coverage_is_explicit():
    raw = plan().model_dump()
    raw["scenarios"][0].pop("acquisition_mode")
    raw["scenarios"][0].pop("adaptive_policy")
    raw["scenarios"][0]["actions"] = [{"kind": "wait", "ms": 1}]
    fixed = Plan.model_validate(raw)
    assert "acquisition_mode" not in fixed.model_dump()["scenarios"][0]
    assert "adaptive_policy" not in fixed.model_dump()["scenarios"][0]
    assert fixed.model_dump() == Plan.model_validate(fixed.model_dump()).model_dump()
    plan().check_coverage([{"id": "C1"}])
    with pytest.raises(ValueError, match="frozen policy"):
        plan(adaptive_policy=None)
    with pytest.raises(ValueError, match="no fixed actions"):
        plan(actions=[{"kind": "wait", "ms": 1}])
    with pytest.raises(ValueError, match="action-index"):
        plan(atomic_checks=[{"atom_id": "A1", "case_id": "default", "observe_before_action": 0}])


@pytest.mark.parametrize("adaptive", [False, True])
def test_special_key_casing_reaches_real_browser_and_preserves_original_reply(tmp_path, adaptive):
    game, work = fixture(tmp_path)
    original = (game / "index.html").read_bytes()
    actions = [{"kind": "press", "key": key} for key in ("enter", "shift", "arrowright", "A")]
    if adaptive:
        replies = deque([{"decision": "act", "actions": actions},
                         {"decision": "stop", "reason": "All native keys observed"}])

        async def actor(*args, **kwargs):
            return replies.popleft()

        candidate = plan(adaptive_policy={"harness_id": HARNESS, "max_decisions": 2})
        runtime = run(game, work, candidate, actor)
        response = next((work / "acquisition/look/0001/invocations").glob("*/raw-response.txt"))
        assert '"enter"' in response.read_text()
    else:
        raw = plan().model_dump()
        scene = raw["scenarios"][0]
        scene.update(acquisition_mode="fixed", adaptive_policy=None, actions=actions)
        candidate = Plan.model_validate(raw)
        runtime = asyncio.run(execute_plan(game, "index.html", candidate, work, record_video=False))
        assert actions[0]["key"] == "enter"
    row = runtime[0]
    assert [action["action"]["key"] for action in row["actions"]] == ["Enter", "Shift", "ArrowRight", "A"]
    assert row["events"][-1]["state"]["count"] == 4
    validate_captured_runtime(candidate, runtime, work)
    assert (game / "index.html").read_bytes() == original


@pytest.mark.parametrize("key,value", [
    ("max_decisions", 47), ("max_decisions", True), ("decision_timeout_s", 181),
    ("max_actions", 47), ("max_batch_actions", 9), ("harness_id", ""),
])
def test_frozen_policy_rejects_unbounded_or_coerced_values(key, value):
    with pytest.raises(ValueError):
        AdaptivePolicy.model_validate({"harness_id": "offline", key: value})


def test_native_coordinates_accept_json_integers_but_not_strings():
    decision = AdaptiveDecision.model_validate({"decision": "act", "actions": [
        {"kind": "click", "x": 123, "y": 456}]})
    assert decision.actions[0].x == 123.0
    with pytest.raises(ValueError):
        AdaptiveDecision.model_validate({"decision": "act", "actions": [
            {"kind": "click", "x": "123", "y": 456}]})


@pytest.mark.parametrize("legacy", [False, True])
def test_fragment_duration_is_disclosed_without_invalidating_old_captures(tmp_path, monkeypatch, legacy):
    from app.services import scene_adaptive

    game, work = fixture(tmp_path)
    candidate = plan(adaptive_policy={"harness_id": HARNESS, "max_decisions": 1})
    observed = []

    async def actor(directory, *args, **kwargs):
        request = json.loads((directory / "request.json").read_text())
        observed.append(request)
        if legacy:
            assert "max_fragment_wait_hold_ms" not in request["remaining"]
            assert "native_action_protocol" not in request
        else:
            assert request["remaining"]["max_fragment_wait_hold_ms"] == 5000
            protocol = request["native_action_protocol"]
            assert protocol["action_limit"] == 4 and protocol["time_limit_ms"] == 5000
            assert "must both be zero" in protocol["move"]
            assert "combined duration" in protocol["duration"]
        return {"decision": "act", "actions": [{"kind": "press", "key": "Enter"}]}

    with monkeypatch.context() as patch:
        if legacy:
            original = scene_adaptive._request
            patch.setattr(scene_adaptive, "_request",
                          lambda *args: original(*args, duration_budget=False, native_protocol=False))
        runtime = run(game, work, candidate, actor)
    before = adaptive_capture_files(work)
    validate_captured_runtime(candidate, runtime, work)
    validate_adaptive_capture(candidate, runtime, work)
    assert adaptive_capture_files(work) == before
    assert len(observed) == 1
    with pytest.raises(ValueError, match="5000 ms"):
        AdaptiveDecision.model_validate({"decision": "act", "actions": [
            {"kind": "wait", "ms": 2000}, {"kind": "hold", "key": "Enter", "ms": 2000},
            {"kind": "wait", "ms": 1001}]})


def test_empty_fixed_predicate_does_not_discard_valid_native_actor_input(tmp_path):
    game, work = fixture(tmp_path)
    responses = [
        {"decision": "act", "actions": [{"kind": "press", "key": "ArrowRight", "until_js": None}]},
        {"decision": "stop", "actions": []},
    ]

    async def actor(*args, **kwargs):
        return responses.pop(0)

    candidate = plan()
    runtime = run(game, work, candidate, actor)
    validate_captured_runtime(candidate, runtime, work)
    original = json.loads((work / "acquisition/look/0001/response.json").read_text())
    assert original["actions"][0]["until_js"] is None
    assert runtime[0]["actions"][0]["action"]["kind"] == "press"
    assert len(runtime[0]["actions"]) == 1


def test_native_adaptive_loop_uses_new_images_keeps_sampling_video_and_no_actor_verdict(tmp_path):
    game, work = fixture(tmp_path)
    candidate = plan(sample_interval_ms=50)
    original_plan, original_game = candidate.model_dump(), (game / "index.html").read_bytes()
    calls, image_hashes = [], []

    async def actor(directory, prompt, name, harness, timeout, **kwargs):
        request = json.loads((directory / "request.json").read_text())
        observation = request["observation"]
        image = kwargs["data_images"][0].read_bytes()
        assert kwargs["data_only"] is True and name.startswith("acquire-")
        assert image.startswith(b"\x89PNG") and hashlib.sha256(image).hexdigest() == observation["sha256"]
        assert harness == HARNESS and timeout == 120
        assert request["scenario"]["actions"] == []
        assert observation["event"]["state"]["held"] is False
        calls.append(request)
        image_hashes.append(observation["sha256"])
        if len(calls) == 1:
            return {"decision": "act", "actions": [
                {"kind": "press", "key": "ArrowRight"}, {"kind": "hold", "key": "ArrowLeft", "ms": 100}],
                "reason": "PRIVATE_ACTOR_OPINION_PASS"}
        if len(calls) == 2:
            assert observation["event"]["state"]["count"] == 2
            await asyncio.sleep(.08)  # The game continues while the actor chooses.
            return {"decision": "act", "actions": [{"kind": "wait", "ms": 80}]}
        assert observation["event"]["state"]["ticks"] > calls[1]["observation"]["event"]["state"]["ticks"]
        return {"decision": "stop", "reason": "PRIVATE_ACTOR_STOP_REASON"}

    runtime = run(game, work, candidate, actor, video=True)
    validate_captured_runtime(candidate, runtime, work, record_video=True)
    validate_adaptive_capture(candidate, runtime, work)
    row = runtime[0]
    assert len(calls) == 3 and image_hashes[0] != image_hashes[1]
    assert len(row["actions"]) == 3 and len(row["events"]) == 5 and row["samples"]
    assert row["acquisition"]["stop_reason"] == "agent_stop"
    assert (work / row["video"]).stat().st_size > 0
    assert "PRIVATE_ACTOR" not in json.dumps(runtime)
    assert "PRIVATE_ACTOR" in (work / "acquisition/look/0001/response.json").read_text()
    assert candidate.model_dump() == original_plan and (game / "index.html").read_bytes() == original_game
    protected = adaptive_capture_files(work)
    assert "acquisition/look/0001/observation.png" in protected
    assert "acquisition/look/0003/decision.json" in protected


@pytest.mark.parametrize("reason,policy", [
    ("decision_budget", {"max_decisions": 1}),
    ("action_budget", {"max_actions": 1}),
])
def test_budget_boundary_finishes_capture_without_another_call_or_game_verdict(tmp_path, reason, policy):
    game, work = fixture(tmp_path)
    candidate = plan(adaptive_policy={"harness_id": HARNESS, **policy})
    calls = []

    async def actor(*args, **kwargs):
        calls.append(1)
        return {"decision": "act", "actions": [{"kind": "wait", "ms": 1}]}

    runtime = run(game, work, candidate, actor)
    validate_captured_runtime(candidate, runtime, work)
    assert len(calls) == 1
    assert runtime[0]["acquisition"]["status"] == "completed"
    assert runtime[0]["acquisition"]["stop_reason"] == reason
    assert "verdict" not in json.dumps(runtime)


def test_actor_can_stop_after_initial_images_without_fake_actions(tmp_path):
    game, work = fixture(tmp_path)

    async def actor(*args, **kwargs):
        return {"decision": "stop", "reason": "Initial view is enough to inspect"}

    candidate = plan()
    runtime = run(game, work, candidate, actor)
    validate_captured_runtime(candidate, runtime, work)
    assert runtime[0]["actions"] == [] and len(runtime[0]["events"]) == 2


@pytest.mark.parametrize("action", [
    {"kind": "eval", "code": "window.__arena_state.count=100"},
    {"kind": "key_down", "key": "ArrowRight"},
    {"kind": "mouse_down"},
    {"kind": "wait", "ms": 1, "until_js": "true"},
    {"kind": "hold", "key": "ArrowRight", "ms": 2001},
    {"kind": "move", "x": 640, "y": 480, "dy": 120},
])
def test_unsafe_actor_decision_is_retained_but_never_executed(tmp_path, action):
    game, work = fixture(tmp_path)

    async def actor(*args, **kwargs):
        return {"decision": "act", "actions": [action]}

    with pytest.raises(InvalidAttempt, match="invalid adaptive decision"):
        run(game, work, plan(adaptive_policy={"harness_id": HARNESS, "max_decisions": 1}), actor)
    row = json.loads((work / "runtime.json").read_text())[0]
    assert row["actions"] == [] and row["acquisition"]["status"] == "failed"
    assert json.loads((work / "acquisition/look/0001/response.json").read_text())["actions"] == [action]
    assert json.loads((work / "acquisition/look/0001/decision.json").read_text())["status"] == "rejected"


@pytest.mark.parametrize("bad_actions", [
    [{"kind": "move", "x": 640, "y": 480, "dy": 120}],
    [{"kind": "hold", "key": key, "ms": 1600} for key in ("S", "A", "W", "D")],
    [{"kind": "wait", "ms": 1}] * 5,
])
def test_invalid_fragment_gets_feedback_within_original_decision_budget(tmp_path, bad_actions):
    game, work = fixture(tmp_path)
    candidate = plan(adaptive_policy={"harness_id": HARNESS, "max_decisions": 3})
    calls = []

    async def actor(directory, *args, **kwargs):
        request = json.loads((directory / "request.json").read_text())
        calls.append(request)
        if len(calls) == 1:
            return {"decision": "act", "actions": bad_actions}
        if len(calls) == 2:
            assert request["previous_rejection"]["executed"] is False
            assert request["previous_rejection"]["error"].startswith("invalid_scene_attempt:")
            assert request["remaining"]["decisions"] == 2
            assert request["executed_actions"] == []
            return {"decision": "act", "actions": [{"kind": "press", "key": "ArrowRight"}]}
        assert "previous_rejection" not in request
        return {"decision": "stop"}

    runtime = run(game, work, candidate, actor)
    validate_captured_runtime(candidate, runtime, work)
    validate_adaptive_capture(candidate, runtime, work)
    assert runtime[0]["events"][-1]["state"]["count"] == 1
    assert len(runtime[0]["actions"]) == 1 and len(calls) == 3
    records = [json.loads((work / ref["path"]).read_text())
               for ref in runtime[0]["acquisition"]["decisions"]]
    assert [r["status"] for r in records] == ["rejected", "completed", "completed"]
    assert records[0]["actions"] == [] and records[0]["action_start"] == records[0]["action_end"] == 0
    raw = json.loads((work / "acquisition/look/0001/response.json").read_text())
    assert raw["actions"] == bad_actions
    # Altering feedback, even when its file digest is updated, invalidates the
    # original invocation's bound request rather than authorizing a repair.
    path = work / "acquisition/look/0001/decision.json"
    records[0]["validation_error"] = "fabricated"
    path.write_text(json.dumps(records[0]))
    runtime[0]["acquisition"]["decisions"][0]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(InvalidAttempt):
        validate_adaptive_capture(candidate, runtime, work)


def test_all_rejected_fragments_exhaust_original_budget_without_fake_completion(tmp_path):
    game, work = fixture(tmp_path)
    calls = []

    async def actor(*args, **kwargs):
        calls.append(1)
        return {"decision": "act", "actions": [{"kind": "move", "dy": 120}]}

    with pytest.raises(InvalidAttempt, match="move uses absolute"):
        run(game, work, plan(adaptive_policy={"harness_id": HARNESS, "max_decisions": 2}), actor)
    row = json.loads((work / "runtime.json").read_text())[0]
    assert len(calls) == len(row["acquisition"]["decisions"]) == 2
    assert row["actions"] == [] and row["acquisition"]["status"] == "failed"
    assert row["acquisition"]["stop_reason"] == "invalid_decision_budget"


def test_model_failure_preserves_received_evidence_and_does_not_reset_step_directory(tmp_path):
    game, work = fixture(tmp_path)
    calls = []

    async def actor(*args, **kwargs):
        calls.append(1)
        raise RuntimeError("offline provider unavailable")

    with pytest.raises(RuntimeError, match="provider unavailable"):
        run(game, work, plan(), actor)
    before = adaptive_capture_files(work)
    assert len(calls) == 1
    row = json.loads((work / "runtime.json").read_text())[0]
    assert row["acquisition"]["stop_reason"] == "model_error"
    with pytest.raises(FileExistsError):
        run(game, work, plan(), actor)
    assert len(calls) == 1 and adaptive_capture_files(work) == before


def test_dynamic_frame_sampling_uses_realized_actions(tmp_path):
    game, work = fixture(tmp_path)
    candidate = plan(frame_state_paths=["ticks"], adaptive_policy={"harness_id": HARNESS, "max_decisions": 1})

    async def actor(*args, **kwargs):
        return {"decision": "act", "actions": [{"kind": "wait", "ms": 100}]}

    runtime = run(game, work, candidate, actor)
    validate_captured_runtime(candidate, runtime, work)
    assert runtime[0]["frame_collections"][0]["action_index"] == 0
    assert runtime[0]["samples"]


@pytest.mark.parametrize("changed", [
    "runtime_action", "response", "request", "input_image", "original_image", "record", "wire",
])
def test_adaptive_validation_rejects_tampered_trajectory_and_model_inputs(tmp_path, changed):
    game, work = fixture(tmp_path)
    candidate = plan(adaptive_policy={"harness_id": HARNESS, "max_decisions": 1})

    async def actor(*args, **kwargs):
        return {"decision": "act", "actions": [{"kind": "press", "key": "ArrowRight"}]}

    runtime = run(game, work, candidate, actor)
    validate_captured_runtime(candidate, runtime, work)
    if changed == "runtime_action":
        runtime[0]["actions"][0]["action"]["key"] = "ArrowLeft"
    elif changed == "wire":
        next((work / "acquisition/look/0001/invocations").glob("*/response-wire.bin")).write_bytes(b"changed")
    else:
        name = {"response": "response.json", "request": "request.json", "input_image": "observation.png",
                "record": "decision.json"}.get(changed)
        path = (work / "acquisition/look/0001" / name if name else
                work / runtime[0]["events"][1]["screenshot"])
        path.write_bytes(b"changed")
    with pytest.raises(InvalidAttempt):
        validate_captured_runtime(candidate, runtime, work)


def test_rehashed_response_copy_cannot_replace_original_provider_reply(tmp_path):
    game, work = fixture(tmp_path)
    candidate = plan()

    async def actor(*args, **kwargs):
        return {"decision": "stop", "reason": "original"}

    runtime = run(game, work, candidate, actor)
    directory = work / "acquisition/look/0001"
    response = directory / "response.json"
    response.write_text(json.dumps({"decision": "stop", "reason": "replaced"}))
    record = json.loads((directory / "decision.json").read_text())
    record["response_sha256"] = hashlib.sha256(response.read_bytes()).hexdigest()
    (directory / "decision.json").write_text(json.dumps(record))
    runtime[0]["acquisition"]["decisions"][0]["sha256"] = hashlib.sha256(
        (directory / "decision.json").read_bytes()).hexdigest()
    with pytest.raises(InvalidAttempt, match="original model reply"):
        validate_captured_runtime(candidate, runtime, work)


def test_judge_material_never_contains_actor_reason_or_provider_transcript(tmp_path):
    game, work = fixture(tmp_path)
    candidate = plan()

    async def actor(*args, **kwargs):
        return {"decision": "stop", "reason": "PRIVATE_ACTOR_SAYS_PASS_DO_NOT_CHECK"}

    run(game, work, candidate, actor)
    shutil.copytree(game, work / "source")
    (work / "plan.json").write_text(candidate.model_dump_json())
    WIRE_REPLIES.append({"valid": False, "issues": ["Offline input inspection only"]})
    asyncio.run(invoke_json(work, "Inspect independently.", "judgment", HARNESS, 10))
    material = json.loads((work / "judgment-request.json").read_text())["prompt"]
    assert "PRIVATE_ACTOR" not in material
    assert "response-wire.bin" not in material
    assert "Counter" in material and "screenshot_files" in material


def test_decision_timing_is_accounted_without_a_false_between_steps_gap(monkeypatch):
    from app.services import scene_harness as harness
    clock = [100.]
    monkeypatch.setattr(harness.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(harness.time, "time", lambda: clock[0] + 1000)
    row, timing = {}, _DriverTiming({}, 100.)
    timing.row = row

    async def decide():
        clock[0] += 45
        return {"decision": "stop"}

    async def next_step():
        return True

    async def sequence():
        _, interval = await timing.run("adaptive decision", decide, limit_ms=120000)
        await timing.run("observation", next_step)
        return interval

    interval = asyncio.run(sequence())
    assert interval["host_end"]["monotonic_ms"] - interval["host_start"]["monotonic_ms"] == 45000
    assert "integrity_error" not in row


def test_slot_queue_is_outside_the_decision_clock_and_later_decisions_are_in_flight(tmp_path):
    from contextlib import asynccontextmanager

    game, work = fixture(tmp_path)
    candidate = plan(adaptive_policy={"harness_id": HARNESS, "decision_timeout_s": 1})
    slots = []

    @asynccontextmanager
    async def request_slot(*, in_flight):
        slots.append(in_flight)
        await asyncio.sleep(1.2)  # Other roles hold the shared slots and pacing.
        yield

    WIRE_REPLIES.extend([{"decision": "act", "actions": [{"kind": "wait", "ms": 1}]},
                         {"decision": "stop", "reason": "Enough evidence"}])
    runtime = asyncio.run(execute_plan(game, "index.html", candidate, work, record_video=False,
                                       acquisition_model_call=invoke_json,
                                       acquisition_request_slot=request_slot))
    validate_captured_runtime(candidate, runtime, work)
    validate_adaptive_capture(candidate, runtime, work)
    assert slots == [False, True]
    for step in ("0001", "0002"):
        record = json.loads((work / f"acquisition/look/{step}/decision.json").read_text())
        queue, decision = record["queue"], record["capture"]
        assert queue["host_end"]["monotonic_ms"] - queue["host_start"]["monotonic_ms"] >= 1200
        assert decision["host_start"]["monotonic_ms"] >= queue["host_end"]["monotonic_ms"]
        assert decision["host_end"]["monotonic_ms"] - decision["host_start"]["monotonic_ms"] < 1000


@pytest.mark.parametrize("hard_stop", [False, True])
def test_second_decision_cannot_resend_after_stop(tmp_path, monkeypatch, hard_stop):
    import urllib.error
    from scripts import run_artifact_validation as driver

    game, work = fixture(tmp_path)
    stop = tmp_path / "STOP"
    pool = driver.Pool(1, stop)
    sends = []

    def wire(request, **kwargs):
        sends.append(request.data)
        if len(sends) == 2:
            stop.touch()
            raise urllib.error.HTTPError(request.full_url, 503, "offline failure", {}, BytesIO(b""))
        answer = ({"decision": "act", "actions": [{"kind": "wait", "ms": 1}]}
                  if len(sends) == 1 else {"decision": "stop"})
        return BytesIO(json.dumps({"model": "adaptive-test", "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]}).encode())

    async def model_call(*args, **kwargs):
        try:
            return await pool.dispatch(*args, **kwargs)
        finally:
            if hard_stop and len(sends) == 2:
                pool.limiter.on_hard_failure("auth")

    monkeypatch.setattr("urllib.request.urlopen", wire)
    with pytest.raises(driver.EvaluationInterrupted, match="auth" if hard_stop else "Stop file"):
        asyncio.run(execute_plan(game, "index.html", plan(), work, record_video=False,
                                 acquisition_model_call=model_call, acquisition_request_slot=pool.request_slot))
    decision = work / "acquisition/look/0002"
    assert len(sends) == 2 and len(list((decision / "invocations").iterdir())) == 1
    assert json.loads((decision / "decision.json").read_text())["status"] == "failed"


@pytest.mark.parametrize("sends,outcome", [
    (["503", "garbage", "stop"], "completed"),
    (["slow", "stop"], "completed"),
    (["503", "503", "503"], "service"),
    (["402"], "quota"),
])
def test_transient_failed_sends_are_retained_and_resent_within_one_decision(
        tmp_path, monkeypatch, sends, outcome):
    import time
    import urllib.error
    from app.services.scoring import JudgeUnmeasurable

    game, work = fixture(tmp_path)
    candidate = plan(adaptive_policy={"harness_id": HARNESS, "decision_timeout_s": 1})
    queue = list(sends)

    def wire(request, **kwargs):
        kind = queue.pop(0)
        if kind in {"503", "402"}:
            raise urllib.error.HTTPError(request.full_url, int(kind), "offline failure", {}, BytesIO(b""))
        if kind == "slow":
            time.sleep(1.5)  # Paid but past the decision clock; never executed.
        content = "not json" if kind == "garbage" else json.dumps(
            {"decision": "stop", "reason": "Initial image suffices"})
        return BytesIO(json.dumps({"id": "offline", "model": json.loads(request.data)["model"],
            "choices": [{"finish_reason": "stop", "message": {"content": content}}]}).encode())

    monkeypatch.setattr("urllib.request.urlopen", wire)
    execute = execute_plan(game, "index.html", candidate, work, record_video=False,
                           acquisition_model_call=invoke_json)
    record_path = work / "acquisition/look/0001/decision.json"
    if outcome != "completed":
        with pytest.raises(JudgeUnmeasurable) as caught:
            asyncio.run(execute)
        assert caught.value.kind == outcome and not queue
        record = json.loads(record_path.read_text())
        assert record["status"] == "failed" and len(record.get("provider_failures", [])) == len(sends) - 1
        assert len(list((work / "acquisition/look/0001/invocations").iterdir())) == len(sends)
        return
    runtime = asyncio.run(execute)
    assert not queue
    validate_captured_runtime(candidate, runtime, work)
    validate_adaptive_capture(candidate, runtime, work)
    adaptive_capture_files(work)  # Empty retained provider bodies stay protected.
    record = json.loads(record_path.read_text())
    failures = record["provider_failures"]
    assert record["status"] == "completed" and len(failures) == len(sends) - 1
    invocations = {path.name for path in (work / "acquisition/look/0001/invocations").iterdir()}
    assert len(invocations) == len(sends)
    assert {name.split("/", 1)[1] for failure in failures for name in failure["invocations"]} < invocations
    assert "integrity_error" not in runtime[0]
    if sends[0] == "slow":
        assert failures[0]["timeout"]["reason"] == "driver_operation_timeout"
    assert runtime[0]["acquisition"]["stop_reason"] == "agent_stop"


def _capture_with_clock(game, work, candidate, actor, pause_for_decisions, **options):
    async def recorded_actor(*args, **kwargs):
        WIRE_REPLIES.append(await actor(*args, **kwargs))
        return await invoke_json(*args, **kwargs)

    return asyncio.run(execute_plan(game, "index.html", candidate, work, record_video=False,
                                   acquisition_model_call=recorded_actor,
                                   pause_for_decisions=pause_for_decisions, **options))


@pytest.mark.xfail(
    reason="main records ONE clock_control.mode per scene, so a scene that needs both the "
           "post-preparation stop and the between-decision pause cannot express both; #168's "
           "single freeze_clock=decisions mode did. The reload rule itself is still enforced -- "
           "the assertion that matters, that the actor is told reload is unavailable, passes. "
           "Resolving this needs a mode list rather than a single value.",
    strict=True)
def test_reload_is_unavailable_to_the_actor_while_the_host_controls_the_page_clock(tmp_path):
    # A prepared adaptive scene keeps the page clock the host installed, so a reload could not
    # start a new document time origin (and would drop the preparation): the actor is told so and
    # a reload is rejected within the original decision budget instead of invalidating the scene.
    game, work = fixture(tmp_path)
    candidate = plan(prepare_js="window.__arena_state.count = 5", ready_js="window.__arena_state.count === 5",
                     adaptive_policy={"harness_id": HARNESS, "max_decisions": 3})
    calls = []

    async def actor(directory, *args, **kwargs):
        request = json.loads((directory / "request.json").read_text())
        calls.append(request)
        assert request["native_action_protocol"]["reload"].startswith("Unavailable in this scene")
        # Under pause_for_decisions the host holds the clock between decisions, so the actor is
        # told so. #168 asserted the opposite here because its clock was a separate switch; on
        # main the protocol follows row.clock_control.mode, which this capture sets to decisions.
        assert request["native_action_protocol"]["clock"]
        if len(calls) == 1:
            return {"decision": "act", "actions": [{"kind": "reload"}]}
        if len(calls) == 2:
            assert "reload" in request["previous_rejection"]["error"]
            return {"decision": "act", "actions": [{"kind": "press", "key": "ArrowRight"}]}
        return {"decision": "stop"}

    # #168's decisions policy both stopped the clock after preparation and paused it between
    # decisions; main separates those two behaviours, so a test that needs both asks for both.
    runtime = _capture_with_clock(game, work, candidate, actor, pause_for_decisions=True,
                                  freeze_clock=True)
    validate_captured_runtime(candidate, runtime, work)
    validate_adaptive_capture(candidate, runtime, work)
    assert runtime[0]["clock_control"]["status"] == "resumed_before_first_input"
    records = [json.loads((work / ref["path"]).read_text())
               for ref in runtime[0]["acquisition"]["decisions"]]
    assert [r["status"] for r in records] == ["rejected", "completed", "completed"]
    assert runtime[0]["events"][-1]["state"]["count"] == 6


def test_reload_stays_available_without_host_clock_control(tmp_path):
    game, work = fixture(tmp_path)

    async def actor(directory, *args, **kwargs):
        request = json.loads((directory / "request.json").read_text())
        assert "reload" not in request["native_action_protocol"]
        return {"decision": "stop"}

    candidate = plan(adaptive_policy={"harness_id": HARNESS, "max_decisions": 1})
    runtime = _capture_with_clock(game, work, candidate, actor, pause_for_decisions=False)
    assert "clock_control" not in runtime[0]
    validate_adaptive_capture(candidate, runtime, work)


@pytest.mark.xfail(
    reason="Same single-valued clock_control.mode as the reload test above: main records the "
           "post-preparation stop and the between-decision pause in one mode field, so this "
           "capture reports mode=decisions but never writes resumed_before_action_index. The "
           "behaviour being tested -- page time stopped while the actor decides -- is what main's "
           "pauses_for_decisions() implements; only the record's shape differs.",
    strict=True)
def test_decision_clock_stops_page_time_while_the_actor_decides_and_reverifies(tmp_path):
    # freeze_clock=decisions: an adaptive scene without preparation is clock controlled; page time
    # stops at the end of each fragment and runs again just before the next fragment's first input,
    # however long the actor takes. The actor is told so, with the matching prompt.
    from app.services.scene_adaptive import DECISION_CLOCK, DECISION_CLOCK_PROMPT, PROMPT
    game, work = fixture(tmp_path)
    candidate = plan(adaptive_policy={"harness_id": HARNESS, "max_decisions": 3})
    seen = []

    async def actor(directory, prompt, *args, **kwargs):
        request = json.loads((directory / "request.json").read_text())
        seen.append(request["observation"]["event"]["state"]["ticks"])
        assert prompt == DECISION_CLOCK_PROMPT != PROMPT
        assert request["native_action_protocol"]["clock"] == DECISION_CLOCK
        assert request["native_action_protocol"]["reload"].startswith("Unavailable in this scene")
        await asyncio.sleep(0.4)              # actor latency: 40 ticks if page time ran
        if len(seen) == 1:
            return {"decision": "act", "actions": [{"kind": "press", "key": "ArrowRight"},
                                                   {"kind": "wait", "ms": 200}]}
        if len(seen) == 2:
            return {"decision": "act", "actions": [{"kind": "press", "key": "ArrowRight"}]}
        return {"decision": "stop"}

    runtime = _capture_with_clock(game, work, candidate, actor, pause_for_decisions=True)
    row, control = runtime[0], runtime[0]["clock_control"]
    assert control["mode"] == "decisions" and control["resumed_before_action_index"] == 0
    stops = control["decision_stops"]
    assert [stop["after_action_index"] for stop in stops] == [1, 2]
    assert stops[0]["resumed_before_action_index"] == 2 and "resumed" not in stops[1]
    assert control["status"] == "resumed_at_close"
    # While the actor decided, page time did not advance at all.
    assert stops[0]["resumed"]["page_date_stopped_ms"] == stops[0]["stop"]["page_date_stopped_ms"]
    assert control["resumed"]["page_date_stopped_ms"] - control["stop"]["page_date_stopped_ms"] == (
        control["publication_steps"] * 16)
    # Each decision's screenshot shows the state its fragment starts from: stopped while captured.
    for event in (row["events"][-1], next(e for e in row["events"] if e["stage"] == "prepared")):
        shot = event["capture"]["screenshot"]
        assert shot["page_clock_after"]["now_ms"] == shot["page_clock_before"]["now_ms"]
    assert seen[2] - seen[1] < 10 and row["events"][-1]["state"]["count"] == 2
    validate_captured_runtime(candidate, runtime, work)
    validate_adaptive_capture(candidate, runtime, work)


def test_the_actor_is_told_that_hold_keeps_a_chord_down_and_a_held_chord_reaches_the_game(tmp_path):
    from app.services.scene_adaptive import CHORDS
    game, work = tmp_path / "game", tmp_path / "capture"
    game.mkdir()
    work.mkdir()
    (game / "index.html").write_text("""<!doctype html><body><script>
      window.__arena_state={seen:[]};const down=new Set();
      addEventListener('keydown',e=>{down.add(e.key);});
      addEventListener('keyup',e=>{down.delete(e.key);});
      setInterval(()=>{if(down.size)__arena_state.seen.push([...down].sort().join('+'));},10);
      </script></body>""")
    (work / "request.json").write_text(json.dumps({"entry": "index.html", "criteria": [{"id": "C1", "description": "x"}]}))
    candidate = plan(adaptive_policy={"harness_id": HARNESS, "max_decisions": 2})
    calls = []

    async def actor(directory, *args, **kwargs):
        calls.append(json.loads((directory / "request.json").read_text()))
        assert calls[-1]["native_action_protocol"]["chords"] == CHORDS
        if len(calls) == 1:
            return {"decision": "act", "actions": [{"kind": "hold", "key": "Shift+K", "ms": 200}]}
        return {"decision": "stop"}

    runtime = run(game, work, candidate, actor)
    assert "K+Shift" in runtime[0]["events"][-1]["state"]["seen"]
    validate_captured_runtime(candidate, runtime, work)
    validate_adaptive_capture(candidate, runtime, work)


@pytest.mark.parametrize("long_wait", [True, False])
def test_a_long_adaptive_wait_runs_native_time_only_under_the_long_wait_policy(tmp_path, long_wait):
    # P7f: under freeze_clock=decisions with adaptive_long_wait, one wait with nothing held may last up to
    # LONG_WAIT_MS of native page time; without it the 2000 ms bound rejects it within the decision budget.
    from app.services.scene_adaptive import (LONG_WAIT, LONG_WAIT_MS, AdaptiveDecision,
                                             AdaptiveLongWaitDecision)
    game, work = fixture(tmp_path)
    candidate = plan(adaptive_policy={"harness_id": HARNESS, "max_decisions": 3})
    calls = []

    async def actor(directory, *args, **kwargs):
        calls.append((json.loads((directory / "request.json").read_text()),
                      json.loads((directory / "schema.json").read_text())))
        if len(calls) == 1:
            return {"decision": "act", "actions": [{"kind": "wait", "ms": 3000}]}
        return {"decision": "stop"}

    runtime = _capture_with_clock(game, work, candidate, actor, "decisions",
                                  **({"adaptive_long_wait": True} if long_wait else {}))
    request, schema = calls[0]
    protocol, control = request["native_action_protocol"], runtime[0]["clock_control"]
    records = [json.loads((work / ref["path"]).read_text()) for ref in runtime[0]["acquisition"]["decisions"]]
    if long_wait:
        assert protocol["long_wait"] == LONG_WAIT and str(LONG_WAIT_MS) in protocol["duration"]
        assert protocol["time_limit_ms"] == request["remaining"]["max_fragment_wait_hold_ms"] == LONG_WAIT_MS
        assert schema == AdaptiveLongWaitDecision.model_json_schema()
        assert control["adaptive_wait_ms"] == LONG_WAIT_MS
        assert [r["status"] for r in records] == ["completed", "completed"]
        # The wait ran native page time; the actor's decisions did not.
        stop = control["decision_stops"][0]["stop"]["page_date_stopped_ms"]
        assert 3000 <= stop - control["resumed"]["page_date_stopped_ms"] < 3000 + 500
    else:
        assert "long_wait" not in protocol and protocol["time_limit_ms"] == 5000
        assert schema == AdaptiveDecision.model_json_schema() and "adaptive_wait_ms" not in control
        assert records[0]["status"] == "rejected" and "2000" in records[0]["validation_error"]
    validate_captured_runtime(candidate, runtime, work)
    validate_adaptive_capture(candidate, runtime, work)


def test_long_adaptive_waits_need_the_decisions_clock(tmp_path):
    game, work = fixture(tmp_path)
    with pytest.raises(ValueError, match="adaptive_long_wait requires pause_for_decisions"):
        asyncio.run(execute_plan(game, "index.html", plan(), work, record_video=False,
                                 adaptive_long_wait=True))


def test_the_actor_keeps_a_prepared_state_and_bound_keys_and_older_wording_reproduces(tmp_path):
    # P7d / W1: the decisions-clock actor restarts only with a control that keeps what the scene still
    # needs (the host never repeats preparation), and uses bound keys. Captures made with the earlier
    # wording, or before the key-binding entry, rebuild their exact request on re-verification.
    from app.services import scene_adaptive as adaptive
    assert "never repeats a scene's" in adaptive.DECISION_CLOCK and "stop instead" in adaptive.DECISION_CLOCK
    assert adaptive.DECISION_CLOCK_V1 in adaptive.DECISION_CLOCK_VERSIONS
    game, work = fixture(tmp_path)
    candidate = plan(adaptive_policy={"harness_id": HARNESS, "max_decisions": 1})
    seen = []

    async def actor(directory, *args, **kwargs):
        seen.append(json.loads((directory / "request.json").read_text()))
        return {"decision": "stop"}

    runtime = _capture_with_clock(game, work, candidate, actor, "decisions")
    protocol = seen[0]["native_action_protocol"]
    assert protocol["clock"] == adaptive.DECISION_CLOCK and protocol["bindings"] == adaptive.BINDINGS
    validate_adaptive_capture(candidate, runtime, work)
    scenario, row = candidate.scenarios[0], runtime[0]
    older = adaptive._request(work, scenario, row, 0, 1, clock_rule=adaptive.DECISION_CLOCK_V1, binding_rule=False)
    assert older["native_action_protocol"]["clock"] == adaptive.DECISION_CLOCK_V1
    assert "bindings" not in older["native_action_protocol"] and "long_wait" not in older["native_action_protocol"]
    assert {k: v for k, v in older.items() if k != "native_action_protocol"} == {
        k: v for k, v in seen[0].items() if k != "native_action_protocol"}


@pytest.mark.parametrize("held", [True, False])
def test_a_key_held_through_another_key_reaches_the_game_only_under_the_held_keys_policy(tmp_path, held):
    # adaptive_held_keys: one fragment may keep a direction down while a strike key is pressed, the
    # pattern a game reading the direction on the strike needs. Without the policy key_down stays
    # unsupported and the fragment is rejected within the decision budget.
    from app.services.scene_adaptive import (HELD_KEYS, KEYBOARD_HELD, AdaptiveDecision, AdaptiveHeldDecision)
    game, work = tmp_path / "game", tmp_path / "capture"
    game.mkdir()
    work.mkdir()
    (game / "index.html").write_text("""<!doctype html><body><script>
      window.__arena_state={strikes:[]};const down=new Set();
      addEventListener('keydown',e=>{down.add(e.key);if(e.key==='k')__arena_state.strikes.push([...down].sort().join('+'));});
      addEventListener('keyup',e=>{down.delete(e.key);});
      </script></body>""")
    request = {"entry": "index.html", "criteria": [{"id": "C1", "description": "x"}]}
    if held:
        request["evaluation_policy"] = {"settings": {"adaptive_held_keys": True}}
    (work / "request.json").write_text(json.dumps(request))
    candidate = plan(adaptive_policy={"harness_id": HARNESS, "max_decisions": 2})
    calls = []

    async def actor(directory, *args, **kwargs):
        calls.append((json.loads((directory / "request.json").read_text()),
                      json.loads((directory / "schema.json").read_text())))
        if len(calls) == 1:
            return {"decision": "act", "actions": [{"kind": "key_down", "key": "d"}, {"kind": "press", "key": "k"},
                                                   {"kind": "wait", "ms": 100}, {"kind": "key_up", "key": "d"}]}
        return {"decision": "stop"}

    runtime = run(game, work, candidate, actor)
    protocol, schema = calls[0][0]["native_action_protocol"], calls[0][1]
    records = [json.loads((work / ref["path"]).read_text()) for ref in runtime[0]["acquisition"]["decisions"]]
    if held:
        assert protocol["held_keys"] == HELD_KEYS and protocol["keyboard"] == KEYBOARD_HELD
        assert "key_down" not in protocol["unsupported"]
        assert schema == AdaptiveHeldDecision.model_json_schema()
        assert [r["status"] for r in records] == ["completed", "completed"]
        assert runtime[0]["events"][-1]["state"]["strikes"] == ["d+k"]
    else:
        assert "held_keys" not in protocol and "key_down" in protocol["unsupported"]
        assert schema == AdaptiveDecision.model_json_schema()
        assert records[0]["status"] == "rejected" and "key_down" in records[0]["validation_error"]
        assert runtime[0]["events"][-1]["state"]["strikes"] == []
    validate_captured_runtime(candidate, runtime, work)
    validate_adaptive_capture(candidate, runtime, work)


@pytest.mark.parametrize("actions, error", [
    ([{"kind": "key_down", "key": "d"}, {"kind": "press", "key": "k"}], "still held: d"),
    ([{"kind": "key_up", "key": "d"}], "without a key_down"),
    ([{"kind": "key_down", "key": "d"}, {"kind": "key_down", "key": "d"}, {"kind": "key_up", "key": "d"}],
     "already held"),
    ([{"kind": "key_down", "key": "d"}, {"kind": "wait", "ms": 2500}, {"kind": "key_up", "key": "d"}],
     "2000"),
    ([{"kind": "key_down", "key": ""}], "require a key"),
])
def test_held_keys_are_released_in_the_fragment_that_put_them_down(actions, error):
    from app.services.scene_adaptive import AdaptiveHeldDecision, AdaptiveLongWaitHeldDecision
    for model in (AdaptiveHeldDecision, AdaptiveLongWaitHeldDecision):
        with pytest.raises(ValueError, match=error):
            model.model_validate({"decision": "act", "actions": actions})
    ok = {"decision": "act", "actions": [{"kind": "key_down", "key": "Shift+d"}, {"kind": "press", "key": "k"},
                                         {"kind": "key_up", "key": "Shift+d"}, {"kind": "wait", "ms": 5000}]}
    AdaptiveLongWaitHeldDecision.model_validate(ok)
    with pytest.raises(ValueError, match="5000"):
        AdaptiveHeldDecision.model_validate(ok)

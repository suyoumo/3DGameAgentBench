"""The per-parent worker process: failure classification, the browser gate and the outcome file."""
import asyncio
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from app.services import scene_harness, scene_parent_worker as worker
from app.services.scene_harness import InvalidAttempt
from app.services.scoring import JudgeUnmeasurable
from app.services.trajectory_evaluator import EVALUATOR_MISMATCH, EvaluatorMismatch

ROOT = Path(__file__).resolve().parents[1]


def raised(error, cause=None):
    """`error` as it arrives at the worker: raised, optionally `from cause`."""
    try:
        if cause is None:
            raise error
        try:
            raise cause
        except BaseException as inner:
            raise error from inner
    except BaseException as caught:
        return caught


# --- failure classification ------------------------------------------------------------------

@pytest.mark.parametrize("error, kind, infrastructure", [
    (raised(JudgeUnmeasurable("auth", "401 from the judge")), "auth", True),
    (raised(InvalidAttempt("plan failed"), JudgeUnmeasurable("quota", "insufficient_quota")), "quota", True),
    (raised(EvaluatorMismatch("Evaluator code mismatch")), EVALUATOR_MISMATCH, True),
    (raised(InvalidAttempt("adapter unsafe")), "invalid_scene_attempt", False),
    (raised(ValueError("bad row")), "ValueError", False),
    (raised(JudgeUnmeasurable("timeout", "judge took too long")), "timeout", False),
])
def test_failure_outcome_names_run_wide_causes(error, kind, infrastructure):
    outcome = worker.failure_outcome(error)
    assert (outcome["status"], outcome["kind"], outcome["infrastructure"]) == ("failed", kind, infrastructure)
    assert outcome["error"].startswith(type(error).__name__ + ": ")


def handled(suppress):
    """An InvalidAttempt raised while handling an auth failure, with or without `from None`."""
    try:
        try:
            raise JudgeUnmeasurable("auth", "401 from the judge")
        except JudgeUnmeasurable:
            if suppress:
                raise InvalidAttempt("adapter rejected") from None
            raise InvalidAttempt("adapter rejected")
    except InvalidAttempt as caught:
        return caught


def test_a_suppressed_context_is_not_a_cause():
    hidden = worker.failure_outcome(handled(suppress=True))
    assert (hidden["kind"], hidden["infrastructure"]) == ("invalid_scene_attempt", False)
    implicit = worker.failure_outcome(handled(suppress=False))
    assert (implicit["kind"], implicit["infrastructure"]) == ("auth", True)


# --- the browser gate ------------------------------------------------------------------------

@pytest.fixture
def gated(tmp_path, monkeypatch):
    """Install the gate over a fake execute_plan; monkeypatch restores the module global."""
    spans = []

    async def execute_plan(name, delay=0.15, fail=False):
        start = time.monotonic()
        await asyncio.sleep(delay)
        spans.append((name, start, time.monotonic()))
        if fail:
            raise RuntimeError(f"{name} browser crashed")
        return name

    monkeypatch.setattr(scene_harness, "execute_plan", execute_plan)
    monkeypatch.setattr(worker, "GATE_POLL_SECONDS", 0.01)
    worker.install_browser_gate(str(tmp_path / ".browser.lock"))
    assert scene_harness.execute_plan is not execute_plan
    return spans


def assert_disjoint(spans):
    ordered = sorted(spans, key=lambda span: span[1])
    for (_, _, end), (_, start, _) in zip(ordered, ordered[1:]):
        assert end <= start, ordered


def test_the_gate_lets_one_capture_run_at_a_time(gated):
    async def both():
        return await asyncio.gather(scene_harness.execute_plan("a"), scene_harness.execute_plan("b"),
                                    scene_harness.execute_plan("c"))
    assert asyncio.run(both()) == ["a", "b", "c"]
    assert len(gated) == 3
    assert_disjoint(gated)


def test_the_gate_is_released_when_the_capture_raises(gated):
    async def both():
        first = asyncio.create_task(scene_harness.execute_plan("a", fail=True))
        await asyncio.sleep(0.02)
        second = await asyncio.wait_for(scene_harness.execute_plan("b"), 2)
        with pytest.raises(RuntimeError, match="a browser crashed"):
            await first
        return second
    assert asyncio.run(both()) == "b"
    assert_disjoint(gated)


GATE_SCRIPT = textwrap.dedent("""
    import asyncio, sys, time
    from pathlib import Path
    from app.services import scene_harness, scene_parent_worker as worker
    lock, log, ready, other = sys.argv[1:5]

    async def execute_plan():
        with open(log, "a") as f:
            f.write(f"start {time.time()}\\n")
        await asyncio.sleep(0.3)
        with open(log, "a") as f:
            f.write(f"end {time.time()}\\n")

    scene_harness.execute_plan = execute_plan
    worker.GATE_POLL_SECONDS = 0.02
    worker.install_browser_gate(lock)
    Path(ready).touch()
    deadline = time.monotonic() + 60
    while not Path(other).exists() and time.monotonic() < deadline:
        time.sleep(0.01)

    async def main():
        for _ in range(2):
            await scene_harness.execute_plan()
    asyncio.run(main())
""")


def test_the_gate_serializes_captures_across_processes(tmp_path):
    lock, log = tmp_path / ".browser.lock", tmp_path / "spans.log"
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    processes = [subprocess.Popen([sys.executable, "-c", GATE_SCRIPT, str(lock), str(log),
                                   str(tmp_path / f"ready-{me}"), str(tmp_path / f"ready-{1 - me}")],
                                  cwd=ROOT, env=env) for me in (0, 1)]
    assert [process.wait(timeout=120) for process in processes] == [0, 0]
    events = [line.split()[0] for line in log.read_text().splitlines()]
    assert events == ["start", "end"] * 4


# --- main: one outcome document per process ---------------------------------------------------

def request(tmp_path, **values):
    path = tmp_path / "parent-request.json"
    path.write_text(json.dumps({"parent_id": "C1", **values}))
    return path, tmp_path / "parent-outcome.json"


def test_main_writes_a_completed_outcome(tmp_path, monkeypatch):
    seen = []

    async def evaluate(document):
        seen.append(document)
        return {"status": "completed", "result": {"criterion_id": "C1"}, "evidence": {"directory": "x"}}

    monkeypatch.setattr(worker, "evaluate", evaluate)
    request_path, outcome_path = request(tmp_path)
    assert worker.main([str(request_path), str(outcome_path)]) == 0
    assert seen == [{"parent_id": "C1"}]
    assert json.loads(outcome_path.read_text()) == {
        "status": "completed", "result": {"criterion_id": "C1"}, "evidence": {"directory": "x"}}


@pytest.mark.parametrize("error, kind, infrastructure", [
    (JudgeUnmeasurable("quota", "insufficient_quota"), "quota", True),
    (ValueError("broken plan"), "ValueError", False),
])
def test_main_writes_a_failed_outcome_when_evaluation_raises(tmp_path, monkeypatch, error, kind, infrastructure):
    async def evaluate(document):
        raise error

    monkeypatch.setattr(worker, "evaluate", evaluate)
    request_path, outcome_path = request(tmp_path)
    assert worker.main([str(request_path), str(outcome_path)]) == 1
    outcome = json.loads(outcome_path.read_text())
    assert (outcome["status"], outcome["kind"], outcome["infrastructure"]) == ("failed", kind, infrastructure)


def test_the_orphan_watch_cancels_once_the_scheduler_is_gone(monkeypatch):
    parents = iter([100, 100])
    monkeypatch.setattr(worker.os, "getppid", lambda: next(parents, 1))

    async def run():
        work = asyncio.create_task(asyncio.sleep(30))
        await asyncio.wait_for(worker.stop_when_orphaned(work, 100, poll=0.01), 5)
        with pytest.raises(asyncio.CancelledError):
            await work
    asyncio.run(run())


def test_the_orphan_watch_never_cancels_while_the_scheduler_lives(monkeypatch):
    calls = []
    monkeypatch.setattr(worker.os, "getppid", lambda: calls.append(1) or 100)

    async def run():
        work = asyncio.create_task(asyncio.sleep(0.3, result="done"))
        watch = asyncio.create_task(worker.stop_when_orphaned(work, 100, poll=0.01))
        assert await work == "done"
        assert not watch.done()
        watch.cancel()
    asyncio.run(run())
    assert len(calls) > 5


def test_main_stops_a_worker_whose_scheduler_died(tmp_path, monkeypatch):
    # main reads the scheduler pid once; every later look finds the worker re-parented.
    parents = iter([100])
    monkeypatch.setattr(worker.os, "getppid", lambda: next(parents, 1))

    async def evaluate(document):
        await asyncio.sleep(30)

    monkeypatch.setattr(worker, "evaluate", evaluate)
    request_path, outcome_path = request(tmp_path)
    started = time.monotonic()
    assert worker.main([str(request_path), str(outcome_path)]) == 1
    assert time.monotonic() - started < 10
    outcome = json.loads(outcome_path.read_text())
    assert (outcome["status"], outcome["kind"], outcome["infrastructure"]) == ("failed", "stopped", False)


def test_main_runs_to_completion_while_the_scheduler_lives(tmp_path, monkeypatch):
    monkeypatch.setattr(worker.os, "getppid", lambda: 100)

    async def evaluate(document):
        await asyncio.sleep(0.2)
        return {"status": "completed", "result": {"criterion_id": "C1"}, "evidence": {}}

    monkeypatch.setattr(worker, "evaluate", evaluate)
    request_path, outcome_path = request(tmp_path)
    assert worker.main([str(request_path), str(outcome_path)]) == 0
    assert json.loads(outcome_path.read_text())["status"] == "completed"


ORPHAN_WORKER = textwrap.dedent("""
    import asyncio, sys
    from pathlib import Path
    from app.services import scene_parent_worker as worker

    async def evaluate(request):
        Path(request["ready"]).touch()
        await asyncio.sleep(120)

    worker.evaluate = evaluate
    sys.exit(worker.main(sys.argv[1:]))
""")
ORPHAN_SCHEDULER = textwrap.dedent("""
    import subprocess, sys, time
    child = subprocess.Popen([sys.executable, "-c", sys.argv[1], *sys.argv[3:]])
    open(sys.argv[2], "w").write(str(child.pid))
    time.sleep(120)
""")


def test_a_real_worker_exits_on_its_own_when_its_scheduler_is_killed(tmp_path):
    ready, pid_file = tmp_path / "ready", tmp_path / "worker.pid"
    request_path, outcome_path = request(tmp_path, ready=str(ready))
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    scheduler = subprocess.Popen([sys.executable, "-c", ORPHAN_SCHEDULER, ORPHAN_WORKER, str(pid_file),
                                  str(request_path), str(outcome_path)], cwd=ROOT, env=env)
    try:
        deadline = time.monotonic() + 60
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert ready.exists(), "worker never started evaluating"
        pid = int(pid_file.read_text())
        scheduler.kill()
        scheduler.wait(timeout=10)
        deadline = time.monotonic() + worker.ORPHAN_POLL_SECONDS + 15
        while not outcome_path.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        outcome = json.loads(outcome_path.read_text())
        assert (outcome["status"], outcome["kind"]) == ("failed", "stopped")
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    finally:
        if scheduler.poll() is None:
            scheduler.kill()
        if pid_file.exists():
            try:
                os.kill(int(pid_file.read_text()), 9)
            except ProcessLookupError:
                pass


def full_request(tmp_path, **values):
    return request(tmp_path, source=str(tmp_path / "game"), entry="index.html",
                   criteria=[{"id": "C1"}, {"id": "C2"}], prompt="p", destination=str(tmp_path / "work"),
                   harness_id="mock", progress_harness=None, timeout=900, record_video=False,
                   rubric_specification={"view": "C1"}, evaluation_policy={"name": "per-parent"},
                   evaluator_sha256=None, judge_api_sha256=None, browser_gate=None, **values)


@pytest.mark.parametrize("rows, status", [
    ([{"criterion_id": "C1", "passed": True}], "completed"),
    ([], "failed"),
    ([{"criterion_id": "C1"}, {"criterion_id": "C1"}], "failed"),
    ([{"criterion_id": "C2"}], "failed"),
])
def test_main_requires_exactly_one_row_for_its_parent(tmp_path, monkeypatch, rows, status):
    calls = []

    async def evaluate_scenes(**kwargs):
        calls.append(kwargs)
        return rows, {"directory": "attempt-1"}

    monkeypatch.setattr(scene_harness, "evaluate_scenes", evaluate_scenes)
    request_path, outcome_path = full_request(tmp_path)
    assert worker.main([str(request_path), str(outcome_path)]) == (0 if status == "completed" else 1)
    outcome = json.loads(outcome_path.read_text())
    assert outcome["status"] == status
    if status == "completed":
        assert outcome["result"] == rows[0] and outcome["evidence"] == {"directory": "attempt-1"}
    else:
        assert (outcome["kind"], outcome["infrastructure"]) == ("ValueError", False)
        assert f"returned {len([r for r in rows if r['criterion_id'] == 'C1'])} rows" in outcome["error"]
    # The worker hands evaluate_scenes exactly the parent view and the bound policy, nothing else.
    assert calls[0]["rubric_specification"] == {"view": "C1"}
    assert calls[0]["evaluation_policy"] == {"name": "per-parent"}
    assert calls[0]["destination"] == tmp_path / "work" and calls[0]["source"] == tmp_path / "game"
    assert "model_call" not in calls[0] and "recovery_from" not in calls[0]
    assert "initial_repair_feedback" not in calls[0]


REPAIR_FEEDBACK = [{"source": "first_evidence_collection", "policy": "collect the missing evidence",
                    "findings": [{"parent_id": "C1", "atom_id": "C1.a1", "case_id": "default"}]}]


@pytest.mark.parametrize("values, forwarded", [
    ({"initial_repair_feedback": REPAIR_FEEDBACK}, REPAIR_FEEDBACK),
    ({}, None),
    ({"initial_repair_feedback": []}, None),
    ({"initial_repair_feedback": None}, None),
])
def test_the_worker_forwards_initial_repair_feedback_exactly_when_present(tmp_path, monkeypatch, values, forwarded):
    calls = []

    async def evaluate_scenes(**kwargs):
        calls.append(kwargs)
        return [{"criterion_id": "C1", "passed": True}], {"directory": "attempt-1"}

    monkeypatch.setattr(scene_harness, "evaluate_scenes", evaluate_scenes)
    request_path, outcome_path = full_request(tmp_path, **values)
    assert worker.main([str(request_path), str(outcome_path)]) == 0
    [arguments] = calls
    if forwarded is None:
        assert "initial_repair_feedback" not in arguments
    else:
        assert arguments["initial_repair_feedback"] == forwarded
    assert {key for key in arguments if key != "initial_repair_feedback"} == {
        "source", "entry", "criteria", "prompt", "destination", "harness_id", "progress_harness", "timeout",
        "record_video", "rubric_specification", "evaluation_policy"}


def test_the_worker_module_refuses_a_different_evaluator_before_any_model_call(tmp_path):
    # Only the evaluator pin is given: reaching evaluate_scenes would fail with KeyError instead.
    request_path, outcome_path = request(tmp_path, evaluator_sha256="0" * 64)
    env = {key: value for key, value in os.environ.items() if key != "ARENA_JUDGE_TRANSPORT"}
    env["PYTHONPATH"] = str(ROOT)
    finished = subprocess.run([sys.executable, "-m", "app.services.scene_parent_worker",
                               str(request_path), str(outcome_path)],
                              cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert finished.returncode == 1, finished.stderr
    outcome = json.loads(outcome_path.read_text())
    assert (outcome["status"], outcome["kind"], outcome["infrastructure"]) == ("failed", EVALUATOR_MISMATCH, True)
    assert "Evaluator code mismatch" in outcome["error"]

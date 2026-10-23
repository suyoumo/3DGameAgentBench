import asyncio
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock
import signal
import subprocess
import sys
import runpy

import pytest

from app.services.scene_harness import invoke_json


expand_transport = runpy.run_path(str(Path(__file__).with_name('test_scene_payload.py')))['expand']


@pytest.mark.parametrize("model", ["gpt-6-astra", "gpt-6.1-sol"])
@pytest.mark.parametrize('response', [
    '{"hidden_rubrics":[]}',
    'Reviewed the supplied material.\n{"hidden_rubrics":[]}',
    '```json\n{"hidden_rubrics":[]}\n```',
    '\ufeffReviewed the supplied material.\r\n{"hidden_rubrics":[]}\r\n',
])
def test_data_only_authoring_attaches_selected_images_with_hashes(tmp_path, monkeypatch, model, response):
    import hashlib
    from pathlib import Path
    image = tmp_path / "sample.png"
    image.write_bytes(b"selected rendered PNG")
    (tmp_path / "request.json").write_text(json.dumps({"task": "author hidden rubric"}))
    async def launch(*args, **kwargs):
        assert args[args.index("-m") + 1] == model
        assert args[args.index("--image") + 1] == str(image)
        output = Path(args[args.index("--output-last-message") + 1])
        class Process:
            pid, returncode = 4321, 0
            async def communicate(self, payload):
                text = payload.decode()
                material = json.loads(text[text.index('{"request.json":'):])
                assert "source_files" not in material and "runtime.json" not in material
                assert material["image_files"] == [{"path": "sample.png",
                    "sha256": hashlib.sha256(image.read_bytes()).hexdigest()}]
                output.write_bytes(response.encode('utf-8'))
                return b"", b""
        return Process()
    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", launch)
    monkeypatch.setattr("app.services.scene_harness.reap_model_process",
                        AsyncMock(return_value={"status": "termination_sent_and_leader_reaped"}))
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    result = asyncio.run(invoke_json(tmp_path, "Author", "hidden", f"codex+{model}", 60,
        data_only=True, data_images=[image]))
    assert result == {"hidden_rubrics": []}
    assert (tmp_path / 'hidden.json').read_bytes() == response.encode('utf-8')
    if response != '{"hidden_rubrics":[]}':
        assert (tmp_path / 'hidden-raw-response.txt').read_bytes() == response.encode('utf-8')
        envelope = json.loads((tmp_path / 'hidden-parse-envelope.json').read_text())
        assert envelope['raw_sha256'] == hashlib.sha256(response.encode()).hexdigest()


def test_data_only_authoring_rejects_outside_images_before_model_call(tmp_path, monkeypatch):
    from app.services.scene_harness import InvalidAttempt
    work = tmp_path / "call"
    work.mkdir()
    (work / "request.json").write_text("{}")
    image = tmp_path / "outside.png"
    image.write_bytes(b"PNG")
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    with pytest.raises(InvalidAttempt, match="inside"):
        asyncio.run(invoke_json(work, "Author", "hidden", "codex+gpt-6-astra", 60,
            data_only=True, data_images=[image]))


def test_lossless_compact_material_fits_without_dropping_runtime(tmp_path, monkeypatch):
    from pathlib import Path
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>game</html>")
    request = {"entry": "index.html", "context": "x" * 300_000}
    runtime = [{"id": "s", "events": [], "samples": [
        {"frame": i, "left": 1, "right": 2, "distance": 1, "position": [1, 2, 3], "phase": "running"}
        for i in range(6800)]}]
    assert len(json.dumps(request)) + len(json.dumps(runtime)) > 950_000
    (tmp_path / "request.json").write_text(json.dumps(request))
    (tmp_path / "runtime.json").write_text(json.dumps(runtime))

    async def launch(*args, **kwargs):
        output = Path(args[args.index("--output-last-message") + 1])
        class Process:
            pid, returncode = 1234, 0
            async def communicate(self, payload):
                prompt = payload.decode()
                assert len(prompt) <= 950_000
                material = json.loads(prompt[prompt.index('{"request.json":'):])
                assert material["request.json"] == request
                assert expand_transport(material) == runtime
                output.write_text(json.dumps({"valid": True, "scenarios": [{"id": "s"}]}))
                return b"", b""
        return Process()
    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", launch)
    monkeypatch.setattr("app.services.scene_harness.reap_model_process",
                        AsyncMock(return_value={"status": "termination_sent_and_leader_reaped"}))
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    result = asyncio.run(invoke_json(tmp_path, "Judge", "judgment-001", "codex+gpt-6-astra", 60,
                                     scenario_ids=["s"]))
    assert result["valid"] is True


def test_all_judgment_batches_are_size_checked_before_first_model_call(tmp_path, monkeypatch):
    from app.services.scene_harness import InvalidAttempt
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>game</html>")
    (tmp_path / "request.json").write_text(json.dumps({"entry": "index.html"}))
    (tmp_path / "runtime.json").write_text(json.dumps([
        {"id": "small", "events": []}, {"id": "oversized", "events": [], "data": "x" * 950_000}]))
    async def unexpected(*args, **kwargs):
        pytest.fail("No model call may start when a later complete scene exceeds the budget")
    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", unexpected)
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    with pytest.raises(InvalidAttempt, match="before judgment.*oversized"):
        asyncio.run(invoke_json(tmp_path, "Judge", "judgment", "codex+gpt-6-astra", 60))
    capacity = json.loads((tmp_path / "judgment-capacity.json").read_text())
    assert len(capacity["batches"]) == 2
    assert capacity["batches"][-1]["prompt_chars"] > capacity["limit"]


@pytest.mark.parametrize("name,scoped", [("judgment", False), ("judgment-001", True), ("review", False)])
def test_only_judge_excludes_obsolete_build_history_preserving_active_plan_and_capture(tmp_path, monkeypatch, name, scoped):
    from pathlib import Path
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>game</html>")
    request = {"entry": "index.html", "rubric_specification": {"frozen": "contract"},
               "previous_candidate": {"rejected": "x" * 900_000},
               "repair_feedback": [{"error": "old proposed route"}]}
    plan = {"reviewed": "actual active route", "scenarios": [{"id": "s", "depends_on": []}]}
    runtime = [{"id": "s", "events": [], "samples": [{"actual": 1}]}]
    for filename, value in [("request", request), ("plan", plan), ("runtime", runtime)]:
        (tmp_path / f"{filename}.json").write_text(json.dumps(value))

    async def launch(*args, **kwargs):
        output = Path(args[args.index("--output-last-message") + 1])
        class Process:
            pid, returncode = 1234, 0
            async def communicate(self, payload):
                prompt = payload.decode()
                material = json.loads(prompt[prompt.index('{"request.json":'):])
                actual = material["request.json"]
                assert ("previous_candidate" in actual) == (name == "review")
                assert ("repair_feedback" in actual) == (name == "review")
                assert actual["rubric_specification"] == request["rubric_specification"]
                assert material["plan.json"] == plan and material["runtime.json"] == runtime
                output.write_text(json.dumps({"valid": True}))
                return b"", b""
        return Process()
    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", launch)
    monkeypatch.setattr("app.services.scene_harness.reap_model_process",
                        AsyncMock(return_value={"status": "termination_sent_and_leader_reaped"}))
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    asyncio.run(invoke_json(tmp_path, "Review", name, "codex+gpt-6-astra", 60,
                            scenario_ids=["s"] if scoped else None))
    assert json.loads((tmp_path / "request.json").read_text()) == request


@pytest.mark.parametrize("reject", [False, True])
def test_judgment_batches_overlap_with_bounded_concurrency_and_cancel_on_rejection(tmp_path, monkeypatch, reject):
    from app.services.scene_harness import InvalidAttempt

    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>game</html>")
    (tmp_path / "request.json").write_text(json.dumps({"entry": "index.html"}))
    (tmp_path / "runtime.json").write_text(json.dumps([
        {"id": f"s{i}", "events": [], "observation": "x" * 600_000} for i in range(3)]))
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    active, finished = set(), []
    peak = 0

    async def run():
        pair_started = asyncio.Event()

        async def batch(work, prompt, name, harness, timeout, scenario_ids=None):
            nonlocal peak
            sid, = scenario_ids
            active.add(sid)
            peak = max(peak, len(active))
            if len(active) == 2:
                pair_started.set()
            try:
                # A sequential implementation cannot pass this barrier.
                await asyncio.wait_for(pair_started.wait(), .2)
                if sid == "s0":
                    if reject:
                        await asyncio.Event().wait()
                    await asyncio.sleep(.01)
                (work / f"{name}-request.json").write_text(json.dumps({"prompt": name}))
                finished.append(sid)
                return {"valid": not (reject and sid == "s1"), "issues": ["bad adapter"] if reject else [],
                        "scenarios": [{"id": sid, "checks": []}]}
            finally:
                active.remove(sid)

        monkeypatch.setattr("app.services.scene_harness.invoke_json", batch)
        return await invoke_json(tmp_path, "Judge evidence", "judgment", "codex+gpt-6-astra", 60)

    if reject:
        with pytest.raises(InvalidAttempt, match="bad adapter"):
            asyncio.run(run())
        assert not (tmp_path / "judgment-request.json").exists()
    else:
        verdict = asyncio.run(run())
        assert [row["id"] for row in verdict["scenarios"]] == ["s0", "s1", "s2"]
        assert finished[0] == "s1"  # Completion order does not change merge order.
    assert peak == 2
    assert not active  # No orphan calls can keep writing after failure.


def test_model_timeout_preserves_live_log_and_process_diagnostics(tmp_path, monkeypatch):
    (tmp_path / "request.json").write_text("{}")
    process = None

    async def launch(*args, **kwargs):
        nonlocal process
        class Process:
            pid = 1234
            returncode = None

            async def communicate(self, payload):
                kwargs["stdout"].write(b"waiting for model service\n")
                kwargs["stdout"].flush()
                await asyncio.Event().wait()

            def kill(self):
                self.returncode = -9

            async def wait(self):
                return self.returncode

        process = Process()
        return process

    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", launch)
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    async def reap_mock(tree):
        tree.process.kill()
        await tree.process.wait()
        return {"status": "termination_sent_and_leader_reaped", "owner_pid": tree.pid}
    monkeypatch.setattr("app.services.scene_harness.reap_model_process", reap_mock)
    with pytest.raises(TimeoutError, match="decomposition model call timed out"):
        asyncio.run(invoke_json(tmp_path, "Return JSON", "decomposition", "codex+gpt-6-astra", .01, data_only=True))
    assert process.returncode == -9
    assert "waiting for model service" in (tmp_path / "decomposition.log").read_text()
    record = json.loads((tmp_path / "decomposition-process.json").read_text())
    assert record["status"] == "timeout"
    assert record["pid"] == 1234
    assert record["finished_unix"] >= record["started_unix"]


def _process_is_running(pid):
    result = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return bool(result.stdout.strip()) and not result.stdout.lstrip().startswith("Z")


@pytest.mark.skipif(os.name == "nt", reason="Real POSIX wrapper/child process-group integration")
@pytest.mark.parametrize("interruption", ["timeout", "cancel", "cancel_twice"])
def test_model_interruption_reaps_wrapper_and_stubborn_child_without_touching_other_call(
        tmp_path, monkeypatch, interruption):
    """Exercise a real wrapper, rather than a mock whose kill has no descendants."""
    (tmp_path / "request.json").write_text("{}")
    ready = tmp_path / "child-ready.json"
    child = (
        "import json,os,signal,sys,time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "open(sys.argv[1], 'w').write(json.dumps({'pid':os.getpid()}))\n"
        "print('native child waiting', flush=True)\n"
        "while True: time.sleep(.1)\n"
    )
    wrapper = (
        "import subprocess,sys,time\n"
        "subprocess.Popen([sys.executable, '-u', '-c', sys.argv[1], sys.argv[2]])\n"
        "sys.stdin.buffer.read()\n"
        "while True: time.sleep(.1)\n"
    )
    launch = asyncio.create_subprocess_exec
    owned = []

    async def substitute(*args, **kwargs):
        process = await launch(sys.executable, "-u", "-c", wrapper, child, str(ready), **kwargs)
        owned.append(process)
        return process

    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", substitute)
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: sys.executable)

    async def run():
        unrelated = await launch(sys.executable, "-c", "import time; time.sleep(30)")
        task = asyncio.create_task(invoke_json(tmp_path, "Return JSON", "review", "codex+gpt-6-astra",
                                              .8 if interruption == "timeout" else 30, data_only=True))
        try:
            for _ in range(200):
                if ready.exists():
                    break
                await asyncio.sleep(.01)
            assert ready.exists(), "test child did not start"
            if interruption != "timeout":
                task.cancel()
                if interruption == "cancel_twice":
                    await asyncio.sleep(.02)
                    task.cancel()
            with pytest.raises(TimeoutError if interruption == "timeout" else asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
            child_pid = json.loads(ready.read_text())["pid"]
            assert not _process_is_running(child_pid), "model child survived its wrapper"
            assert owned[0].returncode is not None
            assert unrelated.returncode is None
            record = json.loads((tmp_path / "review-process.json").read_text())
            assert record["status"] == ("timeout" if interruption == "timeout" else "cancelled")
            assert "native child waiting" in (tmp_path / "review.log").read_text()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            # Only test-created PIDs are cleaned, including on the old broken implementation.
            if ready.exists():
                child_pid = json.loads(ready.read_text())["pid"]
                if _process_is_running(child_pid):
                    os.kill(child_pid, signal.SIGKILL)
            for process in [*owned, unrelated]:
                if process.returncode is None:
                    process.kill()
                await process.wait()

    asyncio.run(run())


@pytest.mark.skipif(os.name == "nt", reason="Real POSIX launch cancellation integration")
def test_cancellation_during_process_launch_still_reaps_owned_process(tmp_path, monkeypatch):
    (tmp_path / "request.json").write_text("{}")
    launch = asyncio.create_subprocess_exec

    async def run():
        created, deliver = asyncio.Event(), asyncio.Event()
        owned = []

        async def substitute(*args, **kwargs):
            process = await launch(sys.executable, "-c", "import time; time.sleep(30)", **kwargs)
            owned.append(process)
            created.set()
            await deliver.wait()
            return process

        monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", substitute)
        monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: sys.executable)
        task = asyncio.create_task(invoke_json(tmp_path, "Return JSON", "review", "codex+gpt-6-astra",
                                              30, data_only=True))
        try:
            await asyncio.wait_for(created.wait(), 2)
            task.cancel()
            deliver.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 3)
            assert owned[0].returncode is not None
            assert json.loads((tmp_path / "review-process.json").read_text())["status"] == "cancelled"
        finally:
            deliver.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            for process in owned:
                if process.returncode is None:
                    process.kill()
                await process.wait()

    asyncio.run(run())


@pytest.mark.skipif(os.name == "nt", reason="Real POSIX process-group integration")
def test_owned_group_cleanup_still_targets_descendants_after_wrapper_exit(tmp_path):
    from app.services.scene_model_process import reap_model_process, start_model_process
    ready = tmp_path / "ready"
    child = (
        "import os,signal,sys,time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
        "while True: time.sleep(.1)\n"
    )
    wrapper = "import subprocess,sys; subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2]])"

    async def run():
        tree = await start_model_process(sys.executable, "-c", wrapper, child, str(ready))
        try:
            await asyncio.wait_for(tree.wait(), 2)
            for _ in range(200):
                if ready.exists():
                    break
                await asyncio.sleep(.01)
            assert ready.exists()
            assert tree.process.returncode == 0
            record = await reap_model_process(tree)
            assert record["status"] == "termination_sent_and_leader_reaped"
            assert not _process_is_running(int(ready.read_text()))
        finally:
            await reap_model_process(tree)
            if ready.exists() and _process_is_running(int(ready.read_text())):
                os.kill(int(ready.read_text()), signal.SIGKILL)

    asyncio.run(run())


def test_windows_model_launch_assigns_suspended_wrapper_to_owned_job(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import app.services.scene_model_process as owner
    import arena_runtime.owned_process as backend

    process = SimpleNamespace(pid=1234, returncode=None, wait=AsyncMock(return_value=0))
    calls = []

    async def launch(*args, **kwargs):
        assert kwargs["creationflags"] == backend.CREATE_SUSPENDED
        assert "start_new_session" not in kwargs
        calls.append("launch_suspended")
        return process

    monkeypatch.setattr(owner, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(owner.asyncio, "create_subprocess_exec", launch)
    monkeypatch.setattr(backend, "_new_kill_on_close_job", lambda: "owned_job")
    monkeypatch.setattr(backend, "_assign_and_resume_windows_process",
                        lambda job, proc: calls.append(("assign_resume", job, proc.pid)))
    monkeypatch.setattr(backend, "_close_handle", lambda job: calls.append(("close_job", job)))

    async def run():
        tree = await owner.start_model_process("codex", "exec")
        record = await owner.reap_model_process(tree)
        assert record["scope"] == "windows_job"
        assert record["status"] == "termination_sent_and_leader_reaped"

    asyncio.run(run())
    assert calls == ["launch_suspended", ("assign_resume", "owned_job", 1234), ("close_job", "owned_job")]


@pytest.mark.skipif(os.name == "nt", reason="Real POSIX successful model transport integration")
def test_successful_model_call_preserves_result_log_and_unrelated_process(tmp_path, monkeypatch):
    (tmp_path / "request.json").write_text("{}")
    launch = asyncio.create_subprocess_exec
    ready = tmp_path / "child-ready"
    child = (
        "import os,signal,sys,time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
        "while True: time.sleep(.1)\n"
    )
    owned = []

    async def substitute(*args, **kwargs):
        output = args[args.index("--output-last-message") + 1]
        script = (
            "import pathlib,subprocess,sys,time\n"
            "sys.stdin.buffer.read()\n"
            "subprocess.Popen([sys.executable,'-c',sys.argv[2],sys.argv[3]])\n"
            "deadline = time.monotonic() + 2\n"
            "while not pathlib.Path(sys.argv[3]).exists() and time.monotonic() < deadline: time.sleep(.01)\n"
            "open(sys.argv[1],'w').write('{\"ok\":true}')\n"
            "print('done')\n"
        )
        process = await launch(sys.executable, "-c", script, output, child, str(ready), **kwargs)
        owned.append(process)
        return process

    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", substitute)
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: sys.executable)

    async def run():
        unrelated = await launch(sys.executable, "-c", "import time; time.sleep(30)")
        try:
            result = await invoke_json(tmp_path, "Return JSON", "review", "codex+gpt-6-astra", 5, data_only=True)
            assert result == {"ok": True}
            assert ready.exists(), "test child did not start"
            assert not _process_is_running(int(ready.read_text())), "model child survived its successful wrapper"
            assert unrelated.returncode is None
            record = json.loads((tmp_path / "review-process.json").read_text())
            assert record["status"] == "completed" and record["returncode"] == 0
            assert record["process_tree_cleanup"]["status"] == "termination_sent_and_leader_reaped"
            assert (tmp_path / "review.log").read_text().strip() == "done"
        finally:
            if ready.exists() and _process_is_running(int(ready.read_text())):
                os.kill(int(ready.read_text()), signal.SIGKILL)
            for process in [*owned, unrelated]:
                if process.returncode is None:
                    process.kill()
                await process.wait()

    asyncio.run(run())


def test_failed_tree_cleanup_does_not_turn_model_timeout_into_game_failure(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    (tmp_path / "request.json").write_text("{}")

    async def communicate(payload):
        await asyncio.Event().wait()

    process = SimpleNamespace(pid=1234, returncode=None, communicate=communicate)
    tree = SimpleNamespace(pid=1234, process=process,
                           terminate_tree=AsyncMock(side_effect=RuntimeError("process_tree_reap_failed")))
    monkeypatch.setattr("app.services.scene_harness.start_model_process", AsyncMock(return_value=tree))
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    with pytest.raises(TimeoutError, match="review model call timed out"):
        asyncio.run(invoke_json(tmp_path, "Return JSON", "review", "codex+gpt-6-astra", .01, data_only=True))
    record = json.loads((tmp_path / "review-process.json").read_text())
    assert record["status"] == "timeout"
    assert record["process_tree_cleanup"]["status"] == "cleanup_failed"
    assert "process_tree_reap_failed" in record["process_tree_cleanup"]["error"]


def test_failed_tree_cleanup_prevents_successful_model_result(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.services.scoring import JudgeUnmeasurable
    (tmp_path / "request.json").write_text("{}")

    async def communicate(payload):
        (tmp_path / "review.json").write_text('{"ok":true}')

    process = SimpleNamespace(pid=1234, returncode=0, communicate=communicate)
    tree = SimpleNamespace(pid=1234, process=process,
                           terminate_tree=AsyncMock(side_effect=RuntimeError("process_tree_reap_failed")))
    monkeypatch.setattr("app.services.scene_harness.start_model_process", AsyncMock(return_value=tree))
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    with pytest.raises(JudgeUnmeasurable) as error:
        asyncio.run(invoke_json(tmp_path, "Return JSON", "review", "codex+gpt-6-astra", 1, data_only=True))
    assert error.value.kind == "process_cleanup"
    record = json.loads((tmp_path / "review-process.json").read_text())
    assert record["status"] == "cleanup_failed"
    assert record["process_tree_cleanup"]["status"] == "cleanup_failed"


def test_cancellation_during_successful_exit_cleanup_is_preserved(tmp_path, monkeypatch):
    from types import SimpleNamespace
    (tmp_path / "request.json").write_text("{}")

    async def run():
        cleaning, complete = asyncio.Event(), asyncio.Event()

        async def communicate(payload):
            (tmp_path / "review.json").write_text('{"ok":true}')

        async def cleanup():
            cleaning.set()
            await complete.wait()

        process = SimpleNamespace(pid=1234, returncode=0, communicate=communicate)
        tree = SimpleNamespace(pid=1234, process=process, terminate_tree=cleanup)
        monkeypatch.setattr("app.services.scene_harness.start_model_process", AsyncMock(return_value=tree))
        monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
        task = asyncio.create_task(invoke_json(tmp_path, "Return JSON", "review", "codex+gpt-6-astra",
                                              1, data_only=True))
        try:
            await asyncio.wait_for(cleaning.wait(), 1)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            complete.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
            record = json.loads((tmp_path / "review-process.json").read_text())
            assert record["status"] == "cancelled"
            assert record["process_tree_cleanup"]["status"] == "termination_sent_and_leader_reaped"
        finally:
            complete.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())

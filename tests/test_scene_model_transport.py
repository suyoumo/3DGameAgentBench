import asyncio
import json

import pytest

from app.services.scene_harness import invoke_json


def test_data_only_authoring_attaches_selected_images_with_hashes(tmp_path, monkeypatch):
    import hashlib
    from pathlib import Path
    image = tmp_path / "sample.png"
    image.write_bytes(b"selected rendered PNG")
    (tmp_path / "request.json").write_text(json.dumps({"task": "author hidden rubric"}))
    async def launch(*args, **kwargs):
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
                output.write_text('{"hidden_rubrics":[]}')
                return b"", b""
        return Process()
    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", launch)
    monkeypatch.setattr("app.services.scene_harness.shutil.which", lambda _: "codex")
    result = asyncio.run(invoke_json(tmp_path, "Author", "hidden", "codex+gpt-6-astra", 60,
        data_only=True, data_images=[image]))
    assert result == {"hidden_rubrics": []}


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
                assert material["runtime.json"] == runtime
                output.write_text(json.dumps({"valid": True, "scenarios": [{"id": "s"}]}))
                return b"", b""
        return Process()
    monkeypatch.setattr("app.services.scene_harness.asyncio.create_subprocess_exec", launch)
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
    plan = {"reviewed": "actual active route"}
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
        {"id": f"s{i}", "events": [], "observation": "x" * 300_000} for i in range(3)]))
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
    def kill_group(pid, sig):
        assert pid == process.pid
        process.kill()
    monkeypatch.setattr("app.services.scene_harness.os.killpg", kill_group)
    with pytest.raises(TimeoutError, match="decomposition model call timed out"):
        asyncio.run(invoke_json(tmp_path, "Return JSON", "decomposition", "codex+gpt-6-astra", .01, data_only=True))
    assert process.returncode == -9
    assert "waiting for model service" in (tmp_path / "decomposition.log").read_text()
    record = json.loads((tmp_path / "decomposition-process.json").read_text())
    assert record["status"] == "timeout"
    assert record["pid"] == 1234
    assert record["finished_unix"] >= record["started_unix"]


@pytest.mark.skipif(__import__("os").name != "posix", reason="process groups are POSIX")
@pytest.mark.parametrize("cancel", [False, True])
def test_model_timeout_or_cancellation_stops_native_child(tmp_path, monkeypatch, cancel):
    """Use a real launcher+child to catch the orphan missed by mocked kill()."""
    import os
    import sys
    from pathlib import Path
    from app.services import scene_harness

    (tmp_path / "request.json").write_text("{}")
    child_pid = tmp_path / "child.pid"
    child_done = tmp_path / "child-finished"
    child_code = (
        "import time; from pathlib import Path; time.sleep(1); "
        f"Path({str(child_done)!r}).write_text('orphan survived')"
    )
    launcher_code = (
        "import subprocess, sys, time; from pathlib import Path; "
        f"child=subprocess.Popen([sys.executable, '-c', {child_code!r}]); "
        f"Path({str(child_pid)!r}).write_text(str(child.pid)); time.sleep(30)"
    )
    real_launch = asyncio.create_subprocess_exec

    async def launch(*args, **kwargs):
        assert kwargs["start_new_session"] is True
        return await real_launch(sys.executable, "-c", launcher_code, **kwargs)

    monkeypatch.setattr(scene_harness.asyncio, "create_subprocess_exec", launch)
    monkeypatch.setattr(scene_harness.shutil, "which", lambda _: "codex")

    async def run():
        call = asyncio.create_task(invoke_json(tmp_path, "Return JSON", "decomposition",
                                               "codex+gpt-6-astra", .2 if not cancel else 30,
                                               data_only=True))
        if cancel:
            for _ in range(100):
                if child_pid.exists():
                    break
                await asyncio.sleep(.01)
            assert child_pid.exists()
            call.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
            await call
        assert child_pid.exists()
        await asyncio.sleep(1.05)
        assert not child_done.exists()
        record = json.loads((tmp_path / "decomposition-process.json").read_text())
        assert record["status"] == ("cancelled" if cancel else "timeout")

    asyncio.run(run())

"""Local checks retain all evidence gates while yielding and draining on cancel."""
import asyncio
from contextvars import ContextVar
import threading

import pytest

from scripts import run_full_task_evaluation as driver
from test_full_task_evaluation import checkpoint
from test_full_task_resume import prepared_task, wire


def test_local_checks_share_one_worker_and_preserve_context_without_blocking_loop():
    scope = ContextVar("local_check_scope")
    release = threading.Event()
    threads, order = [], []

    async def exercise():
        loop, entered = asyncio.get_running_loop(), asyncio.Event()

        def check(index, *, expected):
            threads.append(threading.get_ident())
            assert scope.get() == expected
            order.append(index)
            if index == 0:
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(5)
            return index

        tasks = []
        for index in range(4):
            scope.set(f"parent-{index}")
            tasks.append(asyncio.create_task(
                driver.run_local_check(check, index, expected=f"parent-{index}")))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            # This coroutine can run while the first worker is blocked; later
            # checks remain queued instead of starting additional worker threads.
            await asyncio.sleep(0)
            assert order == [0] and not any(task.done() for task in tasks)
        finally:
            release.set()
        assert await asyncio.gather(*tasks) == list(range(4))
        assert len(set(threads)) == 1 and threads[0] != threading.get_ident()

    asyncio.run(exercise())


@pytest.mark.parametrize("worker_fails", [False, True])
def test_repeated_cancellation_drains_worker_before_releasing_output_lock(tmp_path, worker_fails):
    release, finished = threading.Event(), threading.Event()
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("frozen bytes")
    expected = driver.files(source)

    async def exercise():
        loop, entered = asyncio.get_running_loop(), asyncio.Event()

        def check():
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5)
            assert driver.files(source) == expected
            finished.set()
            if worker_fails:
                raise ValueError("worker failure after cancellation")

        async def run():
            with driver.output_lock(tmp_path):
                await driver.run_local_check(check)

        running = asyncio.create_task(run())
        try:
            await asyncio.wait_for(entered.wait(), 5)
            for _ in range(2):
                running.cancel()
                await asyncio.sleep(0)
                assert not running.done() and not finished.is_set()
                with pytest.raises(ValueError, match="already in use"):
                    with driver.output_lock(tmp_path):
                        pass
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert finished.is_set()
        with driver.output_lock(tmp_path):
            pass

    asyncio.run(exercise())


def test_local_check_failure_propagates_and_worker_remains_usable():
    def rejected():
        raise ValueError("frozen evidence changed")

    async def exercise():
        with pytest.raises(ValueError, match="frozen evidence changed"):
            await driver.run_local_check(rejected)
        assert await driver.run_local_check(lambda: "verified") == "verified"

    asyncio.run(exercise())


def test_cancelled_queued_check_keeps_lock_until_its_worker_finishes(tmp_path):
    release, finished = threading.Event(), threading.Event()

    async def exercise():
        loop = asyncio.get_running_loop()
        occupied, queued = asyncio.Event(), asyncio.Event()

        def first():
            loop.call_soon_threadsafe(occupied.set)
            assert release.wait(5)

        async def second():
            with driver.output_lock(tmp_path):
                queued.set()
                await driver.run_local_check(finished.set)

        blocker = asyncio.create_task(driver.run_local_check(first))
        await asyncio.wait_for(occupied.wait(), 5)
        running = asyncio.create_task(second())
        try:
            await asyncio.wait_for(queued.wait(), 5)
            running.cancel()
            await asyncio.sleep(0)
            assert not running.done() and not finished.is_set()
            with pytest.raises(ValueError, match="already in use"):
                with driver.output_lock(tmp_path):
                    pass
        finally:
            release.set()
        await blocker
        with pytest.raises(asyncio.CancelledError):
            await running
        assert finished.is_set()
        with driver.output_lock(tmp_path):
            pass

    asyncio.run(exercise())


@pytest.mark.parametrize("phase", ["verify", "summary"])
def test_cancelled_whole_task_drains_actual_checks_and_keeps_output_lock(
        tmp_path, monkeypatch, phase):
    manifest, output, spec = prepared_task(tmp_path)
    release, finished = threading.Event(), threading.Event()
    yield_loop = asyncio.sleep
    calls, _ = wire(monkeypatch, spec, {})
    name = "evaluator_fingerprint" if phase == "verify" else "summarize_evaluation"
    original = getattr(driver, name)

    async def exercise():
        loop, entered = asyncio.get_running_loop(), asyncio.Event()

        def checked(*args, **kwargs):
            if threading.current_thread().name.startswith("evaluation-check"):
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(5)
                result = original(*args, **kwargs)
                finished.set()
                return result
            return original(*args, **kwargs)

        monkeypatch.setattr(driver, name, checked)
        running = asyncio.create_task(driver.run(manifest, output))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            for _ in range(2):
                running.cancel()
                await yield_loop(0)
                assert not running.done() and not finished.is_set()
                with pytest.raises(ValueError, match="already in use"):
                    with driver.output_lock(output):
                        pass
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert finished.is_set()
        assert len(calls) == (0 if phase == "verify" else 4)
        assert driver.read(output / "progress.json")["status"] == "INTERRUPTED"
        with driver.output_lock(output):
            pass

    asyncio.run(exercise())


@pytest.mark.parametrize("verify_point", [1, 2, 3, 4],
                         ids=["initial", "slot-entry", "pre-invocation", "post-invocation"])
@pytest.mark.parametrize("changed,error", [
    ("request.json", "Frozen input changed"),
    ("plan.json", "Frozen input changed"),
    ("runtime.json", "Frozen input changed"),
    ("review.json", "Frozen input changed"),
    ("interventions.json", "Frozen input changed"),
    ("screenshots", "Frozen screenshots changed"),
    ("source/assets/nested.bin", "Frozen source changed"),
    ("game/assets/nested.bin", "Captured game differs"),
    ("evaluator", "Evaluator changed"),
])
def test_each_original_verify_point_rejects_changed_frozen_bytes(
        tmp_path, monkeypatch, verify_point, changed, error):
    work, spec, frozen, _ = checkpoint(tmp_path)
    for directory in ("source", "game"):
        asset = work / directory / "assets/nested.bin"
        asset.parent.mkdir()
        asset.write_bytes(b"frozen non-rendered asset")
    frozen["sources"]["1"] = driver.files(work / "source")
    calls, _ = wire(monkeypatch, spec, {})
    original, checks = driver.run_local_check, 0

    async def checked(function, *args, **kwargs):
        nonlocal checks
        if function.__name__ == "verify":
            checks += 1
            if checks == verify_point:
                if changed == "evaluator":
                    frozen["evaluator_code_sha256"] = "0" * 64
                else:
                    target = (next(path for path in (work / changed).rglob("*") if path.is_file())
                              if changed == "screenshots" else work / changed)
                    target.write_bytes(target.read_bytes() + b"\n")
        return await original(function, *args, **kwargs)

    monkeypatch.setattr(driver, "run_local_check", checked)
    with pytest.raises(ValueError, match=error):
        asyncio.run(driver.judge_checkpoint(work, frozen, asyncio.Semaphore(1)))
    assert len(calls) == (1 if verify_point == 4 else 0)
    assert not list((work / "slots").glob("*.json"))

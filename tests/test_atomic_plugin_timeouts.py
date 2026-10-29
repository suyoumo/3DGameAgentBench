import asyncio
from types import SimpleNamespace

import pytest

from app.services.atomic_plugin_runtime import prepare_atomic_start
from app.services.progress_validation import BOOT, EVAL


class Context:
    metadata = {"binding_id": "host-frozen-binding"}
    package = {"plan": {"controls": [{
        "id": "stage", "changes": ["game.phase"], "boot_js": "nativeBoot",
        "prepare_js": "nativePrepare", "ready_js": "nativeReady", "observe_js": "nativeObserve",
        "resume_js": "nativeResume", "running_js": "nativeRunning", "stable_js": "nativeStable",
        "pointer_lock_selector": "canvas",
    }]}}

    def __init__(self, start="stage"):
        self.start = start

    def start_for_scenario(self, scenario):
        return self.start


class MockPage:
    """Native running may already be true while the resume Promise remains pending."""
    def __init__(self, *, hang=None, resume_error=None, pending_resume=False):
        self.hang = hang
        self.resume_error = resume_error
        self.pending_resume = pending_resume
        self.calls = []
        self.observations = 0
        self.clicked = False
        self.settled = False
        self.cancelled = []

    async def operation(self, stage, result):
        self.calls.append(stage)
        if stage == self.hang or (stage == "resume settlement" and self.pending_resume):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled.append(stage)
                raise
        return result

    async def evaluate(self, code, arg=None):
        if code == EVAL:
            if arg == "nativeStable":
                return await self.operation("stable state", True)
            assert arg == "nativeObserve"
            self.observations += 1
            stage = "before observation" if self.observations == 1 else "running observation"
            return await self.operation(stage, {"phase": self.observations})
        if "await run(c.prepare_js)" in code:
            return await self.operation("prepare and arrival", {"ready": True, "state": {"phase": 2}})
        if "document.createElement" in code:
            return await self.operation("resume button installation", None)
        if code == "({...window.__atomicPluginResumeResult})":
            return await self.operation("resume result", {"settled": self.settled, "error": self.resume_error})
        raise AssertionError((code, arg))

    async def wait_for_function(self, code, *, arg=None, timeout):
        assert timeout == 20
        if code == BOOT:
            return await self.operation("boot" if arg == "nativeBoot" else "running state", True)
        if "__atomicPluginResumeResult" in code:
            assert self.clicked
            await self.operation("resume settlement", True)
            self.settled = True
            return True
        assert "document.pointerLockElement" in code
        return await self.operation("pointer lock", True)

    def locator(self, selector):
        assert selector == "#arena-atomic-plugin-resume"
        return self

    async def click(self, *, timeout):
        assert timeout == 20
        await self.operation("resume click", None)
        self.clicked = True


def run(page, record, *, start="stage"):
    async def invoke():
        return await asyncio.wait_for(prepare_atomic_start(
            page, Context(start), SimpleNamespace(id="synthetic"), record, timeout_ms=20), 0.25)
    return asyncio.run(invoke())


@pytest.mark.parametrize("stage", [
    "boot", "before observation", "prepare and arrival", "resume button installation",
    "resume click", "resume settlement", "resume result", "running state", "pointer lock",
    "stable state", "running observation",
])
def test_every_async_prepare_resume_and_read_has_an_internal_host_timeout(stage):
    page, record = MockPage(hang=stage), {}
    with pytest.raises(TimeoutError, match=f"plugin {stage} exceeded 20 ms"):
        run(page, record)
    assert page.cancelled == [stage]
    assert record["status"] == "failed" and record["active_step"] == stage
    assert record["failure_origin"] == "plugin_preparation" and record["game_verdict"] is None
    assert "preparation_is_scoring_evidence" not in record


def test_pending_resume_is_refused_even_when_native_running_is_already_true():
    page, record = MockPage(pending_resume=True), {}
    with pytest.raises(TimeoutError, match="plugin resume settlement exceeded"):
        run(page, record)
    assert page.clicked and "running state" not in page.calls
    assert record["status"] == "failed" and record["game_verdict"] is None
    assert record.get("resume_settled") is not True


@pytest.mark.parametrize("error", ["native resume rejected", "synchronous native exception", ""])
def test_resume_rejection_never_advances_to_running_or_creates_a_game_verdict(error):
    page, record = MockPage(resume_error=error), {}
    with pytest.raises(ValueError, match="plugin resume failed:"):
        run(page, record)
    assert record["resume"]["error"] == error and record["resume_settled"] is True
    assert record["status"] == "failed" and record["game_verdict"] is None
    assert "running state" not in page.calls


def test_success_requires_real_click_and_settlement_before_running_and_observations():
    page, record = MockPage(), {}
    run(page, record)
    assert page.calls == ["boot", "before observation", "prepare and arrival",
                          "resume button installation", "resume click", "resume settlement",
                          "resume result", "running state", "pointer lock", "stable state", "running observation"]
    assert record["status"] == "prepared" and record["resume_settled"] is True
    assert record["resume"] == {"settled": True, "error": None}
    assert record["resume_input"] == "real browser button click"
    assert record["preparation_is_scoring_evidence"] is False and "active_step" not in record


def test_fresh_start_invokes_no_plugin_or_native_mutation():
    page, record = MockPage(), {}
    run(page, record, start=None)
    assert page.calls == [] and record == {"start": None, "invoked": False}

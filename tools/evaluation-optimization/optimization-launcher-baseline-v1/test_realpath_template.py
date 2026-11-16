"""REAL-PATH test template for the HardBench37 launcher baseline.

The offline suite (test_launch_template.py) proves the template's own logic;
this file proves the COMBINATION "template x frozen driver x import layout" -
the class of defect that killed duo v88, T092 v94/v95 and c6x8 v98 AFTER
their offline suites were green (audit Q3). Modeled directly on the two
precedents that ended that pattern:

  - preparation-minimax-t092-c10-1-v96-poincare/test_realpath_first_adaptive.py
    (the REAL frozen driver walks the launch-time layout into the first
    adaptive dispatch; the signature must clear the live guard),
  - preparation-minimax-t092-c10-1-v97-poincare/test_realpath_continuation.py
    (a refusal against the real driver is an executable negative proof).

Both tests run against the REAL frozen actor (actor-evidence-v61), the REAL
frozen v94 batch and the REAL v94/v97 materials. The probe aborts at the
dispatch boundary: zero real model calls, zero credential reads, all browser
traffic loopback-only.

Run with the frozen actor's dependency environment (the T092 v97 preparation
venv is known-good):

  ../preparation-minimax-t092-c10-1-v97-poincare/.venv/bin/python \
      -m pytest test_realpath_template.py -q

Slow (about a minute): the driver really captures the leading fixed
scenarios in a loopback-only browser before the first adaptive decision.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import socket
import stat as stat_module
import sys
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import launch_template as T  # noqa: E402

EXAMPLE_PROFILE = HERE / "profiles" / "t092-v97-example.json"
IMPORT_MANIFEST = (ROOT / "preparation-minimax-t092-c10-1-v97-poincare"
                   / "review-import-v97.json")
V94_ORIGIN = ROOT / "output-minimax-t092-c10-1-v94" / "T092" / "C10#1"
V95_MANIFEST = (ROOT / "preparation-minimax-t092-c10-1-v95-poincare"
                / "manifest-minimax-t092-c10-1-v95.json")
V95_REGISTRY = (ROOT / "preparation-minimax-t092-c10-1-v95-poincare"
                / "registry-minimax-t092-c10-1-v95.json")
V95_DEATH_RECEIPT = (ROOT / "output-minimax-t092-c10-1-v95" / "T092" / "C10#1"
                     / "validation-status.json")


class ProbeReached(BaseException):
    """Raised at the first adaptive dispatch boundary (BaseException so the
    driver's per-attempt Exception handlers cannot swallow it into retries)."""


@pytest.fixture(autouse=True)
def offline_and_write_sandbox(monkeypatch, tmp_path):
    monkeypatch.setattr(os, "environ", {
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
        "HOME": str(Path.home()),
        "JUDGE_API_KEY": "offline-probe-unused",
        "JUDGE_API_PROTOCOL": "anthropic",
        "JUDGE_REASONING_EFFORT": "high",
        "JUDGE_MAX_OUTPUT_TOKENS": "65536",
    })

    def no_network(*args, **kwargs):
        raise AssertionError("Offline test attempted real networking")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network, raising=False)
    real_write = T.write

    def sandboxed_write(path, value, *, exclusive=False):
        target = Path(path).resolve()
        allowed = (str(tmp_path.resolve()) + os.sep, str(HERE.resolve()) + os.sep)
        if not str(target).startswith(allowed):
            raise AssertionError(f"TEST POLLUTION BLOCKED: launch write outside "
                                 f"the sandbox: {target}")
        return real_write(path, value, exclusive=exclusive)

    monkeypatch.setattr(T, "write", sandboxed_write)
    yield


def materialize_review_import(work: Path):
    """The exact launch-time layout: the pinned v94 approved-review include
    set copied byte-identically into the fresh output parent (capture-side
    state stays excluded - the capture runs fresh)."""
    document = json.loads(IMPORT_MANIFEST.read_text())
    for name, digest in document["include"].items():
        source, target = V94_ORIGIN / name, work / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        os.chmod(target, stat_module.S_IMODE(source.stat().st_mode))
        assert T.sha(target) == digest, f"import copy drifted: {name}"
    return document


def loopback_browser():
    from playwright.async_api import Browser
    original_new_context = Browser.new_context

    async def local_context(browser, *args, **kwargs):
        context = await original_new_context(browser, *args, **kwargs)

        async def route(route):
            url = urlsplit(route.request.url)
            if url.hostname not in {"127.0.0.1", "localhost", "::1"}:
                await route.abort("blockedbyclient")
                return
            await route.continue_()

        await context.route("**/*", route)
        return context

    return patch.object(Browser, "new_context", local_context)


def test_real_driver_reaches_first_adaptive_dispatch(tmp_path):
    """The positive real path: the template profile (frozen v94 batch, v94
    review import, differentiated guard, send gate) must walk the REAL frozen
    driver to the first adaptive dispatch and the driver's actual signature
    must reserve cleanly under the LIVE template guard. This single test
    would have caught both the v94 blind guard and the v95 identity deadlock
    pre-launch."""
    profile = T.load_profile(EXAMPLE_PROFILE)
    output = tmp_path / "out"
    work = output / "T092" / "C10#1"
    materialize_review_import(work)
    driver, full, scene = T.load_runner()

    # The live guard, exactly as launch() constructs it - bounded to the
    # sandbox output root, claiming its exclusive latch inside the sandbox.
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    guard = T.Guard(profile, state_dir=state_dir, output_root=output)

    calls = []

    async def probe(work_dir, prompt, name, harness, timeout, **kwargs):
        signature = {"name": name, "harness": harness, "timeout": timeout,
                     "kwargs": sorted(kwargs), "work": str(work_dir)}
        calls.append(signature)
        if name.startswith("acquire-"):
            # THE REAL-PATH ASSERTION: the driver's actual adaptive signature
            # must reserve cleanly under the template's differentiated guard.
            guard.reserve_call(work_dir, name, harness, timeout, kwargs)
            raise ProbeReached(name)
        raise AssertionError(f"unexpected pre-acquire model call {name!r} "
                             f"(harness={harness}, timeout={timeout})")

    async def no_process(*args, **kwargs):
        raise AssertionError("start_model_process is forbidden in the offline probe")

    def no_prompt(*args, **kwargs):
        raise AssertionError("credential reading is forbidden in the offline probe")

    with patch.object(driver, "invoke_json", probe), \
            patch.object(scene, "invoke_json", probe), \
            patch.object(full, "invoke_json", probe), \
            patch.object(scene, "start_model_process", no_process), \
            patch.object(driver.getpass, "getpass", no_prompt), \
            loopback_browser():
        terminal = None
        try:
            asyncio.run(asyncio.wait_for(
                driver.run(T.root_path(profile["identity"]["manifest"]), output,
                           prebuilt_candidates=T.root_path(profile["identity"]["registry"])),
                timeout=600))
        except ProbeReached as reached:
            terminal = f"probe reached: {reached}"
        except BaseException as error:  # noqa: BLE001 - asserted below
            terminal = f"{type(error).__name__}: {error}"

    # 1) the run dispatched at least one adaptive decision (i.e. it cleared
    #    the frozen-parent identity check - the v95 failure - and imported
    #    review short-circuit - the v94 regression watch)
    assert calls, f"no model call was dispatched (terminal: {terminal})"
    acquires = [c for c in calls if c["name"].startswith("acquire-")]
    assert acquires, f"no acquire call reached (calls={calls}; terminal: {terminal})"
    first = calls[0]
    assert first["name"].startswith("acquire-"), (
        f"a non-adaptive call preceded the first acquire: {first}")
    assert not any(c["name"] == "review-1" for c in calls)
    assert not any(c["name"].startswith("build-") for c in calls)
    # 2) the real signature matches the differentiated guard contract
    assert first["harness"] == profile["policy"]["harness"]
    assert first["timeout"] == profile["parents"][0]["_acquire_timeout"] == 120
    assert any(k.startswith("data") for k in first["kwargs"]), (
        f"the adaptive dispatch must carry its data kwargs: {first['kwargs']}")
    # 3) the guard accepted it live
    assert guard.state["call_ledger"], "the guard ledger never recorded the acquire"
    assert all(row["name"].startswith("acquire-")
               for row in guard.state["call_ledger"])
    # 4) the capture really ran natively before the first adaptive decision
    screenshots = (list((work / "capture-runs").rglob("*.png"))
                   if (work / "capture-runs").exists() else [])
    assert screenshots, "no native capture evidence before the first adaptive dispatch"


def test_real_driver_refuses_the_rebuilt_batch_layout(tmp_path):
    """The N2 executable negative proof (the T092 v95 death, replayed): the
    REAL frozen driver over the SAME materialized import layout but dispatched
    with the REBUILT v95 manifest/registry must refuse pre-send with 'Frozen
    parent changed' - the exact error of the pinned v95 death receipt - and
    zero model calls. The template refuses this earlier (N2a/N2b + the
    three-way equality); this proves the refusal is grounded in what the
    driver itself enforces, not in template bookkeeping alone."""
    death = json.loads(V95_DEATH_RECEIPT.read_text())
    assert death["status"] == "PAUSED"
    assert "Frozen parent changed" in death["error"]

    profile = T.load_profile(EXAMPLE_PROFILE)
    output = tmp_path / "out"
    work = output / "T092" / "C10#1"
    materialize_review_import(work)
    driver, full, scene = T.load_runner()

    async def no_model(*args, **kwargs):
        raise AssertionError("no model call may happen: the refusal is pre-send")

    with patch.object(driver, "invoke_json", no_model), \
            patch.object(scene, "invoke_json", no_model), \
            patch.object(full, "invoke_json", no_model), \
            loopback_browser():
        terminal = None
        try:
            asyncio.run(asyncio.wait_for(
                driver.run(V95_MANIFEST, output, prebuilt_candidates=V95_REGISTRY),
                timeout=240))
        except BaseException as error:  # noqa: BLE001
            terminal = f"{type(error).__name__}: {error}"

    status_path = work / "validation-status.json"
    assert status_path.is_file(), (
        f"the driver must have PAUSED with a refusal (terminal: {terminal})")
    status = json.loads(status_path.read_text())
    assert status["status"] == "PAUSED"
    assert status["error_type"] == "IntegrityError"
    assert "Frozen parent changed" in status["error"], status["error"]

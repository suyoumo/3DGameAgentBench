"""Security contracts for registered authoring-adapter discovery."""

import asyncio
import os
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.config import AuthoringAdapterSpec
from app.schemas import AuthoringLaneSetupRequest
from app.services import authoring_adapters


def _spec(*, adapter_id="fixture", kind="built_in"):
    return AuthoringAdapterSpec(
        id=adapter_id,
        display_name="Fixture",
        kind=kind,
        binary=sys.executable,
        argv=(),
        prompt_transport="stdin",
        cwd_binding="workspace",
        environment_policy_id="fixture-policy",
        environment_allowlist=("PATH",),
        version_probe_argv=("--version",),
        generation_parameters={"temperature": {"min": 0.0, "max": 1.0, "step": 0.1}},
        capabilities={"network": False},
    )


class AuthoringAdapterTests(unittest.TestCase):
    def _probe_spec(self, payload: str):
        return replace(_spec(), version_probe_argv=("-c", payload))

    def _wait_for_file(self, path: Path, timeout: float = 1.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if path.exists():
                return
            time.sleep(0.02)
        self.fail(f"timed out waiting for {path.name}")

    def test_timed_probe_terminates_complete_descendant_tree(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary_root = Path(temporary_directory)
            heartbeat = temporary_root / "heartbeat.txt"
            started = temporary_root / "started.txt"
            stop = temporary_root / "stop.txt"
            child_payload = """from pathlib import Path
import sys
import time

heartbeat, started, stop = map(Path, sys.argv[1:])
started.write_text("started")
while not stop.exists():
    heartbeat.open("a").write("x")
    time.sleep(0.03)
"""
            payload = (
                "from pathlib import Path; import subprocess, sys, time; "
                "Path('probe-relative-sentinel.txt').write_text('sentinel'); "
                f"subprocess.Popen([sys.executable, '-c', {child_payload!r}, "
                f"{str(heartbeat)!r}, {str(started)!r}, {str(stop)!r}], "
                "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
                "time.sleep(30)"
            )
            spec = self._probe_spec(payload)
            sandbox = temporary_root / "sandbox"
            sentinel = Path.cwd() / "probe-relative-sentinel.txt"
            sentinel.unlink(missing_ok=True)
            try:
                with patch.object(authoring_adapters, "PROBE_TIMEOUT_SECONDS", 1), patch.object(
                    authoring_adapters,
                    "settings",
                    SimpleNamespace(sandbox_dir=sandbox),
                    create=True,
                ):
                    probe = asyncio.run(authoring_adapters.probe_authoring_adapter(spec))
                self.assertEqual(probe.reason, "version_probe_timeout")
                self._wait_for_file(started)
                self._wait_for_file(heartbeat)
                before = heartbeat.stat().st_size
                time.sleep(0.2)
                self.assertEqual(heartbeat.stat().st_size, before)
                self.assertFalse(sentinel.exists())
            finally:
                stop.touch()
                time.sleep(0.1)
                sentinel.unlink(missing_ok=True)

    def test_probe_relative_write_is_contained_in_owned_sandbox(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary_root = Path(temporary_directory)
            sandbox = temporary_root / "sandbox"
            relative_name = "probe-relative-sentinel.txt"
            repository_sentinel = Path.cwd() / relative_name
            repository_sentinel.unlink(missing_ok=True)
            spec = self._probe_spec(
                f"from pathlib import Path; Path({relative_name!r}).write_text('sentinel'); print('fixture 1.0')"
            )
            try:
                with patch.object(
                    authoring_adapters,
                    "settings",
                    SimpleNamespace(sandbox_dir=sandbox),
                    create=True,
                ):
                    probe = asyncio.run(authoring_adapters.probe_authoring_adapter(spec))
                self.assertTrue(probe.available)
                self.assertFalse(repository_sentinel.exists())
                self.assertFalse(any(temporary_root.rglob(relative_name)))
            finally:
                repository_sentinel.unlink(missing_ok=True)

    def test_concurrent_probes_own_disjoint_trees_and_directories(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            sandbox = Path(temporary_directory) / "sandbox"
            observed_cwds: list[Path] = []
            original_create = asyncio.create_subprocess_exec

            async def record_cwd(*args, **kwargs):
                observed_cwds.append(Path(kwargs["cwd"]).resolve())
                return await original_create(*args, **kwargs)

            async def run_concurrent():
                return await asyncio.gather(
                    authoring_adapters.probe_authoring_adapter(spec),
                    authoring_adapters.probe_authoring_adapter(spec),
                )

            spec = self._probe_spec("import time; time.sleep(0.05); print('fixture 1.0')")
            with patch.object(
                authoring_adapters,
                "settings",
                SimpleNamespace(sandbox_dir=sandbox),
                create=True,
            ), patch(
                "app.services.authoring_adapters.asyncio.create_subprocess_exec",
                new=record_cwd,
            ):
                first, second = asyncio.run(run_concurrent())
            self.assertTrue(first.available)
            self.assertTrue(second.available)
            self.assertEqual(len(observed_cwds), 2)
            self.assertNotEqual(*observed_cwds)
            self.assertTrue(all(path.is_relative_to(sandbox.resolve()) for path in observed_cwds))

    def test_registry_status_is_unique_current_and_versioned(self):
        first = _spec(adapter_id="one")
        second = _spec(adapter_id="two")
        with patch.object(authoring_adapters, "AUTHORING_ADAPTER_SPECS", (first, second)):
            self.assertEqual(
                [spec.id for spec in authoring_adapters.registered_authoring_adapters()],
                ["one", "two"],
            )
        with patch.object(authoring_adapters, "AUTHORING_ADAPTER_SPECS", (first, _spec(adapter_id="one"))):
            with self.assertRaisesRegex(ValueError, "duplicate"):
                authoring_adapters.registered_authoring_adapters()

        status = asyncio.run(authoring_adapters.authoring_adapter_status(first))
        self.assertTrue(status.available)
        self.assertTrue(status.version)
        self.assertTrue(status.eligible)

    def test_custom_requires_current_all_six_enforced_controls(self):
        spec = _spec(kind="custom")
        now = datetime.now(timezone.utc)
        controls = {control: "enforced" for control in authoring_adapters.ISOLATION_CONTROLS}
        report = authoring_adapters.IsolationCapabilityReport(
            reporter_id="fixture-runtime",
            policy_id="fixture-policy",
            observed_at=now,
            expires_at=now + timedelta(minutes=1),
            **controls,
        )
        self.assertTrue(authoring_adapters.custom_adapter_is_eligible(spec, report, now=now))
        for control in authoring_adapters.ISOLATION_CONTROLS:
            self.assertFalse(
                authoring_adapters.custom_adapter_is_eligible(
                    spec, replace(report, **{control: "unknown"}), now=now,
                )
            )
        self.assertFalse(authoring_adapters.custom_adapter_is_eligible(spec, None, now=now))
        self.assertFalse(authoring_adapters.custom_adapter_is_eligible(spec, report, now=now + timedelta(minutes=2)))

    def test_exec_probe_is_bounded_and_redacted(self):
        spec = _spec()
        secret = "fixture-secret-value"

        class Stream:
            async def read(self, size):
                return b"Python fixture 1.0\n" if size else b""

        class Process:
            returncode = 0
            stdout = Stream()
            stderr = Stream()

            async def wait(self):
                return 0

            def terminate(self):
                raise AssertionError("successful process must not be terminated")

            def kill(self):
                raise AssertionError("successful process must not be killed")

        async def create_subprocess_exec(binary, *argv, **kwargs):
            self.assertEqual((binary, *argv), (spec.binary, "--version"))
            self.assertEqual(kwargs["cwd"], str(authoring_adapters.AUTHORING_PROBE_CWD))
            self.assertEqual(set(kwargs["env"]), {"PATH"})
            self.assertEqual(kwargs["limit"], authoring_adapters.PROBE_OUTPUT_BYTES)
            return Process()

        with patch.dict(os.environ, {"PATH": secret}, clear=True), patch(
            "app.services.authoring_adapters.asyncio.create_subprocess_exec",
            new=create_subprocess_exec,
        ):
            probe = asyncio.run(authoring_adapters.probe_authoring_adapter(spec))
        self.assertTrue(probe.available)
        self.assertNotIn(secret, repr(probe))

    def test_status_response_and_setup_request_are_redacted_and_strict(self):
        with self.assertRaises(Exception):
            AuthoringLaneSetupRequest.model_validate({
                "base_revision": 1,
                "selections": [{"adapter_id": "fixture", "binary": "secret-cli"}],
            })
        status = authoring_adapters.AuthoringAdapterAvailability(
            _spec(), True, True, "fixture 1.0", None,
        )
        self.assertNotIn("secret", repr(status))

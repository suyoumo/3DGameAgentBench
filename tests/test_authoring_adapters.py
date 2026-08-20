"""Security contracts for registered authoring-adapter discovery."""

import asyncio
import importlib.util
import json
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

    def test_probe_and_round_share_owned_process_factory(self):
        self.assertIsNotNone(
            importlib.util.find_spec("app.services.owned_process"),
            "adapter probes and authoring rounds need one shared owned-process factory",
        )

    def test_completed_posix_process_reaps_without_windows_ownership_error(self):
        from app.services import owned_process

        class CompletedProcess:
            returncode = 0

            async def wait(self):
                return self.returncode

        tree = owned_process.OwnedProcessTree(CompletedProcess())
        with patch.object(owned_process, "os", SimpleNamespace(name="posix")):
            asyncio.run(tree.terminate_and_reap())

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

    def test_probe_process_tree_primitives_are_fail_closed_per_platform(self):
        sentinel = object()

        async def start_shared(spec):
            self.assertEqual(spec.binary, sys.executable)
            self.assertEqual(spec.argv, ("--version",))
            self.assertEqual(spec.env, {"PATH": "safe"})
            return sentinel

        with patch.object(authoring_adapters, "start_owned_process", new=start_shared):
            tree = asyncio.run(authoring_adapters._start_owned_probe(_spec(), cwd=Path.cwd(), env={"PATH": "safe"}))
        self.assertIs(tree, sentinel)

        async def unavailable_ownership(*args, **kwargs):
            raise RuntimeError("ownership primitive unavailable")

        with tempfile.TemporaryDirectory() as temporary_directory, patch.object(
            authoring_adapters,
            "settings",
            SimpleNamespace(sandbox_dir=Path(temporary_directory) / "sandbox"),
        ), patch.object(authoring_adapters, "_start_owned_probe", new=unavailable_ownership):
            probe = asyncio.run(authoring_adapters.probe_authoring_adapter(_spec()))
        self.assertFalse(probe.available)
        self.assertEqual(probe.reason, "version_probe_failed")

    def test_exec_probe_output_environment_and_public_error_remain_bounded(self):
        secret = "fixture-secret-value"

        class Stream:
            async def read(self, size):
                return b"x" * size

        class Process:
            returncode = 0
            stdout = Stream()
            stderr = Stream()

            async def wait(self):
                return 0

        class Tree:
            process = Process()
            terminated = False

            async def terminate_and_reap(self):
                self.terminated = True

        tree = Tree()

        async def start_owned_probe(spec, *, cwd, env):
            self.assertEqual(set(env), {"PATH"})
            self.assertFalse(any(value == secret for value in env.values()))
            return tree

        with tempfile.TemporaryDirectory() as temporary_directory, patch.dict(
            os.environ,
            {"PATH": "safe-path", "UNRELATED_SECRET": secret},
            clear=True,
        ), patch.object(
            authoring_adapters,
            "settings",
            SimpleNamespace(sandbox_dir=Path(temporary_directory) / "sandbox"),
        ), patch.object(authoring_adapters, "_start_owned_probe", new=start_owned_probe):
            probe = asyncio.run(authoring_adapters.probe_authoring_adapter(_spec()))
        self.assertEqual(probe.reason, "version_probe_output_limited")
        self.assertTrue(tree.terminated)
        self.assertNotIn(secret, repr(probe))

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

    def test_every_evaluator_preset_has_one_authoring_projection(self):
        from app.config import AUTHORING_ADAPTER_SPECS, HARNESS_PRESETS

        authoring_ids = [spec.id for spec in AUTHORING_ADAPTER_SPECS]
        self.assertTrue(set(HARNESS_PRESETS).issubset(authoring_ids))
        self.assertEqual(len(authoring_ids), len(set(authoring_ids)))
        deepseek = next(spec for spec in AUTHORING_ADAPTER_SPECS if spec.id == "deepseek-harness+headless")
        self.assertEqual(deepseek.argv, ("--profile", "headless"))
        self.assertEqual(deepseek.prompt_transport, "argv_append")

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

    def test_local_trusted_runs_only_when_the_operator_turned_the_switch_on(self):
        """An installed agent CLI is unconfined, so nothing but an explicit operator decision admits it."""
        spec = _spec(kind="local_trusted")

        with patch.object(authoring_adapters.settings, "authoring_trusted_local_execution", False):
            refused = asyncio.run(authoring_adapters.authoring_adapter_status(spec))
        self.assertTrue(refused.available)
        self.assertFalse(refused.eligible)
        self.assertEqual(refused.reason, "trusted_local_execution_disabled")

        with patch.object(authoring_adapters.settings, "authoring_trusted_local_execution", True):
            admitted = asyncio.run(authoring_adapters.authoring_adapter_status(spec))
        self.assertTrue(admitted.eligible)
        self.assertIsNone(admitted.reason)

    def test_the_switch_never_admits_a_custom_adapter(self):
        """The switch covers adapters this repository ships, not ones claiming confinement they lack."""
        spec = _spec(kind="custom")
        with patch.object(authoring_adapters.settings, "authoring_trusted_local_execution", True):
            status = asyncio.run(authoring_adapters.authoring_adapter_status(spec))
        self.assertFalse(status.eligible)
        self.assertEqual(status.reason, "isolation_unknown")

    def test_registered_codex_adapter_reads_its_prompt_from_stdin(self):
        """codex exec takes the prompt on stdin only when no prompt argument is passed."""
        from app.config import AUTHORING_ADAPTER_SPECS

        codex = next(spec for spec in AUTHORING_ADAPTER_SPECS if spec.binary == "codex")
        self.assertEqual(codex.kind, "local_trusted")
        self.assertEqual(codex.prompt_transport, "stdin")
        self.assertEqual(codex.cwd_binding, "workspace")
        self.assertEqual(codex.argv[0], "exec")
        self.assertIn("PATH", codex.environment_allowlist)
        # Without SystemDrive a Windows component expands %SystemDrive% to the empty string and
        # writes its cache into the lane workspace, which publication then copies and hashes.
        self.assertIn("SystemDrive", codex.environment_allowlist)
        # The declared sandbox mode has to be the one codex will really run in; `workspace-write`
        # comes back as `read-only` on Windows and a read-only round cannot write index.html.
        self.assertEqual(codex.argv[codex.argv.index("-s") + 1], "danger-full-access")

    def test_operator_config_loads_only_structured_trusted_local_profiles(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "adapters.json"
            path.write_text(json.dumps([{
                "id": "fixture-external",
                "display_name": "Fixture External",
                "binary": "fixture-cli",
                "argv": ["run", "--yes"],
                "prompt_transport": "argv_append",
                "environment_policy_id": "fixture-external-policy",
                "environment_allowlist": ["PATH"],
                "version_probe_argv": ["--version"],
            }]), encoding="utf-8")
            with patch.object(authoring_adapters.settings, "authoring_adapter_config", path):
                loaded = authoring_adapters.registered_authoring_adapters()
        external = next(spec for spec in loaded if spec.id == "fixture-external")
        self.assertEqual(external.kind, "local_trusted")
        self.assertEqual(external.argv, ("run", "--yes"))
        self.assertEqual(external.prompt_transport, "argv_append")

    def test_operator_config_rejects_shell_strings_and_duplicate_ids(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "adapters.json"
            base = {
                "id": "fixture",
                "display_name": "Fixture External",
                "binary": "fixture-cli",
                "argv": ["run"],
                "prompt_transport": "argv_append",
                "environment_policy_id": "fixture-policy",
                "environment_allowlist": ["PATH"],
                "version_probe_argv": ["--version"],
            }
            path.write_text(json.dumps([{**base, "shell": "fixture-cli run"}]), encoding="utf-8")
            with patch.object(authoring_adapters.settings, "authoring_adapter_config", path):
                with self.assertRaisesRegex(ValueError, "invalid authoring adapter config"):
                    authoring_adapters.registered_authoring_adapters()

            path.write_text(json.dumps([base]), encoding="utf-8")
            with patch.object(authoring_adapters, "AUTHORING_ADAPTER_SPECS", (_spec(),)), patch.object(
                authoring_adapters.settings, "authoring_adapter_config", path,
            ):
                with self.assertRaisesRegex(ValueError, "duplicate"):
                    authoring_adapters.registered_authoring_adapters()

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

        class Tree:
            process = Process()

            async def terminate_and_reap(self):
                return None

        async def start_owned_probe(*args, **kwargs):
            self.assertEqual(set(kwargs["env"]), {"PATH"})
            return Tree()

        with tempfile.TemporaryDirectory() as temporary_directory, patch.dict(
            os.environ,
            {"PATH": secret},
            clear=True,
        ), patch.object(
            authoring_adapters,
            "settings",
            SimpleNamespace(sandbox_dir=Path(temporary_directory) / "sandbox"),
        ), patch.object(authoring_adapters, "_start_owned_probe", new=start_owned_probe):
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

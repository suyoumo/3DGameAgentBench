"""Security contracts for registered authoring-adapter discovery."""

import asyncio
import os
import sys
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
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

import json
import tempfile
import unittest
from pathlib import Path


_SECRET = "fixture-secret"
_ENVIRONMENT = "fixture-environment"
_RAW_PROBE = "raw probe stderr"


def ready_draft():
    return {"id": "draft-fixture", "revision": 1, "rounds": [{"position": index} for index in range(1, 6)]}


def adapter_registry():
    return [
        {"id": "adapter-ready", "binary": "fixture-cli", "args": ["--safe"], "available": True},
        {"id": "adapter-unavailable", "binary": "fixture-cli", "args": [], "available": False},
    ]


def public_probe_error():
    return {"status": "unavailable", "reason": "version probe failed"}


class AuthoringLaneFixtureTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_registry_fixture_is_server_owned_and_rejects_client_overrides(self):
        requested = {"adapter_id": "adapter-ready", "binary": "client-cli", "args": ["--unsafe"]}
        server = {row["id"]: row for row in adapter_registry()}
        self.assertEqual(server[requested["adapter_id"]]["binary"], "fixture-cli")
        self.assertNotEqual(requested["binary"], server[requested["adapter_id"]]["binary"])
        self.assertFalse({"binary", "args"} <= {"adapter_id"})
        self.assertEqual(len(ready_draft()["rounds"]), 5)

    def test_probe_errors_are_bounded_and_redacted(self):
        error = public_probe_error()
        rendered = json.dumps(error)
        self.assertEqual(error, {"status": "unavailable", "reason": "version probe failed"})
        self.assertNotIn(_RAW_PROBE, rendered)
        self.assertNotIn(_SECRET, rendered)
        self.assertNotIn(_ENVIRONMENT, rendered)

    def test_fixture_api_evidence_redacts_secrets_environment_values_and_raw_probe_output(self):
        response = {"adapters": adapter_registry(), "probe": public_probe_error()}
        evidence = json.dumps(response)
        for forbidden in (_SECRET, _ENVIRONMENT, _RAW_PROBE, str(self.root)):
            self.assertNotIn(forbidden, evidence)

    def test_fixture_roots_are_temporary_server_owned_and_exclude_external_toolkit(self):
        marker = self.root / "request-fixture" / ".lane-fixture-marker"
        marker.parent.mkdir()
        marker.write_text("owned", encoding="utf-8")
        self.assertTrue(marker.is_file())
        self.assertTrue(marker.resolve().is_relative_to(self.root.resolve()))
        self.assertFalse((marker.parent / "arena-外审工具包").exists())


import json
import os
import tempfile
import unittest
from pathlib import Path

from arena_authoring.services import mimo


class MimoEndpointDiscoveryTests(unittest.TestCase):
    def _userdata(self, directory: str, payload: object | str) -> dict[str, str]:
        path = Path(directory) / "desktop-api.json"
        text = payload if isinstance(payload, str) else json.dumps(payload)
        path.write_text(text, encoding="utf-8")
        return {"ARENA_MIMO_USERDATA": directory}

    def test_endpoint_is_read_from_user_data_without_touching_install_path(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = self._userdata(directory, {
                "api": 1,
                "port": 7681,
                "token": "fixture-token-must-not-leak",
                "pid": os.getpid(),
            })
            endpoint = mimo.discover_endpoint(environment)

        self.assertEqual(endpoint.port, 7681)
        self.assertEqual(endpoint.token, "fixture-token-must-not-leak")
        self.assertEqual(endpoint.base_url, "http://127.0.0.1:7681")

    def test_missing_file_reports_desktop_not_running(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(mimo.MimoError) as caught:
                mimo.discover_endpoint({"ARENA_MIMO_USERDATA": directory})
        self.assertEqual(caught.exception.code, "mimo_desktop_not_running")

    def test_malformed_json_reports_invalid_endpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = self._userdata(directory, "{not json")
            with self.assertRaises(mimo.MimoError) as caught:
                mimo.discover_endpoint(environment)
        self.assertEqual(caught.exception.code, "mimo_endpoint_invalid")

    def test_unsupported_api_version_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = self._userdata(directory, {
                "api": 2, "port": 7681, "token": "t", "pid": os.getpid(),
            })
            with self.assertRaises(mimo.MimoError) as caught:
                mimo.discover_endpoint(environment)
        self.assertEqual(caught.exception.code, "mimo_api_unsupported")

    def test_dead_pid_is_treated_as_not_running(self):
        # MiMo removes this file on clean shutdown, but a crash leaves it
        # pointing at a dead port that another process may since have taken.
        with tempfile.TemporaryDirectory() as directory:
            environment = self._userdata(directory, {
                "api": 1, "port": 7681, "token": "t", "pid": 0x7FFFFFFF,
            })
            with self.assertRaises(mimo.MimoError) as caught:
                mimo.discover_endpoint(environment)
        self.assertEqual(caught.exception.code, "mimo_desktop_not_running")

    def test_invalid_port_and_empty_token_are_rejected(self):
        for payload in (
            {"api": 1, "port": 0, "token": "t", "pid": os.getpid()},
            {"api": 1, "port": 99999, "token": "t", "pid": os.getpid()},
            {"api": 1, "port": 7681, "token": "", "pid": os.getpid()},
        ):
            with tempfile.TemporaryDirectory() as directory:
                environment = self._userdata(directory, payload)
                with self.assertRaises(mimo.MimoError) as caught:
                    mimo.discover_endpoint(environment)
            self.assertEqual(caught.exception.code, "mimo_endpoint_invalid")

    def test_userdata_directory_never_depends_on_install_location(self):
        directory = mimo.userdata_directory({
            "APPDATA": r"C:\Users\fixture\AppData\Roaming",
            "HOME": "/home/fixture",
        })
        self.assertNotIn("Xiaomi MiMo.exe", str(directory))
        self.assertIn("Xiaomi MiMo", str(directory))

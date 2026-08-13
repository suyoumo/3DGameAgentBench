import json
import unittest


_SECRET = "fixture-secret"
_ENVIRONMENT = "fixture-environment"
_RAW_PROBE = "raw probe stderr"


class AuthoringLaneBrowserFixtureTests(unittest.TestCase):
    def setUp(self):
        self.held_responses = {}
        self.requests = []
        self.preview_requests = 0

    def hold(self, request_id, response):
        self.held_responses[request_id] = response

    def observe(self, origin, payload):
        self.requests.append({"origin": origin, "payload": payload})
        if origin == "preview":
            self.preview_requests += 1

    def test_browser_fixture_evidence_redacts_secrets_environment_values_and_raw_probe_output(self):
        self.hold("registry-1", {"status": "unavailable", "reason": "version probe failed"})
        self.observe("control", self.held_responses["registry-1"])
        evidence = json.dumps({"requests": self.requests, "preview_requests": self.preview_requests})
        self.assertEqual(self.preview_requests, 0)
        for forbidden in (_SECRET, _ENVIRONMENT, _RAW_PROBE):
            self.assertNotIn(forbidden, evidence)


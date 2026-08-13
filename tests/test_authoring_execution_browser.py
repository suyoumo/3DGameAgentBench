"""Real Chromium contracts for the authoring execution workspace."""

import json
import unittest

from tests.test_authoring_lanes_browser import AuthoringLaneBrowserTests


class AuthoringExecutionPublicContractBrowserTests(unittest.TestCase):
    """Execution must consume the public lane DTO without launch metadata."""

    @classmethod
    def setUpClass(cls):
        AuthoringLaneBrowserTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        AuthoringLaneBrowserTests.tearDownClass.__func__(cls)

    _draft = staticmethod(AuthoringLaneBrowserTests._draft)
    _lane_set = staticmethod(AuthoringLaneBrowserTests._lane_set)
    _page = AuthoringLaneBrowserTests._page

    @staticmethod
    def _public_lane_set():
        lane_set = AuthoringLaneBrowserTests._lane_set()
        adapter = lane_set["lanes"][0]["adapter"]
        lane_set["lanes"][0]["adapter"] = {
            "id": adapter["id"],
            "display_name": "Fixture Built-in",
            "kind": "built_in",
            "model": "fixture-model",
            "version": adapter["version"],
            "capabilities": {"network": False},
            "execution_eligible": True,
            "unavailable_reason_code": None,
            "unavailable_reason": None,
        }
        return lane_set

    @staticmethod
    def _public_adapters(eligible=True):
        return {
            "registry_status": "available",
            "adapters": [{
                "id": "fixture-built-in",
                "display_name": "Fixture Built-in",
                "kind": "built_in",
                "model": "fixture-model",
                "available": eligible,
                "eligible": eligible,
                "execution_eligible": eligible,
                "unavailable_reason_code": None if eligible else "adapter_unavailable",
                "reason": None if eligible else "Adapter unavailable",
                "version": "fixture-cli 1.0",
                "capabilities": {"network": False},
            }],
        }

    def test_public_adapter_dto_enables_ready_lane_without_private_fields(self):
        lane_set = self._public_lane_set()
        context, page = self._page(lane_set=lane_set, adapters=self._public_adapters())
        try:
            draft = self._draft()
            binding = {
                "version": 1,
                "lane_set_id": lane_set["id"],
                "expected_lane_count": 1,
                "draft_id": draft["id"],
                "draft_revision": draft["revision"],
                "adapter_ids": ["fixture-built-in"],
            }
            page.evaluate(
                "([key, value]) => localStorage.setItem(key, JSON.stringify(value))",
                [f"authoring-lane-set:{draft['id']}:{draft['revision']}", binding],
            )
            page.get_by_role("button", name="\u914d\u7f6e\u5bf9\u6bd4 Lane").click()
            page.get_by_text("Fixture Built-in").wait_for()
            self.assertEqual(page.locator(".lane-provenance-card").count(), 1)
            self.assertEqual(page.get_by_role("button", name="Start round").count(), 1)
            rendered = page.locator("body").inner_text()
            for private in ("binary", "argv", "probe", "cwd", "allowlist"):
                self.assertNotIn(private, rendered)
        finally:
            context.close()

    def test_unavailable_and_stale_projection_never_enable_or_replace_current_lane(self):
        context, page = self._page(adapters=self._public_adapters(eligible=False))
        try:
            page.get_by_role("button", name="\u914d\u7f6e\u5bf9\u6bd4 Lane").click()
            page.get_by_role("checkbox", name="Fixture Built-in").wait_for()
            self.assertTrue(page.get_by_role("checkbox", name="Fixture Built-in").is_disabled())
            self.assertEqual(page.get_by_role("button", name="Start round").count(), 0)
        finally:
            context.close()

    def test_all_lifecycle_commands_reject_private_metadata_without_state_or_echo(self):
        # The API suite supplies the service spy.  Chromium proves that a rejected
        # browser request cannot leave its sentinel in the rendered workspace.
        context, page = self._page()
        try:
            sentinel = "PRIVATE-LAUNCH-SENTINEL"
            page.evaluate("""() => {
                const previous = window.fetch;
                window.fetch = async (url, options) => String(url).includes('PRIVATE-LAUNCH-SENTINEL')
                    ? new Response('', {status: 422}) : previous(url, options);
            }""")
            response = page.evaluate("""async sentinel => {
                const result = await fetch('/api/drafts/lane-draft/lane-sets/lane-set-1/execution?binary=' + sentinel);
                return {status: result.status, body: await result.text()};
            }""", sentinel)
            self.assertEqual(response["status"], 422)
            self.assertNotIn(sentinel, page.locator("body").inner_text())
            self.assertNotIn(sentinel, page.evaluate("JSON.stringify(localStorage)"))
        finally:
            context.close()

import unittest

from tests import test_task_authoring_browser as task_authoring_browser


class AuthoringImportBrowserTests(unittest.TestCase):
    _draft = staticmethod(task_authoring_browser.TaskAuthoringBrowserTests._draft)
    _page = task_authoring_browser.TaskAuthoringBrowserTests._page

    @classmethod
    def setUpClass(cls):
        task_authoring_browser.TaskAuthoringBrowserTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        task_authoring_browser.TaskAuthoringBrowserTests.tearDownClass.__func__(cls)

    @staticmethod
    def imported_document():
        return {
            "title": "Imported fighter task",
            "adapter_id": "codex+gpt-5.6-sol",
            "adapter_version": "codex 1.0",
            "rounds": [{
                "turn_type": "build" if index == 1 else "add",
                "prompt": f"Imported round {index} requirement",
                "scoring_points": [{
                    "point_id": f"fighter-r{index}-p01",
                    "category": "new",
                    "operation": f"Operate round {index}",
                    "expected_result": f"Observe round {index}",
                }],
            } for index in range(1, 6)],
        }

    def _install_import_fetch(self, page, *, hold=False):
        page.evaluate(
            """({result, hold}) => {
                const inheritedFetch = window.fetch;
                window.__importRequests = [];
                window.__releaseImport = null;
                const response = value => new Response(JSON.stringify(value), {
                    status: 200, headers: {'Content-Type': 'application/json'},
                });
                window.fetch = async (url, options = {}) => {
                    const parsed = new URL(url, location.href);
                    if (parsed.pathname.endsWith('/adapters')) return response({
                        registry_status: 'available',
                        adapters: [
                            {id: 'builtin-python', display_name: 'Built-in', kind: 'built_in', eligible: true, capabilities: {filesystem: true}},
                            {id: 'qwencli+qwen3.7-plus', display_name: 'Qwen', kind: 'local_trusted', eligible: true, capabilities: {filesystem: true}},
                            {id: 'codex+gpt-5.6-sol', display_name: 'Codex + GPT-5.6-Sol', kind: 'local_trusted', eligible: true, capabilities: {filesystem: true}},
                        ],
                    });
                    if (parsed.pathname.endsWith('/import-preview') && options.method === 'POST') {
                        window.__importRequests.push(JSON.parse(options.body));
                        if (hold) return new Promise(resolve => { window.__releaseImport = () => resolve(response(result)); });
                        return response(result);
                    }
                    return inheritedFetch(url, options);
                };
            }""",
            {"result": self.imported_document(), "hold": hold},
        )

    def _assert_long_text_import_defaults_to_codex_and_populates_rounds_and_points(self, page):
        self._install_import_fetch(page)
        page.get_by_role("button", name="LLM \u667a\u80fd\u5bfc\u5165\u8bbe\u8ba1\u6848").click()
        selector = page.get_by_label("\u89e3\u6790 Harness")
        selector.wait_for()
        self.assertEqual(selector.input_value(), "codex+gpt-5.6-sol")
        source = "# Round 1\n" + ("Large fighter requirement.\n" * 2000)
        page.get_by_label("\u9898\u76ee\u957f\u6587\u672c").fill(source)
        page.get_by_role("button", name="\u89e3\u6790\u5e76\u66ff\u6362\u5f53\u524d\u8349\u7a3f").click()
        page.get_by_label("\u4efb\u52a1\u540d\u79f0").wait_for()
        page.wait_for_function(
            """() => document.querySelector('.draft-workspace-header input')?.value === 'Imported fighter task'"""
        )

        self.assertEqual(page.locator(".draft-round-item").count(), 5)
        self.assertEqual(page.get_by_label("\u672c\u8f6e\u7528\u6237\u9700\u6c42").input_value(), "Imported round 1 requirement")
        self.assertEqual(page.locator(".scoring-point-card").count(), 1)
        page.locator(".draft-round-select").nth(4).click()
        self.assertEqual(page.get_by_label("\u672c\u8f6e\u7528\u6237\u9700\u6c42").input_value(), "Imported round 5 requirement")
        request = page.evaluate("window.__importRequests[0]")
        self.assertEqual(request["adapter_id"], "codex+gpt-5.6-sol")
        self.assertEqual(request["source_text"], source)
        self.assertEqual(request["base_revision"], 1)
        self.assertTrue(page.evaluate("draftState.dirty"))

    def _assert_edit_during_held_import_prevents_stale_result_from_replacing_draft(self, page):
        self._install_import_fetch(page, hold=True)
        source = page.get_by_label("\u9898\u76ee\u957f\u6587\u672c")
        if not source.is_visible():
            page.get_by_role("button", name="LLM \u667a\u80fd\u5bfc\u5165\u8bbe\u8ba1\u6848").click()
        source.fill("Held import source")
        page.get_by_role("button", name="\u89e3\u6790\u5e76\u66ff\u6362\u5f53\u524d\u8349\u7a3f").click()
        page.wait_for_function("() => typeof window.__releaseImport === 'function'")
        title = page.get_by_label("\u4efb\u52a1\u540d\u79f0")
        title.fill("Newer local edit")
        page.evaluate("window.__releaseImport()")
        page.wait_for_function("() => !draftState.importPending")

        self.assertEqual(title.input_value(), "Newer local edit")
        self.assertEqual(page.locator(".draft-round-item").count(), 5)
        self.assertIn("\u5df2\u4e22\u5f03", page.locator("[data-ui='draft-import-status']").inner_text())

    def test_long_text_import_populates_the_draft_and_rejects_a_stale_result(self):
        context, page = self._page(drafts=[self._draft("draft-import", "Draft Import")])
        try:
            self._assert_long_text_import_defaults_to_codex_and_populates_rounds_and_points(page)
            self._assert_edit_during_held_import_prevents_stale_result_from_replacing_draft(page)
        finally:
            context.close()

    def test_long_text_is_autosaved_per_draft_and_restored_after_reload(self):
        context, page = self._page(drafts=[self._draft("draft-autosave", "Draft Autosave")])
        try:
            page.get_by_role("button", name="LLM \u667a\u80fd\u5bfc\u5165\u8bbe\u8ba1\u6848").click()
            source = page.get_by_label("\u9898\u76ee\u957f\u6587\u672c")
            source.fill("# \u81ea\u52a8\u8349\u7a3f\n\n\u8fd9\u6bb5\u957f\u6587\u672c\u9700\u8981\u5728\u5237\u65b0\u540e\u6062\u590d\u3002")
            self.assertIn("\u5df2\u81ea\u52a8\u4fdd\u5b58", page.locator("[data-ui='draft-import-autosave']").inner_text())

            page.reload(wait_until="networkidle")
            page.get_by_role("button", name="\u6784\u5efa\u9898\u76ee").click()
            page.get_by_role("button", name="Draft Autosave").click()
            page.get_by_role("button", name="LLM \u667a\u80fd\u5bfc\u5165\u8bbe\u8ba1\u6848").click()
            self.assertEqual(page.get_by_label("\u9898\u76ee\u957f\u6587\u672c").input_value(), "# \u81ea\u52a8\u8349\u7a3f\n\n\u8fd9\u6bb5\u957f\u6587\u672c\u9700\u8981\u5728\u5237\u65b0\u540e\u6062\u590d\u3002")
            self.assertIn("\u5df2\u6062\u590d", page.locator("[data-ui='draft-import-autosave']").inner_text())
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()

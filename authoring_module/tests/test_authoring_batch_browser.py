import unittest

from tests import test_task_authoring_browser as task_authoring_browser


class AuthoringBatchBrowserTests(unittest.TestCase):
    _draft = staticmethod(task_authoring_browser.TaskAuthoringBrowserTests._draft)
    _page = task_authoring_browser.TaskAuthoringBrowserTests._page

    @classmethod
    def setUpClass(cls):
        task_authoring_browser.TaskAuthoringBrowserTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        task_authoring_browser.TaskAuthoringBrowserTests.tearDownClass.__func__(cls)

    def test_folder_picker_fills_path_and_scans(self):
        context, page = self._page(drafts=[self._draft("draft-picker", "Draft Picker")], open_first=False)
        try:
            page.evaluate("""() => {
                const inheritedFetch = window.fetch;
                const response = value => new Response(JSON.stringify(value), {
                    status: 200, headers: {'Content-Type': 'application/json'},
                });
                window.__folderPickerRequests = [];
                window.fetch = async (url, options = {}) => {
                    const parsed = new URL(url, location.href);
                    if (parsed.pathname === '/api/drafts/batch/adapters') return response({
                        registry_status: 'available', adapters: [{
                            id: 'codex+gpt-5.6-sol', display_name: 'Codex + GPT-5.6-Sol',
                            kind: 'local_trusted', checked: true, available: true, eligible: true,
                            execution_eligible: true, unavailable_reason_code: null, reason: null,
                            version: '1.0', capabilities: {filesystem: true, network: true},
                            setup: {harness_label: 'Codex', install_commands: [], configuration_steps: [], verification_commands: [], notes: []},
                        }],
                    });
                    if (parsed.pathname === '/api/drafts/folder-picker') {
                        window.__folderPickerRequests.push(JSON.parse(options.body));
                        return response({path: 'C:\\\\picked-prompts'});
                    }
                    if (parsed.pathname === '/api/drafts/batch/scan') return response({
                        root_path: 'C:\\\\picked-prompts', collection_key: 'c'.repeat(64),
                        game_count: 1, round_count: 5,
                        games: [{game_key: 'alpha', source_fingerprint: 'a'.repeat(64), round_count: 5,
                            prompt_files: [], context_files: [], payload_file_count: 0, payload_bytes: 0,
                            warnings: [], source_id: null, draft_id: null}],
                    });
                    return inheritedFetch(url, options);
                };
            }""")

            page.locator("[data-ui='authoring-batch'] > .authoring-batch-toggle").click()
            page.locator("[data-ui='authoring-batch-folder-picker']").click()
            page.locator(".authoring-batch-games").wait_for()

            self.assertEqual(
                page.locator(".authoring-batch-source-row input[type='text']").input_value(),
                "C:\\picked-prompts",
            )
            self.assertTrue(page.locator(".authoring-batch-harnesses input[type='checkbox']").is_checked())
            self.assertIn("1 Harness", page.locator(".authoring-batch-launch-row button.primary").inner_text())
            self.assertEqual(page.evaluate("window.__folderPickerRequests"), [{"initial_path": None}])
        finally:
            context.close()

    def test_batch_panel_scans_selects_gemini_and_renders_matrix_progress(self):
        context, page = self._page(drafts=[self._draft("draft-batch", "Draft Batch")], open_first=False)
        try:
            page.evaluate("""() => {
                const inheritedFetch = window.fetch;
                const response = (value, status = 200) => new Response(JSON.stringify(value), {
                    status, headers: {'Content-Type': 'application/json'},
                });
                const adapter = (id, name, eligible = true) => ({
                    id, display_name: name, kind: 'local_trusted', checked: true,
                    available: eligible, eligible, execution_eligible: eligible,
                    unavailable_reason_code: eligible ? null : 'version_probe_failed',
                    reason: eligible ? null : 'version_probe_failed',
                    version: eligible ? `${id} 1.0` : null,
                    capabilities: {filesystem: true, network: true},
                    setup: {harness_label: name, install_commands: [], configuration_steps: [], verification_commands: [], notes: []},
                });
                window.__batchRequests = [];
                window.__batch = {
                    id: 'batch-fixture', source_root: 'C:\\\\prompts', parser_adapter_id: 'codex+gpt-5.6-sol',
                    target_adapter_ids: ['geminicli+default'], concurrency: 2, status: 'queued',
                    cancel_requested: false, error_code: null, created_at: '2026-08-24T00:00:00Z',
                    started_at: null, finished_at: null,
                    terminal_log: ['$ arena-batch batch-fi', '[BATCH] status=queued targets=2 concurrency=2'],
                    recovery_steps: [],
                    targets: [
                        {id: 't1', game_key: 'alpha', source_fingerprint: 'a'.repeat(64), adapter_id: 'geminicli+default', status: 'queued', draft_id: null, lane_set_id: null, lane_id: null, current_round: 0, total_rounds: 5, error_code: null, started_at: null, finished_at: null},
                        {id: 't2', game_key: 'beta', source_fingerprint: 'b'.repeat(64), adapter_id: 'geminicli+default', status: 'queued', draft_id: null, lane_set_id: null, lane_id: null, current_round: 0, total_rounds: 5, error_code: null, started_at: null, finished_at: null},
                    ],
                };
                window.fetch = async (url, options = {}) => {
                    const parsed = new URL(url, location.href);
                    if (parsed.pathname === '/api/drafts/batch/adapters') return response({
                        registry_status: 'available',
                        adapters: [
                            adapter('codex+gpt-5.6-sol', 'Codex + GPT-5.6-Sol'),
                            adapter('geminicli+default', 'Gemini CLI + Default Model'),
                        ],
                    });
                    if (parsed.pathname === '/api/drafts/batch/scan') return response({
                        root_path: 'C:\\\\prompts', collection_key: 'c'.repeat(64), game_count: 2, round_count: 10,
                        games: [
                            {game_key: 'alpha', source_fingerprint: 'a'.repeat(64), round_count: 5, prompt_files: [], context_files: [], payload_file_count: 1, payload_bytes: 10, warnings: [], source_id: null, draft_id: null},
                            {game_key: 'beta', source_fingerprint: 'b'.repeat(64), round_count: 5, prompt_files: [], context_files: [], payload_file_count: 0, payload_bytes: 0, warnings: [], source_id: null, draft_id: null},
                        ],
                    });
                    if (parsed.pathname === '/api/drafts/batches' && options.method === 'POST') {
                        window.__batchRequests.push(JSON.parse(options.body));
                        return response(window.__batch, 201);
                    }
                    if (parsed.pathname === '/api/drafts/batches/batch-fixture') return response(window.__batch);
                    return inheritedFetch(url, options);
                };
            }""")

            page.get_by_role("button", name="批量导入与构建", exact=False).click()
            page.get_by_label("Prompt 根目录").fill("C:\\prompts")
            page.get_by_role("button", name="扫描目录").click()
            page.get_by_text("识别到 2 个游戏、10 轮", exact=False).wait_for()

            self.assertEqual(page.get_by_label("结构解析 Harness").input_value(), "codex+gpt-5.6-sol")
            gemini = page.locator(".authoring-batch-harnesses label", has_text="Gemini CLI + Default Model").locator("input")
            self.assertTrue(gemini.is_checked())
            page.locator("[data-ui='authoring-batch-concurrency']").fill("8")
            through_round = page.locator("[data-ui='authoring-batch-through-round']")
            self.assertIn("运行至轮次", through_round.locator("xpath=..").inner_text())
            self.assertEqual(through_round.input_value(), "")
            through_round.fill("3")
            page.get_by_role("button", name="开始批量构建", exact=False).click()
            page.locator("[data-ui='authoring-batch-progress']").wait_for()

            request = page.evaluate("window.__batchRequests[0]")
            self.assertEqual(request["root_path"], "C:\\prompts")
            self.assertEqual(request["parser_adapter_id"], "codex+gpt-5.6-sol")
            self.assertEqual(request["target_adapter_ids"], ["geminicli+default"])
            self.assertEqual(set(request["game_keys"]), {"alpha", "beta"})
            self.assertEqual(request["concurrency"], 8)
            self.assertEqual(request["through_round"], 3)
            self.assertEqual(page.locator("[data-ui='authoring-batch-progress'] tbody tr").count(), 2)
            self.assertIn("0/5", page.locator("[data-ui='authoring-batch-progress']").inner_text())
            self.assertIn("status=queued", page.locator("[data-ui='authoring-batch-terminal']").inner_text())
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()

import json
import io
import zipfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright


STATIC_ROOT = Path(__file__).resolve().parents[1] / "app" / "static"


class _StaticHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        if self.path.endswith("/export/version-1/download"):
            payload = io.BytesIO()
            with zipfile.ZipFile(payload, "w") as archive:
                archive.writestr("manifest.json", "{\"verified\":true}")
            body = payload.getvalue()
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", "attachment; filename=author-kit-version-1.zip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()


class AuthoringExportWorkspaceTracerTests(unittest.TestCase):
    """Real-Chromium author-kit path inside the initialized authoring workspace."""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            lambda *args: _StaticHandler(*args, directory=STATIC_ROOT),
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.origin = f"http://127.0.0.1:{cls.server.server_port}"
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()
        cls.server.server_close()

    @staticmethod
    def _version(state="frozen"):
        return {
            "id": "version-1", "draft_id": "export-draft", "lane_set_id": "export-set",
            "draft_revision": 7, "source_fingerprint_sha256": "f" * 64,
            "selected_lane_ids": ["lane-1"], "state": state, "state_generation": 1,
            "frozen_source": {"task": {"title": "Export task", "rounds": [{"position": 1, "prompt": "Build a scene", "scoring_points": []}]}, "lanes": [{"id": "lane-1", "ordinal": 1, "adapter_id": "safe-adapter", "adapter_version": "1.0", "checkpoints": [{"id": "checkpoint-1", "round_position": 1, "manifest_sha256": "m" * 64, "artifact_sha256": "a" * 64}]}]},
        }

    def _page(self):
        context = self.browser.new_context(accept_downloads=True, viewport={"width": 1280, "height": 800})
        page = context.new_page()
        page.add_init_script("""(() => {
            const response = (value, status = 200) => new Response(JSON.stringify(value), {status, headers: {'Content-Type': 'application/json'}});
            const draft = {id: 'export-draft', title: 'Export task', revision: 7, rounds: [{id: 'round-1', position: 1, prompt: 'Build a scene', scoring_points: [{id: 'point-1', point_id: 'P-1', category: 'new', operation: 'build', expected_result: 'scene visible'}]}]};
            const version = {id: 'version-1', draft_id: 'export-draft', lane_set_id: 'export-set', draft_revision: 7, source_fingerprint_sha256: 'f'.repeat(64), selected_lane_ids: ['lane-1'], state: 'frozen', state_generation: 1, frozen_source: {task: {title: 'Export task', rounds: [{position: 1, prompt: 'Build a scene', scoring_points: []}]}, lanes: [{id: 'lane-1', ordinal: 1, adapter_id: 'safe-adapter', adapter_version: '1.0', checkpoints: [{id: 'checkpoint-1', round_position: 1, manifest_sha256: 'm'.repeat(64), artifact_sha256: 'a'.repeat(64)}]}]}};
            window.__exportRequests = [];
            window.fetch = async (url, options = {}) => {
                const path = new URL(url, location.href).pathname;
                window.__exportRequests.push({path, method: options.method || 'GET', body: options.body || null});
                if (path === '/api/runtime-config') return response({});
                if (path.endsWith('/export/preflight')) return response({state: 'ready_to_freeze', source_fingerprint_sha256: 'f'.repeat(64), blockers: [], warnings: []});
                if (path.endsWith('/export/freeze')) return response(version, 201);
                if (path.endsWith('/export/version-1/build')) return response({...version, state: 'ready', state_generation: 2, archive_sha256: 'z'.repeat(64), archive_size_bytes: 123, manifest_sha256: 'q'.repeat(64), download_name: 'author-kit-version-1.zip'});
                return response(draft);
            };
        })()""")
        page.goto(self.origin, wait_until="networkidle")
        page.evaluate("""() => {
            draftState.active = {id: 'export-draft', title: 'Export task', revision: 7, rounds: [{id: 'round-1', position: 1, prompt: 'Build a scene', scoring_points: [{id: 'point-1', point_id: 'P-1', category: 'new', operation: 'build', expected_result: 'scene visible'}]}]};
            draftState.laneMode = true; draftState.laneTargetId = 'export-draft'; draftState.laneSequence += 1;
            draftState.laneSet = {id: 'export-set', draft_id: 'export-draft', draft_revision: 7, expected_lane_count: 1, initialization_state: 'ready', frozen_snapshot: {id: 'export-draft', revision: 7, title: 'Export task', rounds: []}, lanes: [{id: 'lane-1', ordinal: 1, label: 'Lane 1', created_at: '2026-08-14T00:00:00Z', adapter: {id: 'safe-adapter', display_name: 'Safe Adapter', version: '1.0', execution_eligible: true}, namespaces: {workspace: 'PRIVATE_WORKSPACE_SENTINEL', state: 'PRIVATE_STATE_SENTINEL', log: 'PRIVATE_LOG_SENTINEL', checkpoint: 'PRIVATE_CHECKPOINT_SENTINEL'}}]};
            draftState.laneBinding = {version: 1, expected_lane_count: 1, adapter_ids: ['safe-adapter'], draft_id: 'export-draft', draft_revision: 7, lane_set_id: 'export-set'};
            draftState.laneExecution = {draft_id: 'export-draft', draft_revision: 7, lane_set_id: 'export-set', lanes: [{lane_id: 'lane-1', status: 'succeeded', next_round_position: 2, attempts: [], checkpoints: [{id: 'checkpoint-1', round_position: 1, publish_state: 'ready', manifest_sha256: 'm'.repeat(64), artifact_sha256: 'a'.repeat(64)}]}]};
            document.getElementById('longhorizon-section').classList.remove('hidden');
            renderLaneWorkspace();
        }""")
        return context, page

    def test_one_lane_preflight_freeze_build_and_download_stays_in_workspace(self):
        context, page = self._page()
        try:
            workspace = page.locator("[data-ui='authoring-export-workspace']")
            self.assertEqual(workspace.count(), 1)
            self.assertEqual(page.locator(".nav-btn").filter(has_text="Export").count(), 0)
            self.assertNotIn("PRIVATE_WORKSPACE_SENTINEL", workspace.inner_text())
            workspace.locator("label.export-lane-card").click()
            workspace.get_by_role("button", name="检查导出条件").click()
            workspace.get_by_text("ready_to_freeze").wait_for()
            workspace.get_by_role("button", name="冻结为不可变版本").click()
            workspace.locator("[data-ui='export-version'] .export-identity").wait_for()
            workspace.get_by_role("button", name="构建 Author-Kit ZIP").click()
            workspace.get_by_role("link", name="下载已验证的 Author-Kit ZIP").wait_for()
            self.assertEqual(workspace.get_by_role("link", name="下载已验证的 Author-Kit ZIP").count(), 1)
            with page.expect_download() as download_info:
                workspace.get_by_role("link", name="下载已验证的 Author-Kit ZIP").click()
            download = download_info.value
            self.assertEqual(download.suggested_filename, "author-kit-version-1.zip")
            with zipfile.ZipFile(download.path()) as archive:
                self.assertEqual(archive.namelist(), ["manifest.json"])
            self.assertEqual([request["path"] for request in page.evaluate("window.__exportRequests") if "/export/" in request["path"]], [
                "/api/drafts/export-draft/lane-sets/export-set/export/preflight",
                "/api/drafts/export-draft/lane-sets/export-set/export/freeze",
                "/api/drafts/export-draft/lane-sets/export-set/export/version-1/build",
            ])
        finally:
            context.close()

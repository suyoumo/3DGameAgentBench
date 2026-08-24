import ast
import hashlib
import json
import io
import zipfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright


STATIC_ROOT = Path(__file__).resolve().parents[1] / "app" / "static"

UI5_ROW_COUNT = 30

UI5_STATE_MATRIX = (
    {"id": "UI5-01", "fixture": {"lanes": 1, "complete": False}, "actions": ["render"], "observable": "export-empty-entry", "expectation": "还没有可导出的演示 Lane", "negative": {"lanes": 1}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-02", "fixture": {"lanes": 2}, "actions": ["render"], "observable": "safe-provenance", "expectation": "Lane 1,Lane 2", "negative": {"lanes": 2, "leak": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-03", "fixture": {"lanes": 1, "selected": 1}, "actions": ["render", "validate"], "observable": "validated-selection", "expectation": "lane-1", "negative": {"lanes": 1, "selected": 1, "path_lane": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-04", "fixture": {"lanes": 2, "selected": 2}, "actions": ["render", "validate"], "observable": "validated-selection", "expectation": "lane-1,lane-2", "negative": {"lanes": 2, "selected": 2, "duplicate": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-05", "fixture": {"lanes": 2, "selected": 2}, "actions": ["render", "select-third"], "observable": "selection-cap", "expectation": "最多选择 2 个演示 Lane。", "negative": {"lanes": 2, "selected": 1}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-06", "fixture": {"lanes": 1, "blocked": "checkpoint_not_ready"}, "actions": ["render"], "observable": "blocked-candidate", "expectation": "return_to_execution", "negative": {"lanes": 1}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-07", "fixture": {"lanes": 1, "blocked": "review_unsaved"}, "actions": ["render"], "observable": "blocked-candidate", "expectation": "return_to_review", "negative": {"lanes": 1, "blocked": "checkpoint_not_ready"}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-08", "fixture": {"lanes": 1, "selected": 1, "untested_warning": True}, "actions": ["render", "validate"], "observable": "untested-warning", "expectation": "已保存的 untested 会随版本保留，但需要作者留意；它不会阻止冻结。", "negative": {"lanes": 1, "selected": 1, "untested_blocker": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-09", "fixture": {"lanes": 1, "selected": 1, "hold_preflight": True}, "actions": ["render", "validate-held"], "observable": "validating", "expectation": "正在核对已冻结的来源、Checkpoint 和人工复核…", "negative": {"lanes": 1, "selected": 1}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-10", "fixture": {"lanes": 1, "selected": 1, "preflight_blockers": True}, "actions": ["render", "validate"], "observable": "grouped-findings", "expectation": "round,checkpoint,scoring_point,final_regression", "negative": {"lanes": 1, "selected": 1}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-11", "fixture": {"lanes": 1, "selected": 1}, "actions": ["render", "validate"], "observable": "ready-to-freeze", "expectation": "ready_to_freeze", "negative": {"lanes": 1, "selected": 1, "no_fingerprint": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-12", "fixture": {"lanes": 2, "selected": 1, "hold_preflight": True}, "actions": ["render", "validate-held", "change-selection", "release"], "observable": "late-response-ignored", "expectation": "已更改演示 Lane；请重新检查导出条件。", "negative": {"lanes": 2, "selected": 1, "hold_preflight": True, "fault_adopt_late": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-13", "fixture": {"lanes": 1, "selected": 1}, "actions": ["render", "validate", "mutate-source"], "observable": "stale-refresh-required", "expectation": "来源已变化，当前检查结果不能再用于冻结。请重新检查导出条件。", "negative": {"lanes": 1, "selected": 1, "fault_ignore_source_key": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-14", "fixture": {"lanes": 1, "selected": 1}, "actions": ["render", "validate", "freeze"], "observable": "frozen-identity", "expectation": "已冻结：此版本不会随草稿、Lane、Checkpoint 或复核变化而变化。", "negative": {"lanes": 1, "selected": 1, "freeze_other_source": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-15", "fixture": {"lanes": 1, "selected": 1}, "actions": ["render", "validate", "freeze", "validate", "freeze"], "observable": "idempotent-version", "expectation": "当前来源已对应不可变版本 version-1。", "negative": {"lanes": 1, "selected": 1, "second_version": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-16", "fixture": {"lanes": 1, "selected": 1}, "actions": ["render", "validate", "freeze", "mutate-source"], "observable": "old-version", "expectation": "当前来源与此版本不同。请先重新检查，再“冻结为新版本”。旧版本不会被改写。", "negative": {"lanes": 1, "selected": 1, "fault_ignore_source_key": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-17", "fixture": {"lanes": 1, "selected": 1}, "actions": ["render", "validate", "freeze"], "observable": "package-inventory", "expectation": "Lane 1 的完整 cp1…cp2 manifest 树", "negative": {"lanes": 1, "selected": 1, "freeze_other_source": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-18", "fixture": {"lanes": 2, "selected": 2, "long_note": True}, "actions": ["render", "validate", "freeze"], "observable": "merged-comparison", "expectation": "Lane 1 · safe-adapter-1 1.0,Lane 2 · safe-adapter-2 1.0", "negative": {"lanes": 2, "selected": 1, "long_note": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-19", "fixture": {"lanes": 1, "selected": 1, "final_regression": True, "evidence": True}, "actions": ["render", "validate", "freeze"], "observable": "evidence-separation", "expectation": "自动化证据附录（只读，不作为人工结论或新评测结果）", "negative": {"lanes": 1, "selected": 1, "final_regression": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-20", "fixture": {"lanes": 1, "selected": 1, "hold_build": True}, "actions": ["render", "validate", "freeze", "build"], "observable": "building-progress", "expectation": "正在构建 Author-Kit ZIP…（不会离开本页面）", "negative": {"lanes": 1, "selected": 1}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-21", "fixture": {"lanes": 1, "selected": 1, "build_failure": "archive_quota"}, "actions": ["render", "validate", "freeze", "build"], "observable": "build-failure", "expectation": "构建失败：内容超出导出配额上限。不会提供部分或过期的 ZIP 链接。", "negative": {"lanes": 1, "selected": 1}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-22", "fixture": {"lanes": 1, "selected": 1}, "actions": ["render", "validate", "freeze", "build"], "observable": "archive-identity", "expectation": "author-kit-version-1.zip", "negative": {"lanes": 1, "selected": 1, "unsafe_download_name": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-23", "fixture": {"lanes": 1, "selected": 1}, "actions": ["render", "validate", "freeze", "build", "mutate-source", "download"], "observable": "old-archive-download", "expectation": "author-kit-version-1.zip", "negative": {"lanes": 1, "selected": 1, "fault_ignore_source_key": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-24", "fixture": {"lanes": 1, "selected": 1}, "actions": ["render", "validate", "freeze", "build", "handoff"], "observable": "seeded-new-eval", "expectation": "不可变任务版本：version-1", "negative": {"lanes": 1, "selected": 1, "freeze_other_source": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-25", "fixture": {"lanes": 2, "selected": 2}, "actions": ["render", "validate", "freeze", "build"], "observable": "aligned-actions", "expectation": "44", "negative": {"lanes": 2, "selected": 2, "fault_touch": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-26", "fixture": {"lanes": 2, "selected": 2}, "actions": ["render", "validate", "freeze", "build"], "observable": "local-scroll", "expectation": "评分点,Lane 1 · safe-adapter-1 1.0,Lane 2 · safe-adapter-2 1.0", "negative": {"lanes": 2, "selected": 2, "fault_min_width": True}, "viewport": {"width": 1024, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-27", "fixture": {"lanes": 2, "selected": 2, "long_note": True, "long_identity": True}, "actions": ["render", "validate", "freeze", "build"], "observable": "long-text-contained", "expectation": "version-1", "negative": {"lanes": 2, "selected": 2, "long_note": True, "long_identity": True, "fault_nowrap": True}, "viewport": {"width": 800, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-28", "fixture": {"lanes": 2, "selected": 2}, "actions": ["render", "validate", "freeze", "build"], "observable": "stacked-cells", "expectation": "lane-1,lane-2", "negative": {"lanes": 2, "selected": 2, "viewport": {"width": 679, "height": 800}, "fault_min_width": True}, "viewport": {"width": 679, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-29", "fixture": {"lanes": 1, "selected": 1}, "actions": ["render", "validate", "freeze", "build", "tab-walk"], "observable": "keyboard-path", "expectation": "export-lane-lane-1,export-validate,export-freeze,export-table-scroll,export-download,export-handoff", "negative": {"lanes": 1, "selected": 1, "fault_no_keyboard_freeze": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
    {"id": "UI5-30", "fixture": {"lanes": 1, "selected": 1, "reduced_motion": True, "build_failure": "archive_timeout"}, "actions": ["render", "validate", "freeze", "build"], "observable": "reduced-motion-recovery", "expectation": "构建失败：构建超时。不会提供部分或过期的 ZIP 链接。", "negative": {"lanes": 1, "selected": 1, "reduced_motion": True, "build_failure": "archive_timeout", "fault_motion": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"draft_id": "export-draft", "lane_set_id": "export-set", "version_id": "version-1"}},
)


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
                if (path.endsWith('/export/candidates')) return response({candidates: [{lane_id: 'lane-1', ordinal: 1, adapter_id: 'safe-adapter', adapter_version: '1.0', ready_round_positions: [1], total_rounds: 1, selectable: true, reason: null, return_action: null}]});
                if (path.endsWith('/export/preflight')) return response({state: 'ready_to_freeze', source_fingerprint_sha256: 'f'.repeat(64), blockers: [], warnings: []});
                if (path.endsWith('/export/freeze')) return response(version, 201);
                if (path.endsWith('/export/version-1/build')) return response({...version, state: 'ready', state_generation: 2, archive_sha256: 'z'.repeat(64), archive_size_bytes: 123, manifest_sha256: 'q'.repeat(64), download_name: 'author-kit-version-1.zip'});
                if (path.endsWith('/task-package/export')) return response({package_id: 'package-1', draft_id: draft.id, folder_path: '/exports/package-1', zip_name: 'export-task.zip', zip_size_bytes: 456, build_count: 1, checkpoint_count: 1, manifest_sha256: 'p'.repeat(64), file_count: 12, total_bytes: 3456}, 201);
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
            document.getElementById('authoring-section').classList.remove('hidden');
            draftState.authoringStage = 'build';
            syncAuthoringStageShell();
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
                "/api/drafts/export-draft/lane-sets/export-set/export/candidates",
                "/api/drafts/export-draft/lane-sets/export-set/export/preflight",
                "/api/drafts/export-draft/lane-sets/export-set/export/freeze",
                "/api/drafts/export-draft/lane-sets/export-set/export/version-1/build",
            ])
        finally:
            context.close()

    def test_complete_task_package_exposes_folder_and_zip_download(self):
        context, page = self._page()
        try:
            self.assertEqual(
                page.locator("[data-ui='harness-build-item-summary'] .lane-state-chip").inner_text(),
                "第 1 轮：已完成",
            )
            workspace = page.locator("[data-ui='task-package-workspace']")
            self.assertEqual(workspace.count(), 1)
            workspace.get_by_role("button", name="导出整套任务包（文件夹 + ZIP）").click()
            result = workspace.locator("[data-ui='task-package-result']")
            result.wait_for()
            self.assertIn("/exports/package-1", result.inner_text())
            self.assertIn("1 个 Build，1 个 Checkpoint", workspace.inner_text())
            link = result.get_by_role("link", name="下载整套任务包 ZIP")
            self.assertEqual(link.get_attribute("download"), "export-task.zip")
            self.assertTrue(link.get_attribute("href").endswith(
                "/api/drafts/export-draft/task-package/package-1/download"
            ))
            requests = page.evaluate("window.__exportRequests")
            self.assertTrue(any(
                request["method"] == "POST" and request["path"].endswith("/task-package/export")
                for request in requests
            ))
        finally:
            context.close()


class AuthoringExportCurrentnessTests(AuthoringExportWorkspaceTracerTests):
    test_one_lane_preflight_freeze_build_and_download_stays_in_workspace = None

    def test_held_preflight_clears_its_own_pending_key_without_repainting_new_selection(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                reviewState().readError = true;
                const response = value => new Response(JSON.stringify(value), {status: 200, headers: {'Content-Type': 'application/json'}});
                window.fetch = (url, options = {}) => new Promise(resolve => { window.__releaseExportPreflight = () => resolve(response({state: 'ready_to_freeze', source_fingerprint_sha256: 'f'.repeat(64), blockers: [], warnings: []})); });
                changeExportSelection('lane-1', true, document.querySelector('#export-lane-lane-1'));
                window.__heldExportPreflight = preflightAuthoringExport();
                exportState().generation += 1; exportState().selectedLaneIds = []; exportState().preflight = null;
                window.__releaseExportPreflight();
            }""")
            page.wait_for_timeout(50)
            self.assertEqual(page.evaluate("exportState().preflight"), None)
            self.assertEqual(page.evaluate("Object.keys(exportState().pending).length"), 0)
        finally:
            context.close()


class AuthoringExportHandoffBrowserTests(AuthoringExportWorkspaceTracerTests):
    test_one_lane_preflight_freeze_build_and_download_stays_in_workspace = None

    def test_handoff_opens_new_eval_with_only_version_context_and_no_post(self):
        context, page = self._page()
        try:
            page.evaluate("""() => { const state = exportState(); state.version = {id: 'version-1', state: 'ready'}; renderLaneWorkspace(); }""")
            page.locator("[data-ui='export-handoff']").click()
            self.assertFalse(page.locator("#create-section").evaluate("element => element.classList.contains('hidden')"))
            self.assertEqual(page.evaluate("exportState().handoffSeed?.versionId"), "version-1")
            self.assertEqual(page.evaluate("(window.__exportRequests || []).filter(item => item.method === 'POST').length"), 0)
        finally:
            context.close()

    def test_seeded_new_eval_submits_version_identity_instead_of_a_typed_prompt(self):
        context, page = self._page()
        try:
            page.evaluate("""() => { exportState().version = {id: 'version-1', state: 'ready'}; renderLaneWorkspace(); }""")
            page.locator("[data-ui='export-handoff']").click()
            self.assertEqual(page.locator("[data-ui='new-eval-version']").count(), 1)
            self.assertTrue(page.locator("#prompt").is_disabled())
            page.evaluate("""() => {
                harnesses = [{id: 'safe-adapter', display_name: 'Safe Adapter', binary: 'safe', available: true, generation_parameters: {}}];
                document.getElementById('harness-rows').replaceChildren(); addHarnessRow();
            }""")
            page.locator("#submit-btn").click()
            page.wait_for_function("(window.__exportRequests || []).some(item => item.method === 'POST' && item.path === '/api/eval')")
            body = json.loads(page.evaluate("(window.__exportRequests || []).find(item => item.method === 'POST' && item.path === '/api/eval').body"))
            self.assertEqual(body["authoring_export_version_id"], "version-1")
            self.assertNotIn("prompt", body)
            self.assertEqual(page.evaluate("exportState().handoffSeed"), None)
        finally:
            context.close()

    def test_clearing_the_seed_restores_free_prompt_authoring(self):
        context, page = self._page()
        try:
            page.evaluate("""() => { exportState().version = {id: 'version-1', state: 'ready'}; renderLaneWorkspace(); }""")
            page.locator("[data-ui='export-handoff']").click()
            page.locator("[data-ui='new-eval-version-clear']").click()
            self.assertEqual(page.locator("[data-ui='new-eval-version']").count(), 0)
            self.assertEqual(page.evaluate("exportState().handoffSeed"), None)
            self.assertFalse(page.locator("#prompt").is_disabled())
        finally:
            context.close()


UI5_HARNESS = """(() => {
    const config = window.__ui5Config || {};
    const response = (value, status = 200) => new Response(JSON.stringify(value), {status, headers: {'Content-Type': 'application/json'}});
    window.__ui5Requests = [];
    const rounds = [1, 2].map(position => ({id: `round-${position}`, position, prompt: `Round ${position} prompt`, scoring_points: [{id: `point-${position}`, point_id: `P-${position}`, category: 'new', operation: `operate ${position}`, expected_result: `observe ${position}`}]}));
    const draft = {id: 'export-draft', title: 'Export task', revision: 7, rounds};
    const laneCount = config.lanes || 1;
    const complete = config.complete !== false;
    const laneId = ordinal => (config.path_lane && ordinal === 1 ? '../../etc/passwd' : `lane-${ordinal}`);
    let freezeCalls = 0;
    const blockedReason = complete ? (config.blocked || null) : 'checkpoint_not_ready';
    const readyPositions = blockedReason === 'checkpoint_not_ready' ? (complete ? [1] : []) : rounds.map(round => round.position);
    const candidates = Array.from({length: laneCount}, (_, index) => index + 1).map(ordinal => ({
        lane_id: laneId(ordinal), ordinal, adapter_id: `safe-adapter-${ordinal}`, adapter_version: '1.0',
        ready_round_positions: readyPositions, total_rounds: rounds.length, selectable: !blockedReason, reason: blockedReason,
        return_action: blockedReason === 'checkpoint_not_ready' ? 'return_to_execution' : (blockedReason ? 'return_to_review' : null),
    }));
    window.fetch = async (url, options = {}) => {
        const path = new URL(url, location.href).pathname;
        window.__ui5Requests.push({path, method: options.method || 'GET', body: options.body || null});
        if (path === '/api/runtime-config') return response({});
        if (path.endsWith('/export/candidates')) return response({candidates});
        if (path.endsWith('/build')) {
            if (config.build_failure) return response({detail: {code: config.build_failure}}, 422);
            const ready = {...frozenVersion(), state: 'ready', state_generation: 2, ready_at: '2026-08-16T00:05:00Z',
                archive_sha256: 'a'.repeat(64), archive_size_bytes: 4096, manifest_sha256: 'b'.repeat(64),
                manifest_entry_count: 12, download_name: config.unsafe_download_name ? '../../etc/passwd.zip' : 'author-kit-version-1.zip'};
            if (!config.hold_build) return response(ready);
            return new Promise(resolve => { window.__ui5Release = () => resolve(response(ready)); });
        }
        if (path.endsWith('/export/freeze')) {
            freezeCalls += 1;
            return response({...frozenVersion(), id: config.second_version && freezeCalls > 1 ? 'version-2' : 'version-1'}, 201);
        }
        if (path.endsWith('/export/preflight')) {
            const payload = preflightPayload();
            if (!config.hold_preflight) return response(payload);
            return new Promise(resolve => { window.__ui5Release = () => resolve(response(payload)); });
        }
        return response(draft);
    };
    const frozenSource = () => {
        const selected = config.selected || 1;
        const positions = [1, 2];
        const lanes = Array.from({length: selected}, (_, index) => index + 1).map(ordinal => ({
            id: laneId(ordinal), ordinal, adapter_id: `safe-adapter-${ordinal}`, adapter_version: '1.0',
            checkpoints: positions.map(position => ({id: `checkpoint-${ordinal}-${position}`, round_position: position, manifest_sha256: 'm'.repeat(64), artifact_sha256: String(ordinal).repeat(64)})),
        }));
        const note = config.long_note
            ? '这是一条很长的中文观察备注，用来验证长串文本在对照表里换行而不是撑破布局，同时确认 <img src=x onerror="window.__ui5Injected = true"> 只会按字面渲染。'
            : '观察备注';
        const heads = [];
        lanes.forEach(lane => positions.forEach(position => heads.push({
            lane_id: lane.id, checkpoint_id: `checkpoint-${lane.ordinal}-${position}`, artifact_sha256: String(lane.ordinal).repeat(64),
            round_position: position, scoring_point_id: `point-${position}`, scope: 'original_round',
            verdict: 'pass', note, reviewer: 'Ada',
        })));
        if (config.final_regression) lanes.forEach(lane => heads.push({
            lane_id: lane.id, checkpoint_id: `checkpoint-${lane.ordinal}-2`, artifact_sha256: String(lane.ordinal).repeat(64),
            round_position: 2, scoring_point_id: 'point-1', scope: 'final_regression', verdict: 'pass', note: '终局回归仍然满足', reviewer: 'Ada',
        }));
        return {
            task: {title: 'Export task', rounds: positions.map(position => ({
                position, prompt: config.long_identity ? `第 ${position} 轮的用户请求 ${'很长的中文需求描述'.repeat(14)} ../../etc/passwd` : `第 ${position} 轮的用户请求`,
                scoring_points: [{id: `point-${position}`, point_id: `P-${position}`, category: 'new', operation: `执行动作 ${position}`, expected_result: `观察结果 ${position}`}],
            }))},
            lanes, review_heads: heads,
            evidence: config.evidence ? [{id: 'evidence-1', kind: '确定性检查', artifact_sha256: '1'.repeat(64), summary: '确定性检查已通过'}] : [],
        };
    };
    const frozenVersion = () => ({
        id: 'version-1', draft_id: 'export-draft', lane_set_id: 'export-set', draft_revision: 7,
        source_fingerprint_sha256: config.freeze_other_source ? 'e'.repeat(64) : 'f'.repeat(64),
        selected_lane_ids: Array.from({length: config.selected || 1}, (_, index) => laneId(index + 1)),
        frozen_source: frozenSource(), state: 'frozen', state_generation: 1, frozen_at: '2026-08-16T00:00:00Z',
        ready_at: null, archive_sha256: null, archive_size_bytes: null, manifest_sha256: null,
        manifest_entry_count: null, download_name: null, failure_code: null,
    });
    const issue = (code, location, recovery) => ({code, location, recovery_actions: [recovery]});
    const preflightPayload = () => {
        if (config.preflight_blockers) return {state: 'blocked', source_fingerprint_sha256: 'f'.repeat(64), warnings: [], blockers: [
            issue('missing_rounds', {draft_id: 'export-draft'}, 'return_to_authoring'),
            issue('checkpoint_not_ready', {lane_id: 'lane-1', round_position: 2}, 'return_to_execution'),
            issue('review_unsaved', {lane_id: 'lane-1', round_position: 1, scoring_point_id: 'point-1', scope: 'original_round'}, 'return_to_review'),
            issue('final_regression_unsaved', {lane_id: 'lane-1', scoring_point_id: 'point-1', scope: 'final_regression'}, 'return_to_review'),
        ]};
        const untested = issue('review_untested', {lane_id: 'lane-1', scoring_point_id: 'point-1'}, 'return_to_review');
        if (config.untested_warning) return {state: 'ready_to_freeze', source_fingerprint_sha256: 'f'.repeat(64), blockers: [], warnings: [untested]};
        if (config.untested_blocker) return {state: 'blocked', source_fingerprint_sha256: 'f'.repeat(64), blockers: [untested], warnings: []};
        const ready = {state: 'ready_to_freeze', source_fingerprint_sha256: 'f'.repeat(64), blockers: [], warnings: []};
        if (config.no_fingerprint) delete ready.source_fingerprint_sha256;
        return ready;
    };
    window.__ui5MutateSource = () => {
        const revision = draftState.active.revision + 1;
        draftState.active.revision = revision; draftState.laneSet.draft_revision = revision; draftState.laneSet.frozen_snapshot.revision = revision;
        draftState.laneBinding.draft_revision = revision; renderLaneWorkspace();
    };
    window.__ui5Apply = () => {
        // Deliberate faults remove one production guard so a negative proves the assertion detects its absence.
        if (config.fault_adopt_late) window.exportIsCurrent = () => true;
        if (config.fault_ignore_source_key) window.exportSourceKey = () => 'fault-constant-source-key';
        if (config.fault_no_keyboard_freeze) new MutationObserver(() => document.querySelectorAll('[data-ui="export-freeze"]').forEach(node => { node.tabIndex = -1; })).observe(document.body, {childList: true, subtree: true});
        const lanes = Array.from({length: laneCount}, (_, index) => index + 1).map(ordinal => ({
            id: laneId(ordinal), ordinal, label: `Lane ${ordinal}`, created_at: '2026-08-14T00:00:00Z',
            adapter: {id: `safe-adapter-${ordinal}`, display_name: config.leak ? 'PRIVATE_WORKSPACE_SENTINEL' : `Safe Adapter ${ordinal}`, version: '1.0', execution_eligible: true},
            namespaces: {workspace: `PRIVATE_WORKSPACE_SENTINEL_${ordinal}`, state: `PRIVATE_STATE_SENTINEL_${ordinal}`, log: `PRIVATE_LOG_SENTINEL_${ordinal}`, checkpoint: `PRIVATE_CHECKPOINT_SENTINEL_${ordinal}`},
        }));
        if (config.duplicate) lanes[lanes.length - 1] = {...lanes[0]};
        draftState.active = draft; draftState.laneMode = true; draftState.laneTargetId = draft.id; draftState.laneSequence += 1;
        draftState.laneSet = {id: 'export-set', draft_id: draft.id, draft_revision: 7, expected_lane_count: laneCount, initialization_state: 'ready', frozen_snapshot: {id: draft.id, revision: 7, title: draft.title, rounds: []}, lanes};
        draftState.laneBinding = {version: 1, expected_lane_count: laneCount, adapter_ids: lanes.map(lane => lane.adapter.id), draft_id: draft.id, draft_revision: 7, lane_set_id: 'export-set'};
        draftState.laneExecution = {draft_id: draft.id, draft_revision: 7, lane_set_id: 'export-set', lanes: lanes.map(lane => ({
            lane_id: lane.id, status: complete ? 'succeeded' : 'idle', next_round_position: complete ? rounds.length + 1 : 1, attempts: [],
            checkpoints: rounds.filter(round => readyPositions.includes(round.position)).map(round => ({id: `checkpoint-${lane.ordinal}-${round.position}`, round_position: round.position, publish_state: 'ready', manifest_sha256: 'm'.repeat(64), artifact_sha256: `${lane.ordinal}`.repeat(64)})),
        }))};
        document.getElementById('authoring-section').classList.remove('hidden');
        draftState.authoringStage = 'build'; syncAuthoringStageShell();
        renderLaneWorkspace();
    };
    window.__ui5Select = () => {
        Array.from({length: config.selected || 0}, (_, index) => index + 1).forEach(ordinal => {
            const input = document.getElementById(`export-lane-${laneId(ordinal)}`);
            if (input) { input.checked = true; changeExportSelection(laneId(ordinal), true, input); }
        });
    };
})()"""


E2E_DOWNLOADS: dict[str, tuple[bytes, str]] = {}


class _AuthorKitHandler(SimpleHTTPRequestHandler):
    """Serve the static control app plus the exact Author-Kit bytes the export service produced."""

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        archive = E2E_DOWNLOADS.get(self.path)
        if archive is None:
            super().do_GET()
            return
        body, filename = archive
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f"attachment; filename={filename}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


E2E_HARNESS = """(() => {
    const kit = window.__e2eKit;
    const response = (value, status = 200) => new Response(JSON.stringify(value), {status, headers: {'Content-Type': 'application/json'}});
    window.__e2eRequests = [];
    window.fetch = async (url, options = {}) => {
        const path = new URL(url, location.href).pathname;
        window.__e2eRequests.push({path, method: options.method || 'GET', body: options.body || null});
        if (path === '/api/runtime-config') return response({});
        if (path.endsWith('/drafts/validate')) return response(kit.draft.issues);
        if (path.endsWith('/export/candidates')) return response(kit.candidates);
        if (path.endsWith('/export/preflight')) return response(kit.preflight);
        if (path.endsWith('/export/freeze')) return response(kit.frozen, 201);
        if (path.endsWith('/build')) return response(kit.version);
        if (path === '/api/eval') return response({id: 'never-started'}, 201);
        return response(kit.draft);
    };
    window.__e2eEnter = () => {
        const draft = kit.draft;
        const frozenLanes = kit.frozen.frozen_source.lanes;
        const lanes = kit.candidates.candidates.map(candidate => ({
            id: candidate.lane_id, ordinal: candidate.ordinal, label: `Lane ${candidate.ordinal}`, created_at: '2026-08-14T00:00:00Z',
            adapter: {id: candidate.adapter_id, display_name: `Adapter ${candidate.ordinal}`, version: candidate.adapter_version, execution_eligible: true},
            namespaces: {workspace: `PRIVATE_WORKSPACE_SENTINEL_${candidate.ordinal}`, state: `PRIVATE_STATE_SENTINEL_${candidate.ordinal}`, log: `PRIVATE_LOG_SENTINEL_${candidate.ordinal}`, checkpoint: `PRIVATE_CHECKPOINT_SENTINEL_${candidate.ordinal}`},
        }));
        draftState.active = draft; draftState.laneMode = true; draftState.laneTargetId = draft.id; draftState.laneSequence += 1;
        draftState.laneSet = {id: kit.lane_set_id, draft_id: draft.id, draft_revision: draft.revision, expected_lane_count: lanes.length,
            initialization_state: 'ready', frozen_snapshot: {id: draft.id, revision: draft.revision, title: draft.title, rounds: []}, lanes};
        draftState.laneBinding = {version: 1, expected_lane_count: lanes.length, adapter_ids: lanes.map(lane => lane.adapter.id),
            draft_id: draft.id, draft_revision: draft.revision, lane_set_id: kit.lane_set_id};
        draftState.laneExecution = {draft_id: draft.id, draft_revision: draft.revision, lane_set_id: kit.lane_set_id, lanes: frozenLanes.map(lane => ({
            lane_id: lane.id, status: 'succeeded', next_round_position: lane.checkpoints.length + 1, attempts: [],
            checkpoints: lane.checkpoints.map(checkpoint => ({id: checkpoint.id, round_position: checkpoint.round_position, publish_state: 'ready',
                manifest_sha256: checkpoint.manifest_sha256, artifact_sha256: checkpoint.artifact_sha256})),
        }))};
        document.getElementById('authoring-section').classList.remove('hidden');
        draftState.authoringStage = 'build'; syncAuthoringStageShell();
        renderLaneWorkspace();
    };
})()"""


class AuthoringExportEndToEndTests(unittest.TestCase):
    """One- and two-lane journeys in real Chromium over real export payloads and real Author-Kit bytes."""

    @classmethod
    def setUpClass(cls):
        from tests.test_authoring_export import reference_author_kit

        cls.kits = {}
        for lane_count in (1, 2):
            journey = reference_author_kit(lane_count)
            E2E_DOWNLOADS[journey["download_path"]] = (journey["archive"], journey["download_name"])
            cls.kits[lane_count] = journey
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            lambda *args: _AuthorKitHandler(*args, directory=STATIC_ROOT),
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
        E2E_DOWNLOADS.clear()

    def _journey_page(self, lane_count):
        journey = self.kits[lane_count]
        fixture = {
            "draft": journey["draft"],
            "lane_set_id": journey["version"]["lane_set_id"],
            "candidates": journey["candidates"],
            "preflight": journey["preflight"],
            "frozen": journey["frozen"],
            "version": journey["version"],
        }
        context = self.browser.new_context(accept_downloads=True, viewport={"width": 1280, "height": 800})
        page = context.new_page()
        page.add_init_script("window.__e2eKit = " + json.dumps(fixture, ensure_ascii=False))
        page.add_init_script(E2E_HARNESS)
        page.goto(self.origin, wait_until="networkidle")
        page.evaluate("() => window.__e2eEnter()")
        page.wait_for_function("exportState().candidates !== null")
        return context, page, journey

    def _build_archive_in_workspace(self, page, journey):
        workspace = page.locator("[data-ui='authoring-export-workspace']")
        for lane_id in journey["lane_ids"]:
            page.locator(f"#export-lane-{lane_id}").check()
        workspace.get_by_role("button", name="检查导出条件").click()
        page.wait_for_function("!exportState().pending.preflight")
        workspace.get_by_role("button", name="冻结为不可变版本").click()
        page.wait_for_function("!exportState().pending.freeze")
        workspace.get_by_role("button", name="构建 Author-Kit ZIP").click()
        workspace.locator("[data-ui='export-archive-identity']").wait_for()
        return workspace

    def _assert_verified_download(self, page, workspace, journey):
        version = journey["version"]
        self.assertEqual(workspace.locator("[data-ui='export-version'] .export-identity").get_attribute("title"), version["id"])
        self.assertEqual(workspace.locator(".export-archive-name").inner_text(), f"文件名：{version['download_name']}")
        self.assertEqual(workspace.locator(".export-archive-sha").get_attribute("title"), version["archive_sha256"])
        self.assertEqual(workspace.locator(".export-archive-entries").inner_text(), f"manifest 条目：{version['manifest_entry_count']}")
        with page.expect_download() as downloaded:
            workspace.get_by_role("link", name="下载已验证的 Author-Kit ZIP").click()
        download = downloaded.value
        self.assertEqual(download.suggested_filename, version["download_name"])
        payload = Path(download.path()).read_bytes()
        self.assertEqual(payload, journey["archive"])
        self.assertEqual(hashlib.sha256(payload).hexdigest(), version["archive_sha256"])
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            names = archive.namelist()
            self.assertEqual(len(json.loads(archive.read("manifest.json"))["files"]), version["manifest_entry_count"])
        self.assertNotIn("PRIVATE_", workspace.inner_text())
        return names

    def _assert_journey_requests(self, page, journey):
        version_id = journey["version"]["id"]
        prefix = f"/api/drafts/{journey['draft']['id']}/lane-sets/{journey['version']['lane_set_id']}/export"
        self.assertEqual(
            [request["path"] for request in page.evaluate("window.__e2eRequests") if "/export" in request["path"]],
            [f"{prefix}/candidates", f"{prefix}/preflight", f"{prefix}/freeze", f"{prefix}/{version_id}/build"],
        )
        submitted = json.loads(next(
            request for request in page.evaluate("window.__e2eRequests") if request["path"].endswith("/export/preflight")
        )["body"])
        self.assertEqual(submitted["selected_lane_ids"], journey["lane_ids"])

    def test_one_lane_journey_downloads_and_verifies_the_real_author_kit(self):
        context, page, journey = self._journey_page(1)
        try:
            workspace = self._build_archive_in_workspace(page, journey)
            names = self._assert_verified_download(page, workspace, journey)
            self.assertIn("lanes/lane-1/cp1/manifest.json", names)
            self.assertIn("lanes/lane-1/cp2/manifest.json", names)
            self.assertFalse([name for name in names if name.startswith("lanes/lane-2/")])
            self._assert_journey_requests(page, journey)
        finally:
            context.close()

    def test_two_lane_journey_downloads_and_verifies_the_real_author_kit(self):
        context, page, journey = self._journey_page(2)
        try:
            workspace = self._build_archive_in_workspace(page, journey)
            names = self._assert_verified_download(page, workspace, journey)
            for ordinal in (1, 2):
                self.assertIn(f"lanes/lane-{ordinal}/cp1/manifest.json", names)
                self.assertIn(f"lanes/lane-{ordinal}/cp2/manifest.json", names)
            headers = workspace.locator(".export-comparison-table thead").all_inner_texts()
            self.assertTrue(headers)
            for header in headers:
                self.assertIn("Lane 1", header)
                self.assertIn("Lane 2", header)
            cells = workspace.locator(".export-comparison-table tbody td").all_inner_texts()
            self.assertEqual(len(cells), len(journey["frozen"]["frozen_source"]["review_heads"]))
            self.assertTrue(all("pass" in cell and "Ada" in cell for cell in cells))
            self._assert_journey_requests(page, journey)
        finally:
            context.close()

    def test_handoff_carries_the_version_without_demonstration_results(self):
        context, page, journey = self._journey_page(2)
        try:
            workspace = self._build_archive_in_workspace(page, journey)
            workspace.locator("[data-ui='export-handoff']").click()
            seeded = page.locator("[data-ui='new-eval-version']")
            self.assertEqual(seeded.count(), 1)
            self.assertEqual(page.evaluate("document.activeElement?.dataset?.ui || ''"), "new-eval-version")
            self.assertEqual(seeded.locator(".export-identity").get_attribute("title"), journey["version"]["id"])
            self.assertTrue(page.locator("#prompt").is_disabled())
            self.assertEqual(page.evaluate("exportState().handoffSeed?.versionId"), journey["version"]["id"])
            started = [
                request for request in page.evaluate("window.__e2eRequests")
                if request["method"] == "POST" and request["path"].startswith("/api/eval")
            ]
            self.assertEqual(started, [])
            creation = page.locator("#create-section").inner_text()
            for demonstration in ("pass", "Ada", "观察备注"):
                self.assertNotIn(demonstration, creation)
        finally:
            context.close()

    def test_leaving_the_lane_workspace_drops_the_frozen_version(self):
        """A version belongs to the workspace that froze it; the next draft must not inherit it."""
        context, page, journey = self._journey_page(1)
        try:
            workspace = self._build_archive_in_workspace(page, journey)
            self.assertEqual(workspace.locator("[data-ui='export-archive-identity']").count(), 1)
            page.evaluate("() => leaveLaneMode()")
            self.assertIsNone(page.evaluate("draftState.authoringExport"))
            self.assertEqual(page.locator("[data-ui='authoring-export-workspace']").count(), 0)
            page.evaluate("() => window.__e2eEnter()")
            page.wait_for_function("exportState().candidates !== null")
            self.assertIsNone(page.evaluate("exportState().version"))
            self.assertEqual(page.locator("[data-ui='export-archive-identity']").count(), 0)
        finally:
            context.close()


class AuthoringExportLiteralMatrixTests(AuthoringExportWorkspaceTracerTests):
    """Literal UI5 browser state ledger executed against production DOM in fresh contexts."""

    test_one_lane_preflight_freeze_build_and_download_stays_in_workspace = None

    def _ui5_context(self, config, viewport):
        context = self.browser.new_context(
            accept_downloads=True,
            viewport=config.get("viewport", viewport),
            reduced_motion="reduce" if config.get("reduced_motion") else "no-preference",
        )
        page = context.new_page()
        page.route("**/export/*/download", lambda route: route.fulfill(
            status=200,
            body=b"PK\x05\x06" + bytes(18),
            headers={"content-type": "application/zip", "content-disposition": 'attachment; filename="author-kit-version-1.zip"'},
        ))
        page.add_init_script("window.__ui5Config = " + json.dumps(config))
        page.add_init_script(UI5_HARNESS)
        page.goto(self.origin, wait_until="networkidle")
        if config.get("fault_touch"):
            page.add_style_tag(content=".authoring-export-workspace button, .authoring-export-workspace .export-download { min-height: 0 !important; height: 20px; }")
        if config.get("fault_min_width"):
            page.add_style_tag(content=".authoring-export-workspace { min-width: 2000px; }")
        if config.get("fault_nowrap"):
            page.add_style_tag(content=".authoring-export-workspace p, .export-comparison-table td { white-space: nowrap !important; overflow-wrap: normal !important; }")
        if config.get("fault_motion"):
            page.add_style_tag(content="@keyframes ui5-pulse { to { opacity: 0.4; } } .authoring-export-workspace [role='alert'] { animation: ui5-pulse 2s infinite !important; }")
        return context, page

    def _perform_ui5_action(self, page, action, samples):
        if action == "render":
            page.evaluate("() => window.__ui5Apply()")
            if page.locator("[data-ui='authoring-export-workspace']").count() == 1:
                page.wait_for_function("exportState().candidates !== null")
                page.wait_for_timeout(50)
                page.evaluate("() => window.__ui5Select()")
            return
        if action == "validate":
            button = page.locator("[data-ui='authoring-export-workspace']").get_by_role("button", name="检查导出条件")
            if button.count() == 1 and button.is_enabled():
                button.click()
                page.wait_for_function("(window.__ui5Requests || []).some(item => item.path.endsWith('/export/preflight'))")
                page.wait_for_function("!exportState().pending.preflight")
                page.wait_for_timeout(50)
            return
        if action == "validate-held":
            button = page.locator("[data-ui='authoring-export-workspace']").get_by_role("button", name="检查导出条件")
            if button.count() == 1 and button.is_enabled():
                button.click()
            page.wait_for_timeout(100)
            return
        if action == "freeze":
            button = page.locator("[data-ui='export-freeze']")
            if button.count() == 1 and button.is_enabled():
                button.click()
                page.wait_for_function("!exportState().pending.freeze")
                page.wait_for_timeout(50)
            return
        if action == "build":
            button = page.locator("[data-ui='author-kit-package']").get_by_role("button", name="构建 Author-Kit ZIP")
            if button.count() == 1 and button.is_enabled():
                button.click()
                page.wait_for_timeout(100)
            return
        if action == "download":
            samples["start_url"] = page.url
            link = page.locator("[data-ui='export-download']")
            if link.count() != 1:
                return
            try:
                with page.expect_download(timeout=3000) as download:
                    link.click()
                samples["download"] = download.value
            except PlaywrightTimeoutError:
                samples["download"] = None
            return
        if action == "tab-walk":
            page.evaluate("() => document.querySelector('[data-ui=\"authoring-export-workspace\"] h2').setAttribute('tabindex', '-1')")
            page.evaluate("() => document.querySelector('[data-ui=\"authoring-export-workspace\"] h2').focus()")
            visited = []
            for _ in range(60):
                page.keyboard.press("Tab")
                # A null stop is the browser chrome at the end of the ring, not a lost focus inside the workspace.
                visited.append(page.evaluate("""() => {
                    const node = document.activeElement;
                    if (!node || node === document.body) return "";
                    return node.dataset.ui || node.id || node.tagName.toLowerCase();
                }"""))
            samples["tab_stops"] = visited
            return
        if action == "handoff":
            button = page.locator("[data-ui='export-handoff']")
            if button.count() == 1 and button.is_enabled():
                button.click()
            return
        if action == "change-selection":
            page.locator("#export-lane-lane-2").check()
            return
        if action == "release":
            page.evaluate("() => window.__ui5Release && window.__ui5Release()")
            page.wait_for_timeout(100)
            return
        if action == "mutate-source":
            page.evaluate("() => window.__ui5MutateSource()")
            return
        if action == "select-third":
            page.evaluate("""() => {
                const input = document.createElement('input'); input.type = 'checkbox'; input.id = 'export-lane-lane-3';
                document.body.appendChild(input); input.checked = true; changeExportSelection('lane-3', true, input);
            }""")
            return
        raise AssertionError(f"unknown UI5 action: {action}")

    def _observe_ui5(self, page, observable, expectation, samples):
        workspace = page.locator("[data-ui='authoring-export-workspace']")
        if observable == "export-empty-entry":
            heading = workspace.locator(".export-empty-heading")
            return (
                workspace.count() == 1
                and page.locator(".nav-btn").filter(has_text="Export").count() == 0
                and heading.count() == 1
                and heading.inner_text() == expectation
                and workspace.locator(".export-empty-body").count() == 1
                and workspace.get_by_role("button", name="检查导出条件").is_disabled()
                and workspace.locator("label.export-lane-card").count() == 0
            )
        if observable == "safe-provenance":
            summary = page.locator("[data-ui='export-safe-provenance']")
            cards = workspace.locator("label.export-lane-card span").all_inner_texts()
            if summary.count() != 1 or ",".join(text.split(" · ")[0] for text in cards) != expectation:
                return False
            # text_content also reaches collapsed disclosures, so a hidden namespace leak still fails.
            provenance = summary.text_content()
            return (
                "PRIVATE_" not in f"{provenance}{workspace.text_content()}"
                and all(field in provenance for field in ("safe-adapter-1", "safe-adapter-2", "1.0", "cp1:", "cp2:"))
            )
        if observable == "validated-selection":
            submitted = [item for item in page.evaluate("window.__ui5Requests") if item["path"].endswith("/export/preflight")]
            if len(submitted) != 1:
                return False
            body = json.loads(submitted[0]["body"])
            return (
                set(body) == {"selected_lane_ids"}
                and ",".join(body["selected_lane_ids"]) == expectation
                and not any(token in submitted[0]["body"] for token in ("/", "\\", ".."))
                and str(len(body["selected_lane_ids"])) in workspace.locator(".export-selection-count").inner_text()
            )
        if observable == "untested-warning":
            card = workspace.locator("[data-ui='export-preflight']")
            warning = card.locator(".export-untested-warning")
            return (
                warning.count() == 1
                and warning.inner_text() == expectation
                and card.locator(".export-blocker-count").inner_text().endswith("0")
                and card.locator(".export-warning-count").inner_text().endswith("1")
                and workspace.get_by_role("button", name="冻结为不可变版本").is_enabled()
                and "pass" not in card.inner_text()
            )
        if observable == "validating":
            card = workspace.locator("[data-ui='export-preflight']")
            return (
                card.locator(".export-state-chip").inner_text() == "validating"
                and workspace.locator(".export-operation-status").inner_text() == expectation
                and len(page.evaluate("exportState().selectedLaneIds")) == 1
                and card.locator(".export-identity").count() == 0
                and workspace.get_by_role("button", name="冻结为不可变版本").is_disabled()
            )
        if observable == "grouped-findings":
            card = workspace.locator("[data-ui='export-preflight']")
            groups = card.locator("[data-ui='export-finding-group']")
            return (
                ",".join(groups.evaluate_all("nodes => nodes.map(node => node.dataset.group)")) == expectation
                and card.locator(".export-state-chip").inner_text() == "blocked"
                and card.locator(".export-blocked-heading").count() == 1
                and card.locator("[data-ui='export-finding']").count() == 4
                and card.locator("a").count() == 0
                and workspace.get_by_role("button", name="冻结为不可变版本").is_disabled()
                and workspace.locator("[data-ui='export-download']").count() == 0
                and workspace.locator("[data-ui='export-handoff']").is_disabled()
            )
        if observable == "ready-to-freeze":
            card = workspace.locator("[data-ui='export-preflight']")
            identity = card.locator(".export-identity")
            return (
                card.locator(".export-state-chip").inner_text() == expectation
                and identity.count() == 1
                and identity.get_attribute("title") == "f" * 64
                and card.locator(".export-blocker-count").inner_text().endswith("0")
                and workspace.get_by_role("button", name="冻结为不可变版本").is_enabled()
            )
        if observable == "late-response-ignored":
            return (
                page.evaluate("exportState().preflight") is None
                and workspace.locator(".export-operation-status").inner_text() == expectation
                and workspace.locator("[data-ui='export-preflight'] .export-state-chip").inner_text() == "尚未检查导出条件"
                and workspace.get_by_role("button", name="冻结为不可变版本").is_disabled()
            )
        if observable == "stale-refresh-required":
            card = workspace.locator("[data-ui='export-preflight']")
            stale = card.locator("[data-ui='export-stale']")
            return (
                stale.count() == 1
                and stale.inner_text() == expectation
                and card.locator(".export-state-chip").inner_text() == "stale/refresh_required"
                and workspace.get_by_role("button", name="冻结为不可变版本").is_disabled()
            )
        if observable == "building-progress":
            card = workspace.locator("[data-ui='author-kit-package']")
            progress = card.locator("[data-ui='export-build-progress']")
            if progress.count() != 1:
                return False
            return (
                progress.inner_text() == expectation
                and card.locator("[data-ui='export-download']").count() == 0
                and card.get_by_role("button", name="构建 Author-Kit ZIP").is_disabled()
                and page.evaluate("exportState().version.id") == "version-1"
            )
        if observable == "build-failure":
            card = workspace.locator("[data-ui='author-kit-package']")
            failure = card.locator("[data-ui='export-build-failure']")
            if failure.count() != 1:
                return False
            return (
                failure.inner_text() == expectation
                and card.locator("[data-ui='export-download']").count() == 0
                and card.get_by_role("button", name="重试构建 ZIP").is_enabled()
                and page.evaluate("exportState().version.id") == "version-1"
            )
        if observable == "archive-identity":
            archive = workspace.locator("[data-ui='export-archive-identity']")
            if archive.count() != 1:
                return False
            return (
                archive.locator(".export-archive-name").inner_text().endswith(expectation)
                and archive.locator(".export-archive-sha").get_attribute("title") == "a" * 64
                and archive.locator(".export-archive-entries").inner_text().endswith("12")
                and archive.locator(".export-archive-ready-at").count() == 1
                and workspace.locator("[data-ui='export-download']").is_enabled()
            )
        if observable == "old-archive-download":
            download = samples.get("download")
            card = workspace.locator("[data-ui='export-version']")
            if download is None or card.locator(".export-new-version-prompt").count() != 1:
                return False
            return (
                download.suggested_filename == expectation
                and download.url.startswith(f"{self.origin}/")
                and page.url == samples["start_url"]
                and card.locator("h3").inner_text() == "旧版本（来源已变化）"
                and workspace.locator("[data-ui='export-preflight'] .export-state-chip").inner_text() == "stale/refresh_required"
                and workspace.locator("[data-ui='export-freeze']").is_disabled()
            )
        if observable == "aligned-actions":
            actions = workspace.locator("button:visible, .export-download:visible, [data-ui='export-table-scroll']").all()
            boxes = [action.bounding_box() for action in actions]
            cards = workspace.locator(".export-card").all()
            tops = [card.bounding_box() for card in cards]
            overlapped = any(tops[index]["y"] + tops[index]["height"] > tops[index + 1]["y"] + 1 for index in range(len(tops) - 1))
            return (
                str(int(min(box["height"] for box in boxes))) == expectation
                and not overlapped
                and workspace.locator("[data-ui='export-comparison-table'] thead th[data-lane]").count() == 4
                and workspace.locator("[data-ui='export-download']").is_visible()
                and workspace.locator("[data-ui='export-handoff']").is_visible()
            )
        if observable == "local-scroll":
            scroll = workspace.locator("[data-ui='export-table-scroll']").first
            headers = workspace.locator("[data-ui='export-comparison-table']").first.locator("thead th")
            clipped = [
                action.bounding_box()["x"] + action.bounding_box()["width"] > page.viewport_size["width"] + 1
                for action in workspace.locator("button:visible, .export-download:visible").all()
            ]
            escaping = workspace.evaluate("""node => Array.from(node.querySelectorAll('*'))
                .filter(item => !item.closest('[data-ui="export-table-scroll"]'))
                .some(item => item.getBoundingClientRect().right > window.innerWidth + 1)""")
            return (
                not escaping
                and page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
                and ",".join(headers.evaluate_all("nodes => nodes.map(node => node.textContent)")) == expectation
                and headers.first.get_attribute("scope") == "col"
                and workspace.locator("[data-ui='export-comparison-table'] tbody th").first.get_attribute("scope") == "row"
                and scroll.evaluate("node => node.scrollWidth >= node.clientWidth && getComputedStyle(node).overflowX === 'auto'")
                and not any(clipped)
            )
        if observable == "long-text-contained":
            note = workspace.locator(".export-cell-note").first
            identity = workspace.locator("[data-ui='export-version'] .export-identity")
            # An ancestor hides horizontal overflow, so unwrapped text is clipped rather than growing the document.
            clipped = workspace.evaluate("""node => Array.from(node.querySelectorAll('*'))
                .filter(item => !item.closest('[data-ui="export-table-scroll"]'))
                .some(item => item.getBoundingClientRect().right > window.innerWidth + 1)""")
            return (
                page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
                and not clipped
                and identity.get_attribute("title") == expectation
                and note.inner_text().endswith("只会按字面渲染。")
                and "onerror" in note.inner_text()
                and workspace.locator(".export-round-prompt").first.inner_text().endswith("../../etc/passwd")
                and workspace.locator("[data-ui='export-comparison-round']").first.get_attribute("data-round") == "1"
            )
        if observable == "stacked-cells":
            cells = workspace.locator("[data-ui='export-comparison-table'] tbody tr").first.locator("[data-ui='export-manual-cell']")
            boxes = [cells.nth(index).bounding_box() for index in range(cells.count())]
            actions = workspace.locator("button:visible").all()
            widths = [action.bounding_box()["width"] for action in actions]
            heights = [action.bounding_box()["height"] for action in actions]
            escaping = workspace.evaluate("""node => Array.from(node.querySelectorAll('*'))
                .filter(item => !item.closest('[data-ui="export-table-scroll"]'))
                .some(item => item.getBoundingClientRect().right > window.innerWidth + 1)""")
            return (
                not escaping
                and page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
                and ",".join(cells.evaluate_all("nodes => nodes.map(node => node.dataset.lane)")) == expectation
                and len(boxes) == 2
                and boxes[1]["y"] >= boxes[0]["y"] + boxes[0]["height"] - 1
                and min(heights) >= 44
                and min(widths) >= workspace.locator(".export-card").first.bounding_box()["width"] * 0.8
            )
        if observable == "keyboard-path":
            stops = samples.get("tab_stops") or []
            required = expectation.split(",")
            positions = [stops.index(stop) for stop in required if stop in stops]
            return (
                len(positions) == len(required)
                and positions == sorted(positions)
                and stops.count(required[0]) >= 2
                and workspace.locator("fieldset legend").count() == 1
                and workspace.locator("[data-ui='export-comparison-table'] caption").count() >= 1
                and workspace.locator("[role='status']").count() == 1
            )
        if observable == "reduced-motion-recovery":
            failure = workspace.locator("[data-ui='export-build-failure']")
            if failure.count() != 1:
                return False
            motion = failure.evaluate("node => { const style = getComputedStyle(node); return `${style.animationName}|${style.transitionDuration}`; }")
            return (
                page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
                and failure.inner_text() == expectation
                and motion == "none|0s"
                and workspace.locator("[role='alert']").count() == 1
                and workspace.locator("[data-ui='export-download']").count() == 0
                and page.evaluate("document.activeElement?.dataset?.ui") == "export-build"
            )
        if observable == "seeded-new-eval":
            card = page.locator("[data-ui='new-eval-version']")
            if card.count() != 1:
                return False
            started = [item for item in page.evaluate("window.__ui5Requests") if item["method"] == "POST" and item["path"].startswith("/api/eval")]
            return (
                card.locator(".export-identity").inner_text() == expectation
                and card.locator(".export-identity").get_attribute("title") == "version-1"
                and page.locator("#create-section").is_visible()
                and page.locator("#prompt").is_disabled()
                and not started
            )
        if observable == "package-inventory":
            card = workspace.locator("[data-ui='author-kit-package']")
            contents = card.locator("[data-ui='package-contents-list'] li")
            exclusions = card.locator("[data-ui='package-exclusions-list'] li")
            if contents.count() != 7 or exclusions.count() != 5:
                return False
            text = card.text_content()
            return (
                contents.nth(6).inner_text() == expectation
                and "沙箱" not in text
                and all(word not in text for word in ("workspace/", "/sandbox", "PRIVATE_"))
                and "node_modules" in exclusions.nth(0).inner_text()
                and "excluded.json" in exclusions.nth(3).inner_text()
                and "不做凭据扫描" in exclusions.nth(4).inner_text()
            )
        if observable == "merged-comparison":
            comparison = workspace.locator("[data-ui='export-comparison']")
            columns = comparison.locator("[data-ui='export-comparison-table'] thead th[data-lane]")
            prompts = comparison.locator(".export-round-prompt")
            first = prompts.nth(0).inner_text()
            return (
                ",".join(columns.evaluate_all("nodes => nodes.map(node => node.textContent)")[:2]) == expectation
                and prompts.count() == 2
                and first == "第 1 轮的用户请求"
                and comparison.locator(".export-round-prompt", has_text=first).count() == 1
                and not page.evaluate("Boolean(window.__ui5Injected)")
                and comparison.locator("img").count() == 0
                and "onerror" in comparison.locator(".export-cell-note").nth(0).inner_text()
                and page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
            )
        if observable == "evidence-separation":
            comparison = workspace.locator("[data-ui='export-comparison']")
            appendix = comparison.locator("[data-ui='export-evidence-appendix']")
            regression = comparison.locator("[data-ui='export-final-regression']")
            items = appendix.locator("[data-ui='export-evidence-list'] li")
            if items.count() != 1 or regression.count() != 1:
                return False
            return (
                appendix.locator("h5").inner_text() == expectation
                and "确定性检查已通过" in items.nth(0).inner_text()
                and "确定性检查已通过" not in comparison.locator("[data-ui='export-manual-cell']").nth(0).inner_text()
                and appendix.locator("input, button, select, textarea").count() == 0
                and regression.locator("[data-ui='export-comparison-table']").count() == 1
            )
        if observable == "frozen-identity":
            card = workspace.locator("[data-ui='export-version']")
            identity = card.locator(".export-identity")
            if identity.count() != 1:
                return False
            return (
                identity.get_attribute("title") == "version-1"
                and card.locator(".export-version-fingerprint").get_attribute("title") == "f" * 64
                and card.locator(".export-version-frozen-at").count() == 1
                and card.locator(".export-version-immutable").inner_text() == expectation
            )
        if observable == "idempotent-version":
            return (
                workspace.locator(".export-operation-status").inner_text() == expectation
                and workspace.locator("[data-ui='export-version']").count() == 1
                and workspace.locator("[data-ui='export-version'] .export-identity").count() == 1
                and page.evaluate("exportState().version.id") == "version-1"
            )
        if observable == "old-version":
            card = workspace.locator("[data-ui='export-version']")
            prompt = card.locator(".export-new-version-prompt")
            if prompt.count() != 1:
                return False
            return (
                prompt.inner_text() == expectation
                and card.locator("h3").inner_text() == "旧版本（来源已变化）"
                and card.locator(".export-identity").get_attribute("title") == "version-1"
                and card.locator(".export-version-immutable").count() == 0
            )
        if observable == "blocked-candidate":
            blocked = workspace.locator("[data-ui='export-lane-blocked']")
            if blocked.count() != 1:
                return False
            reason = blocked.locator(".export-lane-blocked-reason").inner_text()
            return (
                workspace.locator("label.export-lane-card").count() == 0
                and blocked.locator("[data-ui='export-lane-return']").get_attribute("data-return-action") == expectation
                and ("人工复核" if expectation == "return_to_review" else "Checkpoint") in reason
                and workspace.get_by_role("button", name="检查导出条件").is_disabled()
            )
        if observable == "selection-cap":
            status = workspace.locator(".export-operation-status")
            return (
                status.count() == 1
                and status.inner_text() == expectation
                and len(page.evaluate("exportState().selectedLaneIds")) == 2
                and "lane-3" not in json.dumps(page.evaluate("window.__ui5Requests"))
                # The rejected checkbox is disabled by the same render, so focus must land on the reason.
                and page.evaluate("document.activeElement?.className || ''") == "export-operation-status"
            )
        raise AssertionError(f"unknown UI5 observable: {observable}")

    def _execute_ui5_row(self, row, negative):
        self.assertEqual(set(row), {"id", "fixture", "actions", "observable", "expectation", "negative", "viewport", "identity"})
        self.assertEqual(set(row["identity"]), {"draft_id", "lane_set_id", "version_id"})
        config = row["negative"] if negative else row["fixture"]
        context, page = self._ui5_context(config, row["viewport"])
        samples = {"id": row["id"], "negative": negative, "config": config, "fresh_context": True}
        try:
            for action in row["actions"]:
                self._perform_ui5_action(page, action, samples)
            samples["result"] = self._observe_ui5(page, row["observable"], row["expectation"], samples)
            self._ui5_runtime_samples.append({"id": samples["id"], "negative": negative, "fresh_context": samples["fresh_context"], "result": samples["result"]})
            return samples["result"]
        finally:
            context.close()

    def _run_ui5_matrix(self):
        completed = []
        self._ui5_runtime_samples = []
        for row in UI5_STATE_MATRIX:
            positive = self._execute_ui5_row(row, negative=False)
            negative = self._execute_ui5_row(row, negative=True)
            if not positive or negative:
                raise AssertionError(f"{row['id']} did not distinguish its declared runtime predicate: positive={positive}, negative={negative}")
            samples = [sample for sample in self._ui5_runtime_samples if sample["id"] == row["id"]]
            if [sample["negative"] for sample in samples] != [False, True] or not all(sample["fresh_context"] for sample in samples):
                raise AssertionError(f"{row['id']} did not record fresh positive and negative samples")
            completed.append(row["id"])
        self.assertEqual(tuple(completed), tuple(row["id"] for row in UI5_STATE_MATRIX))
        self._ui5_completed_rows = tuple(completed)

    def test_literal_ui5_matrix_positive_and_controlled_negative(self):
        self._run_ui5_matrix()

    def test_ui5_matrix_is_literal_generic_complete_and_unsubstituted(self):
        source = Path(__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        methods = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
        matrix = next(node for node in tree.body if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "UI5_STATE_MATRIX" for target in node.targets))
        self.assertIsInstance(matrix.value, ast.Tuple)
        self.assertEqual(len(matrix.value.elts), UI5_ROW_COUNT)
        expected_ids = [f"UI5-{index:02d}" for index in range(1, UI5_ROW_COUNT + 1)]
        literal_ids = []
        for row in matrix.value.elts:
            self.assertIsInstance(row, ast.Dict)
            keys = [key.value for key in row.keys if isinstance(key, ast.Constant)]
            self.assertEqual(keys, ["id", "fixture", "actions", "observable", "expectation", "negative", "viewport", "identity"])
            self.assertTrue(all(isinstance(value, (ast.Dict, ast.List, ast.Constant)) for value in row.values))
            literal_ids.append(row.values[0].value)
        self.assertEqual(literal_ids, expected_ids)
        executor = methods["_execute_ui5_row"]
        runner = methods["_run_ui5_matrix"]
        executor_source = ast.get_source_segment(source, executor)
        fixture_source = ast.get_source_segment(source, methods["_ui5_context"])
        self.assertNotIn("UI5-", executor_source)
        self.assertNotIn("expectation", fixture_source)
        for field in ("id", "fixture", "actions", "observable", "expectation", "negative", "viewport", "identity"):
            self.assertIn(f'row["{field}"]', source, f"unused literal field: {field}")
        execution_calls = []
        for method in methods.values():
            for node in ast.walk(method):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "_execute_ui5_row":
                    execution_calls.append(method.name)
        self.assertEqual(execution_calls, ["_run_ui5_matrix", "_run_ui5_matrix"])
        self.assertEqual(sum(isinstance(node, ast.For) and isinstance(node.iter, ast.Name) and node.iter.id == "UI5_STATE_MATRIX" for node in ast.walk(runner)), 1)
        self.assertFalse(any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id.startswith("test_ui5_") for node in ast.walk(tree)))
        self.assertFalse(any(isinstance(node, ast.Compare) and any(isinstance(item, ast.Constant) and isinstance(item.value, str) and item.value.startswith("UI5-") for item in [node.left, *node.comparators]) for node in ast.walk(executor)))

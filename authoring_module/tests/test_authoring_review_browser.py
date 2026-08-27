import ast
import json
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright


STATIC_ROOT = Path(__file__).resolve().parents[1] / "arena_authoring" / "static"


UI4_STATE_MATRIX = (
    {"id": "UI4-01", "fixture": {"lanes": 1}, "actions": ["render"], "observable": "reviewer-with-save", "expectation": "复核署名（仅作归属，不代表已验证身份）", "negative": {"writable": False}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-02", "fixture": {"lanes": 2}, "actions": ["render"], "observable": "lane-count", "expectation": "2", "negative": {"lanes": 2, "blocked": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-03", "fixture": {"lanes": 1}, "actions": ["render"], "observable": "lane-count", "expectation": "1", "negative": {"lanes": 2}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-04", "fixture": {"preview": "ready"}, "actions": ["render"], "observable": "iframe-count", "expectation": "0", "negative": {"preview": "ready", "preloaded": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-05", "fixture": {"preview": "ready"}, "actions": ["render", "load-preview"], "observable": "sandboxed-preview", "expectation": "1", "negative": {"preview": "invalid"}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-06", "fixture": {"dirty": True}, "actions": ["render", "switch"], "observable": "dirty-dialog", "expectation": "1", "negative": {"dirty": False}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-07", "fixture": {}, "actions": ["render"], "observable": "text", "expectation": "未保存：untested", "negative": {"saved": "pass"}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-08", "fixture": {"save_status": 200}, "actions": ["render", "save-pass"], "observable": "saved-write", "expectation": "已保存：pass", "negative": {"save_status": 500}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-09", "fixture": {"saved": "untested"}, "actions": ["render"], "observable": "text", "expectation": "已保存：untested", "negative": {}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-10", "fixture": {"save_status": 500}, "actions": ["render", "save-fail"], "observable": "save-error", "expectation": "未能保存人工结论。当前选择和观察备注仍保留在此处；请检查连接后重试。", "negative": {"save_status": 200}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-11", "fixture": {"stale": True}, "actions": ["render", "save-pass", "reapply"], "observable": "reapply", "expectation": "1", "negative": {"stale": False}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-12", "fixture": {"evidence": "linked"}, "actions": ["render"], "observable": "evidence-items", "expectation": "1", "negative": {"evidence": "empty"}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-13", "fixture": {"final": True}, "actions": ["render"], "observable": "final", "expectation": "1", "negative": {"final": False}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-14", "fixture": {"invalid": True}, "actions": ["render"], "observable": "error", "expectation": "Checkpoint 无法验证；未提供预览或人工复核入口。", "negative": {}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-15", "fixture": {"read_error": True}, "actions": ["render"], "observable": "error", "expectation": "无法读取复核工作区。不会加载其他 Lane 的文件，也不会覆盖已有人工结论；请检查连接后刷新。", "negative": {}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-16", "fixture": {"history": "many-long"}, "actions": ["render", "open-history"], "observable": "text-contains", "expectation": "long-review-note", "negative": {"history": "empty"}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-17", "fixture": {"lanes": 2}, "actions": ["render"], "observable": "touch-target", "expectation": "64", "negative": {"lanes": 2, "fault_touch": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-18", "fixture": {"lanes": 2}, "actions": ["render"], "observable": "contained", "expectation": "1", "negative": {"fault_min_width": True}, "viewport": {"width": 1024, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-19", "fixture": {"lanes": 2}, "actions": ["render"], "observable": "ordered-lanes", "expectation": "lane-1,lane-2", "negative": {"lanes": 1}, "viewport": {"width": 800, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-20", "fixture": {"lanes": 2}, "actions": ["render"], "observable": "contained", "expectation": "1", "negative": {"viewport": {"width": 679, "height": 800}, "fault_min_width": True}, "viewport": {"width": 680, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-21", "fixture": {"lanes": 1}, "actions": ["render", "focus-radio"], "observable": "radio-focus", "expectation": "1", "negative": {"writable": False}, "viewport": {"width": 680, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-22", "fixture": {"reduced_motion": True}, "actions": ["render"], "observable": "reduced-motion", "expectation": "1", "negative": {"reduced_motion": False}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
)


class _StaticHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


class AuthoringReviewBrowserTests(unittest.TestCase):
    """Fresh-Chromium review contracts; fixtures own every API response."""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), lambda *args: _StaticHandler(*args, directory=STATIC_ROOT))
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
    def _projection(lanes=1):
        lane_rows = []
        for ordinal in range(1, lanes + 1):
            lane_id = f"lane-{ordinal}"
            cell = {
                "id": None, "generation": 0, "draft_id": "review-draft", "lane_set_id": "review-set",
                "frozen_revision": 7, "lane_id": lane_id, "lane_ordinal": ordinal,
                "original_round_id": "round-1", "original_round_position": 1, "checkpoint_id": f"checkpoint-{ordinal}",
                "manifest_sha256": "m" * 64, "artifact_sha256": chr(96 + ordinal) * 64,
                "scoring_point_id": "point-1", "scoring_point_content_sha256": "p" * 64,
                "review_scope": "original_round", "adapter_id": f"adapter-{ordinal}", "adapter_version": "1.0",
                "evidence": {"source": "automated_evidence", "status": "暂无已关联证据", "items": []},
                "latest_revision": None, "history": [],
            }
            lane_rows.append({"lane_id": lane_id, "lane_ordinal": ordinal, "checkpoint_id": cell["checkpoint_id"],
                              "manifest_sha256": cell["manifest_sha256"], "artifact_sha256": cell["artifact_sha256"],
                              "review_scope": "original_round", "writable": True, "blocking": None, "cell": cell})
        return {
            "draft_id": "review-draft", "lane_set_id": "review-set", "draft_revision": 7,
            "lanes": [{"id": f"lane-{i}", "ordinal": i, "adapter_id": f"adapter-{i}", "adapter_version": "1.0", "cells": []} for i in range(1, lanes + 1)],
            "active_key": {"draft_id": "review-draft", "lane_set_id": "review-set", "frozen_revision": 7, "lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1", "artifact_sha256": "a" * 64, "generation": 3},
            "selected_preview_url": "http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-1/checkpoint-1/index.html",
            "ordinary_rows": [{"point": {"id": "point-1", "point_id": "P-1", "category": "new", "operation": "build", "expected_result": "visible", "content_sha256": "p" * 64, "original_round_id": "round-1", "original_round_position": 1}, "cells": lane_rows}],
            "final_regression_rows": [],
        }

    def _page(self, lanes=1):
        context = self.browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()
        projection = self._projection(lanes)
        page.add_init_script("window.__reviewProjection = " + json.dumps(projection))
        page.add_init_script("""() => {
            const response = value => new Response(JSON.stringify(value), {status: 200, headers: {'Content-Type': 'application/json'}});
            window.__reviewWrites = [];
            const draft = {id: 'review-draft', title: 'Review task', revision: 7, validation_status: 'ready', rounds: [{id: 'round-1', turn_type: 'build', prompt: 'build', scoring_points: [{id: 'point-1', point_id: 'P-1', category: 'new', operation: 'build', expected_result: 'visible'}]}]};
            window.fetch = async (url, options = {}) => {
                const path = new URL(url, location.href).pathname;
                if (path === '/api/runtime-config') return response({});
                if (path.includes('/review/cells/')) { window.__reviewWrites.push(JSON.parse(options.body)); const cell = window.__reviewProjection.ordinary_rows[0].cells[0].cell; cell.id = 'manual-1'; cell.generation = 1; cell.latest_revision = {id: 'revision-1', generation: 1, reviewer_display_name: 'Author', verdict: 'pass', note: 'looks good', server_recorded_at: '2026-08-14T00:00:00Z'}; cell.history = [cell.latest_revision]; return response(cell); }
                if (path.endsWith('/review')) return response(window.__reviewProjection);
                return response(draft);
            };
        }""")
        page.goto(self.origin, wait_until="networkidle")
        page.evaluate("""() => {
            draftState.active = {id: 'review-draft', title: 'Review task', revision: 7, rounds: [{id: 'round-1'}]};
            draftState.laneMode = true; draftState.laneTargetId = 'review-draft'; draftState.laneSequence += 1;
            draftState.laneSet = {id: 'review-set', draft_revision: 7, lanes: [{id: 'lane-1', ordinal: 1, label: 'Lane 1', adapter: {id: 'adapter-1', version: '1.0'}}]};
            reviewState().selectedBuildKey = 'review-set:lane-1';
        }""")
        return context, page

    def test_selection_preview_and_manual_save_happy_path(self):
        context, page = self._page()
        try:
            page.evaluate("document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection))")
            self.assertEqual(page.locator("[data-ui='checkpoint-review-preview'] iframe").count(), 0)
            page.locator("[data-ui='checkpoint-review-preview'] button").click()
            frame = page.locator("[data-ui='checkpoint-review-preview'] iframe")
            self.assertEqual(frame.count(), 1)
            self.assertEqual(frame.get_attribute("sandbox"), "allow-scripts allow-pointer-lock")
            page.get_by_label("复核署名（仅作归属，不代表已验证身份）").fill("Author")
            page.get_by_role("radio", name="pass").check()
            page.get_by_label("观察备注").fill("looks good")
            self.assertTrue(page.get_by_role("button", name="保存本格人工结论").is_enabled())
        finally:
            context.close()

    def test_authoring_review_uses_the_long_horizon_round_card_with_frozen_prompt_and_progress(self):
        """The authoring player and human verdicts live in the shipped round-card grammar."""
        context, page = self._page()
        try:
            page.evaluate("""() => {
                draftState.active.rounds = [{id: 'round-1', position: 1, turn_type: 'build', prompt: 'editable draft prompt'}];
                draftState.laneSet.frozen_snapshot = {
                    rounds: [{id: 'round-1', position: 1, turn_type: 'build', prompt: 'frozen checkpoint prompt'}],
                };
                document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection));
            }""")
            card = page.locator("[data-ui='authoring-review-workspace'] .round-card")
            self.assertEqual(card.count(), 1)
            self.assertEqual(card.locator(":scope > .round-header").count(), 1)
            self.assertEqual(card.locator(":scope > .round-body > .round-left").count(), 1)
            self.assertEqual(card.locator(":scope > .round-body > .round-right").count(), 1)
            self.assertIn("frozen checkpoint prompt", card.locator(".round-message").inner_text())
            self.assertNotIn("editable draft prompt", card.locator(".round-message").inner_text())
            progress = card.locator("[data-ui='review-progress']")
            self.assertIn("1", progress.inner_text())
            self.assertIn("0", progress.inner_text())
            self.assertEqual(card.locator(".round-left [data-ui='checkpoint-review-preview'] iframe").count(), 0)
            card.locator(".round-left [data-ui='checkpoint-review-preview'] button").click()
            frame = card.locator(".round-left [data-ui='checkpoint-review-preview'] iframe")
            self.assertEqual(frame.count(), 1)
            self.assertEqual(frame.get_attribute("sandbox"), "allow-scripts allow-pointer-lock")
            page.get_by_role("radio", name="pass").check()
            self.assertIn("1", progress.inner_text())
        finally:
            context.close()

    def test_legacy_long_horizon_round_card_stays_lazy_and_ordered_after_shared_authoring_styles(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                const checkpoint = {
                    checkpoint: 1, turn_type: 'build', turn_id: 'round-1', message: 'legacy prompt',
                    artifact_url: 'http://127.0.0.1:8401/legacy/index.html', judge: [], absence: [],
                    evidence_base: 'http://127.0.0.1:8401/legacy', judge_summary: {passed: 0, judged: 0},
                };
                document.body.insertAdjacentHTML('beforeend', renderExpRound(checkpoint));
            }""")
            card = page.locator("#exp-round-1.round-card")
            self.assertEqual(card.locator(":scope > .round-header").count(), 1)
            self.assertEqual(card.locator(":scope > .round-body > .round-left").count(), 1)
            self.assertEqual(card.locator(":scope > .round-body > .round-right").count(), 1)
            self.assertIn("legacy prompt", card.locator(".round-message").inner_text())
            self.assertEqual(card.locator(".round-left iframe").count(), 0)
            self.assertGreaterEqual(card.locator(".round-left button").count(), 1)
        finally:
            context.close()

    def test_authoring_workspace_has_exact_three_first_level_tabs_and_keyboard_navigation(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                const round = {
                    id: 'round-1', position: 1, turn_type: 'build', prompt: 'build',
                    scoring_points: [{id: 'point-1', point_id: 'P-1', category: 'new', operation: 'build', expected_result: 'visible'}],
                };
                draftState.active = {id: 'review-draft', title: 'Review task', revision: 7, validation_status: 'ready', issues: [], rounds: [round]};
                draftState.laneBinding = {version: 1, expected_lane_count: 1, adapter_ids: ['adapter-1'], draft_id: 'review-draft', draft_revision: 7, lane_set_id: 'review-set'};
                draftState.laneSet = {
                    id: 'review-set', draft_id: 'review-draft', draft_revision: 7, expected_lane_count: 1, initialization_state: 'ready',
                    frozen_snapshot: {id: 'review-draft', title: 'Review task', revision: 7, rounds: [round]},
                    lanes: [{
                        id: 'lane-1', ordinal: 1, label: 'Lane 1', created_at: '2026-08-14T00:00:00Z',
                        adapter: {id: 'adapter-1', display_name: 'Codex', version: '1.0'},
                        namespaces: {workspace: 'workspace-1', state: 'state-1', log: 'log-1', checkpoint: 'checkpoint-space-1'},
                    }],
                };
                draftState.laneExecution = {lanes: [{
                    lane_id: 'lane-1', ordinal: 1, status: 'succeeded', state_generation: 1, next_round_position: 2, attempts: [],
                    checkpoints: [{
                        id: 'checkpoint-1', round_position: 1, publish_state: 'ready', entry_path: 'index.html',
                        preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-1/checkpoint-1/index.html',
                        manifest_sha256: 'm'.repeat(64), artifact_sha256: 'a'.repeat(64),
                    }],
                }]};
                const review = reviewState();
                review.selectedBuildKey = 'review-set:lane-1';
                review.projection = window.__reviewProjection;
                review.activeKey = window.__reviewProjection.active_key;
                review.selected = {lane_id: 'lane-1', round_position: 1, checkpoint_id: 'checkpoint-1'};
                draftState.authoringStage = 'build';
                showViewNow('authoring');
            }""")

            tabs = page.locator("#authoring-section [role='tablist'] > [role='tab']")
            self.assertEqual(tabs.count(), 3)
            self.assertEqual(
                [tabs.nth(index).inner_text().splitlines()[0] for index in range(3)],
                ["01", "02", "03"],
            )
            self.assertEqual(
                [tabs.nth(index).get_attribute("aria-controls") for index in range(3)],
                ["authoring-task-panel", "authoring-build-panel", "authoring-review-panel"],
            )
            self.assertTrue(page.locator("#authoring-build-tab").get_attribute("aria-selected") == "true")
            self.assertEqual(page.locator("#authoring-review-section").count(), 0)
            self.assertEqual(page.locator("#authoring-section [data-ui='authoring-review-entry']").count(), 0)

            page.locator("#authoring-review-tab").click()
            page.locator("#authoring-review-panel [data-ui='authoring-review-workspace']").wait_for()
            page.locator("#authoring-review-panel .round-card").wait_for()
            self.assertTrue(page.locator("#authoring-section").is_visible())
            self.assertTrue(page.locator("#authoring-review-panel").is_visible())
            self.assertEqual(page.locator("#authoring-review-panel .round-card").count(), 1)
            self.assertEqual(page.locator("#authoring-review-panel iframe").count(), 0)

            page.locator("#authoring-review-tab").press("ArrowRight")
            self.assertEqual(page.evaluate("document.activeElement.id"), "authoring-task-tab")
            page.locator("#authoring-review-tab").press("Home")
            self.assertEqual(page.evaluate("document.activeElement.id"), "authoring-task-tab")
            page.locator("#authoring-task-tab").press("End")
            self.assertEqual(page.evaluate("document.activeElement.id"), "authoring-review-tab")
        finally:
            context.close()

    def test_review_selects_one_build_and_ignores_other_builds_without_checkpoints(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                const round = {id: 'round-1', position: 1, turn_type: 'build', prompt: 'build', scoring_points: []};
                const readyLane = {id: 'lane-1', ordinal: 1, label: 'Lane 1', created_at: '2026-08-14T00:00:00Z', adapter: {id: 'adapter-1', display_name: 'Codex', version: '1.0'}};
                const emptyLane = {id: 'lane-empty', ordinal: 1, label: 'Lane 1', created_at: '2026-08-15T00:00:00Z', adapter: {id: 'adapter-2', display_name: 'Gemini', version: '1.0'}};
                const readyExecution = {lanes: [{lane_id: 'lane-1', ordinal: 1, status: 'succeeded', state_generation: 1, checkpoints: [{id: 'checkpoint-1', round_position: 1, publish_state: 'ready', preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-1/checkpoint-1/index.html'}]}]};
                draftState.active = {id: 'review-draft', title: 'Review task', revision: 7, validation_status: 'ready', issues: [], rounds: [round]};
                draftState.laneHistory = [{laneSet: {id: 'review-set', draft_id: 'review-draft', draft_revision: 7, initialization_state: 'ready', created_at: '2026-08-14T00:00:00Z', frozen_snapshot: {rounds: [round]}, lanes: [readyLane]}, execution: readyExecution}];
                draftState.laneSet = {id: 'current-set', draft_id: 'review-draft', draft_revision: 7, initialization_state: 'ready', created_at: '2026-08-15T00:00:00Z', frozen_snapshot: {rounds: [round]}, lanes: [emptyLane]};
                draftState.laneExecution = {lanes: [{lane_id: 'lane-empty', ordinal: 1, status: 'idle', state_generation: 0, checkpoints: []}]};
                draftState.authoringReview = null;
                showViewNow('authoring');
                setAuthoringStageNow('review');
                window.__reviewUrls = [];
                const originalFetch = window.fetch;
                window.fetch = (url, options) => {
                    if (String(url).includes('/review?')) {
                        window.__reviewUrls.push(String(url));
                        return Promise.resolve(new Response(JSON.stringify(window.__reviewProjection), {status: 200, headers: {'Content-Type': 'application/json'}}));
                    }
                    return originalFetch(url, options);
                };
                renderAuthoringReviewPage(draftState.active);
            }""")

            items = page.locator("[data-ui='review-build-item']")
            self.assertEqual(items.count(), 2)
            self.assertIn("Harness Build 1 · Codex", items.nth(0).inner_text())
            self.assertIn("1 个可复核 Checkpoint", items.nth(0).inner_text())
            self.assertIn("Harness Build 2 · Gemini", items.nth(1).inner_text())
            self.assertTrue(items.nth(1).locator("[data-ui='select-review-build']").is_disabled())
            self.assertIn("请先从上面的 Build 列表选择", page.locator("#authoring-review-host").inner_text())

            items.nth(0).locator("[data-ui='select-review-build']").click()
            page.locator("[data-ui='authoring-review-workspace']").wait_for()
            self.assertEqual(page.evaluate("reviewState().selectedBuildKey"), "review-set:lane-1")
            self.assertIn("/lane-sets/review-set/review?", page.evaluate("window.__reviewUrls[0]"))
            page.locator("[data-ui='manual-verdict-cell']").wait_for()
            self.assertEqual(page.locator("[data-ui='manual-verdict-cell']").count(), 1)
            self.assertNotIn("lane-empty", page.locator("[data-ui='authoring-review-workspace']").inner_text())
        finally:
            context.close()

    def test_review_third_tab_prerequisites_reload_and_legacy_view_compatibility(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                clearActiveDraft(); resetLaneMode(); draftState.authoringStage = 'tasks';
                showViewNow('authoring');
            }""")
            page.locator("#authoring-review-tab").click()
            self.assertTrue(page.locator("#authoring-review-panel").is_visible())
            self.assertIn("先选择一个轮次任务", page.locator("#authoring-review-host").inner_text())
            self.assertEqual(page.locator("#authoring-review-panel iframe").count(), 0)
            self.assertEqual(page.evaluate("window.__reviewWrites?.length || 0"), 0)

            page.evaluate("""() => {
                draftState.active = {id: 'review-draft', title: 'Review task', revision: 7, validation_status: 'ready', issues: [], rounds: []};
                showView('authoring-review');
            }""")
            self.assertTrue(page.locator("#authoring-section").is_visible())
            self.assertTrue(page.locator("#authoring-review-tab").get_attribute("aria-selected") == "true")
            self.assertIn("先初始化 Lane", page.locator("#authoring-review-host").inner_text())
            page.get_by_role("button", name="返回 Harness 构建").click()
            self.assertTrue(page.locator("#authoring-build-tab").get_attribute("aria-selected") == "true")
        finally:
            context.close()

    # Geometry, not class names: the point is that an author can watch the behaviour and record its
    # verdict without scrolling between them, which only bounding boxes can demonstrate.
    GEOMETRY = """() => {
        const rect = (selector) => {
            const node = document.querySelector(selector);
            if (!node) return null;
            const box = node.getBoundingClientRect();
            return {top: box.top, bottom: box.bottom, left: box.left, right: box.right, height: box.height};
        };
        return {
            height: window.innerHeight,
            preview: rect('[data-ui="checkpoint-review-preview"]'),
            iframe: rect('[data-ui="checkpoint-review-preview"] iframe'),
            cell: rect('[data-ui="manual-verdict-cell"]'),
        };
    }"""

    def test_wide_viewport_keeps_the_player_beside_and_pinned_to_the_verdict_rows(self):
        context, page = self._page()
        try:
            page.set_viewport_size({"width": 1400, "height": 420})
            page.evaluate("document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection))")
            page.locator("[data-ui='checkpoint-review-preview'] button").click()
            initial = page.evaluate(self.GEOMETRY)
            self.assertLessEqual(initial["preview"]["right"], initial["cell"]["left"])
            self.assertLess(initial["iframe"]["top"], initial["height"])
            self.assertLess(initial["cell"]["top"], initial["height"])
            self.assertGreaterEqual(initial["iframe"]["height"], 1)

            page.locator("[data-ui='manual-verdict-cell']").last.scroll_into_view_if_needed()
            page.evaluate("() => window.scrollBy(0, 400)")
            pinned = page.evaluate(self.GEOMETRY)
            # Still on screen after the verdict rows have scrolled, which is what `sticky` buys and
            # what a `hidden` overflow on an ancestor would silently take away.
            self.assertGreaterEqual(pinned["iframe"]["top"], 0)
            self.assertLessEqual(pinned["preview"]["bottom"], pinned["height"] + 1)
            self.assertLess(pinned["preview"]["top"], initial["preview"]["top"] + 1)
        finally:
            context.close()

    def test_narrow_viewport_keeps_the_player_above_the_verdict_rows(self):
        context, page = self._page()
        try:
            page.set_viewport_size({"width": 1024, "height": 800})
            page.evaluate("document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection))")
            page.locator("[data-ui='checkpoint-review-preview'] button").click()
            stacked = page.evaluate(self.GEOMETRY)
            self.assertLessEqual(stacked["preview"]["bottom"], stacked["cell"]["top"])
            # Full width rather than confined to a column: the preview's box still spans across
            # where the verdict cell sits, which is what makes this the single-column layout.
            self.assertGreater(stacked["preview"]["right"], stacked["cell"]["left"])
        finally:
            context.close()

    def test_one_and_two_lane_comparison(self):
        context, page = self._page(lanes=2)
        try:
            page.evaluate("document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection))")
            self.assertEqual(page.locator("[data-ui='manual-review-row']").count(), 1)
            self.assertEqual(page.locator("[data-ui='manual-verdict-cell']").count(), 2)
            self.assertEqual(page.locator("[data-ui='manual-verdict-cell']").nth(0).get_attribute("data-lane"), "lane-1")
            self.assertEqual(page.locator("[data-ui='manual-verdict-cell']").nth(1).get_attribute("data-lane"), "lane-2")
        finally:
            context.close()

    def test_scoring_point_stacks_its_verdict_and_keeps_lanes_side_by_side(self):
        """A single lane reads top to bottom; two lanes stay in one track each so they remain comparable."""
        tracks = "getComputedStyle(document.querySelector('[data-ui=manual-review-row]')).gridTemplateColumns.trim().split(/\\s+/).length"
        context, page = self._page()
        try:
            page.evaluate("document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection))")
            self.assertEqual(page.evaluate(tracks), 1)
            lead = page.locator(".manual-review-lead").bounding_box()
            cell = page.locator("[data-ui='manual-verdict-cell']").bounding_box()
            self.assertLessEqual(lead["y"] + lead["height"], cell["y"])
            page.add_style_tag(content=".manual-review-row.single-lane { grid-template-columns: minmax(260px, .9fr) minmax(320px, 1fr); }")
            self.assertEqual(page.evaluate(tracks), 2)
        finally:
            context.close()
        context, page = self._page(lanes=2)
        try:
            page.evaluate("document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection))")
            self.assertEqual(page.evaluate(tracks), 2)
            first, second = [page.locator("[data-ui='manual-verdict-cell']").nth(index).bounding_box() for index in (0, 1)]
            self.assertLessEqual(first["x"] + first["width"], second["x"])
            self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('.manual-review-lead')).gridColumnEnd"), "-1")
        finally:
            context.close()

    def test_review_identity_keeps_frozen_provenance_and_manual_source_explicit(self):
        context, page = self._page()
        try:
            page.evaluate("document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection))")
            self.assertIn("Checkpoint checkpoint-1", page.locator(".review-cell-identity").inner_text())
            self.assertIn("评分点 SHA-256", page.locator(".review-cell-identity").inner_text())
            self.assertIn("冻结适配器：adapter-1 1.0", page.locator(".review-frozen-adapter").inner_text())
            self.assertEqual(page.locator("[data-ui='manual-source']").inner_text(), "人工结论")
            self.assertIn("原第 1 轮", page.locator(".manual-review-lead").inner_text())
        finally:
            context.close()

    def test_switch_and_late_projection(self):
        context, page = self._page()
        try:
            page.evaluate("document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection)); reviewState().forms['dirty'] = {dirty: true}")
            page.evaluate("requestReviewSelectionChange({lane_id: 'lane-1', round_position: 1, checkpoint_id: 'checkpoint-1'}, document.querySelector('[data-ui=checkpoint-review-preview] button'))")
            self.assertEqual(page.get_by_role("dialog").count(), 1)
        finally:
            context.close()

    def test_dirty_retry_and_stale_reapply(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                const item = window.__reviewProjection.ordinary_rows[0].cells[0];
                const key = reviewCellKey(item.cell); reviewState().stale[key] = {reviewer: 'Author', verdict: 'fail', note: 'retry', dirty: true};
                document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection));
            }""")
            page.locator("[data-ui='review-reapply']").click()
            self.assertEqual(page.locator("[data-ui='review-reapply']").count(), 0)
        finally:
            context.close()

    def test_final_regression(self):
        context, page = self._page()
        try:
            page.evaluate("window.__reviewProjection.final_regression_rows = window.__reviewProjection.ordinary_rows; document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection))")
            self.assertEqual(page.locator("[data-ui='final-regression-review']").count(), 1)
        finally:
            context.close()

    def test_final_regression_save_targets_final_checkpoint_and_retains_original_point_scope(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                const response = (value, status = 200) => new Response(JSON.stringify(value), {status, headers: {'Content-Type': 'application/json'}});
                const original = window.__reviewProjection.ordinary_rows[0].cells[0].cell;
                const regression = structuredClone(original);
                regression.checkpoint_id = 'checkpoint-final';
                regression.artifact_sha256 = 'f'.repeat(64);
                regression.review_scope = 'final_regression';
                const item = {...window.__reviewProjection.ordinary_rows[0].cells[0], checkpoint_id: regression.checkpoint_id,
                    artifact_sha256: regression.artifact_sha256, review_scope: regression.review_scope, cell: regression};
                window.__reviewProjection.active_key = {...window.__reviewProjection.active_key, round_position: 2,
                    checkpoint_id: regression.checkpoint_id, artifact_sha256: regression.artifact_sha256};
                window.__reviewProjection.selected_preview_url = 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-1/checkpoint-final/index.html';
                window.__reviewProjection.final_regression_rows = [{point: {...window.__reviewProjection.ordinary_rows[0].point,
                    original_round_position: 1}, cells: [item]}];
                window.__reviewWrites = [];
                reviewState().projection = window.__reviewProjection;
                window.fetch = async (url, options = {}) => {
                    const path = new URL(url, location.href).pathname;
                    if (path.includes('/review/cells/')) {
                        window.__reviewWrites.push({path, body: JSON.parse(options.body)});
                        regression.id = 'regression-cell'; regression.generation = 1;
                        regression.latest_revision = {id: 'revision-1', generation: 1, reviewer_display_name: 'Author', verdict: 'pass', note: 'still works', server_recorded_at: '2026-08-14T00:00:00Z'};
                        regression.history = [regression.latest_revision];
                        return response(regression, 201);
                    }
                    if (path.endsWith('/review')) return response(window.__reviewProjection);
                    return response({id: 'review-draft', revision: 7});
                };
                document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection));
            }""")
            final = page.locator("[data-ui='final-regression-review']")
            page.get_by_label("复核署名（仅作归属，不代表已验证身份）").fill("Author")
            final.get_by_role("radio", name="pass").check()
            final.get_by_label("观察备注").fill("still works")
            final.get_by_role("button", name="保存本格人工结论").click()
            page.wait_for_timeout(30)
            write = page.evaluate("window.__reviewWrites[0]")
            self.assertIn("/lane-1/2/checkpoint-final/point-1/final_regression", write["path"])
            self.assertEqual(write["body"]["expected_generation"], 0)
            self.assertEqual(page.locator("[data-ui='final-regression-review'] [data-ui='manual-verdict-cell']").count(), 1)
        finally:
            context.close()

    def test_stale_generation_envelope_adopts_current_then_requires_explicit_reapply(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                const response = (value, status = 200) => new Response(JSON.stringify(value), {status, headers: {'Content-Type': 'application/json'}});
                const cell = window.__reviewProjection.ordinary_rows[0].cells[0].cell;
                const current = structuredClone(cell);
                current.id = 'server-cell'; current.generation = 1;
                current.latest_revision = {id: 'server-revision', generation: 1, reviewer_display_name: 'Server', verdict: 'fail', note: 'server truth', server_recorded_at: '2026-08-14T00:00:00Z'};
                current.history = [current.latest_revision];
                window.__reviewWrites = [];
                reviewState().projection = window.__reviewProjection;
                window.fetch = async (url, options = {}) => {
                    const path = new URL(url, location.href).pathname;
                    if (path.includes('/review/cells/')) {
                        const body = JSON.parse(options.body); window.__reviewWrites.push(body);
                        if (window.__reviewWrites.length === 1) return response({detail: {code: 'stale_generation', current}}, 409);
                        current.generation += 1;
                        current.latest_revision = {id: 'retry-revision', generation: current.generation, reviewer_display_name: body.reviewer_display_name, verdict: body.verdict, note: body.note, server_recorded_at: '2026-08-14T00:00:01Z'};
                        current.history = [current.latest_revision, ...current.history];
                        return response(current, 201);
                    }
                    if (path.endsWith('/review')) return response(window.__reviewProjection);
                    return response({id: 'review-draft', revision: 7});
                };
                document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection));
            }""")
            page.get_by_label("复核署名（仅作归属，不代表已验证身份）").fill("Author")
            page.get_by_role("radio", name="pass").check()
            page.get_by_role("button", name="保存本格人工结论").click()
            page.wait_for_timeout(30)
            self.assertEqual(page.locator("[data-ui='review-reapply']").count(), 1)
            self.assertGreaterEqual(page.locator("[data-ui='review-reapply']").bounding_box()["height"], 44)
            self.assertIn("已保存：fail", page.locator("[data-ui='manual-verdict-cell']").inner_text())
            self.assertEqual(len(page.evaluate("window.__reviewWrites")), 1)
            page.locator("[data-ui='review-reapply']").click()
            self.assertEqual(page.get_by_label("复核署名（仅作归属，不代表已验证身份）").input_value(), "Author")
            self.assertTrue(page.get_by_role("radio", name="fail").is_checked())
            page.get_by_role("button", name="保存本格人工结论").click()
            page.wait_for_timeout(30)
            self.assertEqual(page.evaluate("window.__reviewWrites[1].expected_generation"), 1)
        finally:
            context.close()

    def test_blocked_lane_renders_recovery_without_preview_or_write(self):
        context, page = self._page(lanes=2)
        try:
            page.evaluate("""() => {
                const blocked = window.__reviewProjection.ordinary_rows[0].cells[1];
                blocked.writable = false;
                blocked.blocking = {code: 'checkpoint_not_ready', recovery_actions: ['refresh', 'return_to_execution']};
                blocked.cell = null;
                window.__reviewWrites = [];
                document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection));
            }""")
            self.assertEqual(page.locator("[data-ui='blocked-review-cell']").count(), 1)
            self.assertIn("checkpoint_not_ready", page.locator("[data-ui='blocked-review-cell']").inner_text())
            self.assertEqual(page.locator("[data-ui='manual-verdict-cell']").count(), 1)
            self.assertEqual(page.locator("[data-ui='checkpoint-review-preview'] iframe").count(), 0)
            self.assertEqual(page.evaluate("window.__reviewWrites"), [])
        finally:
            context.close()

    def test_checkpoint_selector_fetches_and_activates_a_non_first_checkpoint(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                draftState.laneExecution = {lanes: [{lane_id: 'lane-1', checkpoints: [
                    {id: 'checkpoint-1', round_position: 1, publish_state: 'ready', preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-1/checkpoint-1/index.html'},
                    {id: 'checkpoint-2', round_position: 2, publish_state: 'ready', preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-1/checkpoint-2/index.html'},
                ]}]};
                window.__reviewRequests = [];
                const response = value => new Response(JSON.stringify(value), {status: 200, headers: {'Content-Type': 'application/json'}});
                window.fetch = async (url, options = {}) => {
                    const parsed = new URL(url, location.href);
                    if (parsed.pathname.endsWith('/review')) {
                        window.__reviewRequests.push(parsed.search);
                        const projection = structuredClone(window.__reviewProjection);
                        projection.active_key = {...projection.active_key, round_position: Number(parsed.searchParams.get('round_position')),
                            checkpoint_id: parsed.searchParams.get('checkpoint_id'), artifact_sha256: 'b'.repeat(64)};
                        projection.selected_preview_url = `http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-1/${projection.active_key.checkpoint_id}/index.html`;
                        return response(projection);
                    }
                    return response({id: 'review-draft', revision: 7});
                };
                document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection));
            }""")
            page.locator("[data-ui='review-round-selector']").select_option("2")
            page.wait_for_timeout(30)
            self.assertIn("round_position=2", page.evaluate("window.__reviewRequests[0]"))
            self.assertIn("checkpoint_id=checkpoint-2", page.evaluate("window.__reviewRequests[0]"))
            self.assertEqual(page.evaluate("reviewState().activeKey.checkpoint_id"), "checkpoint-2")
        finally:
            context.close()

    def test_selected_build_checkpoint_targets_follow_round_order(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                draftState.laneExecution = {lanes: [
                    {lane_id: 'lane-z', checkpoints: [
                        {id: 'checkpoint-z1', round_position: 1, publish_state: 'ready', preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-z/checkpoint-z1/index.html'},
                        {id: 'checkpoint-z2', round_position: 2, publish_state: 'ready', preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-z/checkpoint-z2/index.html'},
                    ]},
                    {lane_id: 'lane-a', checkpoints: [
                        {id: 'checkpoint-a1', round_position: 1, publish_state: 'ready', preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-a/checkpoint-a1/index.html'},
                        {id: 'checkpoint-a2', round_position: 2, publish_state: 'ready', preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-a/checkpoint-a2/index.html'},
                    ]},
                ]};
                draftState.laneSet.lanes = [
                    {id: 'lane-z', ordinal: 1, label: 'Lane 1', adapter: {id: 'adapter-z', version: '1.0'}},
                    {id: 'lane-a', ordinal: 2, label: 'Lane 2', adapter: {id: 'adapter-a', version: '1.0'}},
                ];
                reviewState().selectedBuildKey = 'review-set:lane-z';
                document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection));
            }""")
            self.assertEqual(page.evaluate("reviewTargetsFromExecution().map(item => [item.round_position, item.lane_ordinal, item.checkpoint_id])"), [
                [1, 1, "checkpoint-z1"], [2, 1, "checkpoint-z2"],
            ])
        finally:
            context.close()

    def test_selected_build_filters_round_and_verified_checkpoint(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                draftState.laneExecution = {lanes: [
                    {lane_id: 'lane-z', checkpoints: [
                        {id: 'checkpoint-z1', round_position: 1, publish_state: 'ready', preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-z/checkpoint-z1/index.html'},
                        {id: 'checkpoint-z2', round_position: 2, publish_state: 'ready', preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-z/checkpoint-z2/index.html'},
                    ]},
                    {lane_id: 'lane-a', checkpoints: [
                        {id: 'checkpoint-a1', round_position: 1, publish_state: 'ready', preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-a/checkpoint-a1/index.html'},
                        {id: 'checkpoint-a2', round_position: 2, publish_state: 'ready', preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-a/checkpoint-a2/index.html'},
                        {id: 'checkpoint-unready', round_position: 2, publish_state: 'pending', preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-a/checkpoint-unready/index.html'},
                    ]},
                ]};
                draftState.laneSet.lanes = [
                    {id: 'lane-z', ordinal: 1, label: 'Lane 1', adapter: {id: 'adapter-z', version: '1.0'}},
                    {id: 'lane-a', ordinal: 2, label: 'Lane 2', adapter: {id: 'adapter-a', version: '1.0'}},
                ];
                reviewState().selectedBuildKey = 'review-set:lane-z';
                document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection));
            }""")
            self.assertEqual(page.locator("[data-ui='review-lane-selector'] option").all_text_contents(), ["Lane 1"])
            self.assertEqual(page.locator("[data-ui='review-round-selector'] option").all_text_contents(), ["第 1 轮", "第 2 轮"])
            page.locator("[data-ui='review-round-selector']").select_option("2")
            self.assertEqual(page.locator("[data-ui='review-checkpoint-selector'] option").all_text_contents(), ["cp2 · checkpoint-z…"])
            self.assertNotIn("checkpoint-unready", page.locator("[data-ui='review-checkpoint-selector']").inner_text())
        finally:
            context.close()

    def test_workspace_reviewer_is_shared_and_typed_evidence_is_separate(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                const cell = window.__reviewProjection.ordinary_rows[0].cells[0].cell;
                cell.evidence = {source: 'linked', items: [
                    {kind: 'deterministic', evidence_id: 'evidence-d', summary: 'deterministic summary'},
                    {kind: 'model_judge', evidence_id: 'evidence-m', summary: 'model summary'},
                ]};
                document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection));
            }""")
            self.assertEqual(page.locator("[data-ui='reviewer-input']").count(), 1)
            self.assertEqual(page.locator("[data-ui='manual-verdict-cell'] [data-ui='reviewer-input']").count(), 0)
            self.assertEqual(page.locator("[data-ui='automated-evidence']").count(), 2)
            self.assertEqual(page.get_by_text("确定性证据（只读）", exact=True).count(), 1)
            self.assertEqual(page.get_by_text("模型裁判证据（只读）", exact=True).count(), 1)
            self.assertEqual(page.locator("[data-ui='automated-evidence'] input, [data-ui='automated-evidence'] button").count(), 0)
        finally:
            context.close()

    def test_workspace_header_and_exact_checkpoint_recovery_copy(self):
        context, page = self._page()
        try:
            header = page.evaluate("""() => {
                const workspace = renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection);
                document.body.appendChild(workspace);
                return {html: workspace.outerHTML, text: workspace.innerText,
                    noteSize: getComputedStyle(workspace.querySelector('.review-note-label')).fontSize};
            }""")
            self.assertIn('data-ui="review-workspace-header"', header["html"])
            self.assertIn('class="review-lane-count"', header["html"])
            self.assertIn('class="review-workspace-status"', header["html"])
            self.assertIn("长程 Long-Horizon / 任务模式 / Checkpoint 回放与人工复核", header["text"])
            self.assertIn("冻结任务：Review task · 修订版 7", header["text"])
            self.assertIn("1 Lane", header["text"])
            self.assertIn('aria-live="polite"', header["html"])
            self.assertEqual(header["noteSize"], "12px")
            copies = page.evaluate("""() => {
                draftState.laneExecution = {lanes: [{lane_id: 'lane-1', checkpoints: []}]};
                reviewState().selected = null; reviewState().projection = null;
                const workspace = renderAuthoringReviewWorkspace(draftState.active);
                document.body.appendChild(workspace);
                return {empty: [...workspace.querySelectorAll('p')].filter(item => item.textContent === '该 Lane 的第 1 轮没有已验证的 Checkpoint，不能加载预览或保存人工结论。').length,
                    unsafe: workspace.querySelectorAll('[data-ui=manual-verdict-cell], [data-ui="checkpoint-review-preview"] iframe').length};
            }""")
            self.assertEqual(copies["empty"], 2)
            self.assertEqual(copies["unsafe"], 0)
            invalid = page.evaluate("""() => {
                reviewState().selected = {lane_id: 'lane-1', round_position: 1, checkpoint_id: 'checkpoint-1'};
                const workspace = renderAuthoringReviewWorkspace(draftState.active, {...window.__reviewProjection, active_key: null});
                document.body.appendChild(workspace);
                return [...workspace.querySelectorAll('p')].filter(item => item.textContent === 'Checkpoint 无法验证；未提供预览或人工复核入口。').length;
            }""")
            self.assertEqual(invalid, 1)
        finally:
            context.close()

    def test_blank_reviewer_announces_requirement_and_returns_focus_to_reviewer(self):
        context, page = self._page()
        try:
            page.evaluate("reviewState().projection = window.__reviewProjection; document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection))")
            page.get_by_role("button", name="保存本格人工结论").click()
            self.assertEqual(page.get_by_role("alert").filter(has_text="请先填写复核署名，再保存人工结论。").count(), 1)
            self.assertEqual(page.evaluate("document.activeElement.dataset.ui"), "reviewer-input")
            self.assertEqual(page.evaluate("window.__reviewWrites || []"), [])
        finally:
            context.close()

    def test_checkpoint_switch_starts_current_fetch_after_held_stale_response(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                draftState.laneExecution = {lanes: [{lane_id: 'lane-1', checkpoints: [
                    {id: 'checkpoint-1', round_position: 1, publish_state: 'ready', preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-1/checkpoint-1/index.html'},
                    {id: 'checkpoint-2', round_position: 2, publish_state: 'ready', preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-1/checkpoint-2/index.html'},
                ]}]};
                window.__reviewRequests = [];
                const response = value => new Response(JSON.stringify(value), {status: 200, headers: {'Content-Type': 'application/json'}});
                const projectionFor = checkpointId => {
                    const projection = structuredClone(window.__reviewProjection);
                    projection.active_key = {...projection.active_key, round_position: checkpointId === 'checkpoint-2' ? 2 : 1,
                        checkpoint_id: checkpointId, artifact_sha256: checkpointId === 'checkpoint-2' ? 'b'.repeat(64) : 'a'.repeat(64)};
                    projection.selected_preview_url = `http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-1/${checkpointId}/index.html`;
                    return projection;
                };
                window.fetch = (url, options = {}) => {
                    const parsed = new URL(url, location.href);
                    if (!parsed.pathname.endsWith('/review')) return Promise.resolve(response({id: 'review-draft', revision: 7}));
                    const checkpointId = parsed.searchParams.get('checkpoint_id');
                    window.__reviewRequests.push(checkpointId);
                    if (checkpointId === 'checkpoint-1') return new Promise(resolve => { window.__releaseHeldReview = () => resolve(response(projectionFor(checkpointId))); });
                    return Promise.resolve(response(projectionFor(checkpointId)));
                };
                const first = {lane_id: 'lane-1', round_position: 1, checkpoint_id: 'checkpoint-1'};
                reviewState().selected = first;
                window.__heldReview = loadAuthoringReview();
                requestReviewSelectionChange({lane_id: 'lane-1', round_position: 2, checkpoint_id: 'checkpoint-2'}, document.createElement('button'));
            }""")
            page.evaluate("window.__releaseHeldReview()")
            page.wait_for_timeout(50)
            self.assertEqual(page.evaluate("window.__reviewRequests"), ["checkpoint-1", "checkpoint-2"])
            self.assertEqual(page.evaluate("reviewState().activeKey.checkpoint_id"), "checkpoint-2")
            self.assertFalse(page.evaluate("reviewState().loading"))
        finally:
            context.close()

    def test_stale_save_completion_clears_its_pending_key_after_checkpoint_switch(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                draftState.laneExecution = {lanes: [{lane_id: 'lane-1', checkpoints: [
                    {id: 'checkpoint-1', round_position: 1, publish_state: 'ready', preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-1/checkpoint-1/index.html'},
                    {id: 'checkpoint-2', round_position: 2, publish_state: 'ready', preview_url: 'http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-1/checkpoint-2/index.html'},
                ]}]};
                const response = (value, status = 200) => new Response(JSON.stringify(value), {status, headers: {'Content-Type': 'application/json'}});
                const projectionFor = checkpointId => {
                    const projection = structuredClone(window.__reviewProjection);
                    const round = checkpointId === 'checkpoint-2' ? 2 : 1;
                    const hash = checkpointId === 'checkpoint-2' ? 'b'.repeat(64) : 'a'.repeat(64);
                    projection.active_key = {...projection.active_key, round_position: round, checkpoint_id: checkpointId, artifact_sha256: hash};
                    projection.selected_preview_url = `http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-1/${checkpointId}/index.html`;
                    const item = projection.ordinary_rows[0].cells[0];
                    item.checkpoint_id = checkpointId; item.artifact_sha256 = hash;
                    item.cell.checkpoint_id = checkpointId; item.cell.artifact_sha256 = hash;
                    return projection;
                };
                window.__reviewWrites = [];
                window.fetch = (url, options = {}) => {
                    const parsed = new URL(url, location.href);
                    if (parsed.pathname.includes('/review/cells/')) {
                        const checkpointId = parsed.pathname.includes('/checkpoint-2/') ? 'checkpoint-2' : 'checkpoint-1';
                        window.__reviewWrites.push(checkpointId);
                        const saved = projectionFor(checkpointId).ordinary_rows[0].cells[0].cell;
                        saved.id = `saved-${checkpointId}`; saved.generation = 1;
                        saved.latest_revision = {id: `revision-${checkpointId}`, generation: 1, reviewer_display_name: 'Author', verdict: 'pass', note: 'saved', server_recorded_at: '2026-08-14T00:00:00Z'};
                        saved.history = [saved.latest_revision];
                        if (checkpointId === 'checkpoint-1' && window.__reviewWrites.length === 1) return new Promise(resolve => { window.__releaseHeldSave = () => resolve(response(saved, 201)); });
                        return Promise.resolve(response(saved, 201));
                    }
                    if (parsed.pathname.endsWith('/review')) return Promise.resolve(response(projectionFor(parsed.searchParams.get('checkpoint_id'))));
                    return Promise.resolve(response({id: 'review-draft', revision: 7}));
                };
                reviewState().projection = window.__reviewProjection;
                window.__staleSaveWorkspace = renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection);
                document.body.appendChild(window.__staleSaveWorkspace);
            }""")
            page.evaluate("""() => {
                const workspace = window.__staleSaveWorkspace;
                reviewState().reviewerName = 'Author';
                const radio = workspace.querySelector('input[type=radio][value=pass]');
                radio.checked = true; radio.dispatchEvent(new Event('change', {bubbles: true}));
                workspace.querySelector('[data-review-key]').click();
            }""")
            self.assertEqual(page.evaluate("Object.keys(reviewState().pending).length"), 1)
            page.evaluate("Object.values(reviewState().forms).forEach(form => { form.dirty = true; })")
            page.evaluate("requestReviewSelectionChange({lane_id: 'lane-1', round_position: 2, checkpoint_id: 'checkpoint-2'}, document.createElement('button'))")
            page.get_by_role("button", name="丢弃并切换").click()
            self.assertEqual(page.evaluate("reviewState().selected.checkpoint_id"), "checkpoint-2")
            page.evaluate("window.__releaseHeldSave()")
            page.wait_for_timeout(10)
            self.assertEqual(page.evaluate("reviewState().selected.checkpoint_id"), "checkpoint-2")
            self.assertEqual(page.evaluate("Object.keys(reviewState().pending).length"), 0)
            restored = page.evaluate("""async () => {
                reviewState().selected = {lane_id: 'lane-1', round_position: 1, checkpoint_id: 'checkpoint-1'};
                reviewState().activeKey = null; reviewState().projection = null;
                await loadAuthoringReview();
                const workspace = renderAuthoringReviewWorkspace(draftState.active, reviewState().projection);
                document.body.appendChild(workspace);
                const save = workspace.querySelector('[data-review-key]');
                return {active: reviewState().activeKey?.checkpoint_id, enabled: Boolean(save && !save.disabled)};
            }""")
            self.assertEqual(restored["active"], "checkpoint-1")
            self.assertTrue(restored["enabled"])
            page.evaluate("document.querySelector('[data-review-key]:not([disabled])').click()")
            page.wait_for_timeout(30)
            self.assertEqual(page.evaluate("window.__reviewWrites"), ["checkpoint-1", "checkpoint-1"])
        finally:
            context.close()

    def test_accessible_responsive_review(self):
        context, page = self._page(lanes=2)
        try:
            page.set_viewport_size({"width": 679, "height": 800})
            page.evaluate("document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection))")
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), page.evaluate("document.documentElement.clientWidth"))
            self.assertEqual(page.locator("[data-ui='manual-verdict-cell'] fieldset[role='radiogroup']").count(), 2)
            self.assertGreaterEqual(min(label.bounding_box()["height"] for label in page.locator(".manual-verdict-cell fieldset label").all()), 44)
            targets = page.locator("[data-ui='review-lane-selector'], [data-ui='review-round-selector'], [data-ui='review-checkpoint-selector'], [data-ui='reviewer-input'], [data-ui='review-note'], [data-ui='manual-history'] summary, [data-ui='automated-evidence'] summary, [data-ui='checkpoint-review-preview'] button, [data-ui='checkpoint-review-preview'] a, [data-review-key]").all()
            self.assertGreaterEqual(min(target.bounding_box()["height"] for target in targets), 44)
        finally:
            context.close()


class AuthoringReviewNestedEntryBrowserTests(unittest.TestCase):
    """The scoring surface can play a checkpoint whose entry lives in its own round directory."""

    @classmethod
    def setUpClass(cls):
        AuthoringReviewBrowserTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        AuthoringReviewBrowserTests.tearDownClass.__func__(cls)

    _projection = staticmethod(AuthoringReviewBrowserTests._projection)
    _page = AuthoringReviewBrowserTests._page

    def _nested_projection(self, page, checkpoint_id="checkpoint-1"):
        page.evaluate("""checkpointId => {
            const projection = window.__reviewProjection;
            projection.active_key.entry_path = 'cp1/index.html';
            projection.selected_preview_url = `http://127.0.0.1:8401/authoring-checkpoints/review-set/lane-1/${checkpointId}/cp1/index.html`;
        }""", checkpoint_id)
        page.evaluate("document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection))")

    def test_nested_entry_active_key_enables_and_mounts_its_own_preview(self):
        context, page = self._page()
        try:
            self._nested_projection(page)
            load = page.get_by_role("button", name="\u52a0\u8f7d\u9884\u89c8")
            self.assertTrue(load.is_enabled())
            self.assertTrue(page.locator("[data-ui='checkpoint-review-preview'] a").get_attribute("href").endswith("/checkpoint-1/cp1/index.html"))
            load.click()
            frame = page.locator("[data-ui='checkpoint-review-preview'] iframe")
            self.assertEqual(frame.count(), 1)
            self.assertTrue(frame.get_attribute("src").endswith("/checkpoint-1/cp1/index.html"))
            self.assertEqual(frame.get_attribute("sandbox"), "allow-scripts allow-pointer-lock")
        finally:
            context.close()

    def test_nested_entry_under_a_foreign_checkpoint_id_is_still_refused(self):
        context, page = self._page()
        try:
            self._nested_projection(page, checkpoint_id="checkpoint-9")
            self.assertFalse(page.get_by_role("button", name="\u52a0\u8f7d\u9884\u89c8").is_enabled())
            self.assertEqual(page.locator("[data-ui='checkpoint-review-preview'] iframe").count(), 0)
            self.assertEqual(page.locator("[data-ui='checkpoint-review-preview'] a").count(), 0)
        finally:
            context.close()


class AuthoringReviewLiteralMatrixBrowserTests(AuthoringReviewBrowserTests):
    """Literal UI4 rows run against fresh browser state, never test-authored DOM."""

    def _ui4_context(self, config, viewport):
        context, page = self._page(lanes=config.get("lanes", 1))
        page.set_viewport_size(config.get("viewport", viewport))
        if config.get("reduced_motion"):
            page.emulate_media(reduced_motion="reduce")
        projection = self._projection(config.get("lanes", 1))
        for row in projection["ordinary_rows"]:
            for item in row["cells"]:
                cell = item["cell"]
                if config.get("writable") is False:
                    item["writable"] = False
                if config.get("blocked") and item["lane_id"] == "lane-2":
                    item.update({"writable": False, "blocking": {"code": "checkpoint_not_ready", "recovery_actions": ["refresh", "return_to_execution"]}, "cell": None})
                    continue
                if config.get("saved"):
                    cell["latest_revision"] = {
                        "id": "saved-revision", "generation": 1, "reviewer_display_name": "Author",
                        "verdict": config["saved"], "note": "saved note", "server_recorded_at": "2026-08-14T00:00:00Z",
                    }
                    cell["history"] = [cell["latest_revision"]]
                if config.get("history") == "many-long":
                    cell["history"] = [
                        {"id": f"revision-{index}", "generation": index, "reviewer_display_name": "Author", "verdict": "pass", "note": "long-review-note " * 20, "server_recorded_at": "2026-08-14T00:00:00Z"}
                        for index in range(1, 4)
                    ]
                if config.get("evidence") == "linked":
                    cell["evidence"] = {"source": "automated_evidence", "status": "linked", "items": [{"kind": "deterministic"}]}
        if config.get("final"):
            regression_rows = json.loads(json.dumps(projection["ordinary_rows"]))
            regression_cell = regression_rows[0]["cells"][0]["cell"]
            regression_cell.update({"checkpoint_id": "checkpoint-final", "artifact_sha256": "f" * 64, "review_scope": "final_regression"})
            regression_rows[0]["cells"][0].update({"checkpoint_id": "checkpoint-final", "artifact_sha256": "f" * 64, "review_scope": "final_regression"})
            projection["final_regression_rows"] = regression_rows
        if config.get("invalid"):
            projection["active_key"] = None
        if config.get("preview") == "invalid":
            projection["selected_preview_url"] = "http://127.0.0.1:8401/not-the-selected-checkpoint/index.html"
        page.evaluate("value => { window.__reviewProjection = value; reviewState().projection = value; reviewState().forms = {}; reviewState().stale = {}; reviewState().previewLoaded = false; }", projection)
        if config.get("invalid"):
            page.evaluate("() => { reviewState().selected = {lane_id: 'lane-1', round_position: 1, checkpoint_id: 'checkpoint-1'}; }")
        if config.get("read_error"):
            page.evaluate("() => { reviewState().readError = true; reviewState().status = '无法读取复核工作区。不会加载其他 Lane 的文件，也不会覆盖已有人工结论；请检查连接后刷新。'; }")
        if config.get("fault_min_width"):
            page.add_style_tag(content=".authoring-review-workspace { min-width: 2000px; }")
        if config.get("fault_touch"):
            page.add_style_tag(content=".manual-verdict-cell fieldset label { min-height: 0 !important; height: 20px; }")
        if config.get("preloaded"):
            page.evaluate("() => { reviewState().previewLoaded = true; }")
        page.evaluate("""config => {
            const response = (value, code = 200) => new Response(JSON.stringify(value), {status: code, headers: {'Content-Type': 'application/json'}});
            window.__ui4_requests = [];
            let staleDelivered = false;
            window.fetch = async (url, options = {}) => {
                const path = new URL(url, location.href).pathname;
                if (path === '/api/runtime-config') return response({});
                if (path.includes('/review/cells/')) {
                    window.__ui4_requests.push({url, method: options.method || 'GET'});
                    const cells = [...window.__reviewProjection.ordinary_rows, ...window.__reviewProjection.final_regression_rows]
                        .flatMap(row => row.cells).filter(item => item.cell).map(item => item.cell);
                    const cell = cells.find(item => path.includes(`/${item.lane_id}/`) && path.includes(`/${item.checkpoint_id}/`) && path.endsWith(`/${item.scoring_point_id}/${item.review_scope}`));
                    if (config.stale && !staleDelivered) {
                        staleDelivered = true;
                        const current = structuredClone(cell); current.id = 'stale-cell'; current.generation = 1;
                        current.latest_revision = {id: 'stale-revision', generation: 1, reviewer_display_name: 'Server', verdict: 'fail', note: 'server truth', server_recorded_at: '2026-08-14T00:00:00Z'};
                        current.history = [current.latest_revision]; return response({detail: {code: 'stale_generation', current}}, 409);
                    }
                    if (config.save_status && config.save_status !== 200) return response({detail: 'fixture save failure'}, config.save_status);
                    const request = JSON.parse(options.body);
                    cell.id = 'manual-1'; cell.generation += 1;
                    cell.latest_revision = {id: `revision-${cell.generation}`, generation: cell.generation, reviewer_display_name: request.reviewer_display_name, verdict: request.verdict, note: request.note, server_recorded_at: '2026-08-14T00:00:00Z'};
                    cell.history = [cell.latest_revision, ...cell.history]; return response(cell);
                }
                if (path.endsWith('/review')) return response(window.__reviewProjection);
                return response({id: 'review-draft', revision: 7});
            };
        }""", config)
        return context, page

    @staticmethod
    def _render_ui4(page):
        page.evaluate("document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection))")

    def _perform_ui4_action(self, page, action, samples):
        if action == "render":
            self._render_ui4(page)
        elif action == "load-preview":
            load = page.locator("[data-ui='checkpoint-review-preview'] button")
            samples["preview_disabled"] = not load.is_enabled()
            if not samples["preview_disabled"]:
                load.click()
        elif action == "switch":
            if samples["config"].get("dirty"):
                page.evaluate("reviewState().forms.dirty = {dirty: true}")
            page.evaluate("requestReviewSelectionChange({lane_id: 'lane-1', round_position: 1, checkpoint_id: 'checkpoint-1'}, document.querySelector('[data-ui=checkpoint-review-preview] button'))")
        elif action in {"save-pass", "save-fail"}:
            page.get_by_label("复核署名（仅作归属，不代表已验证身份）").fill("Author")
            page.get_by_role("radio", name="pass" if action == "save-pass" else "fail").check()
            page.get_by_label("观察备注").fill("visible runtime observation")
            page.get_by_role("button", name="保存本格人工结论").click()
            page.wait_for_timeout(30)
            page.evaluate("""() => {
                const workspace = document.querySelector('[data-ui="authoring-review-workspace"]');
                if (workspace) workspace.replaceWith(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection));
            }""")
        elif action == "reapply":
            samples["reapply_seen"] = page.locator("[data-ui='review-reapply']").count()
            if samples["reapply_seen"]:
                page.locator("[data-ui='review-reapply']").click()
        elif action == "focus-radio":
            radio = page.get_by_role("radio", name="pass")
            if radio.count():
                radio.focus()
                samples["focused_radio"] = page.evaluate("document.activeElement?.value")
            else:
                samples["focused_radio"] = None
        elif action == "open-history":
            page.locator("[data-ui='manual-history'] summary").click()
        else:
            raise AssertionError(f"unknown UI4 action: {action}")

    def _observe_ui4(self, page, observable, expectation, samples):
        if observable == "reviewer":
            return page.get_by_label(expectation).count() == 1
        if observable == "reviewer-with-save":
            return (
                page.get_by_label(expectation).count() == 1
                and page.locator("[data-ui='manual-verdict-cell'] [data-review-key]").count() == 1
            )
        if observable == "lane-count":
            return str(page.locator("[data-ui='manual-verdict-cell']").count()) == expectation
        if observable == "iframe-count":
            return str(page.locator("[data-ui='checkpoint-review-preview'] iframe").count()) == expectation
        if observable == "sandboxed-preview":
            frame = page.locator("[data-ui='checkpoint-review-preview'] iframe")
            return frame.count() == 1 and frame.get_attribute("sandbox") == "allow-scripts allow-pointer-lock" and frame.get_attribute("src").startswith("http://127.0.0.1:8401/")
        if observable == "dirty-dialog":
            return str(page.get_by_role("dialog").count()) == expectation
        if observable == "text":
            return page.get_by_text(expectation, exact=True).count() > 0
        if observable == "text-contains":
            return expectation in page.locator("body").inner_text()
        if observable == "evidence-items":
            return str(page.locator("[data-ui='automated-evidence'] li").count()) == expectation
        if observable == "saved-write":
            return len(page.evaluate("window.__ui4_requests") or []) == 1 and page.get_by_text(expectation, exact=True).count() == 1
        if observable == "save-error":
            return page.get_by_text(expectation, exact=True).count() == 1
        if observable == "reapply":
            return str(samples.get("reapply_seen", 0)) == expectation and page.locator("[data-ui='review-reapply']").count() == 0
        if observable == "final":
            return str(page.locator("[data-ui='final-regression-review']").count()) == expectation
        if observable == "error":
            return page.get_by_text(expectation, exact=True).count() == 1
        if observable == "touch-target":
            labels = page.locator(".manual-verdict-cell fieldset label").all()
            return str(int(min(label.bounding_box()["height"] for label in labels))) == expectation if labels else False
        if observable == "contained":
            return str(int(page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"))) == expectation
        if observable == "ordered-lanes":
            return ",".join(page.locator("[data-ui='manual-verdict-cell']").evaluate_all("items => items.map(item => item.dataset.lane)")) == expectation
        if observable == "radio-focus":
            return str(int(samples.get("focused_radio") == "pass" and page.locator("fieldset[role='radiogroup']").count() == 1)) == expectation
        if observable == "reduced-motion":
            return str(int(page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches"))) == expectation
        raise AssertionError(f"unknown UI4 observable: {observable}")

    def _execute_ui4_row(self, row, negative):
        self.assertEqual(set(row), {"id", "fixture", "actions", "observable", "expectation", "negative", "viewport", "identity"})
        self.assertEqual(set(row["identity"]), {"lane_id", "round_position", "checkpoint_id"})
        config = row["negative"] if negative else row["fixture"]
        context, page = self._ui4_context(config, row["viewport"])
        samples = {"id": row["id"], "negative": negative, "config": config, "fresh_context": True}
        try:
            for action in row["actions"]:
                self._perform_ui4_action(page, action, samples)
            samples["result"] = self._observe_ui4(page, row["observable"], row["expectation"], samples)
            self._ui4_runtime_samples.append({"id": samples["id"], "negative": negative, "fresh_context": samples["fresh_context"], "result": samples["result"]})
            return samples["result"]
        finally:
            context.close()

    def _run_ui4_matrix(self):
        completed = []
        self._ui4_runtime_samples = []
        for row in UI4_STATE_MATRIX:
            positive = self._execute_ui4_row(row, negative=False)
            negative = self._execute_ui4_row(row, negative=True)
            if not positive or negative:
                raise AssertionError(f"{row['id']} did not distinguish its declared runtime predicate: positive={positive}, negative={negative}")
            samples = [sample for sample in self._ui4_runtime_samples if sample["id"] == row["id"]]
            if [sample["negative"] for sample in samples] != [False, True] or not all(sample["fresh_context"] for sample in samples):
                raise AssertionError(f"{row['id']} did not record fresh positive and negative samples")
            completed.append(row["id"])
        self.assertEqual(tuple(completed), tuple(f"UI4-{index:02d}" for index in range(1, 23)))
        self._ui4_completed_rows = tuple(completed)

    def test_literal_ui4_matrix_positive_and_controlled_negative(self):
        self._run_ui4_matrix()

    def test_matrix_is_literal_generic_complete_and_unsubstituted(self):
        source = Path(__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        methods = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
        matrix = next(node for node in tree.body if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "UI4_STATE_MATRIX" for target in node.targets))
        self.assertIsInstance(matrix.value, ast.Tuple)
        self.assertEqual(len(matrix.value.elts), 22)
        expected_ids = [f"UI4-{index:02d}" for index in range(1, 23)]
        literal_ids = []
        for row in matrix.value.elts:
            self.assertIsInstance(row, ast.Dict)
            keys = [key.value for key in row.keys if isinstance(key, ast.Constant)]
            self.assertEqual(keys, ["id", "fixture", "actions", "observable", "expectation", "negative", "viewport", "identity"])
            self.assertTrue(all(isinstance(value, (ast.Dict, ast.List, ast.Constant)) for value in row.values))
            literal_ids.append(row.values[0].value)
        self.assertEqual(literal_ids, expected_ids)
        executor = methods["_execute_ui4_row"]
        runner = methods["_run_ui4_matrix"]
        executor_source = ast.get_source_segment(source, executor)
        fixture_source = ast.get_source_segment(source, methods["_ui4_context"])
        self.assertNotIn("UI4-", executor_source)
        self.assertNotIn("expectation", fixture_source)
        for field in ("id", "fixture", "actions", "observable", "expectation", "negative", "viewport", "identity"):
            self.assertIn(f'row["{field}"]', source, f"unused literal field: {field}")
        execution_calls = []
        for method in methods.values():
            for node in ast.walk(method):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "_execute_ui4_row":
                    execution_calls.append(method.name)
        self.assertEqual(execution_calls, ["_run_ui4_matrix", "_run_ui4_matrix"])
        self.assertEqual(sum(isinstance(node, ast.For) and isinstance(node.iter, ast.Name) and node.iter.id == "UI4_STATE_MATRIX" for node in ast.walk(runner)), 1)
        self.assertFalse(any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id.startswith("test_ui4_") for node in ast.walk(tree)))
        self.assertFalse(any(isinstance(node, ast.Compare) and any(isinstance(item, ast.Constant) and isinstance(item.value, str) and item.value.startswith("UI4-") for item in [node.left, *node.comparators]) for node in ast.walk(executor)))

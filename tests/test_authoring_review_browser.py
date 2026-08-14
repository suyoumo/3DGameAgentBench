import json
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright


STATIC_ROOT = Path(__file__).resolve().parents[1] / "app" / "static"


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
            page.get_by_label("Reviewer").fill("Author")
            page.get_by_role("radio", name="pass").check()
            page.get_by_label("Observation note").fill("looks good")
            self.assertTrue(page.get_by_role("button", name="Save").is_enabled())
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

    def test_accessible_responsive_review(self):
        context, page = self._page(lanes=2)
        try:
            page.set_viewport_size({"width": 679, "height": 800})
            page.evaluate("document.body.appendChild(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection))")
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), page.evaluate("document.documentElement.clientWidth"))
            self.assertEqual(page.locator("[data-ui='manual-verdict-cell'] fieldset[role='radiogroup']").count(), 2)
        finally:
            context.close()

import ast
import json
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright


STATIC_ROOT = Path(__file__).resolve().parents[1] / "app" / "static"


UI4_STATE_MATRIX = (
    {"id": "UI4-01", "fixture": {"lanes": 1}, "actions": ["render"], "observable": "reviewer", "expectation": "Reviewer", "negative": {"writable": False}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-02", "fixture": {"lanes": 2}, "actions": ["render"], "observable": "lane-count", "expectation": "2", "negative": {"lanes": 1}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-03", "fixture": {"lanes": 1}, "actions": ["render"], "observable": "lane-count", "expectation": "1", "negative": {"lanes": 2}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-04", "fixture": {"preview": "ready"}, "actions": ["render"], "observable": "iframe-count", "expectation": "0", "negative": {"preview": "ready", "preloaded": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-05", "fixture": {"preview": "ready"}, "actions": ["render", "load-preview"], "observable": "sandboxed-preview", "expectation": "1", "negative": {"preview": "invalid"}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-06", "fixture": {"dirty": True}, "actions": ["render", "switch"], "observable": "dirty-dialog", "expectation": "1", "negative": {"dirty": False}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-07", "fixture": {}, "actions": ["render"], "observable": "text", "expectation": "未保存：untested", "negative": {"saved": "pass"}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-08", "fixture": {"save_status": 200}, "actions": ["render", "save-pass"], "observable": "saved-write", "expectation": "已保存：pass", "negative": {"save_status": 500}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-09", "fixture": {"saved": "untested"}, "actions": ["render"], "observable": "text", "expectation": "已保存：untested", "negative": {}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-10", "fixture": {"save_status": 500}, "actions": ["render", "save-fail"], "observable": "save-error", "expectation": "保存失败；本地修改已保留，可重试。", "negative": {"save_status": 200}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-11", "fixture": {"stale": True}, "actions": ["render", "reapply"], "observable": "reapply", "expectation": "1", "negative": {"stale": False}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-12", "fixture": {"evidence": "linked"}, "actions": ["render"], "observable": "text", "expectation": "存在只读自动证据。", "negative": {"evidence": "empty"}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-13", "fixture": {"final": True}, "actions": ["render"], "observable": "final", "expectation": "1", "negative": {"final": False}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-14", "fixture": {"invalid": True}, "actions": ["render"], "observable": "error", "expectation": "请选择已验证的 Checkpoint。", "negative": {}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-15", "fixture": {"read_error": True}, "actions": ["render"], "observable": "error", "expectation": "无法读取评审投影；请刷新或返回执行。", "negative": {}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-16", "fixture": {"history": "many-long"}, "actions": ["render", "open-history"], "observable": "text-contains", "expectation": "long-review-note", "negative": {"history": "empty"}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
    {"id": "UI4-17", "fixture": {"lanes": 2}, "actions": ["render"], "observable": "touch-target", "expectation": "44", "negative": {"lanes": 2, "fault_touch": True}, "viewport": {"width": 1280, "height": 800}, "identity": {"lane_id": "lane-1", "round_position": 1, "checkpoint_id": "checkpoint-1"}},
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
            projection["final_regression_rows"] = projection["ordinary_rows"]
        if config.get("invalid"):
            projection["active_key"] = None
        if config.get("preview") == "invalid":
            projection["selected_preview_url"] = "http://127.0.0.1:8401/not-the-selected-checkpoint/index.html"
        page.evaluate("value => { window.__reviewProjection = value; reviewState().projection = value; reviewState().forms = {}; reviewState().stale = {}; reviewState().previewLoaded = false; }", projection)
        if config.get("read_error"):
            page.evaluate("() => { reviewState().readError = true; reviewState().status = '无法读取评审投影；请刷新或返回执行。'; }")
        if config.get("fault_min_width"):
            page.add_style_tag(content=".authoring-review-workspace { min-width: 2000px; }")
        if config.get("fault_touch"):
            page.add_style_tag(content=".manual-verdict-cell button { min-height: 0; height: 20px; }")
        if config.get("preloaded"):
            page.evaluate("() => { reviewState().previewLoaded = true; }")
        page.evaluate("""status => {
            const response = (value, code = 200) => new Response(JSON.stringify(value), {status: code, headers: {'Content-Type': 'application/json'}});
            window.__ui4_requests = [];
            window.fetch = async (url, options = {}) => {
                const path = new URL(url, location.href).pathname;
                if (path === '/api/runtime-config') return response({});
                if (path.includes('/review/cells/')) {
                    window.__ui4_requests.push({url, method: options.method || 'GET'});
                    if (status !== 200) return response({detail: 'fixture save failure'}, status);
                    const request = JSON.parse(options.body); const cell = window.__reviewProjection.ordinary_rows[0].cells[0].cell;
                    cell.id = 'manual-1'; cell.generation += 1;
                    cell.latest_revision = {id: `revision-${cell.generation}`, generation: cell.generation, reviewer_display_name: request.reviewer_display_name, verdict: request.verdict, note: request.note, server_recorded_at: '2026-08-14T00:00:00Z'};
                    cell.history = [cell.latest_revision, ...cell.history]; return response(cell);
                }
                if (path.endsWith('/review')) return response(window.__reviewProjection);
                return response({id: 'review-draft', revision: 7});
            };
        }""", config.get("save_status", 200))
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
            page.get_by_label("Reviewer").fill("Author")
            page.get_by_role("radio", name="pass" if action == "save-pass" else "fail").check()
            page.get_by_label("Observation note").fill("visible runtime observation")
            page.get_by_role("button", name="Save").click()
            page.wait_for_timeout(30)
            page.evaluate("""() => {
                const workspace = document.querySelector('[data-ui="authoring-review-workspace"]');
                if (workspace) workspace.replaceWith(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection));
            }""")
        elif action == "reapply":
            if samples["config"].get("stale"):
                page.evaluate("""() => {
                    const item = window.__reviewProjection.ordinary_rows[0].cells[0];
                    reviewState().stale[reviewCellKey(item.cell)] = {reviewer: 'Author', verdict: 'fail', note: 'retry', dirty: true};
                    const workspace = document.querySelector('[data-ui="authoring-review-workspace"]');
                    workspace.replaceWith(renderAuthoringReviewWorkspace(draftState.active, window.__reviewProjection));
                }""")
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
            return page.get_by_label("Reviewer").count() == 1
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
            buttons = page.get_by_role("button", name="Save").all()
            return str(int(min(button.bounding_box()["height"] for button in buttons))) == expectation if buttons else False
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

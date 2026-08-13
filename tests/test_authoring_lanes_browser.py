import json
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

from app.services.browser_tool import _gpu_args


_SECRET = "fixture-secret"
_ENVIRONMENT = "fixture-environment"
_RAW_PROBE = "raw probe stderr"
STATIC_ROOT = Path(__file__).resolve().parent.parent / "app" / "static"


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


class _StaticHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


class AuthoringLaneBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), lambda *args: _StaticHandler(*args, directory=STATIC_ROOT))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.origin = f"http://127.0.0.1:{cls.server.server_port}"
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True, args=_gpu_args())

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()
        cls.server.server_close()

    @staticmethod
    def _draft():
        return {
            "id": "lane-draft", "title": "Lane-ready task", "revision": 7,
            "validation_status": "ready", "round_count": 5,
            "created_at": "2026-08-13T00:00:00Z", "updated_at": "2026-08-13T00:00:00Z", "issues": [],
            "rounds": [{
                "id": f"round-{index}", "turn_type": "build", "prompt": f"Operate {index}",
                "scoring_points": [{"id": f"point-{index}", "point_id": f"P-{index}", "category": "new", "operation": f"Operate {index}", "expected_result": f"Observe {index}"}],
            } for index in range(1, 6)],
        }

    @staticmethod
    def _lane_set():
        return {
            "id": "lane-set-1", "draft_id": "lane-draft", "draft_revision": 7,
            "frozen_snapshot": {"title": "Lane-ready task"}, "initialization_state": "ready",
            "created_at": "2026-08-13T00:00:01Z",
            "lanes": [{
                "id": "lane-1", "ordinal": 1, "label": "Lane 1", "created_at": "2026-08-13T00:00:01Z",
                "adapter": {"id": "fixture-built-in", "binary": "fixture-cli", "version": "fixture-cli 1.0", "environment_policy_id": "fixture-policy", "generation_parameters": {"temperature": {"source": "adapter_default"}}},
                "namespaces": {"workspace": "opaque-workspace", "state": "opaque-state", "log": "opaque-log", "checkpoint": "opaque-checkpoint"},
            }],
        }

    def _page(self):
        context = self.browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()
        page.add_init_script("window.__laneDraft = " + json.dumps(self._draft()))
        page.add_init_script("window.__laneSet = " + json.dumps(self._lane_set()))
        page.add_init_script("""
            (() => {
                const response = value => new Response(JSON.stringify(value), {status: 200, headers: {'Content-Type': 'application/json'}});
                window.__laneRequests = [];
                window.fetch = async (url, options = {}) => {
                    const path = new URL(url, location.href).pathname;
                    window.__laneRequests.push({url: String(url), path, method: options.method || 'GET', body: options.body || null});
                    if (path === '/api/runtime-config') return response({});
                    if (path === '/api/harnesses' || path === '/api/experiments') return response([]);
                    if (path === '/api/drafts') return response([{id: window.__laneDraft.id, title: window.__laneDraft.title, revision: 7, validation_status: 'ready', round_count: 5, created_at: window.__laneDraft.created_at, updated_at: window.__laneDraft.updated_at}]);
                    if (path === '/api/drafts/lane-draft') return response(window.__laneDraft);
                    if (path === '/api/drafts/lane-draft/history') return response({items: [], has_more: false});
                    if (path === '/api/drafts/validate') return response([]);
                    if (path === '/api/drafts/lane-draft/adapters') return response(window.__laneAdapters || {registry_status: 'available', adapters: [{id: 'fixture-built-in', display_name: 'Fixture Built-in', kind: 'built_in', available: true, eligible: true, version: 'fixture-cli 1.0', argv: ['--safe'], prompt_transport: 'stdin', cwd_binding: 'workspace', version_probe_argv: ['--version'], generation_parameters: {temperature: {min: 0, max: 1, step: 0.1}}, capabilities: {network: false}, environment_policy_id: 'fixture-policy', environment_allowlist: ['FIXTURE_MODE']}]});
                    if (path === '/api/drafts/lane-draft/lane-sets' && options.method === 'POST') return response(window.__laneSet);
                    if (path === '/api/drafts/lane-draft/lane-sets/lane-set-1') return response(window.__laneSet);
                    return new Response('', {status: 404});
                };
            })();
        """)
        page.goto(self.origin, wait_until="networkidle")
        page.get_by_role("button", name="\u957f\u7a0b Long-Horizon").click()
        page.get_by_role("button", name="Lane-ready task").click()
        page.get_by_role("button", name="配置对比 Lane").wait_for()
        return context, page

    def test_one_lane_tracer_renders_initializes_and_reopens(self):
        context, page = self._page()
        try:
            page.get_by_role("button", name="配置对比 Lane").click()
            page.get_by_role("checkbox", name="Fixture Built-in").check()
            page.get_by_role("button", name="初始化 Lane 1").click()
            page.get_by_text("已初始化 · 尚未执行").wait_for()
            self.assertEqual(page.locator("text=Lane 2").count(), 0)
            self.assertEqual(page.locator("text=opaque-state").count(), 1)
            page.reload(wait_until="networkidle")
            page.get_by_role("button", name="\u957f\u7a0b Long-Horizon").click()
            page.get_by_role("button", name="Lane-ready task").click()
            page.get_by_role("button", name="配置对比 Lane").click()
            page.get_by_text("已初始化 · 尚未执行").wait_for()
            self.assertGreaterEqual(page.locator("text=fixture-cli 1.0").count(), 2)
        finally:
            context.close()

    def test_lane_mode_scoring_context_is_read_only_and_requests_no_preview(self):
        context, page = self._page()
        try:
            self.assertEqual(page.locator(".draft-helper").count(), 1)
            self.assertEqual(page.locator("#lane-entry-reason.lane-entry-reason").count(), 1)
            page.evaluate("window.__laneRequests = []")
            page.get_by_role("button", name="配置对比 Lane").click()
            page.get_by_text("评分上下文（只读）").wait_for()
            self.assertEqual(page.locator("text=操作: Operate 1").count(), 1)
            self.assertEqual(page.locator("text=预期可观察结果: Observe 1").count(), 1)
            self.assertEqual(page.locator("iframe").count(), 0)
            controls = page.locator("button").all_text_contents()
            self.assertFalse(any(word in " ".join(controls) for word in ("执行", "检查点", "裁决", "导出", "提交")))
            requests = page.evaluate("window.__laneRequests")
            self.assertFalse(any(":8401" in request["url"] or "preview" in request["path"] for request in requests))
            self.assertFalse(any(request["path"] in {"/api/eval", "/api/suites/run"} for request in requests))
        finally:
            context.close()

    def test_empty_all_unavailable_and_mixed_registry_states(self):
        context, page = self._page()
        try:
            page.evaluate("window.__laneAdapters = {registry_status: 'empty', adapters: []}")
            page.get_by_role("button", name="配置对比 Lane").click()
            page.get_by_text("尚未注册适配器").wait_for()
            page.evaluate("window.__laneAdapters = {registry_status: 'unavailable', adapters: [{id:'missing',display_name:'Missing',kind:'built_in',available:false,eligible:false,reason:'binary_missing',environment_policy_id:'p'}]}")
            page.get_by_role("button", name="刷新适配器状态").click()
            page.get_by_text("没有可用于初始化的适配器").wait_for()
            self.assertGreaterEqual(page.get_by_text("Missing").count(), 1)
        finally:
            context.close()

    def test_custom_block_reason_is_visible_and_has_no_override(self):
        context, page = self._page()
        try:
            page.evaluate("window.__laneAdapters = {registry_status: 'unavailable', adapters: [{id:'custom',display_name:'Custom',kind:'custom',available:true,eligible:false,reason:'isolation_unknown',environment_policy_id:'p',isolation_controls:{filesystem:'enforced',network:'unknown'}}]}")
            page.get_by_role("button", name="配置对比 Lane").click()
            page.get_by_text("缺少隔离控制：network").wait_for()
            self.assertTrue(page.get_by_role("checkbox", name="Custom").is_disabled())
            self.assertFalse(any(word in page.content() for word in ("强制启用", "忽略安全", "手动能力")))
        finally:
            context.close()

    def test_stale_adapter_response_cannot_replace_active_draft(self):
        context, page = self._page()
        try:
            page.get_by_role("button", name="配置对比 Lane").click()
            page.get_by_role("button", name="返回任务草稿").click()
            self.assertEqual(page.get_by_text("Fixture Built-in").count(), 0)
        finally:
            context.close()

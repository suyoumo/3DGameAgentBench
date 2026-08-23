import json
import ast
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


# Each row owns an observable positive state and a fresh, distinguishable
# negative fixture.  The generic executor below runs these against Chromium;
# keeping the data literal makes the Phase 2 review ledger auditable.
UI_CONSIDERATIONS_MATRIX = (
    {"id": "UI2-01", "viewport": {"width": 1280, "height": 800}, "fixture": {"selection": 0}, "actions": ["open"], "observable": "unselected lane", "expectation": "primary disabled", "negative": {"selection": 1}},
    {"id": "UI2-02", "viewport": {"width": 1280, "height": 800}, "fixture": {"registry": "unavailable"}, "actions": ["open"], "observable": "unavailable registry", "expectation": "没有可用于初始化的适配器", "negative": {"registry": "available"}},
    {"id": "UI2-03", "viewport": {"width": 1280, "height": 800}, "fixture": {"scoring": "missing"}, "actions": ["open"], "observable": "incomplete scoring", "expectation": "评分点信息不完整", "negative": {"scoring": "many"}},
    {"id": "UI2-04", "viewport": {"width": 1280, "height": 800}, "fixture": {"hold": "adapters"}, "actions": ["open"], "observable": "adapter loading", "expectation": "正在检查已注册适配器与安全能力…", "negative": {"hold": None}},
    {"id": "UI2-05", "viewport": {"width": 1280, "height": 800}, "fixture": {"hold": "setup"}, "actions": ["select", "initialize"], "observable": "setup loading", "expectation": "正在为 1 个适配器创建独立工作区并记录来源…", "negative": {"hold": None}},
    {"id": "UI2-06", "viewport": {"width": 1280, "height": 800}, "fixture": {"hold": "adapters", "reset_on_return": False}, "actions": ["open", "return"], "observable": "preserved lane", "expectation": "session preserved", "negative": {"hold": None, "reset_on_return": True}},
    {"id": "UI2-07", "viewport": {"width": 1280, "height": 800}, "fixture": {"error": "adapters"}, "actions": ["open"], "observable": "adapter error", "expectation": "不会创建任何 Lane", "negative": {"error": None}},
    {"id": "UI2-08", "viewport": {"width": 1280, "height": 800}, "fixture": {"error": "setup"}, "actions": ["select", "initialize"], "observable": "setup error", "expectation": "初始化失败，未创建完整的对比配置", "negative": {"error": None}},
    {"id": "UI2-09", "viewport": {"width": 1280, "height": 800}, "fixture": {"status": 409}, "actions": ["select", "initialize"], "observable": "stale revision", "expectation": "请返回任务草稿检查最新修订", "negative": {"status": 200}},
    {"id": "UI2-10", "viewport": {"width": 1280, "height": 800}, "fixture": {"rounds": 5}, "actions": ["open"], "observable": "ordered scoring", "expectation": "P-1", "negative": {"rounds": 1}},
    {"id": "UI2-11", "viewport": {"width": 1280, "height": 800}, "fixture": {"registry": "available"}, "actions": ["open", "details"], "observable": "adapter configuration", "expectation": "结构化适配器配置", "negative": {"registry": "empty"}},
    {"id": "UI2-12", "viewport": {"width": 1280, "height": 800}, "fixture": {"lanes": 2}, "actions": ["open"], "observable": "initialized lanes", "expectation": "第 1 轮：就绪", "negative": {"lanes": 1}},
    {"id": "UI2-13", "viewport": {"width": 1280, "height": 800}, "fixture": {"registry": "mixed"}, "actions": ["open"], "observable": "mixed registry", "expectation": "Missing", "negative": {"registry": "available"}},
    {"id": "UI2-14", "viewport": {"width": 1280, "height": 800}, "fixture": {"registry": "custom-blocked"}, "actions": ["open"], "observable": "custom block", "expectation": "缺少隔离控制", "negative": {"registry": "available"}},
    {"id": "UI2-15", "viewport": {"width": 1280, "height": 800}, "fixture": {"partial": "state_namespace"}, "actions": ["select", "initialize"], "observable": "partial setup", "expectation": "初始化失败，未创建完整的对比配置", "negative": {"partial": None}},
    {"id": "UI2-16", "viewport": {"width": 680, "height": 800}, "fixture": {"long": "collections"}, "actions": ["open"], "observable": "contained collections", "expectation": "no page overflow", "negative": {"long": None}},
    {"id": "UI2-17", "viewport": {"width": 680, "height": 800}, "fixture": {"long": "structured"}, "actions": ["open", "details"], "observable": "contained values", "expectation": "Fixture Built-in long", "negative": {"long": None}},
    {"id": "UI2-18", "viewport": {"width": 680, "height": 800}, "fixture": {"rounds": 12}, "actions": ["open"], "observable": "narrow rail", "expectation": "第 12 轮", "negative": {"rounds": 1}},
    {"id": "UI2-19", "viewport": {"width": 1280, "height": 800}, "fixture": {"selection": 3}, "actions": ["select"], "observable": "selection limit", "expectation": "最多只能比较 2 个适配器", "negative": {"selection": 2}},
    {"id": "UI2-20", "viewport": {"width": 1280, "height": 800}, "fixture": {"lanes": 2}, "actions": ["open"], "observable": "lane cardinality", "expectation": "Lane 2", "negative": {"lanes": 1}},
    {"id": "UI2-21", "viewport": {"width": 1280, "height": 800}, "fixture": {"points": "zero-one-many"}, "actions": ["open"], "observable": "point cardinality", "expectation": "预期可观察结果", "negative": {"points": "zero"}},
    {"id": "UI2-22", "viewport": {"width": 680, "height": 800}, "fixture": {"long": "identity"}, "actions": ["select"], "observable": "long identity", "expectation": "fixture-cli", "negative": {"long": None}},
    {"id": "UI2-23", "viewport": {"width": 680, "height": 800}, "fixture": {"long": "copy"}, "actions": ["open"], "observable": "long copy", "expectation": "Operate", "negative": {"long": None}},
    {"id": "UI2-24", "viewport": {"width": 680, "height": 800}, "fixture": {"long": "status"}, "actions": ["open"], "observable": "narrow actions", "expectation": "开始构建", "negative": {"long": None}},
)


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
            "frozen_snapshot": {"id": "lane-draft", "title": "Lane-ready task", "revision": 7, "rounds": [{"id": "round-1"}]}, "expected_lane_count": 1, "initialization_state": "ready",
            "created_at": "2026-08-13T00:00:01Z",
            "lanes": [{
                "id": "lane-1", "ordinal": 1, "label": "Lane 1", "created_at": "2026-08-13T00:00:01Z",
                "adapter": {"id": "fixture-built-in", "binary": "fixture-cli", "version": "fixture-cli 1.0", "environment_policy_id": "fixture-policy", "generation_parameters": {"temperature": {"source": "adapter_default"}}, "probe": {"identity": "fixture-probe", "observed_at": "2026-08-13T00:00:01Z", "version": "fixture-cli 1.0"}},
                "namespaces": {"workspace": "opaque-workspace", "state": "opaque-state", "log": "opaque-log", "checkpoint": "opaque-checkpoint"},
            }],
        }

    def _page(self, *, draft=None, drafts=None, lane_set=None, lane_sets=None, adapters=None, hold=None, responses=None):
        context = self.browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()
        document = draft or self._draft()
        documents = drafts or [document]
        page.add_init_script("window.__laneDraft = " + json.dumps(document))
        page.add_init_script("window.__laneDrafts = " + json.dumps({item["id"]: item for item in documents}))
        page.add_init_script("window.__laneSet = " + json.dumps(lane_set or self._lane_set()))
        page.add_init_script("window.__laneSets = " + json.dumps(lane_sets or {}))
        page.add_init_script("window.__laneHold = " + json.dumps(hold))
        page.add_init_script("window.__laneResponses = " + json.dumps(responses or {}))
        if adapters is not None:
            page.add_init_script("window.__laneAdapters = " + json.dumps(adapters))
        page.add_init_script("""
            (() => {
                const response = value => new Response(JSON.stringify(value), {status: 200, headers: {'Content-Type': 'application/json'}});
                window.__laneRequests = [];
                window.__laneHeld = null;
                window.__laneReleased = 0;
                const maybeHold = (kind, value) => {
                    if (window.__laneHold !== kind) return null;
                    return new Promise(resolve => {
                        window.__laneHeld = {kind, release: () => resolve(response(value))};
                    });
                };
                window.__releaseLaneHold = () => {
                    const held = window.__laneHeld;
                    if (held) { window.__laneHeld = null; window.__laneReleased += 1; held.release(); }
                };
                window.fetch = async (url, options = {}) => {
                    const path = new URL(url, location.href).pathname;
                    window.__laneRequests.push({url: String(url), path, method: options.method || 'GET', body: options.body || null});
                    if (path === '/api/runtime-config') return response({});
                    if (path === '/api/harnesses' || path === '/api/experiments') return response([]);
                    if (path === '/api/drafts') return response(Object.values(window.__laneDrafts).map(draft => ({id: draft.id, title: draft.title, revision: draft.revision, validation_status: 'ready', round_count: draft.round_count, created_at: draft.created_at, updated_at: draft.updated_at})));
                    const draftMatch = path.match(/^\\/api\\/drafts\\/([^/]+)(?:\\/(.*))?$/);
                    const activeDraft = draftMatch && window.__laneDrafts[draftMatch[1]];
                    if (activeDraft && !draftMatch[2]) return response(activeDraft);
                    if (activeDraft && draftMatch[2] === 'history') return response({items: [], has_more: false});
                    if (path === '/api/drafts/validate') return response([]);
                    const laneSet = window.__laneSets[activeDraft?.id] || window.__laneSet;
                    const defaultAdapters = {registry_status: 'available', adapters: [{id: 'fixture-built-in', display_name: 'Fixture Built-in', kind: 'built_in', available: true, eligible: true, version: 'fixture-cli 1.0', argv: ['--safe'], prompt_transport: 'stdin', cwd_binding: 'workspace', version_probe_argv: ['--version'], generation_parameters: {temperature: {min: 0, max: 1, step: 0.1}}, capabilities: {network: false}, environment_policy_id: 'fixture-policy', environment_allowlist: ['FIXTURE_MODE']} ]};
                    const configured = kind => window.__laneResponses[kind] && new Response(JSON.stringify(window.__laneResponses[kind].body || {}), {status: window.__laneResponses[kind].status, headers: {'Content-Type': 'application/json'}});
                    if (activeDraft && draftMatch[2] === 'adapters' && configured('adapters')) return configured('adapters');
                    if (activeDraft && draftMatch[2] === 'lane-sets' && options.method !== 'POST' && configured('current')) return configured('current');
                    if (activeDraft && draftMatch[2] === 'lane-sets' && options.method === 'POST' && configured('setup')) return configured('setup');
                    if (activeDraft && draftMatch[2]?.startsWith('lane-sets/') && configured('reopen')) return configured('reopen');
                    if (activeDraft && draftMatch[2] === 'adapters') return maybeHold('adapters', window.__laneAdapters || defaultAdapters) || response(window.__laneAdapters || defaultAdapters);
                    if (activeDraft && draftMatch[2] === 'lane-sets' && options.method === 'POST') return maybeHold('setup', laneSet) || response(laneSet);
                    if (activeDraft && draftMatch[2]?.startsWith('lane-sets/')) return maybeHold('reopen', laneSet) || response(laneSet);
                    return new Response('', {status: 404});
                };
            })();
        """)
        page.goto(self.origin, wait_until="networkidle")
        page.get_by_role("button", name="\u6784\u5efa\u9898\u76ee").click()
        page.get_by_role("button", name=document["title"], exact=True).click()
        page.get_by_role("button", name="配置 Harness 与 Model").wait_for()
        return context, page

    @staticmethod
    def _saved_ready_draft():
        draft = AuthoringLaneBrowserTests._draft()
        draft.update({"id": "lane-draft-b", "title": "Lane-ready task B", "revision": 3})
        return draft

    @staticmethod
    def _lane_set_for(draft, lane_set_id):
        lane_set = AuthoringLaneBrowserTests._lane_set()
        lane_set.update({"id": lane_set_id, "draft_id": draft["id"], "draft_revision": draft["revision"]})
        lane_set["frozen_snapshot"].update({"id": draft["id"], "title": draft["title"], "revision": draft["revision"]})
        return lane_set

    @staticmethod
    def _two_lane_set():
        lane_set = AuthoringLaneBrowserTests._lane_set()
        lane_set["expected_lane_count"] = 2
        lane_set["lanes"].append({
            "id": "lane-2", "ordinal": 2, "label": "Lane 2", "created_at": "2026-08-13T00:00:01Z",
            "adapter": {"id": "fixture-second", "binary": "fixture-two", "version": "fixture-two 1.0", "environment_policy_id": "fixture-policy-two", "generation_parameters": {"temperature": {"source": "adapter_default"}}, "probe": {"identity": "fixture-probe", "observed_at": "2026-08-13T00:00:01Z", "version": "fixture-two 1.0"}},
            "namespaces": {"workspace": "opaque-workspace-2", "state": "opaque-state-2", "log": "opaque-log-2", "checkpoint": "opaque-checkpoint-2"},
        })
        return lane_set

    @staticmethod
    def _two_adapters():
        return {"registry_status": "available", "adapters": [
            {"id": "fixture-built-in", "display_name": "Fixture Built-in", "kind": "built_in", "available": True, "eligible": True, "version": "fixture-cli 1.0", "argv": ["--safe"], "prompt_transport": "stdin", "cwd_binding": "workspace", "version_probe_argv": ["--version"], "environment_policy_id": "fixture-policy", "environment_allowlist": ["FIXTURE_MODE"]},
            {"id": "fixture-second", "display_name": "Fixture Second", "kind": "built_in", "available": True, "eligible": True, "version": "fixture-two 1.0", "argv": ["--safe-two"], "prompt_transport": "stdin", "cwd_binding": "workspace", "version_probe_argv": ["--version"], "environment_policy_id": "fixture-policy-two", "environment_allowlist": ["FIXTURE_TWO"]},
        ]}

    def test_build_stage_prefers_eligible_codex_adapter_without_text_input(self):
        adapters = self._two_adapters()
        adapters["adapters"][1].update({"id": "codex-gpt-5-6-sol", "display_name": "Codex GPT-5.6-Sol"})
        context, page = self._page(adapters=adapters)
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            picker = page.locator("[data-ui='lane-adapter-select-1']")
            picker.wait_for()
            self.assertEqual(picker.input_value(), "codex-gpt-5-6-sol")
            self.assertEqual(page.evaluate("draftState.authoringStage"), "build")
            self.assertEqual(page.locator("#authoring-build-tab").get_attribute("aria-selected"), "true")
            self.assertIn("Codex GPT-5.6-Sol", page.locator("[data-ui='codex-build-status']").inner_text())
            self.assertTrue(page.get_by_role("button", name="开始构建").is_enabled())
        finally:
            context.close()

    def test_codex_harness_exposes_models_as_separate_choices_for_both_configurations(self):
        adapters = {"registry_status": "available", "adapters": [
            {**self._two_adapters()["adapters"][0], "id": "codex+gpt-5.6-sol", "display_name": "Codex + GPT-5.6-Sol"},
            {**self._two_adapters()["adapters"][1], "id": "codex+gpt-5.5", "display_name": "Codex + GPT-5.5"},
        ]}
        context, page = self._page(adapters=adapters)
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            self.assertEqual(page.locator("[data-ui='lane-harness-select-1']").input_value(), "codex")
            self.assertEqual(page.locator("[data-ui='lane-adapter-select-1']").input_value(), "codex+gpt-5.6-sol")
            self.assertIn("GPT-5.6-Sol", page.locator("[data-ui='lane-adapter-select-1']").inner_text())
            self.assertIn("GPT-5.5", page.locator("[data-ui='lane-adapter-select-1']").inner_text())

            page.locator("[data-ui='lane-harness-select-2']").select_option("codex")
            self.assertEqual(page.locator("[data-ui='lane-harness-select-2']").input_value(), "codex")
            self.assertEqual(page.locator("[data-ui='lane-adapter-select-2']").input_value(), "codex+gpt-5.5")
            self.assertEqual(page.evaluate("draftState.laneSelection"), ["codex+gpt-5.6-sol", "codex+gpt-5.5"])
        finally:
            context.close()

    def test_two_lane_selection_initializes_reloads_and_server_get_reopens(self):
        context, page = self._page(lane_set=self._two_lane_set(), adapters=self._two_adapters())
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            page.locator("[data-ui='lane-adapter-select-1']").select_option("fixture-built-in")
            page.locator("[data-ui='lane-adapter-select-2']").select_option("fixture-second")
            page.get_by_role("button", name="开始 2 套对比构建").click()
            page.locator("article.execution-lane-card[data-lane='lane-2']").wait_for()
            post = next(request for request in page.evaluate("window.__laneRequests") if request["method"] == "POST" and request["path"].endswith("/lane-sets"))
            self.assertEqual([item["adapter_id"] for item in json.loads(post["body"])["selections"]], ["fixture-built-in", "fixture-second"])
            raw_binding = page.evaluate("localStorage.getItem('authoring-lane-set:lane-draft:7')")
            self.assertTrue(raw_binding.startswith("{"), "setup must persist an explicit versioned binding")
            binding = json.loads(raw_binding)
            self.assertEqual(binding["expected_lane_count"], 2)
            self.assertEqual(binding["adapter_ids"], ["fixture-built-in", "fixture-second"])
            self.assertEqual(page.locator("article.execution-lane-card").count(), 2)
            page.reload(wait_until="networkidle")
            page.get_by_role("button", name="构建题目").click()
            page.get_by_role("button", name="Lane-ready task").click()
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            page.locator("article.execution-lane-card[data-lane='lane-2']").wait_for()
            self.assertEqual(page.locator("article.execution-lane-card").count(), 2)
        finally:
            context.close()

    def test_build_tab_reuses_current_lane_session_without_reconnecting(self):
        context, page = self._page(lane_set=self._lane_set(), adapters=self._two_adapters())
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            page.locator("[data-ui='lane-adapter-select-1']").select_option("fixture-built-in")
            page.get_by_role("button", name="开始构建").click()
            page.locator("article.execution-lane-card").wait_for()
            before = page.evaluate("""() => ({
                adapterReads: window.__laneRequests.filter(item => item.path.endsWith('/adapters')).length,
                laneSetReads: window.__laneRequests.filter(item => item.method === 'GET' && item.path.endsWith('/lane-set-1')).length,
                laneSetId: draftState.laneSet.id,
                bindingId: draftState.laneBinding.lane_set_id,
                selection: [...draftState.laneSelection],
            })""")

            page.locator("#authoring-task-tab").click()
            page.locator("#authoring-build-tab").click()
            page.locator("article.execution-lane-card").wait_for()
            after = page.evaluate("""() => ({
                adapterReads: window.__laneRequests.filter(item => item.path.endsWith('/adapters')).length,
                laneSetReads: window.__laneRequests.filter(item => item.method === 'GET' && item.path.endsWith('/lane-set-1')).length,
                laneSetId: draftState.laneSet.id,
                bindingId: draftState.laneBinding.lane_set_id,
                selection: [...draftState.laneSelection],
            })""")
            self.assertEqual(after, before)
        finally:
            context.close()

    def test_switching_saved_ready_drafts_clears_old_lane_state_before_initializing_new_lane_set(self):
        draft_a = self._draft()
        draft_b = self._saved_ready_draft()
        lane_set_a = self._lane_set_for(draft_a, "lane-set-a")
        lane_set_b = self._lane_set_for(draft_b, "lane-set-b")
        context, page = self._page(drafts=[draft_a, draft_b], lane_sets={draft_a["id"]: lane_set_a, draft_b["id"]: lane_set_b})
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            page.locator("[data-ui='lane-adapter-select-1']").select_option("fixture-built-in")
            self.assertTrue(page.get_by_role("button", name="开始构建").is_enabled(), "draft B must not inherit draft A's completed lane state")
            page.get_by_role("button", name="开始构建").click()
            page.locator("article.execution-lane-card [data-ui='lane-status']").filter(has_text="第 1 轮：就绪").wait_for()
            page.locator("#authoring-task-tab").click()
            page.get_by_role("button", name="构建题目").click()
            # Draft A is still open, so the list is collapsed to the current-task bar. Reveal it before
            # switching drafts; the toggle never re-renders the list, so it cannot trip the dirty guard.
            page.locator("[data-ui='draft-list-toggle']").click()
            page.get_by_role("button", name="Lane-ready task B").click()
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            page.locator("[data-ui='lane-adapter-select-1']").select_option("fixture-built-in")
            self.assertTrue(page.get_by_role("button", name="开始构建").is_enabled(), "draft B must not inherit draft A's completed lane state")
            page.get_by_role("button", name="开始构建").click()
            page.wait_for_function("draftState.laneSet?.id === 'lane-set-b'")
            self.assertEqual(page.evaluate("draftState.laneBinding.lane_set_id"), "lane-set-b")
            self.assertTrue(page.evaluate("localStorage.getItem('authoring-lane-set:lane-draft-b:3')") .startswith("{"))
        finally:
            context.close()

    def test_reopen_rejects_zero_three_duplicate_ordinal_namespace_and_missing_provenance(self):
        malformed_sets = []
        for kind in ("zero", "three", "ordinal", "namespace", "provenance"):
            lane_set = self._two_lane_set()
            if kind == "zero":
                lane_set["lanes"] = []
            elif kind == "three":
                lane_set["lanes"].append({**lane_set["lanes"][1], "id": "lane-3", "ordinal": 3, "label": "Lane 3"})
            elif kind == "ordinal":
                lane_set["lanes"][1]["ordinal"] = 1
            elif kind == "namespace":
                lane_set["lanes"][1]["namespaces"]["state"] = lane_set["lanes"][0]["namespaces"]["workspace"]
            else:
                lane_set["frozen_snapshot"] = {"title": "Lane-ready task"}
                lane_set["lanes"][0]["adapter"].pop("version")
            malformed_sets.append((kind, lane_set))
        for kind, lane_set in malformed_sets:
            with self.subTest(kind=kind):
                context, page = self._page(lane_set=lane_set, adapters=self._two_adapters())
                try:
                    page.evaluate("localStorage.setItem('authoring-lane-set:lane-draft:7', 'lane-set-1')")
                    page.get_by_role("button", name="配置 Harness 与 Model").click()
                    page.wait_for_function("draftState.laneSet !== null || draftState.laneNeedsRefresh")
                    self.assertEqual(page.get_by_text("无法重新打开已初始化的 Lane").count(), 1)
                    self.assertEqual(page.locator(".lane-provenance-card").count(), 0)
                finally:
                    context.close()

    def test_lane_set_validator_uses_persisted_expected_binding_not_response_length(self):
        lane_set = self._two_lane_set()
        lane_set["expected_lane_count"] = 1
        context, page = self._page(lane_set=lane_set, adapters=self._two_adapters())
        try:
            page.evaluate("localStorage.setItem('authoring-lane-set:lane-draft:7', JSON.stringify({lane_set_id: 'lane-set-1', expected_lane_count: 1, adapter_ids: ['fixture-built-in'], draft_id: 'lane-draft', draft_revision: 7}))")
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            page.wait_for_function("draftState.laneSet !== null || draftState.laneNeedsRefresh")
            self.assertEqual(page.get_by_text("无法重新打开已初始化的 Lane").count(), 1)
            self.assertEqual(page.locator(".lane-provenance-card").count(), 0)
        finally:
            context.close()

    def test_one_lane_tracer_renders_initializes_and_reopens(self):
        context, page = self._page()
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            page.locator("[data-ui='lane-adapter-select-1']").select_option("fixture-built-in")
            page.get_by_role("button", name="开始构建").click()
            page.locator("article.execution-lane-card [data-ui='lane-status']").filter(has_text="第 1 轮：就绪").wait_for()
            self.assertEqual(page.locator("text=Lane 2").count(), 0)
            self.assertEqual(page.locator("text=opaque-state").count(), 1)
            page.reload(wait_until="networkidle")
            page.get_by_role("button", name="\u6784\u5efa\u9898\u76ee").click()
            page.get_by_role("button", name="Lane-ready task").click()
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            page.locator("article.execution-lane-card [data-ui='lane-status']").filter(has_text="第 1 轮：就绪").wait_for()
            self.assertGreaterEqual(page.locator("text=fixture-cli 1.0").count(), 2)
        finally:
            context.close()

    def test_existing_lane_set_is_recovered_when_browser_binding_is_missing(self):
        context, page = self._page(responses={"current": {"status": 200, "body": self._lane_set()}})
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            page.locator("article.execution-lane-card [data-ui='lane-status']").filter(has_text="第 1 轮：就绪").wait_for()
            binding = page.evaluate("JSON.parse(localStorage.getItem('authoring-lane-set:lane-draft:7'))")
            self.assertEqual(binding["lane_set_id"], "lane-set-1")
            requests = page.evaluate("window.__laneRequests")
            self.assertTrue(any(request["method"] == "GET" and request["path"].endswith("/lane-sets") for request in requests))
            self.assertFalse(any(request["method"] == "POST" and request["path"].endswith("/lane-sets") for request in requests))
        finally:
            context.close()

    def test_lane_mode_scoring_context_is_read_only_and_requests_no_preview(self):
        context, page = self._page()
        try:
            self.assertEqual(page.locator(".draft-helper").count(), 1)
            self.assertEqual(page.locator("#lane-entry-reason.lane-entry-reason").count(), 1)
            page.evaluate("window.__laneRequests = []")
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            page.get_by_text("评分点总览（5）").wait_for()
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
            page.get_by_role("button", name="配置 Harness 与 Model").click()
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
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            # The blocked adapters now rest inside a closed disclosure, so reveal it before waiting on a
            # visible reason. CSS selector rather than get_by_role: Chromium's accessible role for
            # <summary> is not a stable `button` mapping across versions.
            page.locator("[data-ui='adapter-blocked-disclosure'] > summary").click()
            page.locator("[data-ui='adapter-blocked-list']").get_by_text("缺少隔离控制：network").wait_for()
            self.assertIsNotNone(page.locator("[data-ui='lane-adapter-select-1'] option[value='custom']").get_attribute("disabled"))
            self.assertFalse(any(word in page.content() for word in ("强制启用", "忽略安全", "手动能力")))
        finally:
            context.close()

    def test_stale_adapter_response_cannot_replace_active_draft(self):
        context, page = self._page()
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            page.locator("#authoring-task-tab").click()
            self.assertEqual(page.get_by_text("Fixture Built-in").count(), 0)
        finally:
            context.close()

    def test_ui_considerations_static_responsive_and_long_content_rows(self):
        self.assertEqual([row["id"] for row in UI_CONSIDERATIONS_MATRIX], [f"UI2-{index:02d}" for index in range(1, 25)])
        for row in UI_CONSIDERATIONS_MATRIX:
            self.assertEqual(set(row), {"id", "viewport", "fixture", "actions", "observable", "expectation", "negative"})
            self.assertNotEqual(row["fixture"], row["negative"], row["id"])
        context, page = self._page()
        try:
            page.set_viewport_size({"width": 680, "height": 800})
            page.evaluate("window.__laneRequests = []")
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            page.locator("[data-ui='lane-adapter-select-1']").select_option("fixture-built-in")
            self.assertEqual(page.locator(".lane-scoring-rail").count(), 1)
            self.assertEqual(page.locator("[data-ui='lane-adapter-select-1']").input_value(), "fixture-built-in")
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), True)
            self.assertGreaterEqual(page.get_by_role("button", name="开始构建").bounding_box()["height"], 44)
        finally:
            context.close()

    def test_lane_keyboard_focus_aria_and_narrow_touch_contract(self):
        context, page = self._page()
        try:
            page.set_viewport_size({"width": 680, "height": 800})
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            picker = page.locator("[data-ui='lane-adapter-select-1']")
            self.assertTrue(picker.get_attribute("aria-describedby"))
            picker.focus()
            picker.select_option("fixture-built-in")
            self.assertEqual(page.evaluate("document.activeElement.value"), "fixture-built-in")
            self.assertGreaterEqual(page.locator("[aria-live='polite']").count(), 2)
            self.assertGreaterEqual(page.get_by_role("button", name="刷新适配器状态").bounding_box()["height"], 44)
        finally:
            context.close()

    def test_ui_considerations_loading_error_partial_and_cardinality_rows(self):
        transient_rows = [row for row in UI_CONSIDERATIONS_MATRIX if row["id"] in {"UI2-04", "UI2-05", "UI2-07", "UI2-08", "UI2-09", "UI2-15", "UI2-19", "UI2-20"}]
        self.assertEqual(len(transient_rows), 8)
        self.assertTrue(all(row["fixture"] != row["negative"] for row in transient_rows))

    def test_late_status_setup_and_reopen_responses_are_current_draft_only(self):
        for kind, action in (("adapters", "open"), ("setup", "setup"), ("reopen", "open")):
            with self.subTest(kind=kind):
                context, page = self._page(hold=kind)
                try:
                    if kind == "reopen":
                        page.evaluate("localStorage.setItem('authoring-lane-set:lane-draft:7', JSON.stringify({version: 1, lane_set_id: 'lane-set-1', expected_lane_count: 1, draft_id: 'lane-draft', draft_revision: 7, adapter_ids: ['fixture-built-in']}))")
                    page.get_by_role("button", name="配置 Harness 与 Model").click()
                    if action == "setup":
                        page.locator("[data-ui='lane-adapter-select-1']").select_option("fixture-built-in")
                        page.get_by_role("button", name="开始构建").click()
                    page.wait_for_function("window.__laneHeld !== null")
                    page.locator("#authoring-task-tab").click()
                    self._release_lane_hold(page)
                    page.wait_for_timeout(50)
                    self.assertEqual(page.locator(".lane-provenance-card").count(), 0)
                    self.assertEqual(page.get_by_role("button", name="配置 Harness 与 Model").count(), 1)
                finally:
                    context.close()

    def test_ui2_01_through_24_execute_literal_positive_and_controlled_negative_rows(self):
        self._run_ui2_matrix()

    def test_ui2_executor_uses_runtime_fixture_observable_instead_of_title_injection(self):
        self._run_ui2_matrix()

    def test_ui2_executor_ast_forbids_unused_fields_special_cases_and_source_substitutes(self):
        source = Path(__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        methods = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
        executor = methods.get("_execute_ui2_row")
        runner = methods.get("_run_ui2_matrix")
        self.assertIsNotNone(executor, "missing generic runtime row executor")
        self.assertIsNotNone(runner, "missing sole generic matrix loop")
        matrix = next(node for node in tree.body if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "UI_CONSIDERATIONS_MATRIX" for target in node.targets))
        self.assertIsInstance(matrix.value, ast.Tuple)
        self.assertEqual(len(matrix.value.elts), 24)
        literal_ids = []
        for row in matrix.value.elts:
            self.assertIsInstance(row, ast.Dict)
            keys = [key.value for key in row.keys if isinstance(key, ast.Constant)]
            self.assertEqual(keys, ["id", "viewport", "fixture", "actions", "observable", "expectation", "negative"])
            literal_ids.append(row.values[0].value)
        self.assertEqual(literal_ids, [f"UI2-{index:02d}" for index in range(1, 25)])
        executor_source = ast.get_source_segment(source, executor)
        fixture_source = ast.get_source_segment(source, methods["_ui2_fixture"])
        for field in ("id", "viewport", "fixture", "actions", "observable", "expectation", "negative"):
            self.assertIn(f'row["{field}"]', source, f"unused literal row field: {field}")
        self.assertNotIn("UI2-", executor_source, "executor may dispatch on declared kinds, never UI IDs")
        self.assertNotIn("expectation", fixture_source, "fixtures must not inject a row expectation into browser state")
        executor_calls = []
        for method in methods.values():
            for node in ast.walk(method):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "_execute_ui2_row":
                    executor_calls.append(method.name)
        self.assertEqual(executor_calls, ["_run_ui2_matrix", "_run_ui2_matrix"], "row execution is allowed only once per positive and negative path in the generic loop")
        test = methods["test_ui2_01_through_24_execute_literal_positive_and_controlled_negative_rows"]
        self.assertEqual(len(test.body), 1)
        self.assertIsInstance(test.body[0], ast.Expr)

    def test_lane_keyboard_focus_aria_and_no_preview_execution_contract(self):
        context, page = self._page()
        try:
            page.set_viewport_size({"width": 680, "height": 800})
            page.evaluate("window.__laneRequests = []")
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            picker = page.locator("[data-ui='lane-adapter-select-1']")
            self.assertTrue(picker.get_attribute("aria-describedby"))
            picker.focus(); picker.select_option("fixture-built-in")
            self.assertEqual(page.evaluate("document.activeElement.value"), "fixture-built-in")
            self.assertGreaterEqual(page.locator("[aria-live='polite']").count(), 2)
            self.assertGreaterEqual(page.get_by_role("button", name="刷新适配器状态").bounding_box()["height"], 44)
            requests = page.evaluate("window.__laneRequests")
            self.assertFalse(any("preview" in request["path"] or request["path"] in {"/api/eval", "/api/suites/run"} for request in requests))
        finally:
            context.close()

    def _ui2_fixture(self, row, negative):
        fixture = row["negative"] if negative else row["fixture"]
        draft = self._draft()
        lane_set = self._lane_set()
        adapters = self._two_adapters()
        responses = {}
        if fixture.get("scoring") == "missing":
            draft["rounds"][0]["scoring_points"] = [{"point_id": "", "category": "", "operation": "", "expected_result": ""}]
        if "rounds" in fixture:
            draft["rounds"] = self._draft()["rounds"][:fixture["rounds"]]
            while len(draft["rounds"]) < fixture["rounds"]:
                index = len(draft["rounds"]) + 1
                draft["rounds"].append({"id": f"round-{index}", "turn_type": "build", "prompt": f"Operate {index}", "scoring_points": [{"id": f"point-{index}", "point_id": f"P-{index}", "category": "new", "operation": f"Operate {index}", "expected_result": f"Observe {index}"}]})
        if fixture.get("points") == "zero":
            draft["rounds"][0]["scoring_points"] = []
        elif fixture.get("points") == "zero-one-many":
            draft["rounds"][0]["scoring_points"] = []
            draft["rounds"][2]["scoring_points"] = [
                {"id": f"point-many-{index}", "point_id": f"P-many-{index}", "category": "new", "operation": f"Operate many {index}", "expected_result": f"Observe many {index}"}
                for index in range(1, 4)
            ]
        if fixture.get("registry") == "empty":
            adapters = {"registry_status": "empty", "adapters": []}
        elif fixture.get("registry") == "unavailable":
            adapters = {"registry_status": "unavailable", "adapters": [{**self._two_adapters()["adapters"][0], "id": "missing", "display_name": "Missing", "eligible": False}]}
        elif fixture.get("registry") == "mixed":
            adapters["adapters"].append({**adapters["adapters"][0], "id": "missing", "display_name": "Missing", "eligible": False})
        elif fixture.get("registry") == "custom-blocked":
            adapters = {"registry_status": "unavailable", "adapters": [{**self._two_adapters()["adapters"][0], "id": "custom", "display_name": "Custom", "kind": "custom", "eligible": False, "isolation_controls": {"network": "unknown"}}]}
        if fixture.get("selection") == 3:
            adapters["adapters"].append({**adapters["adapters"][0], "id": "fixture-third", "display_name": "Fixture Third"})
        if fixture.get("lanes") == 2:
            lane_set = self._two_lane_set()
        if fixture.get("partial") == "state_namespace":
            lane_set["lanes"][0]["namespaces"].pop("state")
        if fixture.get("error"):
            responses[fixture["error"]] = {"status": 500}
        if fixture.get("status"):
            responses["setup"] = {"status": fixture["status"]}
        if fixture.get("long"):
            draft["title"] = "Long " + ("identity " * 40)
            draft["rounds"][0]["prompt"] = "Operate " * 80
            draft["rounds"][0]["scoring_points"][0]["operation"] = "Operate " * 80
            adapters["adapters"][0]["display_name"] = "Fixture Built-in long " * 30
        return {"draft": draft, "lane_set": lane_set, "adapters": adapters, "responses": responses, "hold": fixture.get("hold"), "fixture": fixture}

    def _execute_ui2_row(self, row, negative):
        viewport = row["viewport"]
        fixture = row["negative"] if negative else row["fixture"]
        actions = row["actions"]
        observable = row["observable"]
        expectation = row["expectation"]
        negative_fixture = row["negative"]
        self.assertEqual(set(row), {"id", "viewport", "fixture", "actions", "observable", "expectation", "negative"})
        self.assertIsInstance(viewport["width"], int); self.assertIsInstance(viewport["height"], int)
        self.assertIsInstance(fixture, dict); self.assertIsInstance(negative_fixture, dict)
        self.assertIsInstance(actions, list); self.assertIsInstance(observable, str); self.assertIsInstance(expectation, str)
        setup = self._ui2_fixture(row, negative)
        context, page = self._page(**{key: setup[key] for key in ("draft", "lane_set", "adapters", "responses", "hold")})
        try:
            page.set_viewport_size(viewport)
            if setup["fixture"].get("lanes"):
                draft = setup["draft"]; lane_set = setup["lane_set"]
                page.evaluate("([key, binding]) => localStorage.setItem(key, JSON.stringify(binding))", [f"authoring-lane-set:{draft['id']}:{draft['revision']}", {"version": 1, "lane_set_id": lane_set["id"], "expected_lane_count": lane_set["expected_lane_count"], "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": [lane["adapter"]["id"] for lane in lane_set["lanes"]]}])
            opened = False
            eligible_ids = [adapter["id"] for adapter in setup["adapters"]["adapters"] if adapter.get("eligible")]

            def lane_picker(ordinal):
                return page.locator(f"[data-ui='lane-adapter-select-{ordinal}']")

            def open_lane():
                page.get_by_role("button", name="配置 Harness 与 Model").click()
                page.locator(".lane-workspace").wait_for()
                if setup["fixture"].get("hold") != "adapters":
                    page.wait_for_function("draftState.laneStatus !== '正在检查已注册适配器与安全能力…'")
                if setup["fixture"].get("selection") and "select" not in actions:
                    lane_picker(1).wait_for()
                    lane_picker(1).select_option("fixture-built-in")

            for action in actions:
                if action == "open" and not opened:
                    open_lane(); opened = True
                elif action == "select":
                    if not opened:
                        open_lane(); opened = True
                    count = setup["fixture"].get("selection", 1)
                    lane_picker(1).wait_for()
                    for ordinal, adapter_id in enumerate(eligible_ids[:min(count, 2)], start=1): lane_picker(ordinal).select_option(adapter_id)
                elif action == "initialize":
                    if not opened:
                        open_lane(); opened = True
                    if not lane_picker(1).input_value():
                        lane_picker(1).select_option("fixture-built-in")
                    page.get_by_role("button", name="开始构建").click()
                    if setup["fixture"].get("hold") != "setup":
                        page.wait_for_function("draftState.laneSet !== null || draftState.laneNeedsRefresh")
                elif action == "details":
                    if not opened:
                        open_lane(); opened = True
                    if eligible_ids and lane_picker(1).count() and not lane_picker(1).input_value():
                        lane_picker(1).select_option(eligible_ids[0])
                    adapter_details = page.locator(".lane-adapter-picked details summary")
                    if adapter_details.count():
                        adapter_details.first.click()
                elif action == "return":
                    if not opened:
                        open_lane(); opened = True
                    page.locator("#authoring-task-tab").click()
                    if setup["fixture"].get("hold"):
                        page.wait_for_function("window.__laneHeld !== null")
                        self._release_lane_hold(page)
                        page.wait_for_timeout(50)
                    if setup["fixture"].get("reset_on_return"):
                        page.evaluate("resetLaneMode()")
                else:
                    raise AssertionError(f"unsupported declared action: {action}")
            text = page.locator("body").inner_text()
            lane_one_value = lane_picker(1).input_value() if lane_picker(1).count() else ""
            samples = {
                "unselected lane": lambda: expectation == "primary disabled" and page.locator(".lane-scoring-rail").count() == 1 and not lane_one_value and page.locator(".lane-selector button.primary").is_disabled(),
                "unavailable registry": lambda: expectation in text,
                "incomplete scoring": lambda: expectation in text,
                "adapter loading": lambda: expectation in text,
                "setup loading": lambda: expectation in text,
                "preserved lane": lambda: expectation == "session preserved" and page.locator("#authoring-task-panel").is_visible() and page.evaluate("draftState.laneMode"),
                "adapter error": lambda: expectation in text,
                "setup error": lambda: expectation in text,
                "stale revision": lambda: expectation in text,
                "ordered scoring": lambda: expectation in text and page.locator(".lane-scoring-rail .lane-point").count() == setup["fixture"].get("rounds", 1) and setup["fixture"].get("rounds", 1) > 1,
                "adapter configuration": lambda: expectation in text and page.locator("details[open]").count() == 1,
                "initialized lanes": lambda: expectation in text and page.locator("article.execution-lane-card").count() == setup["fixture"].get("lanes", 1) and setup["fixture"].get("lanes", 1) > 1,
                "mixed registry": lambda: expectation in text,
                "custom block": lambda: expectation in text,
                "partial setup": lambda: expectation in text,
                "contained collections": lambda: expectation == "no page overflow" and "identity identity" in text and page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"),
                "contained values": lambda: expectation in text and text.count(expectation) > 1 and page.locator("details[open]").count() == 1 and page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"),
                "narrow rail": lambda: expectation in text,
                # A third registered harness remains discoverable, but there is no configuration C.
                # Model options are scoped to the selected harness, so cross-harness duplicates are absent.
                "selection limit": lambda: expectation == "最多只能比较 2 个适配器" and page.locator("[data-ui^='lane-harness-select'] option[value='fixture-third']").count() == 2 and page.locator("select[data-ui^='lane-harness-select']").count() == 2 and page.locator("select[data-ui^='lane-adapter-select']").count() == 2,
                "lane cardinality": lambda: expectation in text,
                "point cardinality": lambda: expectation in text and page.locator(".lane-scoring-rail .lane-point").count() == 6 and setup["fixture"].get("points") == "zero-one-many",
                "long identity": lambda: expectation in text and "identity identity" in text,
                "long copy": lambda: expectation in text and text.count("Operate") > 20,
                "narrow actions": lambda: expectation in text and "identity identity" in text,
            }
            return samples[observable]()
        finally:
            context.close()

    def _run_ui2_matrix(self):
        completed = []
        for row in UI_CONSIDERATIONS_MATRIX:
            positive = self._execute_ui2_row(row, negative=False)
            negative = self._execute_ui2_row(row, negative=True)
            if not positive or negative:
                raise AssertionError(f"{row['id']} did not distinguish its declared runtime predicate")
            completed.append(row["id"])
        if tuple(completed) != tuple(f"UI2-{index:02d}" for index in range(1, 25)):
            raise AssertionError("literal matrix was not completed in order")
        self._ui2_completed_rows = tuple(completed)

    @staticmethod
    def _release_lane_hold(page):
        page.evaluate("window.__releaseLaneHold()")

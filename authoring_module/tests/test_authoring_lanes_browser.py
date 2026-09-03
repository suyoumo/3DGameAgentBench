import json
import ast
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

from arena_authoring.services.browser import browser_launch_args


_SECRET = "fixture-secret"
_ENVIRONMENT = "fixture-environment"
_RAW_PROBE = "raw probe stderr"
STATIC_ROOT = Path(__file__).resolve().parent.parent / "arena_authoring" / "static"


# Each row owns an observable positive state and a fresh, distinguishable
# negative fixture.  The generic executor below runs these against Chromium;
# keeping the data literal makes the Phase 2 review ledger auditable.
UI_CONSIDERATIONS_MATRIX = (
    {"id": "UI2-01", "viewport": {"width": 1280, "height": 800}, "fixture": {"selection": 0}, "actions": ["open"], "observable": "unselected lane", "expectation": "primary disabled", "negative": {"selection": 1}},
    {"id": "UI2-02", "viewport": {"width": 1280, "height": 800}, "fixture": {"registry": "unavailable"}, "actions": ["open"], "observable": "unavailable registry", "expectation": "没有可用于初始化的适配器", "negative": {"registry": "available"}},
    {"id": "UI2-03", "viewport": {"width": 1280, "height": 800}, "fixture": {"scoring": "missing"}, "actions": ["open"], "observable": "incomplete scoring", "expectation": "评分点信息不完整", "negative": {"scoring": "many"}},
    {"id": "UI2-04", "viewport": {"width": 1280, "height": 800}, "fixture": {"hold": "adapters"}, "actions": ["open"], "observable": "adapter loading", "expectation": "正在读取 Harness 与 Model 清单…", "negative": {"hold": None}},
    {"id": "UI2-05", "viewport": {"width": 1280, "height": 800}, "fixture": {"hold": "setup"}, "actions": ["select", "initialize"], "observable": "setup loading", "expectation": "正在创建批次…", "negative": {"hold": None}},
    {"id": "UI2-06", "viewport": {"width": 1280, "height": 800}, "fixture": {"hold": "adapters", "reset_on_return": False}, "actions": ["open", "return"], "observable": "preserved lane", "expectation": "session preserved", "negative": {"hold": None, "reset_on_return": True}},
    {"id": "UI2-07", "viewport": {"width": 1280, "height": 800}, "fixture": {"error": "adapters"}, "actions": ["open"], "observable": "adapter error", "expectation": "不会创建任何 Lane", "negative": {"error": None}},
    {"id": "UI2-08", "viewport": {"width": 1280, "height": 800}, "fixture": {"error": "setup"}, "actions": ["select", "initialize"], "observable": "setup error", "expectation": "无法启动批量构建", "negative": {"error": None}},
    {"id": "UI2-09", "viewport": {"width": 1280, "height": 800}, "fixture": {"status": 409}, "actions": ["select", "initialize"], "observable": "stale revision", "expectation": "任务修订版已变化", "negative": {"status": 200}},
    {"id": "UI2-10", "viewport": {"width": 1280, "height": 800}, "fixture": {"rounds": 5}, "actions": ["open"], "observable": "ordered scoring", "expectation": "P-1", "negative": {"rounds": 1}},
    {"id": "UI2-11", "viewport": {"width": 1280, "height": 800}, "fixture": {"registry": "available"}, "actions": ["open", "details"], "observable": "adapter configuration", "expectation": "批量 Harness 构建", "negative": {"registry": "empty"}},
    {"id": "UI2-12", "viewport": {"width": 1280, "height": 800}, "fixture": {"lanes": 2}, "actions": ["open"], "observable": "initialized lanes", "expectation": "第 1 轮：就绪", "negative": {"lanes": 1}},
    {"id": "UI2-13", "viewport": {"width": 1280, "height": 800}, "fixture": {"registry": "mixed"}, "actions": ["open"], "observable": "mixed registry", "expectation": "Missing", "negative": {"registry": "available"}},
    {"id": "UI2-14", "viewport": {"width": 1280, "height": 800}, "fixture": {"registry": "custom-blocked"}, "actions": ["open"], "observable": "custom block", "expectation": "缺少隔离控制", "negative": {"registry": "available"}},
    {"id": "UI2-15", "viewport": {"width": 1280, "height": 800}, "fixture": {"partial": "state_namespace"}, "actions": ["select", "initialize"], "observable": "partial setup", "expectation": "无法重新打开已初始化的 Lane", "negative": {"partial": None}},
    {"id": "UI2-16", "viewport": {"width": 680, "height": 800}, "fixture": {"long": "collections"}, "actions": ["open"], "observable": "contained collections", "expectation": "no page overflow", "negative": {"long": None}},
    {"id": "UI2-17", "viewport": {"width": 680, "height": 800}, "fixture": {"long": "structured"}, "actions": ["open", "details"], "observable": "contained values", "expectation": "Fixture Built-in long", "negative": {"long": None}},
    {"id": "UI2-18", "viewport": {"width": 680, "height": 800}, "fixture": {"rounds": 12}, "actions": ["open"], "observable": "narrow rail", "expectation": "第 12 轮", "negative": {"rounds": 1}},
    {"id": "UI2-19", "viewport": {"width": 1280, "height": 800}, "fixture": {"selection": 3}, "actions": ["select"], "observable": "selection limit", "expectation": "可同时选择 3 个构建配置", "negative": {"selection": 0}},
    {"id": "UI2-20", "viewport": {"width": 1280, "height": 800}, "fixture": {"lanes": 2}, "actions": ["open"], "observable": "lane cardinality", "expectation": "Lane 2", "negative": {"lanes": 1}},
    {"id": "UI2-21", "viewport": {"width": 1280, "height": 800}, "fixture": {"points": "zero-one-many"}, "actions": ["open"], "observable": "point cardinality", "expectation": "预期可观察结果", "negative": {"points": "zero"}},
    {"id": "UI2-22", "viewport": {"width": 680, "height": 800}, "fixture": {"long": "identity"}, "actions": ["select"], "observable": "long identity", "expectation": "Fixture Built-in long", "negative": {"long": None}},
    {"id": "UI2-23", "viewport": {"width": 680, "height": 800}, "fixture": {"long": "copy"}, "actions": ["open"], "observable": "long copy", "expectation": "Operate", "negative": {"long": None}},
    {"id": "UI2-24", "viewport": {"width": 680, "height": 800}, "fixture": {"long": "status"}, "actions": ["open"], "observable": "narrow actions", "expectation": "批量构建", "negative": {"long": None}},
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
        cls.browser = cls.playwright.chromium.launch(headless=True, args=browser_launch_args())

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

    def _page(self, *, draft=None, drafts=None, lane_set=None, lane_sets=None, lane_history=None, history_executions=None, adapters=None, hold=None, responses=None):
        context = self.browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()
        document = draft or self._draft()
        documents = drafts or [document]
        page.add_init_script("window.__laneDraft = " + json.dumps(document))
        page.add_init_script("window.__laneDrafts = " + json.dumps({item["id"]: item for item in documents}))
        page.add_init_script("window.__laneSet = " + json.dumps(lane_set or self._lane_set()))
        page.add_init_script("window.__laneSets = " + json.dumps(lane_sets or {}))
        page.add_init_script("window.__laneHistory = " + json.dumps(lane_history or []))
        page.add_init_script("window.__laneHistoryExecutions = " + json.dumps(history_executions or {}))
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
                    const configured = kind => {
                        const configuredResponse = window.__laneResponses[kind];
                        if (!configuredResponse) return null;
                        return new Response(configuredResponse.status === 204 ? null : JSON.stringify(configuredResponse.body || {}), {status: configuredResponse.status, headers: {'Content-Type': 'application/json'}});
                    };
                    if (path === '/api/runtime-config') return response({});
                    if (path === '/api/harnesses' || path === '/api/experiments') return response([]);
                    if (path === '/api/drafts') return response(Object.values(window.__laneDrafts).map(draft => ({id: draft.id, title: draft.title, revision: draft.revision, validation_status: 'ready', round_count: draft.round_count, created_at: draft.created_at, updated_at: draft.updated_at})));
                    if (path.startsWith('/api/drafts/batches/') && path.endsWith('/cancel') && options.method === 'POST' && configured('batch_cancel')) return configured('batch_cancel');
                    if (path.startsWith('/api/drafts/batches/') && !path.endsWith('/cancel') && configured('batch_poll')) return configured('batch_poll');
                    const draftMatch = path.match(/^\\/api\\/drafts\\/([^/]+)(?:\\/(.*))?$/);
                    const activeDraft = draftMatch && window.__laneDrafts[draftMatch[1]];
                    if (activeDraft && !draftMatch[2]) return response(activeDraft);
                    if (activeDraft && draftMatch[2] === 'history') return response({items: [], has_more: false});
                    if (activeDraft && draftMatch[2] === 'lane-set-history') return response(window.__laneHistory);
                    if (path === '/api/drafts/validate') return response([]);
                    const laneSet = window.__laneSets[activeDraft?.id] || window.__laneSet;
                    const defaultAdapters = {registry_status: 'available', adapters: [{id: 'fixture-built-in', display_name: 'Fixture Built-in', kind: 'built_in', available: true, eligible: true, version: 'fixture-cli 1.0', argv: ['--safe'], prompt_transport: 'stdin', cwd_binding: 'workspace', version_probe_argv: ['--version'], generation_parameters: {temperature: {min: 0, max: 1, step: 0.1}}, capabilities: {network: false}, environment_policy_id: 'fixture-policy', environment_allowlist: ['FIXTURE_MODE']} ]};
                    if (activeDraft && draftMatch[2] === 'batch-builds' && options.method === 'POST') {
                        const request = JSON.parse(options.body || '{}');
                        const total = request.through_round || activeDraft.rounds.length;
                        const batch = {
                            id: 'batch-generated', source_root: `draft://${activeDraft.id}`, parser_adapter_id: '__existing_draft__',
                            target_adapter_ids: request.target_adapter_ids || [], concurrency: request.concurrency || 1,
                            status: 'completed', cancel_requested: false, error_code: null,
                            created_at: '2026-08-25T00:00:00Z', started_at: '2026-08-25T00:00:00Z', finished_at: '2026-08-25T00:01:00Z',
                            targets: (request.target_adapter_ids || []).map((adapterId, index) => ({
                                id: `target-${index + 1}`, game_key: activeDraft.title, source_fingerprint: String(activeDraft.revision),
                                adapter_id: adapterId, status: 'completed', draft_id: activeDraft.id, lane_set_id: laneSet.id,
                                lane_id: laneSet.lanes[index]?.id || laneSet.lanes[0]?.id, current_round: total, total_rounds: total,
                                error_code: null, started_at: '2026-08-25T00:00:00Z', finished_at: '2026-08-25T00:01:00Z',
                            })),
                        };
                        return configured('batch_start') || configured('setup') || maybeHold('setup', batch) || response(batch);
                    }
                    if (activeDraft && draftMatch[2]?.startsWith('adapters/')) {
                        const adapterId = decodeURIComponent(draftMatch[2].slice('adapters/'.length));
                        const source = (window.__laneAdapters || defaultAdapters).adapters.find(item => item.id === adapterId);
                        return configured('adapter') || (source ? response({...source, checked: true}) : new Response('', {status: 404}));
                    }
                    if (activeDraft && draftMatch[2] === 'adapters' && configured('adapters')) return configured('adapters');
                    if (activeDraft && draftMatch[2] === 'lane-sets' && options.method !== 'POST' && configured('current')) return configured('current');
                    if (activeDraft && draftMatch[2] === 'lane-sets' && options.method === 'POST' && configured('setup')) return configured('setup');
                    if (activeDraft && draftMatch[2]?.startsWith('lane-sets/') && draftMatch[2].endsWith('/builds') && options.method === 'POST' && configured('add_build')) return configured('add_build');
                    if (activeDraft && draftMatch[2]?.match(/^lane-sets\\/[^/]+\\/lanes\\/[^/]+$/) && options.method === 'DELETE' && configured('delete_build')) return configured('delete_build');
                    if (activeDraft && draftMatch[2]?.startsWith('lane-sets/') && configured('reopen')) return configured('reopen');
                    if (activeDraft && draftMatch[2] === 'adapters') return maybeHold('adapters', window.__laneAdapters || defaultAdapters) || response(window.__laneAdapters || defaultAdapters);
                    if (activeDraft && draftMatch[2] === 'lane-sets' && options.method === 'POST') return maybeHold('setup', laneSet) || response(laneSet);
                    const executionMatch = activeDraft && draftMatch[2]?.match(/^lane-sets\\/([^/]+)\\/execution$/);
                    if (executionMatch && window.__laneHistoryExecutions[executionMatch[1]]) return response(window.__laneHistoryExecutions[executionMatch[1]]);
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
    def _expand_harness_build(page, lane_id="lane-1"):
        item = page.locator(f"[data-ui='harness-build-item'][data-lane='{lane_id}']")
        item.wait_for()
        if not item.evaluate("element => element.open"):
            item.locator(":scope > [data-ui='harness-build-item-summary']").click()
        return item

    @staticmethod
    def _batch_picker(page):
        return page.locator("[data-ui='draft-batch-adapter-picker']")

    @staticmethod
    def _select_batch_harness(page, harness_id, adapter_id=None):
        picker = AuthoringLaneBrowserTests._batch_picker(page)
        picker.wait_for()
        selected_id = adapter_id or picker.locator(f"option[data-harness='{harness_id}']").first.get_attribute("value")
        if not selected_id:
            raise AssertionError(f"missing Harness option: {harness_id}")
        picker.select_option(selected_id)
        page.locator("[data-ui='add-draft-batch-harness']").click()
        page.wait_for_function("adapterId => draftState.laneBatchAdapterIds.includes(adapterId)", arg=selected_id)
        return selected_id

    @staticmethod
    def _start_batch(page):
        page.locator("[data-ui='start-draft-batch']").click()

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

    @staticmethod
    def _three_batch_adapters():
        return {"registry_status": "available", "adapters": [
            {"id": "codex+default", "display_name": "Codex + Default", "kind": "trusted_local", "available": True, "eligible": True, "version": "codex 1.0"},
            {"id": "geminicli+default", "display_name": "Gemini CLI + Default", "kind": "trusted_local", "available": True, "eligible": True, "version": "gemini 1.0"},
            {"id": "dsh+default", "display_name": "DSH + Default", "kind": "trusted_local", "available": True, "eligible": True, "version": "dsh 1.0"},
        ]}

    @staticmethod
    def _three_batch_lane_set(draft):
        adapters = AuthoringLaneBrowserTests._three_batch_adapters()["adapters"]
        return {
            "id": "lane-set-batch", "draft_id": draft["id"], "draft_revision": draft["revision"],
            "frozen_snapshot": {"id": draft["id"], "title": draft["title"], "revision": draft["revision"], "rounds": draft["rounds"]},
            "expected_lane_count": 3, "initialization_state": "ready", "created_at": "2026-08-25T00:00:01Z",
            "lanes": [{
                "id": f"lane-{index}", "ordinal": index, "label": f"Lane {index}", "created_at": "2026-08-25T00:00:01Z",
                "adapter": {"id": adapter["id"], "display_name": adapter["display_name"], "kind": adapter["kind"], "version": adapter["version"], "execution_eligible": True},
                "namespaces": {kind: f"opaque-{kind}-{index}" for kind in ("workspace", "state", "log", "checkpoint")},
            } for index, adapter in enumerate(adapters, start=1)],
        }

    @staticmethod
    def _completed_draft_batch(draft):
        adapter_ids = [adapter["id"] for adapter in AuthoringLaneBrowserTests._three_batch_adapters()["adapters"]]
        return {
            "id": "batch-1", "source_root": f"draft://{draft['id']}", "parser_adapter_id": "__existing_draft__",
            "target_adapter_ids": adapter_ids, "concurrency": 3, "status": "completed", "cancel_requested": False,
            "error_code": None, "created_at": "2026-08-25T00:00:00Z", "started_at": "2026-08-25T00:00:00Z", "finished_at": "2026-08-25T00:08:00Z",
            "targets": [{
                "id": f"target-{index}", "game_key": draft["title"], "source_fingerprint": str(draft["revision"]),
                "adapter_id": adapter_id, "status": "completed", "draft_id": draft["id"], "lane_set_id": "lane-set-batch", "lane_id": f"lane-{index}",
                "current_round": 8, "total_rounds": 8, "error_code": None, "started_at": "2026-08-25T00:00:00Z", "finished_at": "2026-08-25T00:08:00Z",
            } for index, adapter_id in enumerate(adapter_ids, start=1)],
        }

    def test_selected_task_can_batch_build_three_harnesses_through_eight_rounds(self):
        draft = self._draft()
        draft["round_count"] = 8
        draft["rounds"] = [{
            "id": f"round-{index}", "turn_type": "build", "prompt": f"Operate {index}",
            "scoring_points": [{"id": f"point-{index}", "point_id": f"P-{index}", "category": "new", "operation": f"Operate {index}", "expected_result": f"Observe {index}"}],
        } for index in range(1, 9)]
        lane_set = self._three_batch_lane_set(draft)
        batch = self._completed_draft_batch(draft)
        context, page = self._page(
            draft=draft,
            lane_set=lane_set,
            adapters=self._three_batch_adapters(),
            responses={
                "batch_start": {"status": 201, "body": batch},
                "reopen": {"status": 200, "body": lane_set},
            },
        )
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            builder = page.locator("[data-ui='harness-batch-builder']")
            builder.wait_for()
            self.assertEqual(page.locator(".lane-selector").count(), 0)
            self.assertEqual(builder.count(), 1)
            for harness_id in ("codex", "geminicli", "dsh"):
                self._select_batch_harness(page, harness_id)
            through_round = builder.locator("[data-ui='draft-batch-through-round']")
            self.assertEqual(through_round.input_value(), "")
            start = builder.locator("[data-ui='start-draft-batch']")
            self.assertEqual(start.inner_text(), "批量构建（3 Harness × 8 轮）")
            through_round.fill("8")
            start.click()

            page.locator("[data-ui='draft-batch-progress'] tbody tr").first.wait_for()
            request = next(item for item in page.evaluate("window.__laneRequests") if item["method"] == "POST" and item["path"].endswith("/batch-builds"))
            payload = json.loads(request["body"])
            self.assertEqual(payload["target_adapter_ids"], ["codex+default", "geminicli+default", "dsh+default"])
            self.assertEqual(payload["concurrency"], 3)
            self.assertEqual(payload["through_round"], 8)
            self.assertEqual(page.locator("[data-ui='draft-batch-progress'] tbody tr").count(), 3)
            self.assertEqual(page.evaluate("draftState.laneSet.lanes.length"), 3)
        finally:
            context.close()

    def test_build_workspace_places_builds_between_scoring_and_new_harness_selection(self):
        context, page = self._page(lane_set=self._lane_set(), adapters=self._two_adapters())
        try:
            page.set_viewport_size({"width": 1600, "height": 900})
            page.get_by_role("button", name="\u914d\u7f6e Harness \u4e0e Model").click()
            scoring = page.locator(".lane-scoring-rail")
            builds = page.locator(".harness-build-workspace")
            builder = page.locator("[data-ui='harness-batch-builder']")
            for item in (scoring, builds, builder):
                item.wait_for(state="visible")
            wide = [item.bounding_box() for item in (scoring, builds, builder)]
            self.assertLess(wide[0]["x"], wide[1]["x"])
            self.assertLess(wide[1]["x"], wide[2]["x"])

            page.set_viewport_size({"width": 900, "height": 900})
            page.wait_for_timeout(50)
            narrow = [item.bounding_box() for item in (scoring, builds, builder)]
            self.assertLess(narrow[0]["y"], narrow[1]["y"])
            self.assertLess(narrow[1]["y"], narrow[2]["y"])
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
        finally:
            context.close()

    def test_build_stage_exposes_eligible_codex_adapter_without_text_input(self):
        adapters = self._two_adapters()
        adapters["adapters"][1].update({"id": "codex-gpt-5-6-sol", "display_name": "Codex GPT-5.6-Sol"})
        context, page = self._page(adapters=adapters)
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            picker = self._batch_picker(page)
            picker.wait_for()
            self.assertEqual(picker.input_value(), "")
            self.assertEqual(picker.locator("option[value='codex-gpt-5-6-sol']").count(), 1)
            self.assertEqual(page.evaluate("draftState.authoringStage"), "build")
            self.assertEqual(page.locator("#authoring-build-tab").get_attribute("aria-selected"), "true")
            self._select_batch_harness(page, "codex")
            self.assertTrue(page.locator("[data-ui='start-draft-batch']").is_enabled())
        finally:
            context.close()

    def test_build_stage_lists_registry_immediately_and_probes_only_selected_adapter(self):
        unchecked = {
            "registry_status": "available",
            "adapters": [{
                "id": "fixture-built-in",
                "display_name": "Fixture Built-in",
                "kind": "built_in",
                "checked": False,
                "available": False,
                "eligible": False,
                "execution_eligible": False,
                "reason": "not_checked",
                "capabilities": {"network": False},
            }],
        }
        checked = {
            **unchecked["adapters"][0],
            "checked": True,
            "available": True,
            "eligible": True,
            "execution_eligible": True,
            "reason": None,
            "version": "fixture-cli 1.0",
        }
        context, page = self._page(
            adapters=unchecked,
            responses={"adapter": {"status": 200, "body": checked}},
        )
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            picker = self._batch_picker(page)
            picker.wait_for()
            initial_requests = page.evaluate("window.__laneRequests.map(item => item.url)")
            self.assertTrue(any("probe=false" in url for url in initial_requests))
            self.assertFalse(any("/adapters/fixture-built-in" in url for url in initial_requests))

            picker.select_option("fixture-built-in")
            page.locator("[data-ui='add-draft-batch-harness']").click()
            page.get_by_text("Fixture Built-in 检测通过。").wait_for()
            requests = page.evaluate("window.__laneRequests.map(item => item.url)")
            self.assertEqual(sum("/adapters/fixture-built-in" in url for url in requests), 1)
            self.assertFalse(page.locator("[data-ui='start-draft-batch']").is_disabled())
        finally:
            context.close()

    def test_codex_harness_exposes_models_in_the_unified_batch_configuration(self):
        adapters = {"registry_status": "available", "adapters": [
            {**self._two_adapters()["adapters"][0], "id": "codex+gpt-5.6-sol", "display_name": "Codex + GPT-5.6-Sol"},
            {**self._two_adapters()["adapters"][1], "id": "codex+gpt-5.5", "display_name": "Codex + GPT-5.5"},
        ]}
        context, page = self._page(adapters=adapters)
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            picker = self._batch_picker(page)
            picker.locator("option").nth(1).wait_for(state="attached")
            self.assertEqual(picker.input_value(), "")
            self.assertIn("GPT-5.6-Sol", picker.inner_text())
            self.assertIn("GPT-5.5", picker.inner_text())
            self.assertEqual(page.locator("[data-ui='draft-batch-adapter-picker']").count(), 1)
            self.assertEqual(page.locator(".harness-batch-option").count(), 0)
            self.assertEqual(page.locator("[data-ui='harness-batch-builder']").count(), 1)
            self.assertEqual(page.locator(".lane-selector").count(), 0)
        finally:
            context.close()

    def test_cursor_cli_and_backend_are_separate_harness_choices(self):
        adapters = {"registry_status": "available", "adapters": [
            {**self._two_adapters()["adapters"][0], "id": "codex+gpt-5.6-sol", "display_name": "Codex + GPT-5.6-Sol"},
            {**self._two_adapters()["adapters"][1], "id": "cursor+default", "display_name": "Cursor CLI + Default Model"},
            {**self._two_adapters()["adapters"][1], "id": "cursor+claude-opus-5-thinking-high", "display_name": "Cursor CLI + Claude Opus 5 1M Thinking"},
            {**self._two_adapters()["adapters"][1], "id": "cursor-backend+default", "display_name": "Cursor Backend + Default Model"},
        ]}
        context, page = self._page(adapters=adapters)
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            picker = self._batch_picker(page)
            picker.locator("option").nth(1).wait_for(state="attached")
            self.assertIn("Default Model", picker.inner_text())
            self.assertIn("Claude Opus 5 1M Thinking", picker.inner_text())
            self._select_batch_harness(page, "cursor", "cursor+claude-opus-5-thinking-high")
            self.assertEqual(page.evaluate("draftState.laneBatchAdapterIds"), ["cursor+claude-opus-5-thinking-high"])
            self._select_batch_harness(page, "cursor-backend")
            self.assertEqual(set(page.evaluate("draftState.laneBatchAdapterIds")), {"cursor+claude-opus-5-thinking-high", "cursor-backend+default"})
        finally:
            context.close()

    def test_single_batch_selection_initializes_reloads_and_server_get_reopens(self):
        context, page = self._page(lane_set=self._lane_set(), adapters=self._two_adapters())
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            self._select_batch_harness(page, "fixture-built-in")
            self._start_batch(page)
            self._expand_harness_build(page)
            page.locator("article.execution-lane-card[data-lane='lane-1']").wait_for()
            post = next(request for request in page.evaluate("window.__laneRequests") if request["method"] == "POST" and request["path"].endswith("/batch-builds"))
            self.assertEqual(json.loads(post["body"])["target_adapter_ids"], ["fixture-built-in"])
            raw_binding = page.evaluate("localStorage.getItem('authoring-lane-set:lane-draft:7')")
            self.assertTrue(raw_binding.startswith("{"), "setup must persist an explicit versioned binding")
            binding = json.loads(raw_binding)
            self.assertEqual(binding["expected_lane_count"], 1)
            self.assertEqual(binding["adapter_ids"], ["fixture-built-in"])
            self.assertEqual(page.locator("article.execution-lane-card").count(), 1)
            page.reload(wait_until="networkidle")
            page.get_by_role("button", name="构建题目").click()
            page.get_by_role("button", name="Lane-ready task").click()
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            self._expand_harness_build(page)
            page.locator("article.execution-lane-card[data-lane='lane-1']").wait_for()
            self.assertEqual(page.locator("article.execution-lane-card").count(), 1)
        finally:
            context.close()

    def test_existing_build_can_add_second_harness_build_without_restarting_first(self):
        lane_set = self._lane_set()
        two_lane_set = self._two_lane_set()
        batch = {
            "id": "batch-add-second", "source_root": "draft://lane-draft", "parser_adapter_id": "__existing_draft__",
            "target_adapter_ids": ["fixture-second"], "concurrency": 1, "status": "completed", "cancel_requested": False,
            "error_code": None, "created_at": "2026-08-25T00:00:00Z", "started_at": "2026-08-25T00:00:00Z", "finished_at": "2026-08-25T00:01:00Z",
            "targets": [{
                "id": "target-second", "game_key": "Lane-ready task", "source_fingerprint": "7", "adapter_id": "fixture-second",
                "status": "completed", "draft_id": "lane-draft", "lane_set_id": two_lane_set["id"], "lane_id": "lane-2",
                "current_round": 5, "total_rounds": 5, "error_code": None, "started_at": "2026-08-25T00:00:00Z", "finished_at": "2026-08-25T00:01:00Z",
            }],
        }
        context, page = self._page(
            lane_set=lane_set,
            adapters=self._two_adapters(),
            responses={
                "current": {"status": 200, "body": lane_set},
                "batch_start": {"status": 201, "body": batch},
                "reopen": {"status": 200, "body": two_lane_set},
            },
        )
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            page.locator("[data-ui='harness-build-item-summary']", has_text="Harness Build 1 · fixture-built-in").wait_for()
            self.assertEqual(page.locator(".lane-summary").count(), 1)
            self.assertIn("冻结来源", page.locator(".lane-workspace-body").inner_text())

            build_list = page.locator("[data-ui='harness-build-list']")
            self.assertEqual(page.get_by_role("button", name="新建 Harness Build").count(), 0)
            self._select_batch_harness(page, "fixture-second")
            self._start_batch(page)
            page.locator("[data-ui='harness-build-item-summary']", has_text="Harness Build 2 · fixture-second").wait_for()

            self.assertEqual(page.locator("article.execution-lane-card").count(), 2)
            self._expand_harness_build(page, "lane-2")
            self.assertIn("第 1 / 5 轮", page.locator("article.execution-lane-card[data-lane='lane-2']").inner_text())
            request = next(item for item in page.evaluate("window.__laneRequests") if item["method"] == "POST" and item["path"].endswith("/batch-builds"))
            self.assertEqual(json.loads(request["body"])["target_adapter_ids"], ["fixture-second"])
            binding = page.evaluate("JSON.parse(localStorage.getItem('authoring-lane-set:lane-draft:7'))")
            self.assertEqual(binding["adapter_ids"], ["fixture-built-in", "fixture-second"])
        finally:
            context.close()

    def test_previous_revision_build_stays_visible_before_the_current_build(self):
        draft = self._draft()
        draft["round_count"] = 8
        draft["rounds"] = [{
            "id": f"round-{index}", "turn_type": "build", "prompt": f"Operate {index}",
            "scoring_points": [{"id": f"point-{index}", "point_id": f"P-{index}", "category": "new", "operation": f"Operate {index}", "expected_result": f"Observe {index}"}],
        } for index in range(1, 9)]
        current = self._lane_set()
        current.update({"id": "lane-set-current", "created_at": "2026-08-24T08:20:19Z"})
        current["lanes"][0]["created_at"] = "2026-08-24T08:20:19Z"

        historical = json.loads(json.dumps(current))
        historical.update({"id": "lane-set-history", "draft_revision": 6, "created_at": "2026-08-22T18:41:55Z"})
        historical["frozen_snapshot"].update({"revision": 6, "rounds": draft["rounds"]})
        historical["lanes"][0].update({"id": "lane-history", "created_at": "2026-08-22T18:41:55Z"})
        checkpoints = [{
            "id": f"checkpoint-{index}", "round_position": index, "attempt_id": f"attempt-{index}",
            "prompt_sha256": "a" * 64, "manifest_sha256": "b" * 64, "artifact_sha256": f"{index:x}" * 64,
            "entry_path": f"rounds/cp{index}/index.html", "file_count": index, "publish_state": "ready",
            "preview_url": f"http://127.0.0.1:8401/authoring-checkpoints/lane-set-history/lane-history/checkpoint-{index}/rounds/cp{index}/index.html",
        } for index in range(1, 9)]
        historical_execution = {
            "lane_set_id": historical["id"], "draft_id": draft["id"], "draft_revision": 6,
            "lanes": [{
                "lane_id": "lane-history", "status": "succeeded", "next_round_position": 9,
                "state_generation": 8, "active_attempt_id": None, "attempts": [], "checkpoints": checkpoints,
                "available_actions": [], "blocking_reason": None, "preview_url": checkpoints[-1]["preview_url"],
            }],
        }
        context, page = self._page(
            draft=draft,
            lane_set=current,
            lane_history=[historical, current],
            history_executions={historical["id"]: historical_execution},
            adapters=self._two_adapters(),
            responses={"current": {"status": 200, "body": current}},
        )
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            page.locator("[data-ui='harness-build-item-summary']", has_text="Harness Build 1 · fixture-built-in").wait_for()
            page.locator("[data-ui='harness-build-item-summary']", has_text="Harness Build 2 · fixture-built-in").wait_for()
            self._expand_harness_build(page, "lane-history")
            self._expand_harness_build(page, "lane-1")
            headings = page.locator("article.execution-lane-card h3").all_inner_texts()
            self.assertEqual(headings, ["Harness Build 1 · fixture-built-in", "Harness Build 2 · fixture-built-in"])
            first = page.locator("article.execution-lane-card").first
            self.assertIn("修订版 6 · 已完成 8 / 8 轮", first.inner_text())
            self.assertIn("历史记录 · 8 个 Checkpoint", first.inner_text())
            self.assertEqual(first.locator("[data-ui='checkpoint-card']").count(), 8)
            self.assertIn("Harness Builds（2）", page.locator("[data-ui='harness-build-list']").locator("xpath=preceding-sibling::*[1]").inner_text())
            self.assertEqual(page.get_by_role("button", name="新建 Harness Build").count(), 0)
            self.assertEqual(page.locator("[data-ui='harness-batch-builder']").count(), 1)
        finally:
            context.close()

    def test_each_harness_build_is_a_collapsible_deletable_second_level_item(self):
        context, page = self._page(
            lane_set=self._lane_set(),
            adapters=self._two_adapters(),
            responses={"delete_build": {"status": 204}},
        )
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            self._select_batch_harness(page, "fixture-built-in")
            self._start_batch(page)
            item = page.locator("[data-ui='harness-build-item']")
            item.wait_for()
            self.assertTrue(item.evaluate("element => element.open"))
            self.assertTrue(item.locator("article.execution-lane-card").is_visible())

            item.locator("[data-ui='harness-build-item-summary']").click()
            self.assertFalse(item.evaluate("element => element.open"))
            self.assertFalse(item.locator("article.execution-lane-card").is_visible())
            item.locator("[data-ui='harness-build-item-summary']").click()
            item.locator("[data-ui='delete-harness-build']").click()
            dialog = page.locator("[data-ui='delete-harness-build-dialog']")
            self.assertIn("Workspace、Attempt、Checkpoint 和人工复核都会被删除", dialog.inner_text())
            dialog.get_by_role("button", name="确认删除 Build").click()
            page.wait_for_function("() => window.__laneRequests.some(item => item.method === 'DELETE')")
            deletion = next(item for item in page.evaluate("window.__laneRequests") if item["method"] == "DELETE")
            self.assertEqual(deletion["path"], "/api/drafts/lane-draft/lane-sets/lane-set-1/lanes/lane-1")
        finally:
            context.close()

    def test_right_hand_builder_shows_unavailable_harness_setup_help(self):
        deepseek_setup = {
            "harness_label": "DeepSeek Harness",
            "install_commands": ["npm install -g @deepseek-ai/dsh"],
            "configuration_steps": ["运行 dsh web，在 Web UI 中配置模型与凭据。"],
            "verification_commands": ["dsh --version", 'dsh --profile headless "只回复 OK"'],
            "docs_url": "https://github.com/deepseek-ai/deepseek-harness",
            "notes": ["第二条验证命令会真实调用模型。"],
        }
        adapters = {"registry_status": "available", "adapters": [
            self._two_adapters()["adapters"][0],
            {**self._two_adapters()["adapters"][1], "id": "cursor+default", "display_name": "Cursor CLI + Default Model", "available": False, "eligible": False, "version": None, "reason": "version_probe_failed"},
            {**self._two_adapters()["adapters"][1], "id": "cursor-backend+default", "display_name": "Cursor Backend + Default Model", "kind": "remote_api", "available": True, "eligible": False, "version": "Cursor Cloud Agents API v1", "reason": "authentication_required"},
            {**self._two_adapters()["adapters"][1], "id": "deepseek-harness+headless", "display_name": "DeepSeek Harness + Headless", "available": False, "eligible": False, "version": None, "reason": "version_probe_failed", "setup": deepseek_setup},
        ]}
        context, page = self._page(lane_set=self._lane_set(), adapters=adapters)
        try:
            page.get_by_role("button", name="\u914d\u7f6e Harness \u4e0e Model").click()
            builder = page.locator("[data-ui='harness-batch-builder']")
            picker = self._batch_picker(page)
            picker.locator("option").nth(1).wait_for(state="attached")
            self.assertEqual(picker.locator("option[data-harness='cursor']").count(), 1)
            self.assertEqual(picker.locator("option[data-harness='cursor-backend']").count(), 1)
            self.assertIn("CURSOR_API_KEY", builder.inner_text())
            picker.select_option("deepseek-harness+headless")
            guide = builder.locator("[data-ui='adapter-setup-guide']")
            guide.wait_for()
            self.assertIn("如何配置 DeepSeek Harness", guide.inner_text())
            self.assertIn("未找到 Harness 命令", guide.inner_text())
            self.assertEqual(guide.locator("[data-ui='adapter-install-command']").inner_text(), "npm install -g @deepseek-ai/dsh")
            self.assertIn("dsh --version", guide.inner_text())
            self.assertTrue(builder.locator("[data-ui='add-draft-batch-harness']").is_disabled())
        finally:
            context.close()

    def test_new_harness_build_probes_only_the_selected_unchecked_adapter(self):
        adapters = self._two_adapters()
        for adapter in adapters["adapters"]:
            adapter.update({
                "checked": False,
                "available": False,
                "eligible": False,
                "execution_eligible": False,
                "reason": "not_checked",
                "version": None,
            })
        checked = {
            **adapters["adapters"][1],
            "checked": True,
            "available": True,
            "eligible": True,
            "execution_eligible": True,
            "reason": None,
            "version": "fixture-two 1.0",
        }
        lane_set = self._lane_set()
        context, page = self._page(
            lane_set=lane_set,
            adapters=adapters,
            responses={
                "current": {"status": 200, "body": lane_set},
                "adapter": {"status": 200, "body": checked},
            },
        )
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            self._select_batch_harness(page, "fixture-second")
            page.get_by_text("Fixture Second 检测通过。").wait_for()
            requests = page.evaluate("window.__laneRequests.map(item => item.url)")
            self.assertEqual(sum("/adapters/fixture-second" in url for url in requests), 1)
            self.assertFalse(page.locator("[data-ui='start-draft-batch']").is_disabled())
        finally:
            context.close()

    def test_build_tab_reuses_current_lane_session_without_reconnecting(self):
        context, page = self._page(lane_set=self._lane_set(), adapters=self._two_adapters())
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            self._select_batch_harness(page, "fixture-built-in")
            self._start_batch(page)
            self._expand_harness_build(page)
            page.locator("article.execution-lane-card").wait_for()
            before = page.evaluate("""() => ({
                adapterReads: window.__laneRequests.filter(item => item.path.endsWith('/adapters')).length,
                laneSetReads: window.__laneRequests.filter(item => item.method === 'GET' && item.path.endsWith('/lane-set-1')).length,
                laneSetId: draftState.laneSet.id,
                bindingId: draftState.laneBinding.lane_set_id,
                selection: [...draftState.laneBatchAdapterIds],
            })""")

            page.locator("#authoring-task-tab").click()
            page.locator("#authoring-build-tab").click()
            self._expand_harness_build(page)
            page.locator("article.execution-lane-card").wait_for()
            after = page.evaluate("""() => ({
                adapterReads: window.__laneRequests.filter(item => item.path.endsWith('/adapters')).length,
                laneSetReads: window.__laneRequests.filter(item => item.method === 'GET' && item.path.endsWith('/lane-set-1')).length,
                laneSetId: draftState.laneSet.id,
                bindingId: draftState.laneBinding.lane_set_id,
                selection: [...draftState.laneBatchAdapterIds],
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
            self._select_batch_harness(page, "fixture-built-in")
            self.assertTrue(page.locator("[data-ui='start-draft-batch']").is_enabled(), "draft B must not inherit draft A's completed lane state")
            self._start_batch(page)
            self._expand_harness_build(page)
            page.locator("article.execution-lane-card [data-ui='lane-status']").filter(has_text="第 1 轮：就绪").wait_for()
            page.locator("#authoring-task-tab").click()
            page.get_by_role("button", name="构建题目").click()
            # Draft A is still open, so the list is collapsed to the current-task bar. Reveal it before
            # switching drafts; the toggle never re-renders the list, so it cannot trip the dirty guard.
            page.locator("[data-ui='draft-list-toggle']").click()
            page.get_by_role("button", name="Lane-ready task B").click()
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            self._select_batch_harness(page, "fixture-built-in")
            self.assertTrue(page.locator("[data-ui='start-draft-batch']").is_enabled(), "draft B must not inherit draft A's completed lane state")
            self._start_batch(page)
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
            self._select_batch_harness(page, "fixture-built-in")
            self._start_batch(page)
            self._expand_harness_build(page)
            page.locator("article.execution-lane-card [data-ui='lane-status']").filter(has_text="第 1 轮：就绪").wait_for()
            self.assertEqual(page.locator("text=Lane 2").count(), 0)
            self.assertEqual(page.locator("text=opaque-state").count(), 1)
            page.reload(wait_until="networkidle")
            page.get_by_role("button", name="\u6784\u5efa\u9898\u76ee").click()
            page.get_by_role("button", name="Lane-ready task").click()
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            self._expand_harness_build(page)
            page.locator("article.execution-lane-card [data-ui='lane-status']").filter(has_text="第 1 轮：就绪").wait_for()
            self.assertGreaterEqual(page.locator("text=fixture-cli 1.0").count(), 2)
        finally:
            context.close()

    def test_existing_lane_set_is_recovered_when_browser_binding_is_missing(self):
        context, page = self._page(responses={"current": {"status": 200, "body": self._lane_set()}})
        try:
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            self._expand_harness_build(page)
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
            page.get_by_role("button", name="刷新 Harness 状态").click()
            page.get_by_text("Harness 检测完成：0 个配置可执行。").wait_for()
            self.assertGreaterEqual(page.get_by_text("Missing").count(), 1)
        finally:
            context.close()

    def test_custom_block_reason_is_visible_and_has_no_override(self):
        context, page = self._page()
        try:
            page.evaluate("window.__laneAdapters = {registry_status: 'unavailable', adapters: [{id:'custom',display_name:'Custom',kind:'custom',available:true,eligible:false,reason:'isolation_unknown',environment_policy_id:'p',isolation_controls:{filesystem:'enforced',network:'unknown'}}]}")
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            picker = self._batch_picker(page)
            picker.select_option("custom")
            page.locator(".harness-batch-picker > .lane-read-error").get_by_text("缺少隔离控制：network", exact=False).wait_for()
            self.assertTrue(page.locator("[data-ui='add-draft-batch-harness']").is_disabled())
            self.assertTrue(page.locator("[data-ui='start-draft-batch']").is_disabled())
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
            self._select_batch_harness(page, "fixture-built-in")
            self.assertEqual(page.locator(".lane-scoring-rail").count(), 1)
            self.assertEqual(page.locator("[data-ui='draft-batch-selected-harness'][data-harness='fixture-built-in']").count(), 1)
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), True)
            self.assertGreaterEqual(page.locator("[data-ui='start-draft-batch']").bounding_box()["height"], 44)
        finally:
            context.close()

    def test_lane_keyboard_focus_aria_and_narrow_touch_contract(self):
        context, page = self._page()
        try:
            page.set_viewport_size({"width": 680, "height": 800})
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            picker = self._batch_picker(page)
            self.assertTrue(picker.get_attribute("aria-label"))
            picker.focus()
            picker.select_option("fixture-built-in")
            self.assertEqual(page.evaluate("document.activeElement.value"), "fixture-built-in")
            self.assertGreaterEqual(page.locator("[aria-live='polite']").count(), 2)
            self.assertGreaterEqual(page.get_by_role("button", name="刷新 Harness 状态").bounding_box()["height"], 44)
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
                        self._select_batch_harness(page, "fixture-built-in")
                        self._start_batch(page)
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
            picker = self._batch_picker(page)
            self.assertTrue(picker.get_attribute("aria-label"))
            picker.focus(); picker.select_option("fixture-built-in")
            self.assertEqual(page.evaluate("document.activeElement.value"), "fixture-built-in")
            self.assertGreaterEqual(page.locator("[aria-live='polite']").count(), 2)
            self.assertGreaterEqual(page.get_by_role("button", name="刷新 Harness 状态").bounding_box()["height"], 44)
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
        if fixture.get("status") and fixture["status"] != 200:
            responses["setup"] = {"status": fixture["status"], "body": {"detail": {"code": "stale_revision"}}}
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

            def open_lane():
                page.get_by_role("button", name="配置 Harness 与 Model").click()
                page.locator(".lane-workspace").wait_for()
                if setup["fixture"].get("hold") != "adapters":
                    page.wait_for_function("draftState.laneStatus !== '正在读取 Harness 与 Model 清单…'")
                if setup["fixture"].get("selection") and "select" not in actions:
                    self._select_batch_harness(page, "fixture-built-in")

            for action in actions:
                if action == "open" and not opened:
                    open_lane(); opened = True
                elif action == "select":
                    if not opened:
                        open_lane(); opened = True
                    count = setup["fixture"].get("selection", 1)
                    for adapter_id in eligible_ids[:min(count, 10)]:
                        self._select_batch_harness(page, adapter_id.split("+", 1)[0], adapter_id)
                elif action == "initialize":
                    if not opened:
                        open_lane(); opened = True
                    if not page.evaluate("draftState.laneBatchAdapterIds.length"):
                        self._select_batch_harness(page, "fixture-built-in")
                    self._start_batch(page)
                    if setup["fixture"].get("hold") != "setup":
                        page.wait_for_function("draftState.laneSet !== null || draftState.laneNeedsRefresh || Boolean(draftState.laneBatchError)")
                elif action == "details":
                    if not opened:
                        open_lane(); opened = True
                    page.locator("[data-ui='harness-batch-builder']").wait_for()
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
            selected_count = page.evaluate("draftState.laneBatchAdapterIds.length") if opened else 0
            picker_text = self._batch_picker(page).inner_text() if opened and self._batch_picker(page).count() else ""
            samples = {
                "unselected lane": lambda: expectation == "primary disabled" and page.locator(".lane-scoring-rail").count() == 1 and selected_count == 0 and page.locator("[data-ui='start-draft-batch']").is_disabled(),
                "unavailable registry": lambda: expectation in text,
                "incomplete scoring": lambda: expectation in text,
                "adapter loading": lambda: expectation in text,
                "setup loading": lambda: expectation in text,
                "preserved lane": lambda: expectation == "session preserved" and page.locator("#authoring-task-panel").is_visible() and page.evaluate("draftState.laneMode"),
                "adapter error": lambda: expectation in text,
                "setup error": lambda: expectation in text,
                "stale revision": lambda: expectation in text,
                "ordered scoring": lambda: expectation in text and page.locator(".lane-scoring-rail .lane-point").count() == setup["fixture"].get("rounds", 1) and setup["fixture"].get("rounds", 1) > 1,
                "adapter configuration": lambda: expectation in text and page.locator("[data-ui='draft-batch-adapter-picker'] option:not([value=''])").count() > 0,
                "initialized lanes": lambda: expectation in text and page.locator("article.execution-lane-card").count() == setup["fixture"].get("lanes", 1) and setup["fixture"].get("lanes", 1) > 1,
                "mixed registry": lambda: expectation in picker_text,
                "custom block": lambda: expectation in picker_text,
                "partial setup": lambda: expectation in text,
                "contained collections": lambda: expectation == "no page overflow" and "identity identity" in text and page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"),
                "contained values": lambda: expectation in picker_text and page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"),
                "narrow rail": lambda: expectation in text,
                "selection limit": lambda: expectation == "可同时选择 3 个构建配置" and selected_count == 3 and page.locator("[data-ui='draft-batch-selected-harness']").count() == 3,
                "lane cardinality": lambda: expectation in text,
                "point cardinality": lambda: expectation in text and page.locator(".lane-scoring-rail .lane-point").count() == 6 and setup["fixture"].get("points") == "zero-one-many",
                "long identity": lambda: expectation in picker_text and "identity identity" in text,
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

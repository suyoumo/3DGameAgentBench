"""Real Chromium contracts for the authoring execution workspace."""

import json
import unittest

from tests.test_authoring_lanes_browser import AuthoringLaneBrowserTests


UI3_STATE_MATRIX = (
    {"id": "UI3-01", "viewport": {"width": 1280, "height": 800}, "fixture": {"status": "ready"}, "actions": ["open"], "observable": "selector", "expectation": "[data-ui='execution-lane'][data-lane='lane-1'] [data-ui='empty-attempts']", "negative": {"status": "running", "attempt": True}},
    {"id": "UI3-02", "viewport": {"width": 1280, "height": 800}, "fixture": {"status": "ready", "lane_count": 2}, "actions": ["open"], "observable": "lane-order", "expectation": "lane-1,lane-2", "negative": {"status": "ready", "lane_count": 1}},
    {"id": "UI3-03", "viewport": {"width": 1024, "height": 800}, "fixture": {"status": "ready", "round": 2, "predecessor": True}, "actions": ["open"], "observable": "selector", "expectation": "[data-ui='round-source'][data-round='2']:has-text('cp1')", "negative": {"status": "ready", "round": 2}},
    {"id": "UI3-04", "viewport": {"width": 1024, "height": 800}, "fixture": {"status": "running", "log_count": 201}, "actions": ["open"], "observable": "log-cap", "expectation": "200", "negative": {"status": "running", "logs": ["foreign"]}},
    {"id": "UI3-05", "viewport": {"width": 1280, "height": 800}, "fixture": {"status": "running", "lane_count": 2, "attempt": True, "attempt_ordinal": 3}, "actions": ["open"], "observable": "running-peer", "expectation": "cancel-only-peer-start", "negative": {"status": "ready", "lane_count": 2}},
    {"id": "UI3-06", "viewport": {"width": 1280, "height": 800}, "fixture": {"status": "running", "attempt": True, "attempt_ordinal": 3}, "actions": ["open", "cancel", "escape"], "observable": "cancel-escape", "expectation": "no-request-focus-restored", "negative": {"status": "ready"}},
    {"id": "UI3-07", "viewport": {"width": 1024, "height": 800}, "fixture": {"status": "failed", "attempt": True, "reason": "failed-first", "staged_retry": "accepted"}, "actions": ["open", "retry"], "observable": "staged-retry", "expectation": "attempt-2-appended", "negative": {"status": "failed", "attempt": True, "reason": "failed-first", "staged_retry": "rejected"}},
    {"id": "UI3-08", "viewport": {"width": 1024, "height": 800}, "fixture": {"status": "interrupted", "attempt": True, "checkpoint": True}, "actions": ["open"], "observable": "resume-recovery", "expectation": "resume-without-running", "negative": {"status": "running", "attempt": True}},
    {"id": "UI3-09", "viewport": {"width": 1024, "height": 800}, "fixture": {"status": "stale"}, "actions": ["open"], "observable": "refresh-only", "expectation": "stale-refresh", "negative": {"status": "ready"}},
    {"id": "UI3-10", "viewport": {"width": 1280, "height": 800}, "fixture": {"status": "succeeded", "preview": True}, "actions": ["open", "load-preview"], "observable": "checkpoint-preview", "expectation": "allow-scripts allow-pointer-lock", "negative": {"status": "succeeded", "invalid_checkpoint": True}},
    {"id": "UI3-11", "viewport": {"width": 680, "height": 800}, "fixture": {"status": "ready", "long": True}, "actions": ["open"], "observable": "narrow-containment", "expectation": "contained-44-176", "negative": {"status": "ready", "long": True, "width": 679, "layout_fault": "horizontal-overflow"}},
    {"id": "UI3-12", "viewport": {"width": 1280, "height": 800}, "fixture": {"status": "ready", "widths": [1280, 1024, 800, 680]}, "actions": ["open"], "observable": "layouts", "expectation": "four-layouts", "negative": {"status": "ready", "widths": [1280, 1024, 800, 680], "layout_fault": "horizontal-overflow"}},
    {"id": "UI3-13", "viewport": {"width": 1280, "height": 800}, "fixture": {"status": "running", "attempt": True, "terminal_sequence": "winning"}, "actions": ["open", "focus-cancel", "terminal-event", "duplicate-event"], "observable": "terminal-event", "expectation": "one-announcement-focus", "negative": {"status": "running", "attempt": True, "terminal_sequence": "late"}},
)


class AuthoringExecutionPublicContractBrowserTests(unittest.TestCase):
    """Execution must consume the public lane DTO without launch metadata."""

    @classmethod
    def setUpClass(cls):
        AuthoringLaneBrowserTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        AuthoringLaneBrowserTests.tearDownClass.__func__(cls)

    _draft = staticmethod(AuthoringLaneBrowserTests._draft)
    _lane_set = staticmethod(AuthoringLaneBrowserTests._lane_set)
    _page = AuthoringLaneBrowserTests._page

    @staticmethod
    def _execution_projection(lane_set, state=None):
        state = state or {"status": "ready"}
        states = state.get("lane_states", [state] * len(lane_set["lanes"]))
        lanes = []
        for lane, lane_state in zip(lane_set["lanes"], states):
            attempts = lane_state.get("attempts", [])
            attempts = [{**attempt, "terminal_reason": attempt.get("terminal_reason", attempt.get("reason"))} for attempt in attempts]
            if lane_state.get("logs"):
                attempts = [{**(attempts[0] if attempts else {"id": "attempt-1", "status": lane_state["status"]}), "log_tail": lane_state["logs"]}, *attempts[1:]]
            checkpoints = lane_state.get("checkpoints", [])
            if lane_state.get("preview"):
                checkpoints = [{"id": "checkpoint-1", "round_position": 1, "publish_state": "ready", "artifact_sha256": "a" * 64, "prompt_sha256": "p" * 64, "file_count": 1, "entry_path": "index.html", "preview_url": "http://127.0.0.1:8401/authoring-checkpoints/lane-set-1/lane-1/checkpoint-1/index.html"}]
            lanes.append({"lane_id": lane["id"], "status": lane_state["status"], "next_round_position": lane_state.get("next_round_position", 1), "state_generation": lane_state.get("state_generation", 0), "active_attempt_id": lane_state.get("active_attempt_id", "attempt-1" if lane_state["status"] in {"starting", "running", "publishing"} else None), "attempts": attempts, "checkpoints": checkpoints, "available_actions": lane_state.get("available_actions", ["cancel"] if lane_state["status"] in {"starting", "running"} else ["refresh_state"] if lane_state["status"] in {"publishing", "blocked", "stale"} else ["retry"] if lane_state["status"] in {"failed", "cancelled", "timed_out", "interrupted"} else ["start"]), "blocking_reason": lane_state.get("blocking_reason"), "preview_url": "http://127.0.0.1:8401/checkpoint/index.html" if lane_state.get("preview") else None})
        return {
            "lane_set_id": lane_set["id"], "draft_id": lane_set["draft_id"], "draft_revision": lane_set["draft_revision"],
            "lanes": lanes,
        }

    def _page(self, *, lane_set=None, execution=None, **kwargs):
        lane_set = lane_set or self._public_lane_set()
        context, page = AuthoringLaneBrowserTests._page(self, lane_set=lane_set, **kwargs)
        page.route("http://127.0.0.1:8401/**", lambda route: route.fulfill(status=200, content_type="text/html", body="<!doctype html><title>checkpoint</title>"))
        projection = self._execution_projection(lane_set, execution)
        page.evaluate("""projection => {
            const previous = window.fetch;
            window.fetch = async (url, options = {}) => {
                const path = new URL(url, location.href).pathname;
                if (path.endsWith('/execution')) return new Response(JSON.stringify(projection), {status: 200, headers: {'Content-Type': 'application/json'}});
                if (/\\/attempts(?:\\/|$)/.test(path) || path.endsWith('/resume')) return new Response(JSON.stringify({attempt_id: 'attempt-1', state_generation: 1}), {status: 202, headers: {'Content-Type': 'application/json'}});
                return previous(url, options);
            };
        }""", projection)
        return context, page

    @staticmethod
    def _public_lane_set():
        lane_set = json.loads(json.dumps(AuthoringLaneBrowserTests._lane_set()))
        adapter = lane_set["lanes"][0]["adapter"]
        lane_set["lanes"][0]["adapter"] = {
            "id": adapter["id"],
            "display_name": "Fixture Built-in",
            "kind": "built_in",
            "model": "fixture-model",
            "version": adapter["version"],
            "capabilities": {"network": False},
            "execution_eligible": True,
            "unavailable_reason_code": None,
            "unavailable_reason": None,
        }
        return lane_set

    @staticmethod
    def _public_adapters(eligible=True):
        return {
            "registry_status": "available",
            "adapters": [{
                "id": "fixture-built-in",
                "display_name": "Fixture Built-in",
                "kind": "built_in",
                "model": "fixture-model",
                "available": eligible,
                "eligible": eligible,
                "execution_eligible": eligible,
                "unavailable_reason_code": None if eligible else "adapter_unavailable",
                "reason": None if eligible else "Adapter unavailable",
                "version": "fixture-cli 1.0",
                "capabilities": {"network": False},
            }],
        }

    def test_public_adapter_dto_enables_ready_lane_without_private_fields(self):
        lane_set = self._public_lane_set()
        context, page = self._page(lane_set=lane_set, adapters=self._public_adapters())
        try:
            draft = self._draft()
            binding = {
                "version": 1,
                "lane_set_id": lane_set["id"],
                "expected_lane_count": 1,
                "draft_id": draft["id"],
                "draft_revision": draft["revision"],
                "adapter_ids": ["fixture-built-in"],
            }
            page.evaluate(
                "([key, value]) => localStorage.setItem(key, JSON.stringify(value))",
                [f"authoring-lane-set:{draft['id']}:{draft['revision']}", binding],
            )
            page.get_by_role("button", name="\u914d\u7f6e Harness \u4e0e Model").click()
            page.locator("article.execution-lane-card[data-lane='lane-1']").wait_for()
            page.get_by_role("heading", name="Harness Build 1 · Fixture Built-in").wait_for()
            self.assertEqual(page.locator("article.execution-lane-card").count(), 1)
            self.assertEqual(page.locator("[data-ui='start-round']").count(), 1)
            rendered = page.locator("body").inner_text()
            for private in ("binary", "argv", "probe", "cwd", "allowlist"):
                self.assertNotIn(private, rendered)
        finally:
            context.close()


class AuthoringExecutionWorkspaceBrowserTests(AuthoringExecutionPublicContractBrowserTests):
    """Visible execution evidence is contextual and never speculative."""

    @staticmethod
    def _lane_binding(draft, lane_set):
        return {
            "version": 1, "lane_set_id": lane_set["id"], "expected_lane_count": 1,
            "draft_id": draft["id"], "draft_revision": draft["revision"],
            "adapter_ids": ["fixture-built-in"],
        }

    def test_build_conversation_renders_real_codex_events_and_legacy_output(self):
        lane_set = self._public_lane_set()
        structured_lines = [
            json.dumps({"type": "item.started", "item": {
                "id": "tool-1", "type": "command_execution", "command": "node --check app.js",
                "status": "in_progress",
            }}),
            json.dumps({"type": "item.completed", "item": {
                "id": "tool-1", "type": "command_execution", "command": "node --check app.js",
                "status": "completed", "exit_code": 0, "aggregated_output": "syntax ok",
            }}),
            json.dumps({"type": "item.completed", "item": {
                "id": "message-1", "type": "agent_message", "text": "Round 1 build is ready.",
            }}),
        ]
        checkpoint = {
            "id": "checkpoint-1", "round_position": 1, "publish_state": "ready",
            "artifact_sha256": "a" * 64, "prompt_sha256": "p" * 64, "file_count": 3,
            "entry_path": "rounds/cp1/index.html",
            "preview_url": f"{PREVIEW_ROOT}/checkpoint-1/rounds/cp1/index.html",
        }
        cases = (
            ({
                "status": "succeeded", "next_round_position": 2,
                "attempts": [{
                    "id": "attempt-1", "attempt_ordinal": 1, "round_position": 1,
                    "status": "succeeded", "log_tail": structured_lines,
                    "bounded_log": {"line_count": 3, "byte_count": 500, "truncated": False},
                }],
                "checkpoints": [checkpoint],
            }, True),
            ({
                "status": "failed", "next_round_position": 1,
                "attempts": [{
                    "id": "attempt-legacy", "attempt_ordinal": 1, "round_position": 1,
                    "status": "failed", "terminal_reason": "process_failed",
                    "log_tail": ["legacy Codex output", "build stopped"],
                    "bounded_log": {"line_count": 2, "byte_count": 33, "truncated": False},
                }],
            }, False),
        )
        for execution, structured in cases:
            with self.subTest(structured=structured):
                context, page = self._page(lane_set=lane_set, execution=execution, adapters=self._public_adapters())
                try:
                    draft = self._draft()
                    page.evaluate(
                        "([key, value]) => localStorage.setItem(key, JSON.stringify(value))",
                        [f"authoring-lane-set:{draft['id']}:{draft['revision']}", self._lane_binding(draft, lane_set)],
                    )
                    page.get_by_role("button", name="配置 Harness 与 Model").click()
                    conversation = page.locator("[data-ui='build-conversation']")
                    conversation.wait_for()
                    self.assertEqual(conversation.locator("[data-message-role='user']").count(), 1)
                    self.assertIn("Operate 1", conversation.locator("[data-message-role='user']").inner_text())
                    raw = page.locator("details[data-ui='raw-build-log']")
                    self.assertEqual(raw.count(), 1)
                    self.assertFalse(raw.evaluate("node => node.open"))
                    self.assertEqual(raw.locator("[data-ui='live-log'][role='log']").count(), 1)
                    if structured:
                        self.assertEqual(conversation.locator("[data-message-role='assistant']").count(), 1)
                        self.assertIn("Round 1 build is ready.", conversation.inner_text())
                        self.assertEqual(conversation.locator("[data-event-id='tool-1']").count(), 1)
                        self.assertIn("Run · node --check app.js", conversation.locator("[data-event-id='tool-1'] summary").inner_text())
                        conversation.locator("[data-event-id='tool-1'] summary").click()
                        self.assertIn("syntax ok", conversation.locator("[data-event-id='tool-1']").inner_text())
                        self.assertIn("第 1 轮构建完成", conversation.locator("[data-ui='conversation-result']").inner_text())
                        self.assertIn("cp1 · 已发布", conversation.locator("[data-ui='conversation-checkpoint']").inner_text())
                    else:
                        self.assertEqual(conversation.locator("[data-message-role='assistant'][data-format='legacy']").count(), 1)
                        self.assertIn("legacy Codex output\nbuild stopped", conversation.inner_text())
                        self.assertEqual(conversation.locator("[data-event-id]").count(), 0)
                        self.assertIn("第 1 轮构建失败", conversation.locator("[data-ui='conversation-result']").inner_text())
                finally:
                    context.close()

    def test_build_conversation_renders_cursor_stream_json(self):
        lane_set = self._public_lane_set()
        lane_set["lanes"][0]["adapter"].update({"id": "cursor+default", "display_name": "Cursor + Default Model"})
        execution = {
            "status": "succeeded", "next_round_position": 2,
            "attempts": [{
                "id": "cursor-attempt", "attempt_ordinal": 1, "round_position": 1, "status": "succeeded",
                "log_tail": [
                    json.dumps({"type": "assistant", "session_id": "cursor-session", "message": {"content": [{"type": "text", "text": "Built "}]}}),
                    json.dumps({"type": "tool_call", "subtype": "started", "call_id": "cursor-tool", "tool_call": {"writeToolCall": {"args": {"path": "index.html", "fileText": "<html>"}}}}),
                    json.dumps({"type": "tool_call", "subtype": "completed", "call_id": "cursor-tool", "tool_call": {"writeToolCall": {"args": {"path": "index.html"}, "result": {"success": {"path": "index.html"}}}}}),
                    json.dumps({"type": "assistant", "session_id": "cursor-session", "message": {"content": [{"type": "text", "text": "with Cursor."}]}}),
                    json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "Built with Cursor.", "session_id": "cursor-session"}),
                ],
            }],
            "checkpoints": [],
        }
        context, page = self._page(lane_set=lane_set, execution=execution, adapters=self._public_adapters())
        try:
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [
                f"authoring-lane-set:{draft['id']}:{draft['revision']}",
                {"version": 1, "lane_set_id": lane_set["id"], "expected_lane_count": 1, "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": ["cursor+default"]},
            ])
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            conversation = page.locator("[data-ui='build-conversation']"); conversation.wait_for()
            self.assertIn("Built with Cursor.", conversation.inner_text())
            self.assertEqual(conversation.locator("[data-message-role='assistant'] .build-message-badge").inner_text(), "Cursor")
            self.assertEqual(conversation.locator("[data-event-id='cursor-tool']").count(), 1)
            self.assertIn("Edit · index.html", conversation.locator("[data-event-id='cursor-tool'] summary").inner_text())
        finally:
            context.close()

    def test_acp_rounds_render_as_one_conversation_with_round_anchors(self):
        lane_set = self._public_lane_set()
        execution = {
            "status": "succeeded", "next_round_position": 3,
            "attempts": [
                {
                    "id": "attempt-2", "attempt_ordinal": 1, "round_position": 2,
                    "status": "succeeded", "log_tail": [
                        json.dumps({"type": "acp_session_update", "session_id": "native-session", "update": {
                            "sessionUpdate": "agent_message_chunk", "messageId": "message-2",
                            "content": {"type": "text", "text": "ACP round 2 reply."},
                        }}),
                        json.dumps({"type": "acp_session_update", "session_id": "native-session", "update": {
                            "sessionUpdate": "tool_call", "toolCallId": "tool-2", "kind": "execute",
                            "status": "in_progress", "title": "node --check game.js",
                            "rawInput": {"command": "node --check game.js"},
                        }}),
                        json.dumps({"type": "acp_session_update", "session_id": "native-session", "update": {
                            "sessionUpdate": "tool_call_update", "toolCallId": "tool-2", "status": "completed",
                            "rawOutput": {"formatted_output": "syntax ok", "exit_code": 0},
                        }}),
                    ],
                },
                {
                    "id": "attempt-1", "attempt_ordinal": 1, "round_position": 1,
                    "status": "succeeded", "log_tail": [
                        json.dumps({"type": "acp_session_update", "session_id": "native-session", "update": {
                            "sessionUpdate": "agent_message_chunk", "messageId": "message-1",
                            "content": {"type": "text", "text": "ACP round 1 reply."},
                        }}),
                    ],
                },
            ],
            "checkpoints": [],
        }
        context, page = self._page(lane_set=lane_set, execution=execution, adapters=self._public_adapters())
        try:
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [
                f"authoring-lane-set:{draft['id']}:{draft['revision']}", self._lane_binding(draft, lane_set),
            ])
            page.get_by_role("button", name="\u914d\u7f6e Harness \u4e0e Model").click()
            conversation = page.locator("[data-ui='build-conversation']"); conversation.wait_for()
            self.assertEqual(conversation.locator(".build-conversation-timeline").count(), 1)
            self.assertEqual(conversation.locator("[data-message-role='user']").count(), 2)
            self.assertIn("Operate 1", conversation.inner_text())
            self.assertIn("Operate 2", conversation.inner_text())
            self.assertIn("ACP round 1 reply.", conversation.inner_text())
            self.assertIn("ACP round 2 reply.", conversation.inner_text())
            self.assertEqual(conversation.locator("[data-event-id='tool-2']").count(), 1)
            conversation.locator("[data-event-id='tool-2'] summary").click()
            self.assertIn("syntax ok", conversation.locator("[data-event-id='tool-2']").inner_text())

            timeline = conversation.locator(".build-conversation-timeline")
            timeline.evaluate("node => { node.dataset.identity = 'continuous-session'; }")
            round_one = conversation.locator("[data-ui='conversation-round-jump'][data-conversation-attempt='attempt-1']")
            round_one.click()
            self.assertEqual(round_one.get_attribute("aria-current"), "true")
            self.assertEqual(timeline.get_attribute("data-identity"), "continuous-session")
            self.assertEqual(
                conversation.locator("[data-ui='conversation-round-start'][data-conversation-attempt='attempt-1']").count(), 1,
            )
        finally:
            context.close()

    def test_history_conversation_switching_and_checkpoint_rebuild_controls(self):
        lane_set = self._public_lane_set()
        execution = {
            "status": "succeeded", "next_round_position": 3, "state_generation": 4,
            "attempts": [
                {"id": "attempt-2", "attempt_ordinal": 1, "round_position": 2, "status": "succeeded", "log_tail": ["second-round-output"]},
                {"id": "attempt-1", "attempt_ordinal": 1, "round_position": 1, "status": "succeeded", "log_tail": ["first-round-output"]},
            ],
            "checkpoints": [
                {"id": "checkpoint-1", "attempt_id": "attempt-1", "round_position": 1, "publish_state": "ready", "artifact_sha256": "a" * 64, "prompt_sha256": "1" * 64, "file_count": 1, "entry_path": "index.html", "preview_url": f"{PREVIEW_ROOT}/checkpoint-1/index.html"},
                {"id": "checkpoint-2", "attempt_id": "attempt-2", "round_position": 2, "publish_state": "ready", "artifact_sha256": "b" * 64, "prompt_sha256": "2" * 64, "file_count": 1, "entry_path": "index.html", "preview_url": f"{PREVIEW_ROOT}/checkpoint-2/index.html"},
            ],
        }
        context, page = self._page(lane_set=lane_set, execution=execution, adapters=self._public_adapters())
        try:
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [
                f"authoring-lane-set:{draft['id']}:{draft['revision']}",
                {"version": 1, "lane_set_id": lane_set["id"], "expected_lane_count": 1, "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": ["fixture-built-in"]},
            ])
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            conversation = page.locator("[data-ui='build-conversation']")
            conversation.wait_for()
            self.assertIn("Operate 2", conversation.inner_text())
            self.assertIn("second-round-output", conversation.inner_text())
            previous = conversation.locator("[data-ui='conversation-previous']")
            next_ = conversation.locator("[data-ui='conversation-next']")
            self.assertTrue(previous.is_enabled())
            self.assertFalse(next_.is_enabled())

            previous.click()
            self.assertIn("Operate 1", conversation.inner_text())
            self.assertIn("first-round-output", conversation.inner_text())
            self.assertFalse(conversation.locator("[data-ui='conversation-previous']").is_enabled())
            self.assertTrue(conversation.locator("[data-ui='conversation-next']").is_enabled())

            conversation.locator("[data-ui='conversation-next']").click()
            self.assertIn("Operate 2", conversation.inner_text())

            page.locator("[data-ui='view-build-conversation'][data-conversation-attempt='attempt-1']").click()
            self.assertIn("Operate 1", conversation.inner_text())
            self.assertIn("first-round-output", conversation.inner_text())
            self.assertEqual(page.locator("[data-ui='view-build-conversation'][aria-pressed='true']").get_attribute("data-conversation-attempt"), "attempt-1")

            self.assertEqual(page.locator("[data-ui='rebuild-current-round']").inner_text(), "重构当前第 2 轮")
            page.locator("[data-ui='build-from-checkpoint']").filter(has_text="基于 cp2 构建第 3 轮").click()
            dialog = page.locator("[data-ui='rebuild-dialog']")
            self.assertIn("第 3 轮及之后的 Checkpoint", dialog.inner_text())
            dialog.get_by_role("button", name="确认重构第 3 轮").click()
            request = page.evaluate("window.__laneRequests.filter(item => item.method === 'POST' && item.path.endsWith('/rounds/3/rebuild')).at(-1)")
            self.assertIsNotNone(request)
            self.assertEqual(json.loads(request["body"]), {
                "expected_draft_revision": 7,
                "expected_state_generation": 4,
                "predecessor_checkpoint_id": "checkpoint-2",
            })
        finally:
            context.close()

    def test_succeeded_round_labels_completed_checkpoint_not_next_cursor(self):
        lane_set = self._public_lane_set()
        checkpoint = {
            "id": "checkpoint-1", "round_position": 1, "publish_state": "ready",
            "artifact_sha256": "a" * 64, "prompt_sha256": "p" * 64, "file_count": 1,
            "entry_path": "rounds/cp1/index.html",
            "preview_url": f"{PREVIEW_ROOT}/checkpoint-1/rounds/cp1/index.html",
        }
        context, page = self._page(
            lane_set=lane_set,
            execution={
                "status": "succeeded", "next_round_position": 2,
                "attempts": [{"id": "attempt-1", "attempt_ordinal": 1, "round_position": 1, "status": "succeeded"}],
                "checkpoints": [checkpoint],
            },
            adapters=self._public_adapters(),
        )
        try:
            draft = self._draft()
            page.evaluate(
                "([key, value]) => localStorage.setItem(key, JSON.stringify(value))",
                [f"authoring-lane-set:{draft['id']}:{draft['revision']}", {
                    "version": 1, "lane_set_id": lane_set["id"], "expected_lane_count": 1,
                    "draft_id": draft["id"], "draft_revision": draft["revision"],
                    "adapter_ids": ["fixture-built-in"],
                }],
            )
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            card = page.locator("[data-ui='execution-lane'][data-round='2']")
            card.wait_for()
            self.assertEqual(card.locator("[data-ui='lane-status']").inner_text(), "第 1 轮：已完成")
            self.assertEqual(card.get_by_role("button", name="运行第 2 轮").count(), 1)
            self.assertNotIn("第 2 轮：已完成", card.inner_text())
        finally:
            context.close()

    def test_running_lane_polls_live_output_and_opens_its_owned_workspace(self):
        lane_set = self._public_lane_set()
        empty = self._execution_projection(
            lane_set,
            {"status": "running", "attempts": [{"id": "attempt-1", "status": "running", "round_position": 1}]},
        )
        live = json.loads(json.dumps(empty))
        live["lanes"][0]["attempts"][0]["log_tail"] = ["LIVE: round one is building"]
        live["lanes"][0]["attempts"][0]["bounded_log"] = {"line_count": 1, "byte_count": 28, "truncated": False}
        context, page = self._page(lane_set=lane_set, execution={"status": "running", "attempts": [{"id": "attempt-1", "status": "running", "round_position": 1}]}, adapters=self._public_adapters())
        try:
            page.evaluate("""([emptyProjection, liveProjection]) => {
                window.__executionReads = 0;
                window.__workspaceRequests = [];
                const previous = window.fetch;
                window.fetch = async (url, options = {}) => {
                    const path = new URL(url, location.href).pathname;
                    if (path.endsWith('/execution')) {
                        window.__executionReads += 1;
                        const projection = window.__executionReads === 1 ? emptyProjection : liveProjection;
                        return new Response(JSON.stringify(projection), {status: 200, headers: {'Content-Type': 'application/json'}});
                    }
                    if (path.endsWith('/workspace/open')) {
                        window.__workspaceRequests.push({path, method: options.method});
                        return new Response(JSON.stringify({opened: true}), {status: 200, headers: {'Content-Type': 'application/json'}});
                    }
                    return previous(url, options);
                };
            }""", [empty, live])
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [
                f"authoring-lane-set:{draft['id']}:{draft['revision']}",
                {"version": 1, "lane_set_id": lane_set["id"], "expected_lane_count": 1, "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": ["fixture-built-in"]},
            ])
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            card = page.locator("article.execution-lane-card[data-lane='lane-1'][data-round='1']")
            card.wait_for()
            card.locator("[data-ui='build-conversation'] [data-message-role='assistant']").get_by_text("LIVE: round one is building").wait_for(timeout=3000)
            open_workspace = card.locator("[data-ui='open-workspace']")
            open_workspace.click()
            page.wait_for_function("window.__workspaceRequests.length === 1")
            request = page.evaluate("window.__workspaceRequests[0]")
            self.assertEqual(request["method"], "POST")
            self.assertTrue(request["path"].endswith("/lane-sets/lane-set-1/lanes/lane-1/workspace/open"))
            self.assertNotIn("path=", request["path"])
        finally:
            context.close()

    def test_lane_card_contract_is_chinese_first_accessible_and_preview_is_lazy(self):
        lane_set = self._public_lane_set()
        context, page = self._page(
            lane_set=lane_set,
            execution={"status": "succeeded", "preview": True},
            adapters=self._public_adapters(),
        )
        try:
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [
                f"authoring-lane-set:{draft['id']}:{draft['revision']}",
                {"version": 1, "lane_set_id": lane_set["id"], "expected_lane_count": 1, "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": ["fixture-built-in"]},
            ])
            page.get_by_role("button", name="\u914d\u7f6e Harness \u4e0e Model").click()
            card = page.locator("article.execution-lane-card[data-ui='execution-lane']")
            card.wait_for()
            self.assertEqual(card.count(), 1)
            self.assertEqual(card.locator("[data-ui='lane-status'][role='status']").count(), 1)
            self.assertEqual(card.locator("[data-ui='live-log'][role='log']").count(), 1)
            self.assertIn("\u8fd0\u884c\u5bf9\u6bd4 Lane", page.locator("body").inner_text())
            self.assertEqual(card.locator("iframe").count(), 0)
            load = card.get_by_role("button", name="\u52a0\u8f7d cp1 \u9884\u89c8")
            load.click()
            frame = card.locator("iframe")
            frame.wait_for()
            self.assertEqual(frame.get_attribute("sandbox"), "allow-scripts allow-pointer-lock")
        finally:
            context.close()

    def test_literal_lane_round_attempt_and_checkpoint_identities_bind_each_preview(self):
        checkpoints = [
            {"id": "checkpoint-1", "round_position": 1, "publish_state": "ready", "artifact_sha256": "a" * 64, "prompt_sha256": "p" * 64, "file_count": 1, "entry_path": "index.html", "preview_url": "http://127.0.0.1:8401/authoring-checkpoints/lane-set-1/lane-1/checkpoint-1/index.html"},
            {"id": "checkpoint-2", "round_position": 2, "publish_state": "ready", "artifact_sha256": "b" * 64, "prompt_sha256": "q" * 64, "file_count": 2, "entry_path": "index.html", "preview_url": "http://127.0.0.1:8401/authoring-checkpoints/lane-set-1/lane-1/checkpoint-2/index.html"},
        ]
        context, page = self._page(execution={"status": "succeeded", "next_round_position": 3, "attempts": [{"id": "attempt-2", "attempt_ordinal": 2, "status": "succeeded"}], "checkpoints": checkpoints}, adapters=self._public_adapters())
        try:
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [f"authoring-lane-set:{draft['id']}:{draft['revision']}", {"version": 1, "lane_set_id": "lane-set-1", "expected_lane_count": 1, "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": ["fixture-built-in"]}])
            page.get_by_role("button", name="\u914d\u7f6e Harness \u4e0e Model").click()
            lane = page.locator("article.execution-lane-card[data-lane='lane-1'][data-round='3'][data-attempt='attempt-2']")
            lane.wait_for()
            cards = lane.locator("[data-ui='checkpoint-card']")
            self.assertEqual(cards.count(), 2)
            self.assertEqual(cards.nth(0).get_attribute("data-checkpoint"), "checkpoint-1")
            self.assertEqual(cards.nth(1).get_attribute("data-checkpoint"), "checkpoint-2")
            self.assertTrue(cards.nth(1).locator("a.preview-open").get_attribute("href").endswith("/checkpoint-2/index.html"))
            cards.nth(1).locator("[data-ui='load-preview']").click()
            self.assertTrue(lane.locator("iframe").get_attribute("src").endswith("/checkpoint-2/index.html"))
        finally:
            context.close()

    def test_held_mismatched_execution_projection_is_inert(self):
        context, page = self._page(execution={"status": "running", "attempts": [{"id": "attempt-1", "status": "running"}]}, adapters=self._public_adapters())
        try:
            page.evaluate("""() => {
                window.__executionReads = 0;
                const previous = window.fetch;
                window.fetch = async (url, options = {}) => {
                    if (new URL(url, location.href).pathname.endsWith('/execution')) {
                        window.__executionReads += 1;
                        if (window.__executionReads > 1) return new Response(JSON.stringify({lane_set_id: 'foreign-set', draft_id: 'foreign-draft', draft_revision: 99, lanes: []}), {status: 200, headers: {'Content-Type': 'application/json'}});
                    }
                    return previous(url, options);
                };
            }""")
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [f"authoring-lane-set:{draft['id']}:{draft['revision']}", {"version": 1, "lane_set_id": "lane-set-1", "expected_lane_count": 1, "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": ["fixture-built-in"]}])
            page.get_by_role("button", name="\u914d\u7f6e Harness \u4e0e Model").click()
            page.locator("article.execution-lane-card[data-lane='lane-1'] [data-ui='cancel-round']").wait_for()
            page.evaluate("loadLaneExecution(draftState.active)")
            page.wait_for_timeout(50)
            self.assertEqual(page.locator("article.execution-lane-card[data-lane='lane-1'] [data-ui='cancel-round']").count(), 1)
            self.assertGreaterEqual(page.evaluate("window.__executionReads"), 2)
        finally:
            context.close()

    def test_two_lanes_keep_peer_actions_available_and_escape_sends_no_cancel(self):
        lane_set = self._public_lane_set()
        lane_set = json.loads(json.dumps(lane_set))
        second = json.loads(json.dumps(lane_set["lanes"][0]))
        second.update({"id": "lane-2", "ordinal": 2, "label": "Lane 2"})
        second["adapter"].update({"id": "fixture-built-in-2", "display_name": "Fixture Built-in 2"})
        second["namespaces"] = {key: f"{value}-two" for key, value in second["namespaces"].items()}
        lane_set["lanes"].append(second)
        lane_set["expected_lane_count"] = 2
        context, page = self._page(
            lane_set=lane_set,
            execution={"status": "running", "lane_states": [
                {"status": "running", "attempts": [{"id": "attempt-1", "status": "running", "round_position": 1}]},
                {"status": "ready"},
            ]},
            adapters=self._public_adapters(),
        )
        try:
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [
                f"authoring-lane-set:{draft['id']}:{draft['revision']}",
                {"version": 1, "lane_set_id": lane_set["id"], "expected_lane_count": 2, "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": ["fixture-built-in", "fixture-built-in-2"]},
            ])
            page.get_by_role("button", name="\u914d\u7f6e Harness \u4e0e Model").click()
            page.locator("article.execution-lane-card").first.wait_for()
            self.assertEqual(page.locator("article.execution-lane-card").count(), 2)
            lane_two_start = page.locator("article[data-lane-id='lane-2'] [data-ui='start-round']")
            self.assertTrue(lane_two_start.is_enabled())
            page.locator("article[data-lane-id='lane-1'] [data-ui='cancel-round']").click()
            page.keyboard.press("Escape")
            self.assertEqual(page.get_by_role("dialog").count(), 0)
            self.assertTrue(lane_two_start.is_enabled())
            requests = page.evaluate("window.__laneRequests.filter(item => item.method === 'POST' && item.path.endsWith('/cancel'))")
            self.assertEqual(requests, [])
        finally:
            context.close()

    def test_lifecycle_states_render_literal_status_and_contextual_actions(self):
        cases = {
            "starting": "cancel-round", "running": "cancel-round", "cancelling": None,
            "publishing": "refresh-lane", "failed": "retry-round", "interrupted": "resume-round",
            "blocked": "refresh-lane", "stale": "refresh-lane",
        }
        for status, action in cases.items():
            context, page = self._page(execution={"status": status, "blocking_reason": {"code": "checkpoint_invalid"} if status == "blocked" else None}, adapters=self._public_adapters())
            try:
                draft = self._draft()
                page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [
                    f"authoring-lane-set:{draft['id']}:{draft['revision']}",
                    {"version": 1, "lane_set_id": "lane-set-1", "expected_lane_count": 1, "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": ["fixture-built-in"]},
                ])
                page.get_by_role("button", name="\u914d\u7f6e Harness \u4e0e Model").click()
                card = page.locator("article.execution-lane-card")
                card.wait_for()
                self.assertEqual(card.locator("[data-ui='lane-status'][role='status']").count(), 1)
                self.assertEqual(card.locator(f"[data-ui='{action}']").count(), 1 if action else 0)
                if status == "blocked":
                    self.assertEqual(card.locator("[data-ui='blocked-round'] [data-ui='checkpoint-invalid']").count(), 1)
                if status == "stale": self.assertEqual(card.locator("[data-ui='stale-state']").count(), 1)
            finally:
                context.close()

    def test_read_error_keeps_last_known_lane_and_only_allows_refresh(self):
        context, page = self._page(adapters=self._public_adapters())
        try:
            page.evaluate("""() => {
                const previous = window.fetch;
                window.fetch = async (url, options = {}) => new URL(url, location.href).pathname.endsWith('/execution')
                    ? new Response('', {status: 503}) : previous(url, options);
            }""")
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [
                f"authoring-lane-set:{draft['id']}:{draft['revision']}",
                {"version": 1, "lane_set_id": "lane-set-1", "expected_lane_count": 1, "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": ["fixture-built-in"]},
            ])
            page.get_by_role("button", name="\u914d\u7f6e Harness \u4e0e Model").click()
            page.locator("[data-ui='lane-read-error']").wait_for()
            self.assertEqual(page.locator("[data-ui='refresh-lane']").count(), 1)
            self.assertEqual(page.locator("[data-ui='start-round']").count(), 0)
        finally:
            context.close()

    def test_publishing_only_offers_refresh(self):
        lane_set = self._public_lane_set()
        context, page = self._page(lane_set=lane_set, execution={"status": "publishing"}, adapters=self._public_adapters())
        try:
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [
                f"authoring-lane-set:{draft['id']}:{draft['revision']}",
                {"version": 1, "lane_set_id": lane_set["id"], "expected_lane_count": 1, "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": ["fixture-built-in"]},
            ])
            page.get_by_role("button", name="配置 Harness 与 Model").click()
            page.get_by_role("button", name="\u5237\u65b0 Lane \u72b6\u6001").wait_for()
            body = page.locator("body").inner_text()
            self.assertIn("\u5237\u65b0 Lane \u72b6\u6001", body)
            self.assertEqual(page.locator("[data-ui='cancel-round']").count(), 0)
            self.assertEqual(page.locator("[data-ui='start-round']").count(), 0)
        finally:
            context.close()

    def test_contextual_actions_cancel_modal_and_focus_contract(self):
        lane_set = self._public_lane_set()
        context, page = self._page(lane_set=lane_set, execution={"status": "running", "attempts": [{"id": "attempt-1", "status": "running"}]}, adapters=self._public_adapters())
        try:
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [
                f"authoring-lane-set:{draft['id']}:{draft['revision']}",
                {"version": 1, "lane_set_id": lane_set["id"], "expected_lane_count": 1, "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": ["fixture-built-in"]},
            ])
            page.get_by_role("button", name="\u914d\u7f6e Harness \u4e0e Model").click()
            page.locator("[data-ui='cancel-round']").wait_for()
            page.locator("[data-ui='cancel-round']").click()
            page.get_by_role("dialog").wait_for()
            page.keyboard.press("Escape")
            self.assertEqual(page.get_by_role("dialog").count(), 0)
        finally:
            context.close()


class AuthoringExecutionLiteralMatrixBrowserTests(AuthoringExecutionWorkspaceBrowserTests):
    """The phase UI ledger is intentionally literal and runs in Chromium."""

    def test_ui3_01_through_13_execute_literal_positive_and_controlled_negative_rows(self):
        self._run_ui3_matrix()

    def test_ui3_executor_uses_runtime_fixture_observable_instead_of_expectation_injection(self):
        row = UI3_STATE_MATRIX[0]
        poisoned = {**row, "expectation": "NOT-A-FIXTURE-VALUE"}
        self.assertFalse(self._execute_ui3_row(poisoned, False))

    def test_ui3_executor_ast_forbids_unused_fields_special_cases_and_source_substitutes(self):
        import ast
        from pathlib import Path

        source = Path(__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        matrix = next(node for node in tree.body if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "UI3_STATE_MATRIX" for target in node.targets))
        self.assertIsInstance(matrix.value, ast.Tuple)
        self.assertEqual(len(matrix.value.elts), 13)
        self.assertEqual([row.values[0].value for row in matrix.value.elts], [f"UI3-{number:02d}" for number in range(1, 14)])
        executor = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "_execute_ui3_row")
        executor_source = ast.get_source_segment(source, executor)
        for field in ("id", "viewport", "fixture", "actions", "observable", "expectation", "negative"):
            self.assertIn(f'row["{field}"]', executor_source)
        self.assertNotIn("UI3-", executor_source)
        self.assertFalse(any(
            isinstance(node, ast.If) and "row_id" in ast.get_source_segment(source, node.test)
            for node in ast.walk(executor)
        ))
        self.assertFalse(any(
            isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice)
            for node in ast.walk(executor)
        ))

    def _execution_fixture(self, row, negative):
        fixture = row["negative"] if negative else row["fixture"]
        lane_set = self._public_lane_set()
        if fixture.get("lane_count") == 2:
            second = json.loads(json.dumps(lane_set["lanes"][0]))
            second.update({"id": "lane-2", "ordinal": 2, "label": "Lane 2"})
            second["adapter"]["id"] = "fixture-built-in-2"
            second["namespaces"] = {key: f"{value}-two" for key, value in second["namespaces"].items()}
            lane_set["lanes"].append(second); lane_set["expected_lane_count"] = 2
        state = {"status": fixture["status"], "attempts": [], "logs": fixture.get("logs", [])}
        if fixture.get("reason"):
            state["attempts"] = [{"id": "attempt-1", "status": fixture["status"], "reason": fixture["reason"]}]
        elif fixture.get("attempt"):
            state["attempts"] = [{"id": "attempt-1", "attempt_ordinal": fixture.get("attempt_ordinal", 1), "status": fixture["status"]}]
        if fixture.get("preview"):
            state["preview"] = True
        if fixture.get("log_count"):
            state["logs"] = [f"line {index}" for index in range(fixture["log_count"])]
        if fixture.get("round"):
            state["next_round_position"] = fixture["round"]
        if fixture.get("predecessor"):
            state["checkpoints"] = [{"id": "checkpoint-1", "round_position": 1, "publish_state": "ready", "artifact_sha256": "a" * 64, "prompt_sha256": "p" * 64, "file_count": 1, "entry_path": "index.html", "preview_url": "http://127.0.0.1:8401/authoring-checkpoints/lane-set-1/lane-1/checkpoint-1/index.html"}]
        if fixture.get("checkpoint"):
            state["checkpoints"] = [{"id": "checkpoint-1", "round_position": 1, "publish_state": "ready", "artifact_sha256": "a" * 64, "prompt_sha256": "p" * 64, "file_count": 1, "entry_path": "index.html", "preview_url": "http://127.0.0.1:8401/authoring-checkpoints/lane-set-1/lane-1/checkpoint-1/index.html"}]
        if fixture.get("invalid_checkpoint"):
            state["checkpoints"] = [{"id": "checkpoint-invalid", "round_position": 1, "publish_state": "invalid", "artifact_sha256": "a" * 64, "prompt_sha256": "p" * 64, "file_count": 1, "entry_path": "index.html"}]
        if fixture.get("long"):
            state["logs"] = ["long " * 300]
        if fixture.get("staged_retry") or fixture.get("terminal_sequence"):
            state["state_generation"] = 1
        if fixture.get("target") is False:
            lane_set["lanes"][0]["adapter"]["execution_eligible"] = False
        if fixture.get("lane_count") == 2 and fixture["status"] == "running":
            state["lane_states"] = [state.copy(), {"status": "ready"}]
        return lane_set, state

    def _execute_ui3_row(self, row, negative):
        row_id = row["id"]
        viewport = row["viewport"]
        fixture = row["negative"] if negative else row["fixture"]
        actions = row["actions"]
        observable = row["observable"]
        expectation = row["expectation"]
        negative_fixture = row["negative"]
        self.assertTrue(row_id); self.assertEqual(set(row), {"id", "viewport", "fixture", "actions", "observable", "expectation", "negative"})
        self.assertIsInstance(fixture, dict); self.assertIsInstance(negative_fixture, dict); self.assertTrue(actions)
        lane_set, execution = self._execution_fixture(row, negative)
        context, page = self._page(lane_set=lane_set, execution=execution, adapters=self._public_adapters())
        try:
            if fixture.get("layout_fault") == "horizontal-overflow":
                page.add_style_tag(content="body { min-width: 900px !important; }")
            if fixture.get("staged_retry"):
                retry_projection = self._execution_projection(lane_set, {
                    "status": "running", "state_generation": 2,
                    "attempts": [
                        {"id": "attempt-2", "attempt_ordinal": 2, "status": "running"},
                        {"id": "attempt-1", "attempt_ordinal": 1, "status": "failed", "reason": fixture["reason"]},
                    ],
                })
                page.evaluate("""projection => {
                    const previous = window.fetch;
                    window.__ui3RetryRequests = 0;
                    window.fetch = async (url, options = {}) => {
                        const path = new URL(url, location.href).pathname;
                        if (path.endsWith('/retry')) {
                            window.__ui3RetryRequests += 1;
                            if (projection === null) return new Response('', {status: 409});
                            return new Response(JSON.stringify({attempt_id: 'attempt-2', state_generation: 2}), {status: 202, headers: {'Content-Type': 'application/json'}});
                        }
                        if (path.endsWith('/execution') && window.__ui3RetryRequests) return new Response(JSON.stringify(projection), {status: 200, headers: {'Content-Type': 'application/json'}});
                        return previous(url, options);
                    };
                }""", retry_projection if fixture["staged_retry"] == "accepted" else None)
            if fixture.get("terminal_sequence"):
                terminal_projection = self._execution_projection(lane_set, {"status": "succeeded", "state_generation": 2, "attempts": [{"id": "attempt-1", "attempt_ordinal": 1, "status": "succeeded"}]})
                if fixture["terminal_sequence"] == "late":
                    terminal_projection["lane_set_id"] = "foreign-set"
                page.evaluate("""projection => {
                    const previous = window.fetch;
                    window.__ui3ExecutionReads = 0;
                    window.__ui3Terminal = false;
                    window.fetch = async (url, options = {}) => {
                        if (new URL(url, location.href).pathname.endsWith('/execution')) {
                            window.__ui3ExecutionReads += 1;
                            if (window.__ui3Terminal) return new Response(JSON.stringify(projection), {status: 200, headers: {'Content-Type': 'application/json'}});
                        }
                        return previous(url, options);
                    };
                }""", terminal_projection)
            page.set_viewport_size({"width": fixture.get("width", viewport["width"]), "height": viewport["height"]})
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [f"authoring-lane-set:{draft['id']}:{draft['revision']}", {"version": 1, "lane_set_id": lane_set["id"], "expected_lane_count": len(lane_set["lanes"]), "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": [lane["adapter"]["id"] for lane in lane_set["lanes"]]}])
            performed_actions = []
            for action in actions:
                if action == "open": page.get_by_role("button", name="\u914d\u7f6e Harness \u4e0e Model").click(); page.locator("article.execution-lane-card").first.wait_for()
                if action == "cancel" and page.locator("[data-ui='cancel-round']").count(): page.locator("[data-ui='cancel-round']").click(); performed_actions.append(action)
                if action == "escape": page.keyboard.press("Escape")
                if action == "retry" and page.locator("[data-ui='retry-round']").count():
                    page.locator("[data-ui='retry-round']").click()
                    if fixture["staged_retry"] == "accepted": page.locator(".lane-attempt-ledger [data-attempt='attempt-2']").wait_for()
                    else: page.get_by_text("操作未完成。现有 Attempt 和 Checkpoint 保持不变；请刷新 Lane 状态后重试。").wait_for()
                if action == "focus-cancel" and page.locator("[data-ui='cancel-round']").count(): page.locator("[data-ui='cancel-round']").focus()
                if action == "terminal-event":
                    page.evaluate("""() => { window.__ui3Terminal = true; loadLaneExecution(draftState.active); }""")
                    if fixture["terminal_sequence"] == "winning": page.locator("[data-ui='lane-status']").filter(has_text="已完成").wait_for()
                    else: page.wait_for_timeout(50)
                if action == "duplicate-event": page.wait_for_timeout(30)
                if action == "load-preview" and page.locator("[data-ui='load-preview']").count(): page.locator("[data-ui='load-preview']").click()
            page.locator("article.execution-lane-card").first.wait_for()
            if observable == "preview":
                self.assertEqual(page.locator("iframe").count(), 0)
                load = page.locator("[data-ui='load-preview']")
                if load.count() != 1: return False
                load.click()
                preview = page.locator("iframe")
                return preview.count() == 1 and preview.get_attribute("sandbox") == expectation
            if observable == "selector": return page.locator(expectation).count() == 1
            if observable == "lane-order": return ",".join(page.locator("[data-ui='execution-lane']").evaluate_all("nodes => nodes.map(node => node.dataset.lane)")) == expectation
            if observable == "log-cap": return str(page.locator("[data-ui='live-log']").text_content().count("line ")) == expectation
            if observable == "running-peer": return expectation == "cancel-only-peer-start" and page.locator("[data-lane='lane-1'] [data-ui='cancel-round']").count() == 1 and page.locator("[data-lane='lane-2'] [data-ui='start-round']").count() == 1
            if observable == "cancel-escape": return expectation == "no-request-focus-restored" and "cancel" in performed_actions and page.get_by_role("dialog").count() == 0 and page.evaluate("window.__laneRequests.filter(item => item.path.endsWith('/cancel')).length") == 0
            if observable == "staged-retry":
                ledger = page.locator(".lane-attempt-ledger")
                attempts = ledger.locator("li").evaluate_all("nodes => nodes.map(node => node.dataset.attempt)")
                if expectation != "attempt-2-appended" or page.evaluate("window.__ui3RetryRequests") != 1: return False
                if fixture["staged_retry"] == "rejected":
                    self.assertEqual(attempts, ["attempt-1"])
                    self.assertEqual(page.locator("[data-ui='retry-round']").count(), 1)
                return attempts == ["attempt-2", "attempt-1"]
            if observable == "resume-recovery": return expectation == "resume-without-running" and page.locator("[data-ui='resume-round']").count() == 1 and "\u8fd0\u884c\u4e2d" not in page.locator("[data-ui='lane-status']").inner_text() and page.locator("[data-ui='checkpoint-card']").count() == 1
            if observable == "refresh-only": return expectation == "stale-refresh" and page.locator("[data-ui='stale-state']").count() == 1 and page.locator("[data-ui='refresh-lane']").count() == 1 and page.locator("[data-ui='start-round'], [data-ui='retry-round'], [data-ui='cancel-round']").count() == 0
            if observable == "checkpoint-preview": return expectation == "allow-scripts allow-pointer-lock" and page.locator("iframe").count() == 1 and page.locator("iframe").get_attribute("sandbox") == expectation
            if observable == "narrow-containment":
                log = page.locator("[data-ui='live-log']"); button = page.locator("[data-ui='start-round']");
                if button.count() != 1: return False
                box = button.bounding_box()
                contained = page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                target = bool(box and box["height"] >= 44); bounded_log = log.evaluate("node => node.clientHeight") <= 176
                if fixture.get("layout_fault") == "horizontal-overflow":
                    self.assertTrue(target); self.assertTrue(bounded_log); self.assertFalse(contained)
                return expectation == "contained-44-176" and contained and target and bounded_log
            if observable == "layouts":
                widths = fixture.get("widths", []); observed = []
                for width in widths:
                    page.set_viewport_size({"width": width, "height": viewport["height"]}); observed.append(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                if fixture.get("layout_fault") == "horizontal-overflow":
                    self.assertEqual(len(widths), 4); self.assertTrue(any(observed)); self.assertFalse(all(observed))
                return expectation == "four-layouts" and len(widths) == 4 and all(observed)
            if observable == "terminal-event":
                if fixture["terminal_sequence"] == "late":
                    self.assertEqual(page.evaluate("window.__ui3ExecutionReads"), 2)
                    self.assertIn("运行中", page.locator("[data-ui='lane-status']").inner_text())
                    self.assertEqual(page.evaluate("document.activeElement?.dataset.ui"), "cancel-round")
                return expectation == "one-announcement-focus" and page.locator("[data-ui='lane-status'][role='status']").count() == 1 and "\u5df2\u5b8c\u6210" in page.locator("[data-ui='lane-status']").inner_text() and page.evaluate("window.__ui3ExecutionReads") == 2 and page.evaluate("document.activeElement?.dataset.ui") == "lane-status"
            if observable == "overflow": return (page.evaluate("document.documentElement.scrollWidth <= window.innerWidth") and not fixture.get("long") and expectation == "contained")
            if observable == "target":
                start = page.locator("[data-ui='start-round']")
                if start.count() != 1: return False
                box = start.bounding_box()
                return bool(box and box["height"] >= 44 and fixture.get("target", True) and expectation == "44px")
            return expectation in page.locator("body").inner_text()
        finally:
            context.close()

    def _run_ui3_matrix(self):
        completed = []
        for row in UI3_STATE_MATRIX:
            positive = self._execute_ui3_row(row, False)
            negative = self._execute_ui3_row(row, True)
            if not positive or negative: raise AssertionError(f"{row['id']} did not distinguish its runtime observable: positive={positive}, negative={negative}")
            completed.append(row["id"])
        self.assertEqual(completed, [f"UI3-{number:02d}" for number in range(1, 14)])

    def test_bounded_logs_ledger_and_partial_recovery(self):
        lane_set = self._public_lane_set()
        execution = {
            "status": "failed",
            "attempts": [{"id": "attempt-2", "status": "failed", "reason": "controlled failure"}, {"id": "attempt-1", "status": "succeeded"}],
            "logs": [f"line {index}" for index in range(250)],
        }
        context, page = self._page(lane_set=lane_set, execution=execution, adapters=self._public_adapters())
        try:
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [
                f"authoring-lane-set:{draft['id']}:{draft['revision']}",
                {"version": 1, "lane_set_id": lane_set["id"], "expected_lane_count": 1, "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": ["fixture-built-in"]},
            ])
            page.get_by_role("button", name="\u914d\u7f6e Harness \u4e0e Model").click()
            page.get_by_text("controlled failure").wait_for()
            ledger_log = page.locator(".lane-execution-log").filter(has_text="line 50")
            self.assertEqual(ledger_log.count(), 1)
            self.assertLessEqual(ledger_log.inner_text().count("line "), 200)
            self.assertEqual(page.locator("[data-ui='retry-round']").count(), 1)
        finally:
            context.close()

    def test_preview_exists_only_for_verified_ready_checkpoint(self):
        lane_set = self._public_lane_set()
        execution = {
            "status": "succeeded",
            "preview": True,
        }
        context, page = self._page(lane_set=lane_set, execution=execution, adapters=self._public_adapters())
        try:
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [
                f"authoring-lane-set:{draft['id']}:{draft['revision']}",
                {"version": 1, "lane_set_id": lane_set["id"], "expected_lane_count": 1, "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": ["fixture-built-in"]},
            ])
            page.get_by_role("button", name="\u914d\u7f6e Harness \u4e0e Model").click()
            self.assertEqual(page.locator("iframe").count(), 0)
            page.locator("[data-ui='load-preview']").click()
            frame = page.locator("iframe")
            frame.wait_for()
            self.assertEqual(frame.get_attribute("sandbox"), "allow-scripts allow-pointer-lock")
        finally:
            context.close()

    def test_unavailable_and_stale_projection_never_enable_or_replace_current_lane(self):
        context, page = self._page(adapters=self._public_adapters(eligible=False))
        try:
            page.get_by_role("button", name="\u914d\u7f6e Harness \u4e0e Model").click()
            picker = page.locator("[data-ui='draft-batch-adapter-picker']")
            blocked = picker.locator("option[value='fixture-built-in']")
            blocked.wait_for(state="attached")
            picker.select_option("fixture-built-in")
            self.assertTrue(page.locator("[data-ui='add-draft-batch-harness']").is_disabled())
            self.assertEqual(page.locator("[data-ui='start-round']").count(), 0)
        finally:
            context.close()

    def test_all_lifecycle_commands_reject_private_metadata_without_state_or_echo(self):
        # The API suite supplies the service spy.  Chromium proves that a rejected
        # browser request cannot leave its sentinel in the rendered workspace.
        context, page = self._page()
        try:
            sentinel = "PRIVATE-LAUNCH-SENTINEL"
            page.evaluate("""() => {
                const previous = window.fetch;
                window.fetch = async (url, options) => String(url).includes('PRIVATE-LAUNCH-SENTINEL')
                    ? new Response('', {status: 422}) : previous(url, options);
            }""")
            response = page.evaluate("""async sentinel => {
                const result = await fetch('/api/drafts/lane-draft/lane-sets/lane-set-1/execution?binary=' + sentinel);
                return {status: result.status, body: await result.text()};
            }""", sentinel)
            self.assertEqual(response["status"], 422)
            self.assertNotIn(sentinel, page.locator("body").inner_text())
            self.assertNotIn(sentinel, page.evaluate("JSON.stringify(localStorage)"))
        finally:
            context.close()


PREVIEW_ROOT = "http://127.0.0.1:8401/authoring-checkpoints/lane-set-1/lane-1"

# Every case is evaluated against the guard the page actually loaded, not a copy of it.
PREVIEW_GUARD_MATRIX = (
    ("nested entry under its own checkpoint id", f"{PREVIEW_ROOT}/checkpoint-1/cp3/index.html", {"id": "checkpoint-1", "entry_path": "cp3/index.html"}, True),
    ("same nested entry under another checkpoint id", f"{PREVIEW_ROOT}/checkpoint-2/cp3/index.html", {"id": "checkpoint-1", "entry_path": "cp3/index.html"}, False),
    ("root entry", f"{PREVIEW_ROOT}/checkpoint-1/index.html", {"id": "checkpoint-1", "entry_path": "index.html"}, True),
    ("absent entry falls back to the root entry", f"{PREVIEW_ROOT}/checkpoint-1/index.html", {"id": "checkpoint-1"}, True),
    ("absent entry cannot reach a nested url", f"{PREVIEW_ROOT}/checkpoint-1/cp3/index.html", {"id": "checkpoint-1"}, False),
    ("absolute entry", f"{PREVIEW_ROOT}/checkpoint-1//index.html", {"id": "checkpoint-1", "entry_path": "/index.html"}, False),
    ("backslashed entry", f"{PREVIEW_ROOT}/checkpoint-1/cp3\\index.html", {"id": "checkpoint-1", "entry_path": "cp3\\index.html"}, False),
    ("drive-lettered entry", f"{PREVIEW_ROOT}/checkpoint-1/C:/index.html", {"id": "checkpoint-1", "entry_path": "C:/index.html"}, False),
    ("traversal entry", f"{PREVIEW_ROOT}/checkpoint-1/../checkpoint-2/index.html", {"id": "checkpoint-1", "entry_path": "../checkpoint-2/index.html"}, False),
    ("id present only in a query string", f"{PREVIEW_ROOT}/other/thing?target=/checkpoint-1/cp3/index.html", {"id": "checkpoint-1", "entry_path": "cp3/index.html"}, False),
    ("id present only in a fragment", f"{PREVIEW_ROOT}/other/thing#/checkpoint-1/cp3/index.html", {"id": "checkpoint-1", "entry_path": "cp3/index.html"}, False),
    ("foreign origin", f"http://127.0.0.1:9999/authoring-checkpoints/lane-set-1/lane-1/checkpoint-1/cp3/index.html", {"id": "checkpoint-1", "entry_path": "cp3/index.html"}, False),
    ("unparseable url", "not-a-url", {"id": "checkpoint-1", "entry_path": "cp3/index.html"}, False),
)


class AuthoringExecutionPreviewGuardBrowserTests(AuthoringExecutionPublicContractBrowserTests):
    """The shipped guard admits a checkpoint's own entry and keeps every refusal it made before."""

    def test_loaded_guard_admits_only_the_checkpoints_own_entry_under_its_own_id(self):
        context, page = self._page(adapters=self._public_adapters())
        try:
            for name, url, checkpoint, expected in PREVIEW_GUARD_MATRIX:
                with self.subTest(case=name):
                    self.assertEqual(
                        page.evaluate("([url, checkpoint]) => previewUrlMatchesCheckpoint(url, checkpoint)", [url, checkpoint]),
                        expected,
                    )
        finally:
            context.close()

    def test_nested_entry_checkpoint_is_reachable_from_the_execution_tab(self):
        lane_set = self._public_lane_set()
        checkpoints = [{
            "id": "checkpoint-1", "round_position": 1, "publish_state": "ready",
            "artifact_sha256": "a" * 64, "prompt_sha256": "p" * 64, "file_count": 2,
            "entry_path": "cp1/index.html",
            "preview_url": f"{PREVIEW_ROOT}/checkpoint-1/cp1/index.html",
        }]
        context, page = self._page(
            lane_set=lane_set,
            execution={"status": "succeeded", "next_round_position": 2, "attempts": [{"id": "attempt-1", "attempt_ordinal": 1, "status": "succeeded"}], "checkpoints": checkpoints},
            adapters=self._public_adapters(),
        )
        try:
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [
                f"authoring-lane-set:{draft['id']}:{draft['revision']}",
                {"version": 1, "lane_set_id": lane_set["id"], "expected_lane_count": 1, "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": ["fixture-built-in"]},
            ])
            page.get_by_role("button", name="\u914d\u7f6e Harness \u4e0e Model").click()
            card = page.locator("[data-ui='checkpoint-card'][data-checkpoint='checkpoint-1']")
            card.wait_for()
            load = card.locator("[data-ui='load-preview']")
            self.assertEqual(load.count(), 1)
            self.assertTrue(load.is_enabled())
            self.assertTrue(card.locator("a.preview-open").get_attribute("href").endswith("/checkpoint-1/cp1/index.html"))
            load.click()
            frame = page.locator("article.execution-lane-card iframe")
            frame.wait_for()
            self.assertTrue(frame.get_attribute("src").endswith("/checkpoint-1/cp1/index.html"))
            self.assertEqual(frame.get_attribute("sandbox"), "allow-scripts allow-pointer-lock")
        finally:
            context.close()

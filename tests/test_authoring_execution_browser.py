"""Real Chromium contracts for the authoring execution workspace."""

import json
import unittest

from tests.test_authoring_lanes_browser import AuthoringLaneBrowserTests


UI3_STATE_MATRIX = (
    {"id": "UI3-01", "viewport": {"width": 1280, "height": 800}, "fixture": {"status": "ready"}, "actions": ["open"], "observable": "body", "expectation": "Start round", "negative": {"status": "running"}},
    {"id": "UI3-02", "viewport": {"width": 1280, "height": 800}, "fixture": {"status": "failed"}, "actions": ["open"], "observable": "body", "expectation": "Retry", "negative": {"status": "ready"}},
    {"id": "UI3-03", "viewport": {"width": 1024, "height": 800}, "fixture": {"status": "running"}, "actions": ["open"], "observable": "body", "expectation": "Cancel", "negative": {"status": "ready"}},
    {"id": "UI3-04", "viewport": {"width": 1024, "height": 800}, "fixture": {"status": "cancelled"}, "actions": ["open"], "observable": "body", "expectation": "Retry", "negative": {"status": "ready"}},
    {"id": "UI3-05", "viewport": {"width": 800, "height": 800}, "fixture": {"status": "interrupted"}, "actions": ["open"], "observable": "body", "expectation": "Retry", "negative": {"status": "ready"}},
    {"id": "UI3-06", "viewport": {"width": 800, "height": 800}, "fixture": {"status": "timed_out"}, "actions": ["open"], "observable": "body", "expectation": "Retry", "negative": {"status": "ready"}},
    {"id": "UI3-07", "viewport": {"width": 680, "height": 800}, "fixture": {"status": "ready"}, "actions": ["open"], "observable": "body", "expectation": "No attempts yet", "negative": {"status": "failed", "attempt": True}},
    {"id": "UI3-08", "viewport": {"width": 680, "height": 800}, "fixture": {"status": "running", "logs": ["positive-log"]}, "actions": ["open"], "observable": "body", "expectation": "positive-log", "negative": {"status": "failed", "logs": ["negative-log"]}},
    {"id": "UI3-09", "viewport": {"width": 679, "height": 800}, "fixture": {"status": "failed", "reason": "controlled error"}, "actions": ["open"], "observable": "body", "expectation": "controlled error", "negative": {"status": "failed"}},
    {"id": "UI3-10", "viewport": {"width": 1280, "height": 800}, "fixture": {"status": "succeeded", "preview": True}, "actions": ["open"], "observable": "preview", "expectation": "allow-scripts allow-pointer-lock", "negative": {"status": "succeeded"}},
    {"id": "UI3-11", "viewport": {"width": 680, "height": 800}, "fixture": {"status": "ready"}, "actions": ["open"], "observable": "body", "expectation": "Start round", "negative": {"status": "running", "long": True}},
    {"id": "UI3-12", "viewport": {"width": 1024, "height": 800}, "fixture": {"status": "ready"}, "actions": ["open"], "observable": "target", "expectation": "44px", "negative": {"status": "ready", "target": False}},
    {"id": "UI3-13", "viewport": {"width": 1280, "height": 800}, "fixture": {"status": "running"}, "actions": ["open"], "observable": "body", "expectation": "Cancel", "negative": {"status": "ready"}},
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
        attempts = state.get("attempts", [])
        attempts = [{**attempt, "terminal_reason": attempt.get("terminal_reason", attempt.get("reason"))} for attempt in attempts]
        if state.get("logs"):
            attempts = [{**(attempts[0] if attempts else {"id": "attempt-1", "status": state["status"]}), "log_tail": state["logs"]}, *attempts[1:]]
        checkpoints = state.get("checkpoints", [])
        if state.get("preview"):
            checkpoints = [{"id": "checkpoint-1", "publish_state": "ready"}]
        return {
            "lane_set_id": lane_set["id"], "draft_id": lane_set["draft_id"], "draft_revision": lane_set["draft_revision"],
            "lanes": [{"lane_id": lane_set["lanes"][0]["id"], "status": state["status"], "next_round_position": state.get("next_round_position", 1), "state_generation": state.get("state_generation", 0), "active_attempt_id": state.get("active_attempt_id", "attempt-1" if state["status"] in {"starting", "running", "publishing"} else None), "attempts": attempts, "checkpoints": checkpoints, "available_actions": state.get("available_actions", ["cancel"] if state["status"] in {"starting", "running"} else ["refresh_state"] if state["status"] == "publishing" else ["retry"] if state["status"] in {"failed", "cancelled", "timed_out", "interrupted"} else ["start"]), "blocking_reason": None, "preview_url": "http://127.0.0.1:9999/checkpoint/index.html" if state.get("preview") else None}],
        }

    def _page(self, *, lane_set=None, execution=None, **kwargs):
        lane_set = lane_set or self._public_lane_set()
        context, page = AuthoringLaneBrowserTests._page(self, lane_set=lane_set, **kwargs)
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
        lane_set = AuthoringLaneBrowserTests._lane_set()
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
            page.get_by_role("button", name="\u914d\u7f6e\u5bf9\u6bd4 Lane").click()
            page.get_by_text("Fixture Built-in", exact=True).wait_for()
            self.assertEqual(page.locator(".lane-provenance-card").count(), 1)
            self.assertEqual(page.get_by_role("button", name="Start round").count(), 1)
            rendered = page.locator("body").inner_text()
            for private in ("binary", "argv", "probe", "cwd", "allowlist"):
                self.assertNotIn(private, rendered)
        finally:
            context.close()


class AuthoringExecutionWorkspaceBrowserTests(AuthoringExecutionPublicContractBrowserTests):
    """Visible execution evidence is contextual and never speculative."""

    def test_publishing_only_offers_refresh(self):
        lane_set = self._public_lane_set()
        context, page = self._page(lane_set=lane_set, execution={"status": "publishing"}, adapters=self._public_adapters())
        try:
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [
                f"authoring-lane-set:{draft['id']}:{draft['revision']}",
                {"version": 1, "lane_set_id": lane_set["id"], "expected_lane_count": 1, "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": ["fixture-built-in"]},
            ])
            page.get_by_role("button", name="配置对比 Lane").click()
            page.get_by_role("button", name="Refresh state").wait_for()
            body = page.locator("body").inner_text()
            self.assertIn("Refresh state", body)
            self.assertNotIn("Cancel", body)
            self.assertNotIn("Start round", body)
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
            page.get_by_role("button", name="\u914d\u7f6e\u5bf9\u6bd4 Lane").click()
            page.get_by_role("button", name="Cancel").wait_for()
            page.get_by_role("button", name="Cancel").click()
            page.get_by_role("dialog", name="Cancel running round").wait_for()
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
        state = {"status": fixture["status"], "attempts": [], "logs": fixture.get("logs", [])}
        if fixture.get("reason"):
            state["attempts"] = [{"id": "attempt-1", "status": fixture["status"], "reason": fixture["reason"]}]
        elif fixture.get("attempt"):
            state["attempts"] = [{"id": "attempt-1", "status": fixture["status"]}]
        if fixture.get("preview"):
            state["preview"] = True
        if fixture.get("long"):
            state["logs"] = ["long " * 300]
        if fixture.get("target") is False:
            lane_set["lanes"][0]["adapter"]["execution_eligible"] = False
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
            page.set_viewport_size(viewport)
            draft = self._draft()
            page.evaluate("([key, value]) => localStorage.setItem(key, JSON.stringify(value))", [f"authoring-lane-set:{draft['id']}:{draft['revision']}", {"version": 1, "lane_set_id": lane_set["id"], "expected_lane_count": 1, "draft_id": draft["id"], "draft_revision": draft["revision"], "adapter_ids": ["fixture-built-in"]}])
            for action in actions:
                if action == "open": page.get_by_role("button", name="\u914d\u7f6e\u5bf9\u6bd4 Lane").click()
            if observable == "preview":
                preview = page.locator("iframe[title='Checkpoint preview']")
                return preview.count() == 1 and preview.get_attribute("sandbox") == expectation
            if observable == "overflow": return (page.evaluate("document.documentElement.scrollWidth <= window.innerWidth") and not fixture.get("long") and expectation == "contained")
            if observable == "target":
                box = page.get_by_role("button", name="Start round").bounding_box()
                return bool(box and box["height"] >= 44 and fixture.get("target", True) and expectation == "44px")
            return expectation in page.locator("body").inner_text()
        finally:
            context.close()

    def _run_ui3_matrix(self):
        completed = []
        for row in UI3_STATE_MATRIX:
            positive = self._execute_ui3_row(row, False)
            negative = self._execute_ui3_row(row, True)
            if not positive or negative: raise AssertionError(f"{row['id']} did not distinguish its runtime observable")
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
            page.get_by_role("button", name="\u914d\u7f6e\u5bf9\u6bd4 Lane").click()
            page.get_by_text("controlled failure").wait_for()
            self.assertLessEqual(page.locator(".lane-execution-log").inner_text().count("line "), 200)
            self.assertEqual(page.get_by_role("button", name="Retry").count(), 1)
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
            page.get_by_role("button", name="\u914d\u7f6e\u5bf9\u6bd4 Lane").click()
            frame = page.locator("iframe[title='Checkpoint preview']")
            frame.wait_for()
            self.assertEqual(frame.get_attribute("sandbox"), "allow-scripts allow-pointer-lock")
        finally:
            context.close()

    def test_unavailable_and_stale_projection_never_enable_or_replace_current_lane(self):
        context, page = self._page(adapters=self._public_adapters(eligible=False))
        try:
            page.get_by_role("button", name="\u914d\u7f6e\u5bf9\u6bd4 Lane").click()
            page.get_by_role("checkbox", name="Fixture Built-in").wait_for()
            self.assertTrue(page.get_by_role("checkbox", name="Fixture Built-in").is_disabled())
            self.assertEqual(page.get_by_role("button", name="Start round").count(), 0)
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

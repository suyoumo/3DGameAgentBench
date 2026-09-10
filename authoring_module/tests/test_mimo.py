import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path

import httpx

from arena_authoring.services import mimo


class MimoEndpointDiscoveryTests(unittest.TestCase):
    def _userdata(self, directory: str, payload: object | str) -> dict[str, str]:
        path = Path(directory) / "desktop-api.json"
        text = payload if isinstance(payload, str) else json.dumps(payload)
        path.write_text(text, encoding="utf-8")
        return {"ARENA_MIMO_USERDATA": directory}

    def test_endpoint_is_read_from_user_data_without_touching_install_path(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = self._userdata(directory, {
                "api": 1,
                "port": 7681,
                "token": "fixture-token-must-not-leak",
                "pid": os.getpid(),
            })
            endpoint = mimo.discover_endpoint(environment)

        self.assertEqual(endpoint.port, 7681)
        self.assertEqual(endpoint.token, "fixture-token-must-not-leak")
        self.assertEqual(endpoint.base_url, "http://127.0.0.1:7681")

    def test_missing_file_reports_desktop_not_running(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(mimo.MimoError) as caught:
                mimo.discover_endpoint({"ARENA_MIMO_USERDATA": directory})
        self.assertEqual(caught.exception.code, "mimo_desktop_not_running")

    def test_malformed_json_reports_invalid_endpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = self._userdata(directory, "{not json")
            with self.assertRaises(mimo.MimoError) as caught:
                mimo.discover_endpoint(environment)
        self.assertEqual(caught.exception.code, "mimo_endpoint_invalid")

    def test_unsupported_api_version_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = self._userdata(directory, {
                "api": 2, "port": 7681, "token": "t", "pid": os.getpid(),
            })
            with self.assertRaises(mimo.MimoError) as caught:
                mimo.discover_endpoint(environment)
        self.assertEqual(caught.exception.code, "mimo_api_unsupported")

    def test_dead_pid_is_treated_as_not_running(self):
        # MiMo removes this file on clean shutdown, but a crash leaves it
        # pointing at a dead port that another process may since have taken.
        with tempfile.TemporaryDirectory() as directory:
            environment = self._userdata(directory, {
                "api": 1, "port": 7681, "token": "t", "pid": 0x7FFFFFFF,
            })
            with self.assertRaises(mimo.MimoError) as caught:
                mimo.discover_endpoint(environment)
        self.assertEqual(caught.exception.code, "mimo_desktop_not_running")

    def test_invalid_port_and_empty_token_are_rejected(self):
        for payload in (
            {"api": 1, "port": 0, "token": "t", "pid": os.getpid()},
            {"api": 1, "port": 99999, "token": "t", "pid": os.getpid()},
            {"api": 1, "port": 7681, "token": "", "pid": os.getpid()},
        ):
            with tempfile.TemporaryDirectory() as directory:
                environment = self._userdata(directory, payload)
                with self.assertRaises(mimo.MimoError) as caught:
                    mimo.discover_endpoint(environment)
            self.assertEqual(caught.exception.code, "mimo_endpoint_invalid")

    def test_userdata_directory_never_depends_on_install_location(self):
        directory = mimo.userdata_directory({
            "APPDATA": r"C:\Users\fixture\AppData\Roaming",
            "HOME": "/home/fixture",
        })
        self.assertNotIn("Xiaomi MiMo.exe", str(directory))
        self.assertIn("Xiaomi MiMo", str(directory))


class MimoClientTests(unittest.TestCase):
    def _client(self, handler) -> "mimo.MimoClient":
        endpoint = mimo.MimoEndpoint(port=7681, token="fixture-token", pid=os.getpid())
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return mimo.MimoClient(endpoint, http)

    def test_health_sends_bearer_token_and_returns_engine_state(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            seen["auth"] = request.headers.get("authorization")
            return httpx.Response(200, json={"ok": True, "api": 1, "app": "1.2.3", "engine": "ready"})

        client = self._client(handler)
        health = asyncio.run(client.health())
        asyncio.run(client.close())

        self.assertEqual(health["engine"], "ready")
        self.assertEqual(health["app"], "1.2.3")
        self.assertEqual(seen["url"], "http://127.0.0.1:7681/v1/health")
        self.assertEqual(seen["auth"], "Bearer fixture-token")

    def test_not_logged_in_engine_requires_authentication(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"ok": True, "api": 1, "app": "1.2.3", "engine": "not-logged-in"})

        client = self._client(handler)
        with self.assertRaises(mimo.MimoError) as caught:
            asyncio.run(client.health())
        asyncio.run(client.close())
        self.assertEqual(caught.exception.code, "authentication_required")

    def test_transport_failure_is_service_unreachable(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        client = self._client(handler)
        with self.assertRaises(mimo.MimoError) as caught:
            asyncio.run(client.health())
        asyncio.run(client.close())
        self.assertEqual(caught.exception.code, "mimo_service_unreachable")

    def test_unauthorized_response_is_reported_as_authentication_required(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"code": "unauthorized", "message": "no"})

        client = self._client(handler)
        with self.assertRaises(mimo.MimoError) as caught:
            asyncio.run(client.health())
        asyncio.run(client.close())
        self.assertEqual(caught.exception.code, "authentication_required")

    def test_list_sessions_accepts_both_id_shapes(self):
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertIn("limit=200", str(request.url))
            return httpx.Response(200, json=[
                {"id": "ses_alpha"},
                {"sessionID": "ses_beta"},
                {"unexpected": "shape"},
            ])

        client = self._client(handler)
        sessions = asyncio.run(client.list_sessions())
        asyncio.run(client.close())
        self.assertEqual(sessions, ["ses_alpha", "ses_beta"])

    def test_token_is_exposed_only_as_a_redaction(self):
        client = self._client(lambda request: httpx.Response(200, json={}))
        self.assertEqual(client.redactions(), ("fixture-token",))
        asyncio.run(client.close())


class MimoSessionClaimTests(unittest.TestCase):
    def _client(self, sessions: list[str]) -> "mimo.MimoClient":
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=[{"id": value} for value in sessions])

        endpoint = mimo.MimoEndpoint(port=7681, token="fixture-token", pid=os.getpid())
        return mimo.MimoClient(endpoint, httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    def test_two_lanes_never_claim_the_same_session(self):
        client = self._client(["ses_one", "ses_two"])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = asyncio.run(client.ensure_session(
                "lane-a", root / "wsa", root / "sa", "mimo-x-pro-preview",
            ))
            second = asyncio.run(client.ensure_session(
                "lane-b", root / "wsb", root / "sb", "mimo-x-pro-preview",
            ))
        asyncio.run(client.close())
        self.assertNotEqual(first, second)
        self.assertEqual({first, second}, {"ses_one", "ses_two"})

    def test_a_saved_claim_is_reused_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, state = root / "ws", root / "state"
            first_client = self._client(["ses_one", "ses_two"])
            first = asyncio.run(first_client.ensure_session(
                "lane-a", workspace, state, "mimo-x-pro-preview",
            ))
            asyncio.run(first_client.close())

            # A fresh client models an arena restart: the in-memory claim
            # table is empty but the durable binding must still win.
            second_client = self._client(["ses_one", "ses_two"])
            second = asyncio.run(second_client.ensure_session(
                "lane-a", workspace, state, "mimo-x-pro-preview",
            ))
            asyncio.run(second_client.close())
        self.assertEqual(first, second)

    def test_a_saved_claim_is_ignored_when_the_model_changed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, state = root / "ws", root / "state"
            client = self._client(["ses_one", "ses_two"])
            asyncio.run(client.ensure_session("lane-a", workspace, state, "mimo-x-pro-preview"))
            self.assertIsNone(client.saved_session(
                "lane-a", workspace, state, "mimo-x-flash-preview",
            ))
            asyncio.run(client.close())

    def test_a_vanished_session_is_not_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, state = root / "ws", root / "state"
            first_client = self._client(["ses_one"])
            asyncio.run(first_client.ensure_session(
                "lane-a", workspace, state, "mimo-x-pro-preview",
            ))
            asyncio.run(first_client.close())

            # The user deleted ses_one in MiMo; only ses_nine remains.
            second_client = self._client(["ses_nine"])
            claimed = asyncio.run(second_client.ensure_session(
                "lane-a", workspace, state, "mimo-x-pro-preview",
            ))
            asyncio.run(second_client.close())
        self.assertEqual(claimed, "ses_nine")

    def test_an_exhausted_pool_reports_no_free_session(self):
        client = self._client(["ses_one"])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            asyncio.run(client.ensure_session(
                "lane-a", root / "wsa", root / "sa", "mimo-x-pro-preview",
            ))
            with self.assertRaises(mimo.MimoError) as caught:
                asyncio.run(client.ensure_session(
                    "lane-b", root / "wsb", root / "sb", "mimo-x-pro-preview",
                ))
        asyncio.run(client.close())
        self.assertEqual(caught.exception.code, "mimo_no_free_session")

    def test_a_rebuild_claims_a_different_session(self):
        client = self._client(["ses_one", "ses_two"])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, state = root / "ws", root / "state"
            original = asyncio.run(client.ensure_session(
                "lane-a", workspace, state, "mimo-x-pro-preview",
            ))
            rebuilt = asyncio.run(client.ensure_session(
                "lane-a", workspace, state, "mimo-x-pro-preview",
                exclude=frozenset({original}),
            ))
        asyncio.run(client.close())
        self.assertNotEqual(rebuilt, original)

    def test_the_state_file_never_contains_the_token(self):
        client = self._client(["ses_one"])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "state"
            asyncio.run(client.ensure_session("lane-a", root / "ws", state, "mimo-x-pro-preview"))
            written = (state / mimo.SESSION_STATE_FILE).read_text(encoding="utf-8")
        asyncio.run(client.close())
        self.assertNotIn("fixture-token", written)

    def test_a_symlinked_state_directory_is_rejected(self):
        client = self._client(["ses_one"])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            real_target = root / "real-state"
            real_target.mkdir()
            link = root / "state-link"
            try:
                os.symlink(real_target, link, target_is_directory=True)
            except (OSError, NotImplementedError) as error:
                asyncio.run(client.close())
                self.skipTest(f"cannot create a directory symlink in this environment: {error}")
            with self.assertRaises(mimo.MimoError) as caught:
                asyncio.run(client.ensure_session("lane-a", root / "ws", link, "mimo-x-pro-preview"))
        asyncio.run(client.close())
        self.assertEqual(caught.exception.code, "workspace_invalid")

    def test_two_concurrent_claims_never_collide(self):
        client = self._client(["ses_one", "ses_two"])

        async def claim_both() -> tuple[str, str]:
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                return await asyncio.gather(
                    client.ensure_session("lane-a", root / "wsa", root / "sa", "mimo-x-pro-preview"),
                    client.ensure_session("lane-b", root / "wsb", root / "sb", "mimo-x-pro-preview"),
                )

        first, second = asyncio.run(claim_both())
        asyncio.run(client.close())
        self.assertNotEqual(first, second)
        self.assertEqual({first, second}, {"ses_one", "ses_two"})


class MimoFrameTests(unittest.TestCase):
    def test_frames_are_parsed_and_the_remainder_is_preserved(self):
        buffer = (
            "event: meta\ndata: {\"api\": 1}\n\n"
            ": ping\n\n"
            "event: busy\ndata: {\"type\": \"busy\"}\n\n"
            "event: idle\ndata: {\"ty"
        )
        frames, remainder = mimo.parse_sse_lines(buffer)

        self.assertEqual([frame["event"] for frame in frames], ["meta", "busy"])
        self.assertEqual(frames[0]["data"], {"api": 1})
        self.assertEqual(remainder, "event: idle\ndata: {\"ty")

    def test_a_split_frame_completes_on_the_next_chunk(self):
        frames, remainder = mimo.parse_sse_lines("event: idle\ndata: {\"ty")
        self.assertEqual(frames, [])
        frames, remainder = mimo.parse_sse_lines(remainder + "pe\": \"idle\"}\n\n")
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0]["data"], {"type": "idle"})
        self.assertEqual(remainder, "")

    def test_idle_is_the_success_terminal_and_error_is_a_failure(self):
        self.assertEqual(mimo.frame_is_terminal({"event": "idle", "data": {}}), "success")
        self.assertEqual(mimo.frame_is_terminal({"event": "error", "data": {}}), "error")
        self.assertEqual(mimo.frame_is_terminal({"event": "closed", "data": {}}), "error")
        self.assertIsNone(mimo.frame_is_terminal({"event": "busy", "data": {}}))
        self.assertIsNone(mimo.frame_is_terminal({"event": "ui", "data": {}}))

    def test_retry_and_keepalive_frames_do_not_count_as_progress(self):
        # A healthy native retry emits frames every few seconds; treating
        # them as progress would keep an otherwise idle watchdog alive.
        self.assertFalse(mimo.frame_makes_progress({"event": "meta", "data": {}}))
        self.assertFalse(mimo.frame_makes_progress({
            "event": "status", "data": {"status": {"type": "retry"}},
        }))
        self.assertTrue(mimo.frame_makes_progress({"event": "busy", "data": {}}))
        self.assertTrue(mimo.frame_makes_progress({"event": "ui", "data": {"kind": "text"}}))
        self.assertTrue(mimo.frame_makes_progress({"event": "text-partial", "data": {}}))

    def test_trace_rows_are_clipped_and_carry_no_raw_payload(self):
        row = mimo.normalize_trace_frame({
            "event": "ui",
            "data": {"ui": {"kind": "tool", "title": "x" * 5000}},
        })
        self.assertEqual(row["event"], "ui")
        self.assertLessEqual(len(json.dumps(row)), 2000)

    def test_keepalive_and_partial_text_are_not_traced(self):
        self.assertIsNone(mimo.normalize_trace_frame({"event": "ping", "data": None}))
        self.assertIsNone(mimo.normalize_trace_frame({"event": "text-partial", "data": {}}))

    def test_a_non_json_data_payload_is_kept_as_the_raw_string(self):
        frames, remainder = mimo.parse_sse_lines("event: ui\ndata: {not json\n\n")
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0]["data"], "{not json")
        self.assertEqual(remainder, "")

    def test_an_oversized_kind_is_clipped_and_stays_a_string(self):
        row = mimo.normalize_trace_frame({
            "event": "ui",
            "data": {"ui": {"kind": "x" * 9000, "title": "y"}},
        })
        self.assertIsInstance(row["kind"], str)
        self.assertLess(len(row["kind"]), 200)

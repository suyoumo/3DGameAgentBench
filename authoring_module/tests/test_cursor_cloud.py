import asyncio
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from arena_authoring.services import cursor_cloud


class CursorCloudClientTests(unittest.TestCase):
    def test_create_follow_up_and_sse_stream_use_durable_agent(self):
        requests = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.url.path == "/v1/models":
                return httpx.Response(200, json={"items": [
                    {"id": "composer-2", "displayName": "Composer 2"},
                    {"id": "claude-thinking", "displayName": "Claude Thinking"},
                ]})
            if request.url.path == "/v1/agents":
                return httpx.Response(200, json={
                    "agent": {"id": "bc-agent"},
                    "run": {"id": "run-one"},
                })
            if request.url.path == "/v1/agents/bc-agent/runs" and request.method == "POST":
                return httpx.Response(200, json={"run": {"id": "run-two"}})
            if request.url.path.endswith("/stream"):
                stream = (
                    'event: assistant\ndata: {"text":"Built."}\n\n'
                    'event: result\ndata: {"status":"FINISHED","text":"Done."}\n\n'
                    'event: done\ndata: {}\n\n'
                )
                return httpx.Response(200, text=stream, headers={"content-type": "text/event-stream"})
            return httpx.Response(404)

        async def run():
            http = httpx.AsyncClient(
                base_url=cursor_cloud.API_BASE,
                auth=("secret", ""),
                transport=httpx.MockTransport(handler),
            )
            client = cursor_cloud.CursorCloudClient("secret", client=http)
            self.assertEqual(await client.list_models(), (
                ("composer-2", "Composer 2"),
                ("claude-thinking", "Claude Thinking"),
            ))
            agent_id, run_id = await client.create_agent("round one", "composer-2")
            self.assertEqual((agent_id, run_id), ("bc-agent", "run-one"))
            self.assertEqual(await client.create_run(agent_id, "round two"), "run-two")
            events = []
            self.assertEqual(await client.stream_run(agent_id, "run-two", lambda kind, data: events.append((kind, data))), "FINISHED")
            await http.aclose()
            return events

        events = asyncio.run(run())
        self.assertEqual([kind for kind, _ in events], ["assistant", "result", "done"])
        create_payload = json.loads(next(request.content for request in requests if request.url.path == "/v1/agents"))
        self.assertNotIn("repos", create_payload)
        self.assertEqual(create_payload["mode"], "agent")
        self.assertEqual(create_payload["model"], {"id": "composer-2"})


class CursorCloudArtifactTests(unittest.TestCase):
    def _archive(self, entries: dict[str, bytes]) -> bytes:
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            for name, payload in entries.items():
                archive.writestr(name, payload)
        return output.getvalue()

    def test_cloud_prompt_requires_one_shared_root_product(self):
        prompt = cursor_cloud.cloud_prompt("add the next feature", 2)
        self.assertIn("Modify index.html and its supporting assets in place", prompt)
        self.assertIn("current product tree at the archive root", prompt)
        self.assertNotIn("build this round at rounds/cp2", prompt)

    def test_shared_product_replaces_the_local_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary) / "lane" / "workspace"
            workspace.mkdir(parents=True)
            (workspace / "index.html").write_text("old", encoding="utf-8")
            (workspace / "removed.txt").write_text("old", encoding="utf-8")
            payload = self._archive({
                "index.html": b"new",
                "assets/game.js": b"game",
            })
            cursor_cloud.extract_round_artifact(payload, workspace, 2, 1024)
            self.assertEqual((workspace / "index.html").read_text(), "new")
            self.assertEqual((workspace / "assets" / "game.js").read_text(), "game")
            self.assertFalse((workspace / "removed.txt").exists())

    def test_parent_path_and_wrong_round_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary) / "lane" / "workspace"
            workspace.mkdir(parents=True)
            for name in ("../../../escape.txt", "rounds/cp1/index.html"):
                with self.subTest(name=name), self.assertRaises(cursor_cloud.CursorCloudError):
                    cursor_cloud.extract_round_artifact(self._archive({name: b"bad"}), workspace, 2, 1024)

    def test_rebuild_forgets_the_old_agent_and_creates_a_fresh_one(self):
        async def exercise():
            with tempfile.TemporaryDirectory() as temporary:
                workspace = Path(temporary) / "lane" / "workspace"
                workspace.mkdir(parents=True)
                cursor_cloud._write_agent_id(workspace, "bc-old-agent")
                payload = self._archive({"index.html": b"rebuilt"})
                client = MagicMock()
                client.create_agent = AsyncMock(return_value=("bc-new-agent", "run-new"))
                client.create_run = AsyncMock(side_effect=AssertionError("old Agent must not receive the rebuilt round"))
                client.stream_run = AsyncMock(return_value="FINISHED")
                client.download_round_artifact = AsyncMock(return_value=payload)
                client.cancel_run = AsyncMock()
                client.close = AsyncMock()
                with patch.object(cursor_cloud, "api_key", return_value="secret"), patch.object(
                    cursor_cloud, "CursorCloudClient", return_value=client,
                ):
                    result = await cursor_cloud.run_round(
                        workspace, "replay through cp1", 2, 1024, 1024,
                        lambda _output: None, lambda _remote: None,
                        fresh_session=True,
                    )
                self.assertEqual(result[0], 0)
                client.create_agent.assert_awaited_once()
                client.create_run.assert_not_awaited()
                self.assertEqual(cursor_cloud._read_agent_id(workspace), "bc-new-agent")

        asyncio.run(exercise())


if __name__ == "__main__":
    unittest.main()

import asyncio
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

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

    def test_only_selected_round_is_extracted(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary) / "lane" / "workspace"
            (workspace / "rounds" / "cp1").mkdir(parents=True)
            (workspace / "rounds" / "cp1" / "index.html").write_text("old", encoding="utf-8")
            payload = self._archive({
                "rounds/cp2/index.html": b"new",
                "rounds/cp2/assets/game.js": b"game",
            })
            cursor_cloud.extract_round_artifact(payload, workspace, 2, 1024)
            self.assertEqual((workspace / "rounds" / "cp1" / "index.html").read_text(), "old")
            self.assertEqual((workspace / "rounds" / "cp2" / "index.html").read_text(), "new")

    def test_parent_path_and_wrong_round_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary) / "lane" / "workspace"
            workspace.mkdir(parents=True)
            for name in ("rounds/cp2/../../../escape.txt", "rounds/cp1/index.html"):
                with self.subTest(name=name), self.assertRaises(cursor_cloud.CursorCloudError):
                    cursor_cloud.extract_round_artifact(self._archive({name: b"bad"}), workspace, 2, 1024)


if __name__ == "__main__":
    unittest.main()

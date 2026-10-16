import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import quote
from unittest.mock import AsyncMock, patch

import httpx

from arena_authoring.services import mimo, mimo_ipc
from websockets.asyncio.server import serve


class AutoSessionTests(unittest.TestCase):
    def test_creates_before_claiming_pool_and_persists_for_resume(self):
        async def run():
            available = ["ses_pool"]
            async def create(**kwargs):
                available.append("ses_created")
                return "ses_created"
            http = httpx.AsyncClient(transport=httpx.MockTransport(
                lambda r: httpx.Response(200, json=[{"id": s} for s in available])))
            client = mimo.MimoClient(mimo.MimoEndpoint(1234, "secret", 1), http, cdp_port=9229)
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with patch("arena_authoring.services.mimo_ipc.create_session", side_effect=create) as hook:
                    first = await client.ensure_session("lane", root, root / "state", "model")
                    second = await client.ensure_session("lane", root, root / "state", "model")
                    self.assertEqual((first, second), ("ses_created", "ses_created"))
                    self.assertEqual(hook.call_count, 1)
                    self.assertEqual(json.loads((root / "state/mimo-session.json").read_text())["session_id"], first)
            await client.close()
        asyncio.run(run())


class CdpTransportTests(unittest.TestCase):
    def test_wire_protocol_discovers_hook_and_creates_without_credentials(self):
        async def run():
            expressions = []
            async def handler(socket):
                request = json.loads(await socket.recv())
                expression = request["params"]["expression"]
                expressions.append(expression)
                value = True if expression.startswith("typeof") else {"ok": True, "id": "ses_new"}
                await socket.send(json.dumps({"method": "Runtime.consoleAPICalled"}))
                await socket.send(json.dumps({"id": request["id"], "result": {"result": {"value": value}}}))
            async with serve(handler, "127.0.0.1", 0) as server:
                port = server.sockets[0].getsockname()[1]
                def http_handler(request):
                    self.assertNotIn("authorization", request.headers)
                    if request.url.path == "/json/version":
                        return httpx.Response(200, json={"User-Agent": "XiaomiMiMo/fixture"})
                    return httpx.Response(200, json=[{"type": "page", "webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/devtools/page/1"}])
                http = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
                with patch.object(mimo_ipc.httpx, "AsyncClient", return_value=http):
                    result = await mimo_ipc.create_session(port=port, workspace=Path.cwd(), title='Arena "quoted"')
                self.assertEqual(result, "ses_new")
                self.assertEqual(len(expressions), 2)
                args = json.loads(expressions[1].removeprefix("window.__mimoSessionChatHook.create(")[:-1])
                self.assertEqual(args["name"], 'Arena "quoted"')
                self.assertNotIn("task", args)
        asyncio.run(run())

    def test_unrelated_browser_is_never_evaluated(self):
        async def run():
            http = httpx.AsyncClient(transport=httpx.MockTransport(
                lambda r: httpx.Response(200, json={"User-Agent": "Chrome/fixture"})))
            with patch.object(mimo_ipc.httpx, "AsyncClient", return_value=http), patch.object(mimo_ipc, "_evaluate", new=AsyncMock()) as evaluate:
                self.assertIsNone(await mimo_ipc.create_session(port=9229, workspace=Path.cwd(), title="test"))
                evaluate.assert_not_called()
        asyncio.run(run())

    def test_creation_disconnect_is_reported_without_retry(self):
        async def run():
            def handler(request):
                if request.url.path == "/json/version":
                    return httpx.Response(200, json={"User-Agent": "XiaomiMiMo/fixture"})
                return httpx.Response(200, json=[{"type": "page", "webSocketDebuggerUrl": "ws://127.0.0.1:9229/devtools/page/1"}])
            http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            with patch.object(mimo_ipc.httpx, "AsyncClient", return_value=http), patch.object(mimo_ipc, "_evaluate", new=AsyncMock(side_effect=[True, TimeoutError()])) as evaluate:
                with self.assertRaises(mimo_ipc.MimoIpcError):
                    await mimo_ipc.create_session(port=9229, workspace=Path.cwd(), title="test")
                self.assertEqual(evaluate.await_count, 2)
        asyncio.run(run())

    def test_unavailable_cdp_uses_engine_session_creation(self):
        async def run():
            available = [{"id": "ses_pool", "directory": "/somewhere/else"}]
            http = httpx.AsyncClient(transport=httpx.MockTransport(
                lambda r: httpx.Response(200, json=available)))
            client = mimo.MimoClient(mimo.MimoEndpoint(1234, "secret", 1), http, cdp_port=9229)
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)

                async def create_engine(**kwargs):
                    available.append({"id": "ses_engine", "directory": str(root.resolve())})
                    return "ses_engine"

                with (
                    patch("arena_authoring.services.mimo_ipc.create_session", new=AsyncMock(return_value=None)),
                    patch("arena_authoring.services.mimo_ipc.create_engine_session", side_effect=create_engine),
                ):
                    self.assertEqual(await client.ensure_session("lane", root, root / "state", "model"), "ses_engine")
            await client.close()
        asyncio.run(run())

    def test_engine_creation_uses_the_workspace_directory(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                workspace = root / "workspace"
                workspace.mkdir()
                userdata = root / "userdata"
                logs = userdata / "logs"
                logs.mkdir(parents=True)
                (logs / "current.log").write_text(
                    "engine in-process server ready http://127.0.0.1:61234\n",
                    encoding="utf-8",
                )
                auth_file = root / "auth.json"
                auth_file.write_text(json.dumps({
                    "username": "user",
                    "password": "secret",
                    "state": str(userdata),
                }), encoding="utf-8")

                def handler(request):
                    self.assertEqual(request.url.path, "/session")
                    self.assertEqual(request.headers["x-mimocode-directory"], quote(str(workspace.resolve()), safe=""))
                    self.assertEqual(json.loads(request.content), {"title": "Arena lane"})
                    return httpx.Response(200, json={
                        "id": "ses_engine",
                        "directory": str(workspace.resolve()),
                    })

                http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
                with patch.object(mimo_ipc.httpx, "AsyncClient", return_value=http) as factory:
                    result = await mimo_ipc.create_engine_session(
                        workspace=workspace,
                        title="Arena lane",
                        auth_file=auth_file,
                    )
                self.assertEqual(result, "ses_engine")
                self.assertIsInstance(factory.call_args.kwargs["auth"], httpx.BasicAuth)
        asyncio.run(run())

    def test_unverified_created_id_is_not_bound_or_replaced_with_pool(self):
        async def run():
            http = httpx.AsyncClient(transport=httpx.MockTransport(
                lambda r: httpx.Response(200, json=[{"id": "ses_pool"}])))
            client = mimo.MimoClient(mimo.MimoEndpoint(1234, "secret", 1), http, cdp_port=9229)
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with patch("arena_authoring.services.mimo_ipc.create_session", new=AsyncMock(return_value="ses_missing")):
                    with self.assertRaises(mimo.MimoError):
                        await client.ensure_session("lane", root, root / "state", "model")
                self.assertFalse((root / "state/mimo-session.json").exists())
            await client.close()
        asyncio.run(run())

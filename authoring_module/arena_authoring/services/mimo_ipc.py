"""Create MiMo sessions through its renderer bridge, using loopback CDP only.

This is an internal MiMo interface. No engine credentials leave the renderer,
and this module never starts, restarts, or closes the desktop application.
"""

import asyncio
import json
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException


class MimoIpcError(RuntimeError):
    pass


async def _evaluate(url: str, expression: str) -> object:
    async with asyncio.timeout(30):
        async with connect(url, proxy=None, open_timeout=5, close_timeout=1, max_size=1_000_000) as socket:
            await socket.send(json.dumps({
                "id": 1, "method": "Runtime.evaluate",
                "params": {"expression": expression, "awaitPromise": True, "returnByValue": True},
            }))
            async for message in socket:
                payload = json.loads(message)
                if payload.get("id") != 1:
                    continue
                result = payload.get("result", {})
                if payload.get("error") or result.get("exceptionDetails"):
                    raise MimoIpcError("MiMo renderer evaluation failed")
                return result.get("result", {}).get("value")
    raise MimoIpcError("MiMo renderer closed before returning a result")


async def create_session(*, port: int, workspace: Path, title: str) -> str | None:
    """Return None when CDP isn't available; never retry an uncertain creation."""
    url = None
    try:
        async with httpx.AsyncClient(timeout=3, trust_env=False) as http:
            version = await http.get(f"http://127.0.0.1:{port}/json/version")
            version.raise_for_status()
            if "XiaomiMiMo/" not in version.json().get("User-Agent", ""):
                return None
            response = await http.get(f"http://127.0.0.1:{port}/json/list")
            response.raise_for_status()
            targets = response.json()
        if not isinstance(targets, list):
            return None
        for target in targets:
            if not isinstance(target, dict) or target.get("type") != "page":
                continue
            candidate = target.get("webSocketDebuggerUrl", "")
            parsed = urlsplit(candidate)
            if (parsed.scheme != "ws" or parsed.hostname != "127.0.0.1"
                    or parsed.port != port or parsed.username or parsed.password):
                continue
            if await _evaluate(candidate, 'typeof window.mimo?.engineInfo === "function" && '
                               'typeof window.__mimoSessionChatHook?.create === "function"') is True:
                url = candidate
                break
    except (httpx.HTTPError, OSError, TimeoutError, ValueError, WebSocketException, MimoIpcError):
        return None
    if url is None:
        return None
    args = json.dumps({
        "name": title, "purpose": "Arena authoring test lane",
        "workspace": str(workspace.resolve()),
    })
    try:
        result = await _evaluate(url, f"window.__mimoSessionChatHook.create({args})")
    except (OSError, TimeoutError, ValueError, WebSocketException, MimoIpcError) as error:
        raise MimoIpcError("MiMo session creation result is unknown; inspect the desktop before retrying") from error
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise MimoIpcError("MiMo rejected session creation")
    session_id = result.get("id")
    if not isinstance(session_id, str) or not session_id.startswith("ses_"):
        raise MimoIpcError("MiMo session creation returned no valid session ID")
    return session_id

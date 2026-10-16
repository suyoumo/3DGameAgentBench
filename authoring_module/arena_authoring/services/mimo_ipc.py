"""Create MiMo sessions through loopback-only desktop interfaces.

This module never starts, restarts, or closes the desktop application. Engine
credentials stay in memory and are never returned to callers.
"""

import asyncio
import json
import os
import re
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

ENGINE_READY_PATTERN = re.compile(r"engine in-process server ready http://127\.0\.0\.1:(\d+)")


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


def _engine_credentials(auth_file: Path | None = None) -> tuple[int, str, str] | None:
    configured = os.environ.get("ARENA_MIMO_ENGINE_AUTH")
    path = auth_file or (Path(configured) if configured else None)
    path = path or Path("/tmp/mimo-engine-auth.json")
    try:
        if path.is_symlink() or not path.is_file():
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        username = payload.get("username")
        password = payload.get("password")
        userdata = payload.get("state")
        if not all(isinstance(value, str) and value for value in (username, password, userdata)):
            return None
        logs = Path(userdata) / "logs"
        candidates = sorted(
            (entry for entry in logs.glob("*.log") if entry.is_file()),
            key=lambda entry: entry.stat().st_mtime,
            reverse=True,
        )
        for log in candidates:
            port = None
            with log.open("r", encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    match = ENGINE_READY_PATTERN.search(line)
                    if match is not None:
                        port = int(match.group(1))
            if port is not None:
                return port, username, password
    except (OSError, ValueError, TypeError):
        return None
    return None


async def create_engine_session(
    *, workspace: Path, title: str, auth_file: Path | None = None,
) -> str | None:
    """Create a workspace-bound session when the renderer hook is unavailable."""
    credentials = _engine_credentials(auth_file)
    if credentials is None:
        return None
    port, username, password = credentials
    directory = str(workspace.resolve())
    headers = {"x-mimocode-directory": quote(directory, safe="")}
    try:
        async with httpx.AsyncClient(
            timeout=10,
            trust_env=False,
            auth=httpx.BasicAuth(username, password),
        ) as http:
            response = await http.post(
                f"http://127.0.0.1:{port}/session",
                headers=headers,
                json={"title": title},
            )
    except (httpx.HTTPError, OSError, RuntimeError) as error:
        raise MimoIpcError(
            "MiMo engine session creation result is unknown; inspect the desktop before retrying"
        ) from error
    if response.status_code != 200:
        raise MimoIpcError("MiMo engine rejected session creation")
    try:
        payload = response.json()
    except ValueError as error:
        raise MimoIpcError("MiMo engine returned no session creation result") from error
    session_id = payload.get("id") if isinstance(payload, dict) else None
    if (
        not isinstance(session_id, str)
        or not session_id.startswith("ses_")
        or payload.get("directory") != directory
    ):
        raise MimoIpcError("MiMo engine returned an invalid workspace session")
    return session_id

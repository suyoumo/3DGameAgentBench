"""MiMo Desktop authoring sessions over its localhost desktop-api.

MiMo Desktop is a user-owned GUI application, not an arena-owned child
process: the arena discovers its HTTP endpoint and talks to it, and never
spawns or terminates it.  Port and bearer token are published by the app
into ``desktop-api.json`` under its user-data directory, so the arena never
needs to know where MiMo was installed.

The token is treated exactly like the ZCode provider key: it stays in
memory, is added to every log redaction list, and is never written to a
trace row.

Error codes: ``mimo_desktop_not_running``, ``mimo_endpoint_invalid``,
``mimo_api_unsupported``, ``authentication_required``,
``mimo_service_unreachable``, ``mimo_protocol``, ``mimo_engine_not_ready``
(raised on HTTP 503 — the engine is starting up but not yet ready).
"""

import asyncio
import contextlib
import json
import os
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

import httpx

ENDPOINT_FILE = "desktop-api.json"
SUPPORTED_API_VERSION = 1
SESSION_STATE_FILE = "mimo-session.json"
SESSION_STATE_VERSION = 1
# ``mf.FullAccess`` in MiMo maps to {mode:"auto", reply:"always"}.  An
# unattended round requires it: the desktop-api exposes no route for
# answering a permission request, so any prompt would block forever.
FULL_ACCESS_PERM = "完全访问权限"
APPLICATION_DIRECTORY_NAME = "Xiaomi MiMo"


class MimoError(RuntimeError):
    """One stable arena-facing MiMo configuration or protocol failure."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class MimoEndpoint:
    port: int
    token: str
    pid: int

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


def userdata_directory(environment: dict[str, str] | None = None) -> Path:
    source = environment if environment is not None else dict(os.environ)
    configured = source.get("ARENA_MIMO_USERDATA")
    if configured:
        return Path(configured).expanduser()
    if os.name == "nt":
        base = source.get("APPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Roaming"
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        base = source.get("XDG_CONFIG_HOME")
        root = Path(base) if base else Path.home() / ".config"
    return root / APPLICATION_DIRECTORY_NAME


def _process_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        # PROCESS_QUERY_LIMITED_INFORMATION; enough to prove existence
        # without asking for rights an unelevated arena may not hold.
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def discover_endpoint(environment: dict[str, str] | None = None) -> MimoEndpoint:
    """Read the running app's endpoint without exposing its token."""
    path = userdata_directory(environment) / ENDPOINT_FILE
    try:
        if path.is_symlink() or not path.is_file():
            raise MimoError("mimo_desktop_not_running", "MiMo Desktop is not running")
        payload = json.loads(path.read_text(encoding="utf-8"))
    except MimoError:
        raise
    except FileNotFoundError as error:
        raise MimoError("mimo_desktop_not_running", "MiMo Desktop is not running") from error
    except (OSError, ValueError) as error:
        raise MimoError("mimo_endpoint_invalid", f"Cannot read MiMo endpoint: {path}") from error
    if not isinstance(payload, dict):
        raise MimoError("mimo_endpoint_invalid", "MiMo endpoint payload is not an object")
    api = payload.get("api")
    if api != SUPPORTED_API_VERSION:
        raise MimoError("mimo_api_unsupported", f"Unsupported MiMo desktop-api version: {api!r}")
    port = payload.get("port")
    token = payload.get("token")
    pid = payload.get("pid")
    if (
        not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535
        or not isinstance(token, str) or not token
        or not isinstance(pid, int) or isinstance(pid, bool)
    ):
        raise MimoError("mimo_endpoint_invalid", "MiMo endpoint payload is incomplete")
    if not _process_is_alive(pid):
        # A stale file can point at a port another process now owns; never
        # send the bearer token to an unexpected listener.
        raise MimoError("mimo_desktop_not_running", "MiMo Desktop process is gone")
    return MimoEndpoint(port=port, token=token, pid=pid)


HEALTH_TIMEOUT_SECONDS = 10.0
REQUEST_TIMEOUT_SECONDS = 30.0
DEFAULT_SESSION_LIMIT = 200


def _session_id(entry: object) -> str | None:
    if not isinstance(entry, dict):
        return None
    for key in ("id", "sessionID", "sessionId"):
        value = entry.get(key)
        if isinstance(value, str) and value:
            return value
    return None


class MimoClient:
    """One authenticated conversation with a running MiMo Desktop."""

    def __init__(self, endpoint: MimoEndpoint, http: httpx.AsyncClient):
        self._endpoint = endpoint
        self._http = http
        self._claimed: set[str] = set()
        self._lane_locks: dict[str, asyncio.Lock] = {}

    @property
    def endpoint(self) -> MimoEndpoint:
        return self._endpoint

    def redactions(self) -> tuple[str, ...]:
        return (self._endpoint.token,)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._endpoint.token}"}

    def _url(self, path: str) -> str:
        return f"{self._endpoint.base_url}/v{SUPPORTED_API_VERSION}{path}"

    async def _get(self, path: str, *, timeout: float) -> object:
        try:
            response = await self._http.get(
                self._url(path), headers=self._headers(), timeout=timeout,
            )
        except httpx.HTTPError as error:
            # Never interpolate the token; only the path is safe to surface.
            raise MimoError("mimo_service_unreachable", f"MiMo request failed: {path}") from error
        if response.status_code in {401, 403}:
            raise MimoError("authentication_required", "MiMo rejected the desktop-api token")
        if response.status_code == 503:
            raise MimoError("mimo_engine_not_ready", "MiMo engine is not ready")
        if response.status_code != 200:
            raise MimoError("mimo_protocol", f"MiMo returned {response.status_code} for {path}")
        try:
            return response.json()
        except ValueError as error:
            raise MimoError("mimo_protocol", f"MiMo returned a non-JSON body for {path}") from error

    async def health(self) -> dict:
        payload = await self._get("/health", timeout=HEALTH_TIMEOUT_SECONDS)
        if not isinstance(payload, dict):
            raise MimoError("mimo_protocol", "MiMo health returned no object")
        if payload.get("engine") == "not-logged-in":
            raise MimoError("authentication_required", "MiMo Desktop is not signed in")
        return payload

    async def list_sessions(self, limit: int = DEFAULT_SESSION_LIMIT) -> list[str]:
        payload = await self._get(f"/sessions?limit={int(limit)}", timeout=REQUEST_TIMEOUT_SECONDS)
        if not isinstance(payload, list):
            raise MimoError("mimo_protocol", "MiMo session listing returned no array")
        return [value for entry in payload if (value := _session_id(entry)) is not None]

    async def close(self) -> None:
        await self._http.aclose()

    def _state_path(self, state_directory: Path) -> Path:
        return state_directory.resolve() / SESSION_STATE_FILE

    def saved_session(
        self,
        lane_id: str,
        workspace: Path,
        state_directory: Path,
        model_id: str,
    ) -> str | None:
        """Return the lane's durable binding when it still matches this lane."""
        path = self._state_path(state_directory)
        if not path.is_file() or path.is_symlink():
            return None
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if (
            not isinstance(state, dict)
            or state.get("version") != SESSION_STATE_VERSION
            or state.get("lane_id") != lane_id
            or state.get("workspace") != str(workspace.resolve())
            or state.get("model_id") != model_id
        ):
            return None
        session_id = state.get("session_id")
        return session_id if isinstance(session_id, str) and session_id else None

    def save_session(
        self,
        lane_id: str,
        session_id: str,
        workspace: Path,
        state_directory: Path,
        model_id: str,
    ) -> None:
        # Check the unresolved path: ``.resolve()`` follows symlinks to their
        # target, so checking ``is_symlink()`` after resolving would always
        # be False and silently follow an attacker- or mistake-planted link.
        if state_directory.is_symlink():
            raise MimoError("workspace_invalid", "MiMo state directory may not be a symlink")
        state_directory = state_directory.resolve()
        state_directory.mkdir(parents=True, exist_ok=True)
        state = {
            "version": SESSION_STATE_VERSION,
            "lane_id": lane_id,
            "session_id": session_id,
            "workspace": str(workspace.resolve()),
            "model_id": model_id,
        }
        temporary = state_directory / f".mimo-session-{os.getpid()}-{uuid.uuid4().hex}.tmp"
        try:
            temporary.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
            os.replace(temporary, self._state_path(state_directory))
        except OSError as error:
            with contextlib.suppress(OSError):
                temporary.unlink()
            raise MimoError("workspace_invalid", f"Cannot persist MiMo session state: {error}") from error

    async def ensure_session(
        self,
        lane_id: str,
        workspace: Path,
        state_directory: Path,
        model_id: str,
        *,
        exclude: frozenset[str] = frozenset(),
    ) -> str:
        """Bind one lane to one MiMo session for the life of the lane.

        The desktop-api cannot create a session, so lanes claim from a pool
        the operator pre-built in the app.  ``exclude`` supports rebuild: a
        MiMo conversation cannot be cleared through this API, so a rebuild
        must move to a different session rather than reuse dirty history.
        """
        available = await self.list_sessions()
        saved = self.saved_session(lane_id, workspace, state_directory, model_id)
        if saved is not None and saved not in exclude and saved in available:
            self._claimed.add(saved)
            return saved
        candidate = next(
            (
                session_id for session_id in available
                if session_id not in self._claimed and session_id not in exclude
            ),
            None,
        )
        if candidate is None:
            raise MimoError(
                "mimo_no_free_session",
                "No unclaimed MiMo session is available; open more empty sessions in MiMo Desktop",
            )
        self.save_session(lane_id, candidate, workspace, state_directory, model_id)
        self._claimed.add(candidate)
        return candidate

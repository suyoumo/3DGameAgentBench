"""MiMo Desktop authoring sessions over its localhost desktop-api.

MiMo Desktop is a user-owned GUI application, not an arena-owned child
process: the arena discovers its HTTP endpoint and talks to it, and never
spawns or terminates it.  Port and bearer token are published by the app
into ``desktop-api.json`` under its user-data directory, so the arena never
needs to know where MiMo was installed.

The token is treated exactly like the ZCode provider key: it stays in
memory, is added to every log redaction list, and is never written to a
trace row.
"""

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

ENDPOINT_FILE = "desktop-api.json"
SUPPORTED_API_VERSION = 1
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

import asyncio
import os
import subprocess
import sys
from importlib.metadata import entry_points
from urllib.parse import urlsplit

import httpx

from app.config import resolve_control_origin, settings


def discover_plugins() -> dict[str, dict]:
    plugins = {}
    for entry_point in entry_points(group="arena.plugins"):
        manifest = entry_point.load()()
        plugins[manifest["id"]] = manifest
    return plugins


class PluginHost:
    def __init__(self, plugin_id: str, origin: str):
        self.plugin_id = plugin_id
        self.origin = origin.rstrip("/")
        self.manifest = discover_plugins()[plugin_id]
        self.process: subprocess.Popen | None = None

    async def _remote_manifest(self) -> dict | None:
        try:
            async with httpx.AsyncClient(timeout=1) as client:
                response = await client.get(f"{self.origin}{self.manifest['manifest_path']}")
            if response.status_code == 200 and response.json().get("id") == self.plugin_id:
                return response.json()
        except (httpx.HTTPError, ValueError):
            pass
        return None

    async def start(self) -> None:
        if await self._remote_manifest():
            return
        if not settings.authoring_plugin_auto_start:
            raise RuntimeError(f"Plugin {self.plugin_id} is unavailable at {self.origin}")

        address = urlsplit(self.origin)
        port = address.port or 80
        environment = os.environ.copy()
        environment.update({
            "ARENA_SERVER_PORT": str(port),
            "ARENA_PREVIEW_PORT": str(port + 1),
            "ARENA_DATA_DIR": str(settings.data_dir / "authoring"),
            "ARENA_SANDBOX_DIR": str(settings.sandbox_dir / "authoring"),
            "ARENA_CONTROL_ORIGIN": resolve_control_origin(),
        })
        self.process = subprocess.Popen(
            [sys.executable, "-m", self.manifest["serve_module"]],
            env=environment,
        )
        for _ in range(100):
            if await self._remote_manifest():
                return
            if self.process.poll() is not None:
                break
            await asyncio.sleep(0.1)
        await self.stop()
        raise RuntimeError(f"Plugin {self.plugin_id} failed to start at {self.origin}")

    async def stop(self) -> None:
        if self.process is None:
            return
        if self.process.poll() is None:
            self.process.terminate()
            await asyncio.to_thread(self.process.wait, 5)
        self.process = None

    async def status(self) -> dict:
        remote = await self._remote_manifest()
        return {
            "id": self.plugin_id,
            "origin": self.origin,
            "ui_url": f"{self.origin}/",
            "available": remote is not None,
            "manifest": remote or self.manifest,
        }


authoring_plugin = PluginHost("arena-authoring", settings.authoring_plugin_url)

import asyncio
import hashlib
import json
import logging
import os
import subprocess
import sys
from importlib.metadata import entry_points
from urllib.parse import quote, urlsplit

import httpx

from app.config import resolve_control_origin, settings


log = logging.getLogger(__name__)


class PluginError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def contract_hash(contract: dict) -> str:
    payload = json.dumps(contract, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def discover_plugins() -> dict[str, dict]:
    plugins = {}
    for entry_point in entry_points(group="arena.plugins"):
        manifest = entry_point.load()()
        plugins[manifest["id"]] = manifest
    return plugins


class PluginHost:
    def __init__(self, manifest: dict, origin: str, *, auto_start: bool = True):
        self.plugin_id = manifest["id"]
        self.origin = origin.rstrip("/")
        self.manifest = manifest
        self.auto_start = auto_start
        self.process: subprocess.Popen | None = None

    async def _remote_manifest(self) -> dict | None:
        try:
            async with httpx.AsyncClient(timeout=1) as client:
                response = await client.get(f"{self.origin}{self.manifest['manifest_path']}")
            remote = response.json()
            if response.status_code == 200 and remote.get("id") == self.plugin_id:
                return remote
        except (httpx.HTTPError, ValueError):
            pass
        return None

    async def start(self) -> None:
        if await self._remote_manifest():
            return
        if not self.auto_start:
            raise RuntimeError(f"Plugin {self.plugin_id} is unavailable at {self.origin}")

        address = urlsplit(self.origin)
        port = address.port or 80
        environment = os.environ.copy()
        data_dir_name = self.manifest.get("data_dir_name", self.plugin_id)
        sandbox_dir_name = self.manifest.get("sandbox_dir_name", self.plugin_id)
        environment.update({
            "ARENA_SERVER_PORT": str(port),
            "ARENA_PREVIEW_PORT": str(port + 1),
            "ARENA_DATA_DIR": str(settings.data_dir / data_dir_name),
            "ARENA_SANDBOX_DIR": str(settings.sandbox_dir / sandbox_dir_name),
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

    async def resolve_handoff(self, source) -> dict:
        template = self.manifest.get("handoff_path_template")
        if not isinstance(template, str):
            raise PluginError("handoff_unsupported")
        path = template.format(
            draft_id=quote(source.draft_id, safe=""),
            lane_set_id=quote(source.lane_set_id, safe=""),
            version_id=quote(source.version_id, safe=""),
        )
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get(f"{self.origin}{path}")
        except httpx.HTTPError as error:
            raise PluginError("plugin_unavailable") from error
        if response.status_code == 404:
            raise PluginError("not_found")
        if response.status_code != 200:
            raise PluginError("handoff_rejected")

        handoff = response.json()
        if (
            handoff.get("version_id") != source.version_id
            or handoff.get("source_fingerprint_sha256") != source.source_fingerprint_sha256
        ):
            raise PluginError("identity_mismatch")
        contract = handoff.get("evaluation_contract")
        if not isinstance(contract, dict):
            raise PluginError("invalid_contract")
        return contract


class PluginRegistry:
    def __init__(self, origins: dict[str, str]):
        manifests = discover_plugins()
        self._plugins = {
            plugin_id: PluginHost(
                manifest,
                origins[plugin_id],
                auto_start=settings.authoring_plugin_auto_start if plugin_id == "arena-authoring" else False,
            )
            for plugin_id, manifest in manifests.items()
            if plugin_id in origins
        }

    def get(self, plugin_id: str) -> PluginHost | None:
        return self._plugins.get(plugin_id)

    async def start_all(self) -> None:
        for plugin in self._plugins.values():
            try:
                await plugin.start()
            except RuntimeError as error:
                log.warning("Plugin startup skipped: %s", error)

    async def stop_all(self) -> None:
        await asyncio.gather(*(plugin.stop() for plugin in self._plugins.values()))

    async def status(self, plugin_id: str) -> dict | None:
        plugin = self.get(plugin_id)
        return None if plugin is None else await plugin.status()

    async def resolve_handoff(self, plugin_id: str, source) -> dict:
        plugin = self.get(plugin_id)
        if plugin is None:
            raise PluginError("unknown_plugin")
        return await plugin.resolve_handoff(source)


plugin_registry = PluginRegistry({
    "arena-authoring": settings.authoring_plugin_url,
    **settings.plugin_origins,
})

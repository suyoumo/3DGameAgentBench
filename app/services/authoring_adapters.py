"""Registered authoring-adapter lookup and bounded version probes."""

import asyncio
from dataclasses import dataclass, replace
import inspect
import os
import re
import secrets
import shutil
from datetime import datetime, timezone
from pathlib import Path

from app.config import (
    AUTHORING_ADAPTER_SPECS,
    AuthoringAdapterSpec,
    load_authoring_adapter_specs,
    settings,
)
from app.services.harness_invocation import CWD_BINDINGS, PROMPT_TRANSPORTS
from app.services import cursor_cloud
from app.services.owned_process import (
    CREATE_SUSPENDED,
    OwnedProcessSpec,
    OwnedProcessTree,
    _assign_and_resume_windows_process,
    _new_kill_on_close_job,
    start_owned_process,
)


@dataclass(frozen=True, slots=True)
class AuthoringAdapterProbe:
    available: bool
    version: str | None = None
    reason: str | None = None


ISOLATION_CONTROLS = (
    "filesystem",
    "process_tree_termination",
    "cpu",
    "memory",
    "output",
    "network",
)
PROBE_TIMEOUT_SECONDS = 3
PROBE_OUTPUT_BYTES = 8 * 1024
PROBE_TREE_REAP_SECONDS = 1


@dataclass(frozen=True, slots=True)
class IsolationCapabilityReport:
    """Current runtime-owned evidence for custom adapter confinement."""

    reporter_id: str
    policy_id: str
    observed_at: datetime
    expires_at: datetime
    filesystem: str
    process_tree_termination: str
    cpu: str
    memory: str
    output: str
    network: str


@dataclass(frozen=True, slots=True)
class AuthoringAdapterAvailability:
    spec: AuthoringAdapterSpec
    available: bool
    eligible: bool
    version: str | None
    reason: str | None
    isolation_report: IsolationCapabilityReport | None = None


def _default_isolation_report(spec: AuthoringAdapterSpec) -> IsolationCapabilityReport | None:
    """This host has no confinement integration, so custom adapters fail closed."""
    return None


def registered_authoring_adapters() -> tuple[AuthoringAdapterSpec, ...]:
    specs = (*AUTHORING_ADAPTER_SPECS, *load_authoring_adapter_specs(settings.authoring_adapter_config))
    ids = [spec.id for spec in specs]
    if not ids or any(not adapter_id.strip() for adapter_id in ids):
        if not ids:
            return specs
        raise ValueError("authoring adapter ID must be non-empty")
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate authoring adapter ID")
    for spec in specs:
        if spec.kind not in {"built_in", "custom", "local_trusted", "remote_api"}:
            raise ValueError("invalid authoring adapter kind")
        if spec.execution_mode not in {"local_process", "cursor_cloud", "acp_process"}:
            raise ValueError("invalid authoring adapter execution mode")
        if (spec.kind == "remote_api") != (spec.execution_mode == "cursor_cloud"):
            raise ValueError("remote authoring adapter metadata is inconsistent")
        if not all(isinstance(value, tuple) for value in (spec.argv, spec.version_probe_argv, spec.environment_allowlist)):
            raise ValueError("authoring adapter vectors must be tuples")
        if not spec.binary or not spec.environment_policy_id:
            raise ValueError("authoring adapter metadata is incomplete")
        if spec.prompt_transport not in PROMPT_TRANSPORTS or spec.cwd_binding not in CWD_BINDINGS:
            raise ValueError("invalid authoring adapter command strategy")
        if (spec.prompt_transport == "argv_after_flag") != bool(spec.prompt_flag):
            raise ValueError("authoring prompt strategy does not match prompt_flag")
        if (spec.cwd_binding == "argument") != bool(spec.cwd_flag):
            raise ValueError("authoring cwd strategy does not match cwd_flag")
    return specs


def get_authoring_adapter_spec(adapter_id: str) -> AuthoringAdapterSpec | None:
    return next((spec for spec in registered_authoring_adapters() if spec.id == adapter_id), None)


async def _read_limited(stream) -> bytes:
    return await stream.read(PROBE_OUTPUT_BYTES + 1)


def _probe_directory() -> Path | None:
    """Create one validated, server-owned cwd for exactly one metadata probe."""
    try:
        sandbox_root = settings.sandbox_dir.resolve()
        probe_root = sandbox_root / "authoring-probes"
        probe_root.mkdir(parents=True, exist_ok=True)
        resolved_probe_root = probe_root.resolve()
        if not resolved_probe_root.is_relative_to(sandbox_root):
            return None
        probe_directory = resolved_probe_root / secrets.token_hex(16)
        probe_directory.mkdir(mode=0o700)
        resolved_probe_directory = probe_directory.resolve()
        if not resolved_probe_directory.is_relative_to(resolved_probe_root):
            shutil.rmtree(probe_directory, ignore_errors=True)
            return None
        return resolved_probe_directory
    except OSError:
        return None


async def _start_owned_probe(spec: AuthoringAdapterSpec, *, cwd: Path, env: dict[str, str]) -> OwnedProcessTree:
    binary, argv = resolve_authoring_command(spec.binary, spec.version_probe_argv, env)
    return await start_owned_process(OwnedProcessSpec(
        binary=binary,
        argv=argv,
        cwd=cwd,
        env=env,
        log_max_bytes=PROBE_OUTPUT_BYTES,
    ))


def resolve_authoring_command(binary: str, argv: tuple[str, ...], env: dict[str, str]) -> tuple[str, tuple[str, ...]]:
    """Resolve trusted Windows script shims to owned Node processes without invoking a shell."""
    if os.name != "nt":
        return binary, argv
    if binary == "npx":
        shim = shutil.which("npx.cmd", path=env.get("PATH"))
        if shim is None:
            return binary, argv
        root = Path(shim).resolve().parent
        node = (root / "node.exe").resolve()
        entry = (root / "node_modules" / "npm" / "bin" / "npx-cli.js").resolve()
        if node.is_file() and entry.is_file() and node.is_relative_to(root) and entry.is_relative_to(root):
            return str(node), (str(entry), *argv)
        return binary, argv
    if binary == "dsh":
        shim = shutil.which("dsh.cmd", path=env.get("PATH"))
        node = shutil.which("node.exe", path=env.get("PATH"))
        if shim is None or node is None:
            return binary, argv
        root = Path(shim).resolve().parent
        entry = (root / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js").resolve()
        if Path(node).is_file() and entry.is_file() and entry.is_relative_to(root):
            return str(Path(node).resolve()), (str(entry), *argv)
        return binary, argv
    if binary not in {"cursor-agent", "agent"}:
        return binary, argv
    local_app_data = env.get("LOCALAPPDATA")
    if not local_app_data:
        return binary, argv
    root = (Path(local_app_data) / "cursor-agent").resolve()
    versions = root / "versions"
    if root.is_symlink() or versions.is_symlink() or not versions.is_dir():
        return binary, argv
    candidates = sorted(
        (
            path for path in versions.iterdir()
            if path.is_dir() and not path.is_symlink()
            and re.fullmatch(r"\d{4}\.\d{1,2}\.\d{1,2}(?:-\d{2}-\d{2}-\d{2})?-[a-f0-9]+", path.name)
        ),
        key=lambda path: path.name,
        reverse=True,
    )
    for version in candidates:
        node = (version / "node.exe").resolve()
        entry = (version / "index.js").resolve()
        if node.is_file() and entry.is_file() and node.is_relative_to(root) and entry.is_relative_to(root):
            return str(node), (str(entry), *argv)
    return binary, argv


async def _collect_probe_output(
    tree: OwnedProcessTree,
    *,
    timeout_seconds: int = PROBE_TIMEOUT_SECONDS,
) -> tuple[bytes, bytes, int | None] | None:
    readers = [
        asyncio.create_task(_read_limited(tree.process.stdout)),
        asyncio.create_task(_read_limited(tree.process.stderr)),
    ]
    waiter = asyncio.create_task(tree.process.wait())
    tasks = set(readers + [waiter])
    results: dict[asyncio.Task, object] = {}
    try:
        while tasks:
            done, tasks = await asyncio.wait(
                tasks,
                timeout=timeout_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                return None
            for task in done:
                results[task] = task.result()
                if task in readers and len(results[task]) > PROBE_OUTPUT_BYTES:
                    return b"", b"", None
        stdout, stderr = (results[readers[0]], results[readers[1]])
        return stdout, stderr, results[waiter]
    finally:
        for task in readers + [waiter]:
            if not task.done():
                task.cancel()
        await asyncio.gather(*readers, waiter, return_exceptions=True)


async def probe_authoring_adapter(spec: AuthoringAdapterSpec) -> AuthoringAdapterProbe:
    """Return bounded public availability facts without surfacing process output."""
    probe_directory = _probe_directory()
    if probe_directory is None:
        return AuthoringAdapterProbe(available=False, reason="version_probe_failed")
    tree = None
    try:
        env = {name: os.environ[name] for name in spec.environment_allowlist if name in os.environ}
        tree = await _start_owned_probe(spec, cwd=probe_directory, env=env)
        collected = await _collect_probe_output(
            tree,
            timeout_seconds=30 if spec.execution_mode == "acp_process" and spec.binary == "npx" else PROBE_TIMEOUT_SECONDS,
        )
        if collected is None:
            return AuthoringAdapterProbe(available=False, reason="version_probe_timeout")
        stdout, stderr, returncode = collected
        if returncode is None:
            return AuthoringAdapterProbe(available=False, reason="version_probe_output_limited")
        version = stdout.decode("utf-8", errors="replace").strip().splitlines()
        if returncode != 0 or not version:
            return AuthoringAdapterProbe(available=False, reason="version_probe_failed")
        if spec.id.startswith("cursor+") and not (env.get("CURSOR_API_KEY") or env.get("CURSOR_AUTH_TOKEN")):
            auth_tree = None
            try:
                auth_tree = await _start_owned_probe(replace(spec, version_probe_argv=("status",)), cwd=probe_directory, env=env)
                auth_result = await _collect_probe_output(auth_tree)
                if auth_result is None:
                    return AuthoringAdapterProbe(available=True, version=version[0][:300], reason="authentication_required")
                auth_stdout, auth_stderr, auth_returncode = auth_result
                auth_text = (auth_stdout + auth_stderr).decode("utf-8", errors="replace").lower()
                if auth_returncode != 0 or "not logged in" in auth_text:
                    return AuthoringAdapterProbe(available=True, version=version[0][:300], reason="authentication_required")
            finally:
                if auth_tree is not None:
                    try:
                        await asyncio.shield(auth_tree.terminate_and_reap())
                    except (OSError, asyncio.TimeoutError):
                        pass
        return AuthoringAdapterProbe(available=True, version=version[0][:300])
    except asyncio.CancelledError:
        return AuthoringAdapterProbe(available=False, reason="version_probe_failed")
    except Exception:
        return AuthoringAdapterProbe(available=False, reason="version_probe_failed")
    finally:
        if tree is not None:
            try:
                await asyncio.shield(tree.terminate_and_reap())
            except (OSError, asyncio.TimeoutError):
                pass
        shutil.rmtree(probe_directory, ignore_errors=True)


def custom_adapter_is_eligible(
    spec: AuthoringAdapterSpec,
    report: IsolationCapabilityReport | None,
    *,
    now: datetime | None = None,
) -> bool:
    if report is None or report.policy_id != spec.environment_policy_id or not report.reporter_id:
        return False
    current = now or datetime.now(timezone.utc)
    if report.observed_at > current or report.expires_at <= current:
        return False
    return all(getattr(report, control) == "enforced" for control in ISOLATION_CONTROLS)


async def authoring_adapter_status(spec: AuthoringAdapterSpec) -> AuthoringAdapterAvailability:
    """Project one registered identity into fresh availability and safety evidence."""
    if spec.execution_mode == "cursor_cloud":
        key = cursor_cloud.api_key()
        if key is None:
            return AuthoringAdapterAvailability(spec, True, False, "Cursor Cloud Agents API v1", "authentication_required")
        client = cursor_cloud.CursorCloudClient(key)
        try:
            version = await client.probe()
        except cursor_cloud.CursorCloudError:
            return AuthoringAdapterAvailability(spec, False, False, None, "version_probe_failed")
        finally:
            await client.close()
        return AuthoringAdapterAvailability(spec, True, True, version, None)
    result = probe_authoring_adapter(spec)
    probe = await result if inspect.isawaitable(result) else result
    if not probe.available or not probe.version:
        return AuthoringAdapterAvailability(spec, False, False, None, probe.reason or "version_probe_failed")
    if probe.reason == "authentication_required":
        return AuthoringAdapterAvailability(spec, True, False, probe.version, probe.reason)
    report = _default_isolation_report(spec) if spec.kind == "custom" else None
    if spec.kind == "custom" and not custom_adapter_is_eligible(spec, report):
        return AuthoringAdapterAvailability(spec, True, False, probe.version, "isolation_unknown", report)
    return AuthoringAdapterAvailability(spec, True, True, probe.version, None, report)

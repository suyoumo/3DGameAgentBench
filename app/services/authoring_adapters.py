"""Registered authoring-adapter lookup and bounded version probes."""

import asyncio
import inspect
import os
import secrets
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.config import (
    AUTHORING_ADAPTER_SPECS,
    AuthoringAdapterSpec,
    load_authoring_adapter_specs,
    settings,
)
from app.services.harness_invocation import CWD_BINDINGS, PROMPT_TRANSPORTS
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
        if spec.kind not in {"built_in", "custom", "local_trusted"}:
            raise ValueError("invalid authoring adapter kind")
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
    return await start_owned_process(OwnedProcessSpec(
        binary=spec.binary,
        argv=spec.version_probe_argv,
        cwd=cwd,
        env=env,
        log_max_bytes=PROBE_OUTPUT_BYTES,
    ))


async def _collect_probe_output(tree: OwnedProcessTree) -> tuple[bytes, bytes, int | None] | None:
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
                timeout=PROBE_TIMEOUT_SECONDS,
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
        collected = await _collect_probe_output(tree)
        if collected is None:
            return AuthoringAdapterProbe(available=False, reason="version_probe_timeout")
        stdout, stderr, returncode = collected
        if returncode is None:
            return AuthoringAdapterProbe(available=False, reason="version_probe_output_limited")
        version = stdout.decode("utf-8", errors="replace").strip().splitlines()
        if returncode != 0 or not version:
            return AuthoringAdapterProbe(available=False, reason="version_probe_failed")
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
    result = probe_authoring_adapter(spec)
    probe = await result if inspect.isawaitable(result) else result
    if not probe.available or not probe.version:
        return AuthoringAdapterAvailability(spec, False, False, None, probe.reason or "version_probe_failed")
    if spec.kind == "local_trusted" and not settings.authoring_trusted_local_execution:
        return AuthoringAdapterAvailability(spec, True, False, probe.version, "trusted_local_execution_disabled")
    report = _default_isolation_report(spec) if spec.kind == "custom" else None
    if spec.kind == "custom" and not custom_adapter_is_eligible(spec, report):
        return AuthoringAdapterAvailability(spec, True, False, probe.version, "isolation_unknown", report)
    return AuthoringAdapterAvailability(spec, True, True, probe.version, None, report)

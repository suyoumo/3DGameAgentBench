"""Registered authoring-adapter lookup and bounded version probes."""

import asyncio
import inspect
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.config import AUTHORING_ADAPTER_SPECS, AuthoringAdapterSpec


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
AUTHORING_PROBE_CWD = Path.cwd().resolve()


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
    ids = [spec.id for spec in AUTHORING_ADAPTER_SPECS]
    if not ids or any(not adapter_id.strip() for adapter_id in ids):
        if not ids:
            return AUTHORING_ADAPTER_SPECS
        raise ValueError("authoring adapter ID must be non-empty")
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate authoring adapter ID")
    for spec in AUTHORING_ADAPTER_SPECS:
        if spec.kind not in {"built_in", "custom"}:
            raise ValueError("invalid authoring adapter kind")
        if not all(isinstance(value, tuple) for value in (spec.argv, spec.version_probe_argv, spec.environment_allowlist)):
            raise ValueError("authoring adapter vectors must be tuples")
        if not spec.binary or not spec.environment_policy_id:
            raise ValueError("authoring adapter metadata is incomplete")
    return AUTHORING_ADAPTER_SPECS


def get_authoring_adapter_spec(adapter_id: str) -> AuthoringAdapterSpec | None:
    return next((spec for spec in registered_authoring_adapters() if spec.id == adapter_id), None)


async def _read_limited(stream) -> bytes:
    return await stream.read(PROBE_OUTPUT_BYTES + 1)


async def _terminate_process(process) -> None:
    if process.returncode is None:
        process.terminate()
    try:
        await asyncio.wait_for(process.wait(), timeout=1)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()


async def probe_authoring_adapter(spec: AuthoringAdapterSpec) -> AuthoringAdapterProbe:
    """Return bounded public availability facts without surfacing process output."""
    try:
        AUTHORING_PROBE_CWD.mkdir(parents=True, exist_ok=True)
        env = {name: os.environ[name] for name in spec.environment_allowlist if name in os.environ}
        process = await asyncio.create_subprocess_exec(
            spec.binary,
            *spec.version_probe_argv,
            cwd=str(AUTHORING_PROBE_CWD),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=PROBE_OUTPUT_BYTES,
        )
    except OSError:
        return AuthoringAdapterProbe(available=False, reason="version_probe_failed")

    try:
        stdout, stderr, _ = await asyncio.wait_for(
            asyncio.gather(_read_limited(process.stdout), _read_limited(process.stderr), process.wait()),
            timeout=PROBE_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        await _terminate_process(process)
        return AuthoringAdapterProbe(available=False, reason="version_probe_timeout")
    if len(stdout) > PROBE_OUTPUT_BYTES or len(stderr) > PROBE_OUTPUT_BYTES:
        await _terminate_process(process)
        return AuthoringAdapterProbe(available=False, reason="version_probe_output_limited")
    version = stdout.decode("utf-8", errors="replace").strip().splitlines()
    if process.returncode != 0 or not version:
        return AuthoringAdapterProbe(available=False, reason="version_probe_failed")
    return AuthoringAdapterProbe(available=True, version=version[0][:300])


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
    report = _default_isolation_report(spec) if spec.kind == "custom" else None
    if spec.kind == "custom" and not custom_adapter_is_eligible(spec, report):
        return AuthoringAdapterAvailability(spec, True, False, probe.version, "isolation_unknown", report)
    return AuthoringAdapterAvailability(spec, True, True, probe.version, None, report)

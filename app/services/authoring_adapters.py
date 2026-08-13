"""Registered authoring-adapter lookup and bounded version probes."""

import asyncio
import ctypes
import inspect
import os
import secrets
import shutil
import signal
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.config import AUTHORING_ADAPTER_SPECS, AuthoringAdapterSpec, settings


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
CREATE_SUSPENDED = getattr(subprocess, "CREATE_SUSPENDED", 0x00000004)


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


class _OwnedProbeTree:
    def __init__(self, process):
        self.process = process

    async def terminate_and_reap(self) -> None:
        raise NotImplementedError


class _PosixOwnedProbeTree(_OwnedProbeTree):
    async def terminate_and_reap(self) -> None:
        try:
            os.killpg(self.process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        await asyncio.sleep(0.1)
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await asyncio.wait_for(self.process.wait(), timeout=PROBE_TREE_REAP_SECONDS)


if os.name == "nt":
    from ctypes import wintypes

    class _IoCounters(ctypes.Structure):
        _fields_ = [(field, ctypes.c_ulonglong) for field in (
            "ReadOperationCount",
            "WriteOperationCount",
            "OtherOperationCount",
            "ReadTransferCount",
            "WriteTransferCount",
            "OtherTransferCount",
        )]

    class _JobObjectBasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _JobObjectExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JobObjectBasicLimitInformation),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

    def _close_handle(handle) -> None:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle(wintypes.HANDLE(handle))

    def _new_kill_on_close_job():
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = (
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        )
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")
        information = _JobObjectExtendedLimitInformation()
        information.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
            job,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(information),
            ctypes.sizeof(information),
        ):
            error = ctypes.get_last_error()
            _close_handle(job)
            raise OSError(error, "SetInformationJobObject failed")
        return job

    def _assign_and_resume_windows_process(job, process) -> None:
        popen = process._transport.get_extra_info("subprocess")
        process_handle = getattr(popen, "_handle", None)
        if not process_handle:
            raise OSError("subprocess handle unavailable")
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        if not kernel32.AssignProcessToJobObject(job, process_handle):
            raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject failed")
        ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
        ntdll.NtResumeProcess.argtypes = (wintypes.HANDLE,)
        ntdll.NtResumeProcess.restype = ctypes.c_long
        if ntdll.NtResumeProcess(process_handle) != 0:
            raise OSError("NtResumeProcess failed")

    class _WindowsOwnedProbeTree(_OwnedProbeTree):
        def __init__(self, process, job):
            super().__init__(process)
            self._job = job

        async def terminate_and_reap(self) -> None:
            if self._job:
                job, self._job = self._job, None
                await asyncio.to_thread(_close_handle, job)
            await asyncio.wait_for(self.process.wait(), timeout=PROBE_TREE_REAP_SECONDS)

else:
    def _new_kill_on_close_job():
        raise OSError("Windows Job Objects are unavailable")

    def _assign_and_resume_windows_process(job, process) -> None:
        raise OSError("Windows Job Objects are unavailable")

    class _WindowsOwnedProbeTree(_OwnedProbeTree):
        def __init__(self, process, job):
            super().__init__(process)
            self._job = job

        async def terminate_and_reap(self) -> None:
            self._job = None
            await asyncio.wait_for(self.process.wait(), timeout=PROBE_TREE_REAP_SECONDS)


async def _start_owned_probe(spec: AuthoringAdapterSpec, *, cwd: Path, env: dict[str, str]) -> _OwnedProbeTree:
    kwargs = {
        "cwd": str(cwd),
        "env": env,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "limit": PROBE_OUTPUT_BYTES,
    }
    if os.name != "nt":
        process = await asyncio.create_subprocess_exec(
            spec.binary,
            *spec.version_probe_argv,
            start_new_session=True,
            **kwargs,
        )
        return _PosixOwnedProbeTree(process)

    job = _new_kill_on_close_job()
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            spec.binary,
            *spec.version_probe_argv,
            creationflags=CREATE_SUSPENDED,
            **kwargs,
        )
        _assign_and_resume_windows_process(job, process)
        return _WindowsOwnedProbeTree(process, job)
    except Exception:
        if process is not None and process.returncode is None:
            process.terminate()
            await process.wait()
        _close_handle(job)
        raise


async def _collect_probe_output(tree: _OwnedProbeTree) -> tuple[bytes, bytes, int | None] | None:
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
    report = _default_isolation_report(spec) if spec.kind == "custom" else None
    if spec.kind == "custom" and not custom_adapter_is_eligible(spec, report):
        return AuthoringAdapterAvailability(spec, True, False, probe.version, "isolation_unknown", report)
    return AuthoringAdapterAvailability(spec, True, True, probe.version, None, report)

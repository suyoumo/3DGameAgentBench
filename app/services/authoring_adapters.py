"""Registered authoring-adapter lookup and bounded version probes."""

import os
import subprocess
from dataclasses import dataclass

from app.config import AUTHORING_ADAPTER_SPECS, AuthoringAdapterSpec


@dataclass(frozen=True, slots=True)
class AuthoringAdapterProbe:
    available: bool
    version: str | None = None
    reason: str | None = None


def registered_authoring_adapters() -> tuple[AuthoringAdapterSpec, ...]:
    ids = [spec.id for spec in AUTHORING_ADAPTER_SPECS]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate authoring adapter ID")
    return AUTHORING_ADAPTER_SPECS


def get_authoring_adapter_spec(adapter_id: str) -> AuthoringAdapterSpec | None:
    return next((spec for spec in registered_authoring_adapters() if spec.id == adapter_id), None)


def probe_authoring_adapter(spec: AuthoringAdapterSpec) -> AuthoringAdapterProbe:
    """Return bounded public availability facts without surfacing process output."""
    try:
        completed = subprocess.run(
            [spec.binary, *spec.version_probe_argv],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
            cwd=None,
            env={"PATH": os.environ.get("PATH", "")},
        )
    except (OSError, subprocess.SubprocessError):
        return AuthoringAdapterProbe(available=False, reason="version_probe_failed")
    version = (completed.stdout or completed.stderr).strip().splitlines()
    if completed.returncode != 0 or not version:
        return AuthoringAdapterProbe(available=False, reason="version_probe_failed")
    return AuthoringAdapterProbe(available=True, version=version[0][:300])

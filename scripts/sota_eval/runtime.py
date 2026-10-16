"""Shared path configuration for the SOTA evaluation harness."""

from __future__ import annotations

import os
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent


def resolve_path(value: str | os.PathLike[str]) -> Path:
    return Path(value).expanduser().resolve()


REPO_ROOT = resolve_path(os.environ.get("SOTA_EVAL_REPO_ROOT", SCRIPT_DIR.parents[1]))
OUTPUT_ROOT = resolve_path(
    os.environ.get("SOTA_EVAL_OUTPUT_ROOT", REPO_ROOT / "OUTPUT_DATA" / "sota_eval")
)
REPORT_DIR = resolve_path(os.environ.get("SOTA_EVAL_REPORT_DIR", OUTPUT_ROOT / "reports"))
BACKUP_ROOT = (
    resolve_path(os.environ["SOTA_EVAL_BACKUP_DIR"])
    if os.environ.get("SOTA_EVAL_BACKUP_DIR")
    else None
)


def report_path(filename: str, environment_name: str) -> Path:
    configured = os.environ.get(environment_name)
    return resolve_path(configured) if configured else REPORT_DIR / filename


def require_directory(value: str | os.PathLike[str] | None, label: str) -> Path:
    if not value:
        raise SystemExit(
            f"{label} is required; pass the matching CLI option or environment variable"
        )
    path = resolve_path(value)
    if not path.is_dir():
        raise SystemExit(f"{label} is not a directory: {path}")
    return path

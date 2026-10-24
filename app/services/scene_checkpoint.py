"""Small checkpoint helpers shared without importing the scene harness."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path


class ContinuationRefused(ValueError):
    """Continuing would mix evidence from incompatible attempts or inputs."""


def file_sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


def write_json_atomic(path: Path, value) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)

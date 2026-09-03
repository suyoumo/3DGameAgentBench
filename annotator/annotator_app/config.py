from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _path_from_env(name: str, fallback: Path) -> Path:
    value = os.getenv(name)
    if not value:
        return fallback.resolve()
    return Path(value).expanduser().resolve()


@dataclass
class Settings:
    data_dir: Path = _path_from_env(
        "ANNOTATOR_DATA_DIR",
        _path_from_env("ARENA_DATA_DIR", PROJECT_ROOT / "data"),
    )
    server_host: str = os.getenv("ANNOTATOR_SERVER_HOST", "127.0.0.1")
    server_port: int = int(os.getenv("ANNOTATOR_SERVER_PORT", os.getenv("ARENA_SERVER_PORT", "8400")))
    preview_host: str = os.getenv("ANNOTATOR_PREVIEW_HOST", "127.0.0.1")
    preview_port: int = int(os.getenv("ANNOTATOR_PREVIEW_PORT", os.getenv("ARENA_PREVIEW_PORT", "8401")))
    preview_origin: str | None = os.getenv("ANNOTATOR_PREVIEW_ORIGIN") or None


settings = Settings()

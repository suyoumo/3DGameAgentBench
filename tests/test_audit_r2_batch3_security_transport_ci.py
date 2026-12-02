"""Regression tests for Round 2 Blind Audit Batch 3 (Security, Image Transport, Launchers & CI)."""
from __future__ import annotations

import asyncio
import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from PIL import Image
from starlette.testclient import TestClient

from app import main as app_main
from app.config import settings
from app.routers import eval_router
from app.services import deepseek_judge
from scripts import run_final_only_shards


# ---------------------------------------------------------------------------
# C-P0-1: serve_games forbids symlinks and re-validates directory index.html
# ---------------------------------------------------------------------------

def test_serve_games_rejects_symlink_and_symlinked_index(tmp_path, monkeypatch):
    games_root = tmp_path / "games"
    games_root.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("SECRET", encoding="utf-8")

    # Direct symlink file inside games/
    (games_root / "leak.html").symlink_to(outside)

    # Subdir whose index.html is a symlink outside games/
    sub = games_root / "subgame"
    sub.mkdir()
    (sub / "index.html").symlink_to(outside)

    monkeypatch.setattr(app_main, "__file__", str(tmp_path / "app" / "main.py"))

    resp1 = asyncio.run(app_main.serve_games("leak.html"))
    assert resp1.status_code == 403

    resp2 = asyncio.run(app_main.serve_games("subgame"))
    assert resp2.status_code == 403


# ---------------------------------------------------------------------------
# C-P0-2: Non-loopback client requests require ARENA_API_TOKEN even when
#         settings.server_host is default 127.0.0.1 (e.g. direct uvicorn --host 0.0.0.0)
# ---------------------------------------------------------------------------

def test_open_local_folder_blocks_non_loopback_client_ip(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "server_host", "127.0.0.1")
    fake_req = SimpleNamespace(client=SimpleNamespace(host="192.168.1.50"))
    with pytest.raises(HTTPException) as exc:
        eval_router._open_local_folder(tmp_path, request=fake_req)
    assert exc.value.status_code == 403


def test_preview_app_cors_is_not_wildcard_and_rejects_non_loopback_without_token(monkeypatch):
    # Non-loopback preview binds never use wildcard CORS; loopback keeps '*' for sandboxed Origin: null iframes.
    assert "*" not in app_main._preview_cors_origins_for_host("0.0.0.0")
    assert app_main._preview_cors_origins_for_host("127.0.0.1") == ["*"]

    monkeypatch.setattr(settings, "api_token", "")
    client = TestClient(app_main.preview_app, client=("10.0.0.5", 12345))
    resp = client.get("/games/nonexistent.html")
    assert resp.status_code == 403

    # /health stays accessible
    health = client.get("/health")
    assert health.status_code == 200


# ---------------------------------------------------------------------------
# C-P0-4: _encode_image_for_transport never silently converts PNG -> JPEG when reencode=False
# ---------------------------------------------------------------------------

def test_encode_image_for_transport_keeps_lossless_png_when_reencode_false(monkeypatch):
    # High-entropy random noise PNG: downscaling clearly reduces PNG bytes, and JPEG would be smaller
    import random
    rng = random.Random(42)
    raw_pixels = bytes(rng.getrandbits(8) for _ in range(400 * 300 * 3))
    img = Image.frombytes("RGB", (400, 300), raw_pixels)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw_png = buf.getvalue()

    deepseek_judge._TRANSPORT_IMAGE_CACHE.clear()

    # Downscale with reencode=False -> MUST remain image/png (lossless)
    wire, wire_mime, meta = deepseek_judge._encode_image_for_transport(
        raw_png, Path("shot.png"), 200, reencode=False
    )
    assert wire_mime == "image/png"
    assert meta.get("transport_resized") is True
    assert len(wire) < len(raw_png)

    # Width <= max_width with reencode=False -> MUST return original bytes untouched
    deepseek_judge._TRANSPORT_IMAGE_CACHE.clear()
    wire2, wire_mime2, meta2 = deepseek_judge._encode_image_for_transport(
        raw_png, Path("shot.png"), 800, reencode=False
    )
    assert wire2 == raw_png
    assert wire_mime2 == "image/png"
    assert meta2 == {}


# ---------------------------------------------------------------------------
# C-P1: run_final_only_shards report_path matches _safe_shard_id for dotted/non-ASCII names
# ---------------------------------------------------------------------------

def test_run_final_only_shards_report_path_matches_safe_shard_id(tmp_path):
    shard = tmp_path / "C5#R01.a1 测试"
    rp = run_final_only_shards.report_path(shard, provider="gpt-5.4")
    expected_id = run_final_only_shards._safe_shard_id(shard.name, "gpt-5.4")
    assert rp.name == f"{expected_id}.json"
    assert "." not in rp.stem

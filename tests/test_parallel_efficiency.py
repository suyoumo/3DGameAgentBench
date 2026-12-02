"""Tests for concurrent dual judging, bounded parallel lean atom recovery,
and optional VLM transport image downscaling.
"""
from __future__ import annotations

import asyncio
import io
import time
from pathlib import Path

from app.services import deepseek_judge
from app.services.lean_assertion import recovery, visual


def test_dual_judge_visual_runs_independent_slots_concurrently(tmp_path):
    shot = tmp_path / "frame.png"
    shot.write_bytes(b"png")
    active = {"now": 0, "peak": 0}

    async def slow_model_call(messages, harness_id, timeout, images=None):
        active["now"] += 1
        active["peak"] = max(active["peak"], active["now"])
        await asyncio.sleep(0.05)
        active["now"] -= 1
        return {"answer": "yes", "what_is_visible": "ok", "confidence": "high"}

    started = time.monotonic()
    res = asyncio.run(visual.dual_judge_visual(
        model_call=slow_model_call, harness_id="judge", timeout=30,
        images=[str(shot)], check="hud visible", repeats=2))
    elapsed = time.monotonic() - started
    assert res["status"] == "PASS"
    assert res["agreed"] is True
    assert active["peak"] == 2
    assert elapsed < 0.095


def test_run_atoms_bounded_respects_concurrency_and_preserves_order():
    active = {"now": 0, "peak": 0}

    async def worker(value: int) -> int:
        active["now"] += 1
        active["peak"] = max(active["peak"], active["now"])
        await asyncio.sleep(0.03 if value % 2 == 0 else 0.01)
        active["now"] -= 1
        return value * 10

    out = asyncio.run(recovery._run_atoms_bounded([1, 2, 3, 4, 5], worker, concurrency=2))
    assert out == [10, 20, 30, 40, 50]
    assert active["peak"] == 2


def test_encode_image_for_transport_downscales_only_when_enabled(tmp_path):
    import os
    from PIL import Image

    # Dense RGB bytes (like a real 3D WebGL frame) shrink sharply when resized 1280x720 -> 640x360.
    img = Image.frombytes("RGB", (1280, 720), os.urandom(1280 * 720 * 3))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw = buf.getvalue()
    p = tmp_path / "shot.png"
    p.write_bytes(raw)

    # Disabled (default=0): exact original bytes, no metadata.
    wire0, mime0, meta0 = deepseek_judge._encode_image_for_transport(raw, p, 0)
    assert wire0 == raw
    assert mime0 == "image/png"
    assert meta0 == {}

    # Enabled (640px): downscaled smaller wire bytes, provenance metadata recorded. Photographic
    # frames re-encode to JPEG because it is an order of magnitude smaller than PNG here.
    wire640, mime640, meta640 = deepseek_judge._encode_image_for_transport(raw, p, 640)
    assert mime640 == "image/jpeg"
    assert len(wire640) < len(raw)
    assert meta640["transport_resized"] is True
    assert meta640["transport_width"] == 640
    assert meta640["transport_height"] == 360
    assert meta640["original_bytes"] == len(raw)


def test_encode_image_for_transport_reencodes_without_resizing(tmp_path):
    import os
    from PIL import Image

    # Same-size re-encode: every pixel position survives, only the wire format shrinks.
    img = Image.frombytes("RGB", (1280, 720), os.urandom(1280 * 720 * 3))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw = buf.getvalue()
    p = tmp_path / "shot.png"
    p.write_bytes(raw)

    wire, mime, meta = deepseek_judge._encode_image_for_transport(raw, p, 0, reencode=True)
    assert mime == "image/jpeg"
    assert len(wire) < len(raw)
    assert meta.get("transport_reencoded") is True
    assert "transport_width" not in meta
    with Image.open(io.BytesIO(wire)) as decoded:
        assert decoded.size == (1280, 720)


def test_encode_image_for_transport_keeps_png_when_it_is_smaller(tmp_path):
    from PIL import Image

    # Flat UI-like capture: PNG wins over JPEG, so the wire mime must stay image/png.
    img = Image.new("RGB", (1280, 720), (12, 12, 12))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw = buf.getvalue()
    p = tmp_path / "flat.png"
    p.write_bytes(raw)

    wire, mime, meta = deepseek_judge._encode_image_for_transport(raw, p, 640)
    assert mime == "image/png"
    assert len(wire) < len(raw)
    assert meta["transport_resized"] is True

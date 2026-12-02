"""Regression tests for Blind Audit Batch 1 (Security, Image Transport/Provenance, Web UI, CI)."""
from __future__ import annotations

import asyncio
import importlib
import io
import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main as app_main
from app.config import settings
from app.services import deepseek_judge, evaluation_identity, judge_provenance


# ---------------------------------------------------------------------------
# P0-11: serve_sandbox / serve_screenshot / serve_judge_evidence traversal
# ---------------------------------------------------------------------------

def test_sandbox_and_evidence_routes_block_parent_segment_traversal(tmp_path, monkeypatch):
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    secret = tmp_path / "secret.json"
    secret.write_text('{"hidden": true}', encoding="utf-8")
    valid_dir = sandbox / "task1" / "run1"
    valid_dir.mkdir(parents=True)
    (valid_dir / "index.html").write_text("ok", encoding="utf-8")
    monkeypatch.setattr(settings, "sandbox_dir", sandbox)

    preview = TestClient(app_main.preview_app)
    ctrl = TestClient(app_main.app)

    # Normal sandbox read still works
    assert preview.get("/sandbox/task1/run1/index.html").status_code == 200

    # Percent-encoded '..' in task_id / run_id must be rejected (403), never escape sandbox_dir
    assert preview.get("/sandbox/%2e%2e/secret.json/x").status_code == 403
    assert preview.get("/sandbox/task1/%2e%2e/%2e%2e/secret.json").status_code == 403
    assert preview.get("/sandbox/%2e%2e/sandbox/task1/run1/index.html").status_code == 403
    assert ctrl.get("/screenshots/%2e%2e/secret.json").status_code == 403
    assert ctrl.get("/judge-evidence/%2e%2e/run1/secret.json").status_code == 403

    # Direct function call with '..' segments must also return 403
    resp = asyncio.run(app_main.serve_sandbox("..", "sandbox", "../secret.json"))
    assert resp.status_code == 403
    resp_ss = asyncio.run(app_main.serve_screenshot("..", "secret.json"))
    assert resp_ss.status_code == 403
    resp_ev = asyncio.run(app_main.serve_judge_evidence("..", "r1", "secret.json"))
    assert resp_ev.status_code == 403


# ---------------------------------------------------------------------------
# P0-12: Unauthenticated GET /folder?open=true & path escape
# ---------------------------------------------------------------------------

def test_folder_open_requires_post_auth_loopback_and_sandbox_containment(tmp_path, monkeypatch):
    sandbox = tmp_path / "sandbox"
    (sandbox / "t1" / "r1").mkdir(parents=True)
    monkeypatch.setattr(settings, "sandbox_dir", sandbox)
    monkeypatch.setattr(settings, "api_token", "secret-token")
    monkeypatch.setattr(settings, "server_host", "127.0.0.1")

    called: list[list[str]] = []
    monkeypatch.setattr(subprocess, "Popen", lambda argv, *a, **kw: called.append(list(argv)))

    client = TestClient(app_main.app)

    # GET ?open=true is rejected (405) and NEVER invokes Popen
    assert client.get("/api/eval/t1/folder?open=true").status_code == 405
    assert client.get("/api/eval/t1/runs/r1/folder?open=true").status_code == 405
    assert called == []

    # GET without open=true validates containment inside sandbox_dir
    assert client.get("/api/eval/t1/folder").status_code == 200
    assert client.get("/api/eval/%2e%2e/folder").status_code == 403
    assert client.get("/api/eval/t1/runs/%2e%2e/folder").status_code == 403

    # POST /folder/open requires API token
    assert client.post("/api/eval/t1/folder/open").status_code == 401
    assert client.post("/api/eval/t1/runs/r1/folder/open").status_code == 401
    assert called == []

    # Authenticated POST rejects path traversal
    headers = {"Authorization": "Bearer secret-token"}
    assert client.post("/api/eval/%2e%2e/folder/open", headers=headers).status_code == 403
    assert called == []

    # Authenticated POST on loopback succeeds for valid sandbox folder
    resp = client.post("/api/eval/t1/runs/r1/folder/open", headers=headers)
    assert resp.status_code == 200
    assert len(called) == 1 and called[0][0] == "open"

    # Non-loopback server_host refuses local folder open even with valid token
    called.clear()
    monkeypatch.setattr(settings, "server_host", "0.0.0.0")
    assert client.post("/api/eval/t1/runs/r1/folder/open", headers=headers).status_code == 403
    assert called == []


# ---------------------------------------------------------------------------
# C-P1-6: Direct uvicorn / lifespan bind security guard
# ---------------------------------------------------------------------------

def test_enforce_bind_security_blocks_non_loopback_control_and_preview_without_token(monkeypatch):
    monkeypatch.setattr(settings, "api_token", None)
    monkeypatch.setattr(settings, "server_host", "127.0.0.1")
    monkeypatch.setattr(settings, "preview_host", "127.0.0.1")
    monkeypatch.setattr(settings, "preview_server_enabled", True)
    app_main._enforce_bind_security()  # loopback ok

    monkeypatch.setattr(settings, "server_host", "0.0.0.0")
    with pytest.raises(RuntimeError, match="control API"):
        app_main._enforce_bind_security()

    monkeypatch.setattr(settings, "server_host", "127.0.0.1")
    monkeypatch.setattr(settings, "preview_host", "0.0.0.0")
    with pytest.raises(RuntimeError, match="preview server"):
        app_main._enforce_bind_security()

    monkeypatch.setattr(settings, "api_token", "tok")
    app_main._enforce_bind_security()  # token allows non-loopback


# ---------------------------------------------------------------------------
# P0-13: No image_* keys in outbound API JSON + JPEG provenance verification
# ---------------------------------------------------------------------------

def _make_sample_png(path: Path) -> None:
    from PIL import Image

    img = Image.new("RGB", (64, 64), (40, 120, 200))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    path.write_bytes(buf.getvalue())


def test_jpeg_reencode_excludes_internal_keys_from_outbound_payload_and_passes_provenance(tmp_path, monkeypatch):
    png = tmp_path / "shot.png"
    _make_sample_png(png)
    work = tmp_path / "work"
    work.mkdir()

    monkeypatch.setenv("JUDGE_API_KEY", "sk-test-key-12345")
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    monkeypatch.setenv("ARENA_JUDGE_STREAM", "0")
    monkeypatch.setenv("ARENA_JUDGE_IMAGE_JPEG_REENCODE", "true")
    monkeypatch.setenv("ARENA_JUDGE_IMAGE_JPEG_QUALITY", "82")
    monkeypatch.delenv("ARENA_JUDGE_IMAGE_JPEG", raising=False)
    monkeypatch.delenv("ARENA_JUDGE_IMAGE_MAX_WIDTH", raising=False)
    monkeypatch.setattr(settings, "judge_image_max_width", 0)
    monkeypatch.setattr(settings, "judge_image_jpeg_reencode", False)

    captured_payloads: list[dict] = []

    class _FakeResp:
        headers = {"Content-Type": "application/json"}
        status = 200

        def __init__(self, raw: bytes):
            self._raw = raw

        def read(self):
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=None):
        captured_payloads.append(json.loads(req.data.decode("utf-8")))
        wire = json.dumps({
            "id": "chatcmpl-test-1",
            "model": "step-5-preview",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": '{"ok": true}'}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }).encode("utf-8")
        return _FakeResp(wire)

    monkeypatch.setattr(deepseek_judge.urllib.request, "urlopen", fake_urlopen)

    parsed = deepseek_judge.invoke_deepseek_json(
        work,
        "judge prompt",
        "j1",
        "step-5-preview",
        60,
        [png],
    )
    assert parsed == {"ok": True}
    assert len(captured_payloads) == 1
    sent = captured_payloads[0]
    assert "image_max_width" not in sent
    assert "image_jpeg_reencode" not in sent
    assert "image_jpeg_quality" not in sent

    inv_dirs = list((work / "invocations").iterdir())
    assert len(inv_dirs) == 1
    verified = judge_provenance.verify_invocation(inv_dirs[0], require_completed=True)
    assert verified["process"]["images"][0].get("transport_reencoded") is True
    assert verified["process"]["image_transport"] == {
        "image_jpeg_reencode": True,
        "image_jpeg_quality": 82,
    }


def test_env_alias_arena_judge_image_jpeg_and_reencode_both_work(monkeypatch):
    monkeypatch.setattr(settings, "judge_image_jpeg_reencode", False)
    monkeypatch.setattr(settings, "judge_image_max_width", 0)
    monkeypatch.delenv("ARENA_JUDGE_IMAGE_JPEG", raising=False)
    monkeypatch.delenv("ARENA_JUDGE_IMAGE_JPEG_REENCODE", raising=False)
    monkeypatch.delenv("ARENA_JUDGE_IMAGE_MAX_WIDTH", raising=False)
    assert deepseek_judge.image_transport_parameters() == {}

    monkeypatch.setenv("ARENA_JUDGE_IMAGE_JPEG", "1")
    assert deepseek_judge.image_transport_parameters()["image_jpeg_reencode"] is True

    monkeypatch.delenv("ARENA_JUDGE_IMAGE_JPEG", raising=False)
    monkeypatch.setenv("ARENA_JUDGE_IMAGE_JPEG_REENCODE", "true")
    assert deepseek_judge.image_transport_parameters()["image_jpeg_reencode"] is True


# ---------------------------------------------------------------------------
# P0-14: app/static/app.js has no removed legacy-opt-in DOM references
# ---------------------------------------------------------------------------

def test_frontend_app_js_has_no_removed_legacy_opt_in_references():
    root = Path(__file__).resolve().parents[1]
    app_js = (root / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert "suite-legacy-opt-in" not in app_js
    assert "eval-legacy-opt-in" not in app_js
    assert "/folder?open=true" not in app_js
    assert "/folder/open" in app_js


# ---------------------------------------------------------------------------
# P0-15: scripts/run_archive_tasks.py imports cleanly and hashes archive_infra
# ---------------------------------------------------------------------------

def test_run_archive_tasks_imports_and_computes_protocol_sha256():
    mod = importlib.import_module("scripts.run_archive_tasks")
    digest = mod.protocol_sha256()
    assert isinstance(digest, str) and len(digest) == 64
    assert mod.classify_infra("ModelStreamIdleTimeoutError happened")[0] == "stream_idle"
    assert "DOES NOT RUN" in mod.crash_report({"reason": "canvas blank", "errors": ["TypeError"]})

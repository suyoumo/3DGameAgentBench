"""Regression tests for Blind Audit Batch 4 (Release Provenance, SSE Streams, Launcher, Trimmed Packages & Retries)."""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from app.services import judge_provenance, model_call_retry, release_artifacts, terra_judge
from probe_longhorizon import det_runner
from scripts import (
    hardbench_results,
    launch_eval_from_pack as launcher,
    run_final_only_shards as shard_driver,
    run_folder_trajectory,
)


def _png_bytes(color: tuple[int, int, int], size: tuple[int, int] = (32, 32)) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# P0-5 & C-P2-5: SSE envelope preserves provider id, handles EOF [DONE] & empty finish_reason
# ---------------------------------------------------------------------------

def test_sse_envelopes_preserve_id_and_handle_eof_done_and_empty_finish_reason():
    # OpenAI stream: intermediate empty finish_reason="", EOF without trailing newline after [DONE]
    raw_openai = (
        b'data: {"id":"chatcmpl-999","model":"gpt-test","choices":[{"index":0,"delta":{"content":"{\\"ok\\":"},"finish_reason":""}]}\n\n'
        b'data: {"id":"chatcmpl-999","model":"gpt-test","choices":[{"index":0,"delta":{"content":"true}"},"finish_reason":"stop"}],"usage":{"total_tokens":5}}\n\n'
        b'data: [DONE]'
    )
    env = judge_provenance.openai_stream_envelope(raw_openai)
    assert env["id"] == "chatcmpl-999"
    assert env["model"] == "gpt-test"
    assert env["choices"][0]["message"]["content"] == '{"ok":true}'
    assert env["choices"][0]["finish_reason"] == "stop"

    # Anthropic Messages stream preserves message_start.message.id
    raw_anth = (
        b'event: message_start\n'
        b'data: {"type":"message_start","message":{"id":"msg_abc123","model":"claude-test","usage":{"input_tokens":10}}}\n\n'
        b'event: content_block_start\n'
        b'data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n'
        b'event: content_block_delta\n'
        b'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"{\\"ok\\":true}"}}\n\n'
        b'event: message_delta\n'
        b'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":3}}\n\n'
        b'event: message_stop\n'
        b'data: {"type":"message_stop"}\n\n'
    )
    env_a = judge_provenance.anthropic_stream_envelope(raw_anth)
    assert env_a["id"] == "msg_abc123"
    assert env_a["model"] == "claude-test"
    assert env_a["stop_reason"] == "end_turn"


def test_transformed_wire_image_verification_blocks_substituted_fake_image(tmp_path):
    import base64

    shots = tmp_path / "screenshots"
    shots.mkdir()
    real_png = _png_bytes((10, 20, 30))
    fake_png = _png_bytes((240, 230, 220))
    (shots / "shot1.png").write_bytes(real_png)

    process_fake = {
        "images": [{
            "index": 0,
            "name": "shot1.png",
            "path": str(shots / "shot1.png"),
            "mime": "image/png",
            "sha256": hashlib.sha256(real_png).hexdigest(),
            "transport_resized": True,
            "transport_sha256": hashlib.sha256(fake_png).hexdigest(),
        }]
    }
    verified_fake = {
        "api_request": {
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(fake_png).decode()}}
            ]}]
        }
    }
    with pytest.raises(release_artifacts.ArtifactError, match="visually diverges"):
        release_artifacts._verify_transformed_wire_images(tmp_path, verified_fake, process_fake)

    # Genuine resized version of the SAME image passes
    resized_real = _png_bytes((10, 20, 30), size=(16, 16))
    process_ok = {
        "images": [{
            "index": 0,
            "name": "shot1.png",
            "path": str(shots / "shot1.png"),
            "mime": "image/png",
            "sha256": hashlib.sha256(real_png).hexdigest(),
            "transport_resized": True,
            "transport_sha256": hashlib.sha256(resized_real).hexdigest(),
        }]
    }
    verified_ok = {
        "api_request": {
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(resized_real).decode()}}
            ]}]
        }
    }
    release_artifacts._verify_transformed_wire_images(tmp_path, verified_ok, process_ok)


# ---------------------------------------------------------------------------
# C-P1-1: Dotted provider_tag sanitized so run_folder_trajectory --id accepts it
# ---------------------------------------------------------------------------

def test_derive_provider_tag_replaces_dots_for_valid_trajectory_id():
    tag = launcher._derive_provider_tag(
        None, "codex", "deepseek-api+MiniMax-M3.1-Flash", "codex+gpt-6.1-terra@xhigh"
    )
    assert "." not in tag
    assert tag == "deepseek-api_MiniMax-M3_1-Flash"
    explicit = launcher._derive_provider_tag("kimi.k3.1", "kimi", "h", "h")
    assert "." not in explicit


# ---------------------------------------------------------------------------
# C-P1-2: Direct Kimi harness uses Kimi identity, not default Terra
# ---------------------------------------------------------------------------

def test_direct_judge_configured_respects_kimi_harness(monkeypatch):
    monkeypatch.setenv("JUDGE_BASE_URL", "https://api.kimi.com/coding/v1")
    monkeypatch.setenv("JUDGE_API_KEY", "sk-kimi-test")
    ident = terra_judge.DirectJudge.configured(terra_judge.KIMI_HARNESS).identity
    assert ident["model"] == terra_judge.KIMI_MODEL
    assert ident["request_parameters"]["stream"] is True


# ---------------------------------------------------------------------------
# C-P1-3: _review_cache_key distinguishes ARENA_CODEX_BASE_URL
# ---------------------------------------------------------------------------

def test_review_cache_key_distinguishes_arena_codex_base_url(monkeypatch):
    monkeypatch.setenv("ARENA_CODEX_BASE_URL", "https://gateway-a.example/v1")
    k1 = run_folder_trajectory._review_cache_key(
        {"a": 1}, {"r": 1}, [{"id": "c1"}], "codex+gpt-6.1-terra@xhigh"
    )
    monkeypatch.setenv("ARENA_CODEX_BASE_URL", "https://gateway-b.example/v1")
    k2 = run_folder_trajectory._review_cache_key(
        {"a": 1}, {"r": 1}, [{"id": "c1"}], "codex+gpt-6.1-terra@xhigh"
    )
    assert k1 != k2


# ---------------------------------------------------------------------------
# C-P1-4: Quota-exhausted shard unlinks unmeasurable report so resume retries
# ---------------------------------------------------------------------------

def test_quota_marker_unlinks_unmeasurable_shard_report(tmp_path, monkeypatch):
    shard = tmp_path / "T001" / "modelA" / "parent_shards" / "parent_shard_C1"
    prep = shard / "prepared"
    prep.mkdir(parents=True)
    (prep / "trajectory.json").write_text(json.dumps({"rounds": [{"checkpoint": 1}]}), encoding="utf-8")
    rep_dir = shard / "report_p1"
    rep_dir.mkdir(parents=True)
    rep_file = rep_dir / "parent_shard_C1_p1.json"
    rep_file.write_text(
        json.dumps({"rounds": [{"run": {"status": "unmeasurable", "error": "quota exceeded"}}]}),
        encoding="utf-8",
    )

    class _FakeProc:
        returncode = 1

    monkeypatch.setattr(shard_driver.STOP, "clear", shard_driver.STOP.clear)
    shard_driver.STOP.clear()
    monkeypatch.setattr(shard_driver.subprocess, "run", lambda *a, **k: _FakeProc())
    res = shard_driver.run(shard, "http://127.0.0.1:8400", tmp_path / "logs", provider="p1")
    assert shard_driver.STOP.is_set()
    assert not rep_file.exists()
    assert res["status"] is None
    shard_driver.STOP.clear()


# ---------------------------------------------------------------------------
# C-P1-5: Trimmed authoring package rejects symlinked manifest files & unlisted game files
# ---------------------------------------------------------------------------

def test_trimmed_authoring_package_rejects_symlinks_and_unlisted_files(tmp_path):
    from test_final_round_only_trimmed import _build_trimmed_authoring_submission

    pkg = _build_trimmed_authoring_submission(tmp_path / "pkg", rounds=2)
    game_dir = pkg / "builds" / "001-codex-test-model" / "checkpoints" / "cp2" / "game"
    app_js = game_dir / "app.js"

    # Baseline clean trimmed package passes
    res = hardbench_results._trimmed_authoring_package_binding(pkg)
    assert res is not None
    _receipt, _build_dir, entries_map, _prompts = res
    assert set(entries_map[2][1]) == {"index.html", "app.js"}

    # Adding unlisted file must fail
    injected = game_dir / "injected.js"
    injected.write_text("evil();", encoding="utf-8")
    with pytest.raises(ValueError, match="unlisted final game files"):
        hardbench_results._trimmed_authoring_package_binding(pkg)
    injected.unlink()

    # Replacing manifest-listed app.js with symlink must fail
    outside = tmp_path / "outside.js"
    outside.write_text("console.log('ready');", encoding="utf-8")
    app_js.unlink()
    app_js.symlink_to(outside)
    with pytest.raises(ValueError, match="must not be a symlink"):
        hardbench_results._trimmed_authoring_package_binding(pkg)


# ---------------------------------------------------------------------------
# C-P2-1 / C-P2-2 / C-P2-3: prep_identity hashes prompt/rubric, model_call_retry
# coerces raw HTTPError, det_runner URL-decodes paths
# ---------------------------------------------------------------------------

def test_prep_identity_hashes_round_docs_and_retry_coerces_http_error_and_det_runner_unquotes(tmp_path):
    # C-P2-1
    task_dir = tmp_path / "T001"
    task_dir.mkdir()
    prompt_md = task_dir / "prompt.md"
    rubric_md = task_dir / "rubric.md"
    prompt_md.write_text("v1 prompt", encoding="utf-8")
    rubric_md.write_text("v1 rubric", encoding="utf-8")
    spec_json = task_dir / "spec.json"
    spec_json.write_text(json.dumps({"rounds": [{"prompt_path": "prompt.md", "rubric_path": "rubric.md"}]}), encoding="utf-8")
    entry = launcher.TaskSpecEntry(
        task_id="T001", title="Demo", rounds=1, package_dir=tmp_path,
        task_dir=task_dir, spec_json=spec_json, package_index=None,
        projection_file=None, aliases=("T001",),
    )
    id1 = launcher._compute_prep_identity(
        entry, [], harness="h", resolved_policy=None, only_parents=None,
        record_video=False, final_only_submission=True, evaluator_sha256=None,
    )["identity_sha256"]
    prompt_md.write_text("v2 edited prompt", encoding="utf-8")
    id2 = launcher._compute_prep_identity(
        entry, [], harness="h", resolved_policy=None, only_parents=None,
        record_video=False, final_only_submission=True, evaluator_sha256=None,
    )["identity_sha256"]
    assert id1 != id2

    # C-P2-2
    err429 = urllib.error.HTTPError("https://api.example/v1", 429, "Too Many Requests", {}, None)
    assert model_call_retry.transient_kind(err429) == "rate_limit"
    assert model_call_retry.retry_delay(err429, 0) is not None

    # C-P2-3
    srv_dir = tmp_path / "srv"
    srv_dir.mkdir()
    (srv_dir / "my asset.txt").write_text("hello world", encoding="utf-8")
    server, port = det_runner.serve_dir(srv_dir)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/my%20asset.txt", timeout=5) as resp:
            assert resp.status == 200
            assert resp.read() == b"hello world"
    finally:
        det_runner.stop(server)

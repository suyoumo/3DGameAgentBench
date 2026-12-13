from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
import sys
import urllib.error
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
RELEASE_DIR = REPO_ROOT / "scripts" / "hardbench_release"
MONITOR_DIR = RELEASE_DIR / "eval_monitor"
for _p in (str(REPO_ROOT), str(RELEASE_DIR), str(MONITOR_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import key_pool_router as kpr  # noqa: E402
import run_multi_models_4ch_v31 as R  # noqa: E402
import server as M  # noqa: E402


def test_discover_channels_and_error_classification() -> None:
    env = {
        "CH2_API_KEY": "k2", "CH2_BASE_URL": "https://u2", "CH2_MODEL": "m2",
        "CH1_API_KEY": "k1", "CH1_BASE_URL": "https://u1", "CH1_MODEL": "m1",
        "CH3_API_KEY": "k3",  # missing BASE_URL & MODEL
    }
    assert kpr.discover_channels(env) == ["CH1", "CH2"]
    assert kpr.classify_api_error("HTTP 429: You've reached your 5-hour usage limit") == "quota"
    assert kpr.classify_api_error("HTTP 402: insufficient balance") == "quota"
    assert kpr.classify_api_error("HTTP 401: invalid_api_key") == "fatal"
    assert kpr.classify_api_error("HTTP 429: code 1302 rate limit") == "rate"
    assert kpr.classify_api_error("TimeoutError: read timed out") == "transient"


def test_key_pool_router_quota_failover_and_telemetry(tmp_path: Path) -> None:
    env = {
        "CH1_API_KEY": "k1", "CH1_BASE_URL": "https://u1", "CH1_MODEL": "kimi-for-coding", "CH1_API_CONC": "2", "CH1_RPM": "60",
        "CH2_API_KEY": "k2", "CH2_BASE_URL": "https://u2", "CH2_MODEL": "MiniMax-M4", "CH2_API_CONC": "2", "CH2_RPM": "60",
    }
    calls: list[str] = []

    def _factory(*, base_url, api_key, model, api_concurrency, max_rpm):
        async def _call(*args, **kwargs):
            calls.append(model)
            if model == "kimi-for-coding":
                raise RuntimeError("HTTP 429: You've reached your 5-hour usage limit")
            return {"ok": True, "served_by": model}, {}
        return _call

    telem_file = tmp_path / "live_channel_stats.json"
    router = kpr.KeyPoolRouter(
        env,
        ["CH1", "CH2"],
        {"CH1": "active", "CH2": "active"},
        telemetry_file=telem_file,
        quota_cooldown_s=600.0,
        caller_factory=_factory,
    )
    res, _ = asyncio.run(router.call_llm("sys", "usr"))
    assert res["served_by"] == "MiniMax-M4"
    assert calls == ["kimi-for-coding", "MiniMax-M4"]
    assert router.channels["CH1"]["status"] == "cooldown_quota"
    assert router.channels["CH1"]["failover_out"] == 1
    assert router.channels["CH2"]["ok_api_calls"] == 1

    router.flush(force=True)
    snap = json.loads(telem_file.read_text(encoding="utf-8"))
    assert snap["channels"]["CH1"]["status"] == "cooldown_quota"
    assert snap["channels"]["CH2"]["peak_in_flight_api"] >= 1


def test_key_pool_router_rate_cooldown_auto_recovers() -> None:
    env = {
        "CH1_API_KEY": "k1", "CH1_BASE_URL": "https://u1", "CH1_MODEL": "GLM-5.3-FlashX", "CH1_API_CONC": "1", "CH1_RPM": "60",
    }
    attempts = {"n": 0}

    def _factory(*, base_url, api_key, model, api_concurrency, max_rpm):
        async def _call(*args, **kwargs):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("HTTP 429: code 1302 rate limit")
            return {"ok": True}, {}
        return _call

    router = kpr.KeyPoolRouter(env, ["CH1"], {"CH1": "active"}, rate_cooldown_s=0.05, caller_factory=_factory)
    res, _ = asyncio.run(router.call_llm("sys", "usr"))
    assert res == {"ok": True}
    assert attempts["n"] == 2
    assert router.channels["CH1"]["status"] == "active"


def test_preflight_drops_quota_exhausted_429() -> None:
    env = {
        "CH1_BASE_URL": "https://u1", "CH1_API_KEY": "k1", "CH1_MODEL": "kimi-for-coding",
        "CH2_BASE_URL": "https://u2", "CH2_API_KEY": "k2", "CH2_MODEL": "MiniMax-M4",
    }

    class _OkResp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def _fake_urlopen(req, timeout=0):
        if "u1" in req.full_url:
            raise urllib.error.HTTPError(
                req.full_url, 429, "Too Many Requests", {},
                io.BytesIO(b'{"error":{"message":"You have reached your 5-hour usage limit"}}'),
            )
        return _OkResp()

    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        healthy = R.preflight_filter_channels(env, [("CH1", 10, 90.0, 2, 1), ("CH2", 10, 120.0, 2, 1)])
    assert [c[0] for c in healthy] == ["CH2"]


def test_monitor_telemetry_endpoint_and_jobs_backward_compat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out_dir = tmp_path / "out"
    mon_dir = out_dir / "eval_monitor"
    logs_dir = out_dir / "_logs"
    state_dir = mon_dir / "_monitor_state"
    mon_dir.mkdir(parents=True)
    logs_dir.mkdir(parents=True)
    state_dir.mkdir(parents=True)

    monkeypatch.setattr(M, "OUT_12M", out_dir)
    monkeypatch.setattr(M, "MONITOR_DIR", mon_dir)
    monkeypatch.setattr(M, "LOGS_DIR", logs_dir)
    monkeypatch.setattr(M, "STATE_DIR", state_dir)
    monkeypatch.setattr(M, "CONC_FILE", mon_dir / "concurrency_config.json")
    monkeypatch.setattr(M, "TELEMETRY_FILE", mon_dir / "live_channel_stats.json")
    monkeypatch.setattr(M, "ENV_FILE", tmp_path / "missing.env")

    client = TestClient(M.app)
    # Absent telemetry file -> returns empty dict cleanly (backward compatible)
    r0 = client.get("/api/channels/telemetry")
    assert r0.status_code == 200
    assert r0.json()["telemetry"] == {}

    # Present telemetry file -> exposed in both /api/channels/telemetry and /api/jobs
    (mon_dir / "live_channel_stats.json").write_text(
        json.dumps({"phase": "stage1", "channels": {"CH1": {"in_flight_api": 4, "configured_api_conc": 10}}}),
        encoding="utf-8",
    )
    r1 = client.get("/api/channels/telemetry")
    assert r1.status_code == 200
    assert r1.json()["telemetry"]["channels"]["CH1"]["in_flight_api"] == 4

    r2 = client.get("/api/jobs")
    assert r2.status_code == 200
    assert r2.json()["live_channel_telemetry"]["channels"]["CH1"]["in_flight_api"] == 4

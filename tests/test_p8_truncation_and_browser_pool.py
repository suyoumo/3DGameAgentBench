"""Regression tests for P8-1 (truncation effort stepdown) and P8-2 (shared lean browser pool)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import deepseek_judge
from app.services.judge_provenance import verify_invocation
from app.services.lean_assertion.agent_loop import LeanBrowserPool
from app.services.lean_assertion.recovery import recover_state_agent
from app.services.scoring import JudgeUnmeasurable


# ---------------------------------------------------------------------------
# P8-1: External reasoning-model truncation effort stepdown
# ---------------------------------------------------------------------------


def test_stepdown_reasoning_effort_ladder():
    assert deepseek_judge.stepdown_reasoning_effort("max") == "xhigh"
    assert deepseek_judge.stepdown_reasoning_effort("xhigh") == "high"
    assert deepseek_judge.stepdown_reasoning_effort("high") == "medium"
    assert deepseek_judge.stepdown_reasoning_effort("medium") == "low"
    assert deepseek_judge.stepdown_reasoning_effort("low") is None
    assert deepseek_judge.stepdown_reasoning_effort("disabled") is None
    assert deepseek_judge.stepdown_reasoning_effort("not_applicable") is None
    assert deepseek_judge.stepdown_reasoning_effort("not_applicable", default_when_unset="medium") == "medium"
    assert deepseek_judge.stepdown_reasoning_effort(None, default_when_unset="medium") == "medium"


class _FakeHTTPResponse:
    def __init__(self, body: dict, status: int = 200):
        self._raw = json.dumps(body).encode("utf-8")
        self.status = status
        self.headers = {"content-type": "application/json"}

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_openai_reasoning_model_truncation_steps_down_once_and_preserves_provenance(tmp_path, monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", "test-secret-key")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://api.stepfun.com/step_plan/v1")
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    monkeypatch.setenv("ARENA_TRUNCATION_EFFORT_STEPDOWN", "true")

    seen_payloads: list[dict] = []

    def fake_urlopen(req, timeout=None):
        payload = json.loads(req.data.decode("utf-8"))
        seen_payloads.append(payload)
        if len(seen_payloads) == 1:
            return _FakeHTTPResponse({
                "model": "step-5-preview",
                "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                "usage": {"completion_tokens": 64000},
            })
        return _FakeHTTPResponse({
            "model": "step-5-preview",
            "choices": [{"message": {"content": '{"status":"PASS"}'}, "finish_reason": "stop"}],
            "usage": {"completion_tokens": 1200},
        })

    monkeypatch.setattr(deepseek_judge.urllib.request, "urlopen", fake_urlopen)

    result = deepseek_judge.invoke_deepseek_json(
        tmp_path, "evaluate this scene", "plan", "step-5-preview", 30, [],
    )
    assert result == {"status": "PASS"}
    assert len(seen_payloads) == 2
    assert seen_payloads[0]["reasoning_effort"] == "high"
    assert seen_payloads[1]["reasoning_effort"] == "medium"

    # Both invocations exist separately; the returned one must pass strict provenance verification.
    inv_dirs = sorted((tmp_path / "invocations").iterdir())
    assert len(inv_dirs) == 2
    verify_invocation(tmp_path / result.invocation_path)
    proc = json.loads((tmp_path / result.invocation_path / "process.json").read_text())
    assert proc["status"] == "completed"
    assert proc["reasoning_effort"] == "medium"


def test_openai_reasoning_model_unset_effort_does_not_inject_reasoning_effort(tmp_path, monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", "test-secret-key")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://api.stepfun.com/step_plan/v1")
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    monkeypatch.delenv("JUDGE_REASONING_EFFORT", raising=False)
    monkeypatch.setenv("ARENA_TRUNCATION_EFFORT_STEPDOWN", "true")

    seen_payloads: list[dict] = []

    def fake_urlopen(req, timeout=None):
        payload = json.loads(req.data.decode("utf-8"))
        seen_payloads.append(payload)
        return _FakeHTTPResponse({
            "model": "step-5-preview",
            "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
        })

    monkeypatch.setattr(deepseek_judge.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(JudgeUnmeasurable) as exc:
        deepseek_judge.invoke_deepseek_json(
            tmp_path, "evaluate this scene", "review", "step-5-preview", 30, [],
        )
    assert exc.value.kind == "truncated"
    assert len(seen_payloads) == 1
    assert "reasoning_effort" not in seen_payloads[0]


def test_anthropic_reasoning_model_truncation_steps_down_effort_once(tmp_path, monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", "test-secret-key")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://api.minimaxi.com/anthropic")
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "anthropic")
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "max")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    monkeypatch.setenv("ARENA_TRUNCATION_EFFORT_STEPDOWN", "true")

    seen_payloads: list[dict] = []

    def fake_urlopen(req, timeout=None):
        payload = json.loads(req.data.decode("utf-8"))
        seen_payloads.append(payload)
        if len(seen_payloads) == 1:
            return _FakeHTTPResponse({
                "type": "message",
                "role": "assistant",
                "model": "MiniMax-M3.1-Flash",
                "content": [{"type": "thinking", "thinking": "..."}],
                "stop_reason": "max_tokens",
            })
        return _FakeHTTPResponse({
            "type": "message",
            "role": "assistant",
            "model": "MiniMax-M3.1-Flash",
            "content": [{"type": "text", "text": '{"verdict":"FAIL"}'}],
            "stop_reason": "end_turn",
        })

    monkeypatch.setattr(deepseek_judge.urllib.request, "urlopen", fake_urlopen)

    result = deepseek_judge.invoke_deepseek_json(
        tmp_path, "judge", "visual", "MiniMax-M3.1-Flash", 30, [],
    )
    assert result == {"verdict": "FAIL"}
    assert seen_payloads[0]["output_config"]["effort"] == "max"
    assert seen_payloads[1]["output_config"]["effort"] == "xhigh"


def test_truncation_stepdown_caps_at_one_retry_and_respects_disable_flag(tmp_path, monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", "test-secret-key")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://api.stepfun.com/step_plan/v1")
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")

    calls = 0

    def always_truncated(req, timeout=None):
        nonlocal calls
        calls += 1
        return _FakeHTTPResponse({
            "model": "step-5-preview",
            "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
        })

    monkeypatch.setattr(deepseek_judge.urllib.request, "urlopen", always_truncated)

    # Enabled: tries high, then medium, then raises truncated (no infinite recursion)
    monkeypatch.setenv("ARENA_TRUNCATION_EFFORT_STEPDOWN", "true")
    with pytest.raises(JudgeUnmeasurable) as exc:
        deepseek_judge.invoke_deepseek_json(tmp_path / "a", "p", "n", "step-5-preview", 30, [])
    assert exc.value.kind == "truncated"
    assert calls == 2

    # Disabled: fails immediately on first truncation
    calls = 0
    monkeypatch.setenv("ARENA_TRUNCATION_EFFORT_STEPDOWN", "false")
    with pytest.raises(JudgeUnmeasurable) as exc2:
        deepseek_judge.invoke_deepseek_json(tmp_path / "b", "p", "n", "step-5-preview", 30, [])
    assert exc2.value.kind == "truncated"
    assert calls == 1


# ---------------------------------------------------------------------------
# P8-2: Shared LeanBrowserPool with self-healing reconnect
# ---------------------------------------------------------------------------


class _FakeContext:
    def __init__(self, browser_id: int, ctx_id: int):
        self.browser_id = browser_id
        self.ctx_id = ctx_id
        self.closed = False

    async def close(self):
        self.closed = True


class _FakeBrowser:
    def __init__(self, browser_id: int, *, fail_first_new_context: bool = False):
        self.browser_id = browser_id
        self._connected = True
        self._fail_first = fail_first_new_context
        self._ctx_seq = 0
        self.contexts: list[_FakeContext] = []
        self.closed = False

    def is_connected(self) -> bool:
        return self._connected

    async def new_context(self, viewport=None):
        if self._fail_first:
            self._fail_first = False
            self._connected = False
            raise RuntimeError("Target page, context or browser has been closed")
        self._ctx_seq += 1
        ctx = _FakeContext(self.browser_id, self._ctx_seq)
        self.contexts.append(ctx)
        return ctx

    async def close(self):
        self.closed = True
        self._connected = False


class _FakeServer:
    def __init__(self):
        self.shutdown_calls = 0
        self.close_calls = 0

    def shutdown(self):
        self.shutdown_calls += 1

    def server_close(self):
        self.close_calls += 1


def _make_fake_pool_deps(*, fail_browser_1_new_context: bool = False):
    browsers: list[_FakeBrowser] = []
    servers: list[_FakeServer] = []

    class _FakeChromium:
        async def launch(self, headless=True, args=None):
            b = _FakeBrowser(
                len(browsers) + 1,
                fail_first_new_context=(fail_browser_1_new_context and len(browsers) == 0),
            )
            browsers.append(b)
            return b

    class _FakePWCM:
        async def __aenter__(self):
            return SimpleNamespace(chromium=_FakeChromium())

        async def __aexit__(self, exc_type, exc, tb):
            return False

    def fake_serve(entry_path: Path):
        srv = _FakeServer()
        servers.append(srv)
        return srv, "http://127.0.0.1:45678/index.html"

    return browsers, servers, (lambda: _FakePWCM()), fake_serve


def test_lean_browser_pool_lazy_and_reuses_single_browser_and_server(tmp_path):
    entry = tmp_path / "index.html"
    entry.write_text("<html></html>")
    browsers, servers, pw_factory, serve_fn = _make_fake_pool_deps()

    async def _run():
        # Lazy: entering and exiting without acquiring contexts launches nothing
        async with LeanBrowserPool(entry, playwright_factory=pw_factory, serve_fn=serve_fn) as idle_pool:
            assert idle_pool.launch_count == 0
        assert len(browsers) == 0
        assert len(servers) == 0

        # Active: 3 contexts share 1 browser + 1 HTTP server, each context isolated & closed
        seen_ctx: list[_FakeContext] = []
        async with LeanBrowserPool(entry, playwright_factory=pw_factory, serve_fn=serve_fn) as pool:
            for _ in range(3):
                async with pool.new_context() as (ctx, url):
                    assert url == "http://127.0.0.1:45678/index.html"
                    seen_ctx.append(ctx)
            assert pool.launch_count == 1
        assert len(browsers) == 1
        assert len(servers) == 1
        assert all(c.closed for c in seen_ctx)
        assert len({c.ctx_id for c in seen_ctx}) == 3
        assert browsers[0].closed
        assert servers[0].shutdown_calls == 1
        assert servers[0].close_calls == 1

    asyncio.run(_run())


def test_lean_browser_pool_self_heals_on_disconnect_and_crash(tmp_path):
    entry = tmp_path / "index.html"
    entry.write_text("<html></html>")
    browsers, servers, pw_factory, serve_fn = _make_fake_pool_deps(fail_browser_1_new_context=True)

    async def _run():
        async with LeanBrowserPool(entry, playwright_factory=pw_factory, serve_fn=serve_fn) as pool:
            # First new_context fails on browser #1 -> pool auto-relaunches browser #2
            async with pool.new_context() as (ctx1, _url):
                assert ctx1.browser_id == 2
            assert pool.launch_count == 2

            # Simulate browser #2 disconnecting between atoms -> pool detects is_connected()==False
            browsers[-1]._connected = False
            async with pool.new_context() as (ctx2, _url):
                assert ctx2.browser_id == 3
            assert pool.launch_count == 3
            # Server stayed shared the entire time
            assert len(servers) == 1

    asyncio.run(_run())


def test_recover_state_agent_passes_shared_browser_pool_to_all_atoms(tmp_path, monkeypatch):
    seen_pools = []

    async def fake_run_agent(**kwargs):
        seen_pools.append(kwargs.get("browser_pool"))
        return {
            "status": "UNKNOWN",
            "claim": "mocked",
            "cites": [],
            "substantiated": False,
            "mechanized": False,
            "turns": 1,
            "ledger": {"entries": []},
        }

    monkeypatch.setattr("app.services.lean_assertion.agent_loop.run_agent", fake_run_agent)
    spec = {
        "detailed_rubrics": {
            "rubrics": [{
                "criterion_id": "C1",
                "atoms": [
                    {
                        "id": "C1.A1",
                        "check": "score increases",
                        "expect": "score > 0",
                        "contract": {"evidence": [{"kind": "state"}]},
                    },
                    {
                        "id": "C1.A2",
                        "check": "hp decreases",
                        "expect": "hp < 100",
                        "contract": {"evidence": [{"kind": "state"}]},
                    },
                ],
            }]
        }
    }
    results = [{
        "criterion_id": "C1",
        "status": "UNKNOWN",
        "diagnostics": [
            {"atom_id": "C1.A1", "case_id": "case-1", "status": "UNKNOWN", "unknown_reason": "insufficient_evidence"},
            {"atom_id": "C1.A2", "case_id": "case-2", "status": "UNKNOWN", "unknown_reason": "insufficient_evidence"},
        ],
    }]
    entry_file = tmp_path / "index.html"
    entry_file.write_text("<html></html>")

    asyncio.run(recover_state_agent(
        results=results,
        specification=spec,
        criteria=[{"id": "C1"}],
        source=tmp_path,
        entry="index.html",
        task_prompt="test",
        model_call=None,
        harness_id="deepseek-api+MiniMax-M3.1-Flash",
        concurrency=2,
    ))
    assert len(seen_pools) == 2
    assert isinstance(seen_pools[0], LeanBrowserPool)
    assert seen_pools[0] is seen_pools[1]

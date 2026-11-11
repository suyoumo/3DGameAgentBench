"""The configured API concurrency must not starve browser cleanup threads."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from io import BytesIO
import json
import threading
import urllib.error

import pytest

from app.services.deepseek_judge import invoke_deepseek_json, judge_api_executor, run_judge_api
from app.services.scoring import JudgeUnmeasurable


def test_api_workers_reach_configured_concurrency_without_occupying_default_executor():
    context = ContextVar("test_api_identity")
    release = threading.Event()
    entered = 0
    lock = threading.Lock()

    async def run():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        ready = asyncio.Event()

        def transport():
            nonlocal entered
            with lock:
                entered += 1
                if entered == 24:
                    loop.call_soon_threadsafe(ready.set)
            if not release.wait(10):
                raise AssertionError("API workers did not drain")
            return context.get()

        with judge_api_executor(24):
            token = context.set("frozen-judge-settings")
            try:
                calls = [asyncio.create_task(run_judge_api(transport)) for _ in range(24)]
            finally:
                context.reset(token)
            try:
                await asyncio.wait_for(ready.wait(), 5)
                assert entered == 24
                # Browser teardown can finish while every API worker is busy.
                assert await asyncio.wait_for(asyncio.to_thread(lambda: "cleanup"), 2) == "cleanup"
            finally:
                release.set()
                results = await asyncio.gather(*calls)
            assert results == ["frozen-judge-settings"] * 24
        assert await run_judge_api(lambda: "fallback") == "fallback"

    asyncio.run(run())


def test_http_429_notifies_shared_gate_without_blocking_transport_first(tmp_path, monkeypatch):
    for key, value in {"JUDGE_API_KEY": "offline", "JUDGE_API_PROTOCOL": "openai",
                       "JUDGE_USE_CURL": "0", "JUDGE_BASE_URL": "https://offline.invalid"}.items():
        monkeypatch.setenv(key, value)

    def reply(*args, **kwargs):
        raise urllib.error.HTTPError("https://offline.invalid", 429, "rate limit",
                                    {"Retry-After": "60"}, BytesIO(b'{"error":"rate limit"}'))

    monkeypatch.setattr("urllib.request.urlopen", reply)
    monkeypatch.setattr("app.services.deepseek_judge.time.sleep",
                        lambda _: pytest.fail("Shared gate owns cooldown; transport must not sleep"))
    notifications = []

    async def run():
        with judge_api_executor(1, on_rate_limit=lambda: notifications.append("429")):
            with pytest.raises(JudgeUnmeasurable) as error:
                await run_judge_api(invoke_deepseek_json, tmp_path, "Return JSON", "judge", "test", 5, [])
            assert error.value.kind == "rate_limit"
            await asyncio.sleep(0)
        assert notifications == ["429"]

    asyncio.run(run())
    process = json.loads((tmp_path / "judge-process.json").read_text())
    assert process["retry_delay_seconds"] == 60
    assert process["rate_limit_wait_managed_by"] == "shared_dispatch_gate"

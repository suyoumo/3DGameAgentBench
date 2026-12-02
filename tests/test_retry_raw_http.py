"""A raw HTTPError must not bypass the retry budget.

Measured on r6c: the lean state agent's only model call returned HTTP 429 as a raw
``urllib.error.HTTPError``; the retry policy only recognises ``JudgeUnmeasurable``, so the call
raised at once, the agent loop ended after one turn, and the atom published UNKNOWN.
"""
import urllib.error

import pytest

from app.services import model_call_retry


def _http_error(code):
    return urllib.error.HTTPError("http://x", code, "err", {}, None)


def test_a_raw_429_is_retried_as_a_rate_limit(monkeypatch):
    waits = []
    monkeypatch.setattr(model_call_retry, "_sleep", lambda delay: waits.append(delay) or _done())

    calls = {"n": 0}

    async def call(work, prompt, name, harness, timeout, **kwargs):
        calls["n"] += 1
        if calls["n"] < 3:
            raise _http_error(429)
        return {"ok": True}

    import asyncio
    out = asyncio.run(model_call_retry.call_with_retry(call, None, "p", "n", "h", 10))
    assert out == {"ok": True}
    assert calls["n"] == 3
    assert len(waits) == 2


async def _done():
    return None


def test_a_raw_4xx_is_not_retried():
    calls = {"n": 0}

    async def call(work, prompt, name, harness, timeout, **kwargs):
        calls["n"] += 1
        raise _http_error(400)

    import asyncio
    with pytest.raises(Exception):
        asyncio.run(model_call_retry.call_with_retry(call, None, "p", "n", "h", 10))
    assert calls["n"] == 1

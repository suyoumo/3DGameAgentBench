"""HardBench's opt-in direct Chat Completions profile. Never persist authentication."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import os
from urllib.parse import urlsplit

from app.services.judge_provenance import object_sha256


MODEL = "gpt-6.1-terra"
HARNESS = f"deepseek-api+{MODEL}@xhigh"
TRANSPORT = "openai-chat-direct"
_EXPECTED = ContextVar("expected_direct_judge_sha256", default=None)


def request_parameters(budget):
    return {"reasoning_effort": "xhigh", "max_completion_tokens": budget,
            "response_format": {"type": "json_object"}, "stream": False}


@dataclass(frozen=True)
class DirectJudge:
    url: str
    budget: int

    @property
    def identity(self):
        return {"model": MODEL, "api_protocol": "openai", "transport": TRANSPORT,
                "endpoint_sha256": hashlib.sha256(self.url.encode()).hexdigest(),
                "request_parameters": request_parameters(self.budget)}

    @classmethod
    def configured(cls):
        key = os.environ.get("JUDGE_API_KEY", "")
        if not key or not all(32 < ord(c) < 127 for c in key):
            raise ValueError("Direct judge requires a valid JUDGE_API_KEY")
        if os.environ.get("JUDGE_API_PROTOCOL", "openai") != "openai":
            raise ValueError("Direct judge requires JUDGE_API_PROTOCOL=openai")
        if (os.environ.get("JUDGE_REASONING_EFFORT", "xhigh") != "xhigh"
                or os.environ.get("JUDGE_DISABLE_THINKING") == "1"):
            raise ValueError("Direct judge requires xhigh reasoning")
        if (os.environ.get("JUDGE_USE_CURL") == "1" or os.environ.get("JUDGE_TRANSPORT")
                or os.environ.get("ARENA_JUDGE_TRANSPORT") or os.environ.get("JUDGE_TEMPERATURE")):
            raise ValueError("Direct judge does not accept transport or temperature overrides")
        base = os.environ.get("JUDGE_BASE_URL", "").rstrip("/")
        try:
            parts = urlsplit(base)
            port = parts.port
        except ValueError:
            raise ValueError("Invalid direct judge HTTPS endpoint") from None
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                or parts.password is not None or port == 0 or "?" in base or "#" in base
                or any(ord(c) <= 32 for c in base)):
            raise ValueError("Direct judge requires an HTTPS JUDGE_BASE_URL without URL credentials/query/fragment")
        try:
            budget = int(os.environ.get("JUDGE_MAX_OUTPUT_TOKENS", "32768"))
        except ValueError:
            raise ValueError("JUDGE_MAX_OUTPUT_TOKENS must be a positive integer") from None
        if budget <= 0:
            raise ValueError("JUDGE_MAX_OUTPUT_TOKENS must be a positive integer")
        config = cls(base if base.endswith("/chat/completions") else base + "/chat/completions", budget)
        if _EXPECTED.get() is not None and object_sha256(config.identity) != _EXPECTED.get():
            raise ValueError("Direct judge API settings differ from the frozen run")
        return config


@contextmanager
def pin_direct_judge(fingerprint):
    """Context propagates into child coroutines and the existing API worker thread."""
    token = _EXPECTED.set(fingerprint)
    try:
        if fingerprint is not None:
            DirectJudge.configured()
        yield
    finally:
        _EXPECTED.reset(token)

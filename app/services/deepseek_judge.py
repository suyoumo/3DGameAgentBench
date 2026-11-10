"""Explicit OpenAI/Anthropic judge calls with retained native provider provenance."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import io
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from uuid import uuid4

from app.services.judge_provenance import (InvocationResult, anthropic_response_text, atomic_write_bytes, atomic_write_json,
                                           object_sha256)
from app.services.judge_request_parameters import generation_parameters
from app.services.model_json_envelope import parse_model_object
from app.services.scoring import JudgeUnmeasurable, detect_infra_failure

TRANSPORT = "deepseek-openai-chat"
DEFAULT_BASE_URL = "https://api.deepseek.com"
MAX_OUTPUT_TOKENS = 4096
SYSTEM_PROMPT = ("You are a strict evaluation worker. Return exactly one complete JSON object "
                 "matching the supplied schema. Do not include markdown or explanatory text.")


def api_protocol() -> str:
    protocol = os.environ.get("JUDGE_API_PROTOCOL", "openai")
    if protocol not in {"openai", "anthropic"}:
        raise ValueError("JUDGE_API_PROTOCOL must be openai or anthropic")
    return protocol


def generation_request_parameters(model: str) -> dict:
    """The existing provider controls, shared by request construction and run identity."""
    if api_protocol() == "anthropic":
        if os.environ.get("JUDGE_DISABLE_THINKING") == "1":
            raise ValueError("Anthropic judge requires adaptive thinking; unset JUDGE_DISABLE_THINKING")
        effort = os.environ.get("JUDGE_REASONING_EFFORT") or "max"
        if effort not in {"low", "medium", "high", "xhigh", "max"}:
            raise ValueError("Anthropic judge effort must be low, medium, high, xhigh or max")
        return {"max_tokens": int(os.environ.get("JUDGE_MAX_OUTPUT_TOKENS", 32768)),
                "thinking": {"type": "adaptive"}, "output_config": {"effort": effort}, "stream": False}
    parameters = {"temperature": 0.0,
                  "max_tokens": int(os.environ.get("JUDGE_MAX_OUTPUT_TOKENS", MAX_OUTPUT_TOKENS)),
                  "response_format": {"type": "json_object"}, "stream": False}
    if model.startswith("deepseek") or os.environ.get("JUDGE_DISABLE_THINKING") == "1":
        parameters["thinking"] = {"type": "disabled"}
    elif os.environ.get("JUDGE_REASONING_EFFORT"):
        parameters["reasoning_effort"] = os.environ["JUDGE_REASONING_EFFORT"]
    return parameters


def _write(path: Path, value) -> None:
    atomic_write_json(path, value)


def _request_url(base_url: str, protocol: str = "openai") -> str:
    base_url = base_url.rstrip("/")
    if protocol == "anthropic":
        if base_url.endswith("/v1/messages"):
            return base_url
        return base_url + ("/messages" if base_url.endswith("/v1") else "/v1/messages")
    return base_url if base_url.endswith("/chat/completions") else base_url + "/chat/completions"


class _WireResponse(bytes):
    def __new__(cls, raw, status=200, headers=None, stderr=b""):
        value = super().__new__(cls, raw)
        value.status = status
        value.headers = headers or {}
        value.stderr = stderr
        return value


class _TransportFailure(JudgeUnmeasurable):
    def __init__(self, message, raw=b"", stderr=b"", headers=None):
        super().__init__("service", message)
        self.raw = raw or b""
        self.stderr = stderr or b""
        self.headers = headers or {}


def _safe_headers(headers):
    # Retain diagnostics without persisting response cookies or authentication material.
    return {str(key).lower(): str(value) for key, value in (headers or {}).items()
            if str(key).lower() in {"content-type", "date", "retry-after", "request-id", "x-request-id",
                                    "x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset"}}


def _retry_after_seconds(headers, *, now=None):
    value = _safe_headers(headers).get("retry-after", "").strip()
    try:
        delay = float(value)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            delay = (retry_at - (now or datetime.now(timezone.utc))).total_seconds()
        except (ValueError, TypeError, OverflowError):
            delay = 2.0
    return min(60.0, max(0.0, delay)) if math.isfinite(delay) else 2.0


def _curl_response(url: str, body: bytes, api_key: str, timeout: int):
    command = ["curl", "-sS", "--max-time", str(max(1, int(timeout))),
               "--connect-timeout", str(min(30, max(1, int(timeout)))),
               "-X", "POST", url,
               "-H", "Content-Type: application/json", "--data-binary", "@-",
               "-w", "\n%{http_code}"]
    with tempfile.NamedTemporaryFile(mode="w+", encoding="utf-8") as authorization, \
            tempfile.NamedTemporaryFile() as response_headers:
        # Keep credentials out of process listings; both temporary files are mode 0600.
        authorization.write(f"Authorization: Bearer {api_key}\n")
        authorization.flush()
        try:
            result = subprocess.run(command + ["-H", "@" + authorization.name,
                                    "--dump-header", response_headers.name], input=body,
                                    capture_output=True, timeout=max(1, int(timeout)) + 15)
        except subprocess.TimeoutExpired as error:
            raise _TransportFailure(f"Judge hard timeout after {timeout}s", error.stdout, error.stderr) from error
        header_lines = Path(response_headers.name).read_text(errors="replace").splitlines()
        headers = _safe_headers(dict(line.split(":", 1) for line in header_lines if ":" in line))
    raw_response = result.stdout
    try:
        candidate, status = result.stdout.rsplit(b"\n", 1)
        status_code = int(status)
        raw_response = candidate
    except (ValueError, AttributeError):
        status_code = None
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace")[:1000]
        raise _TransportFailure(f"Judge curl failed ({result.returncode}): {detail}",
                                raw_response, result.stderr, headers)
    if status_code is None:
        raise _TransportFailure("Judge curl response has no HTTP status", raw_response, result.stderr, headers)
    if status_code >= 400:
        raise urllib.error.HTTPError(url, status_code, "judge http error", headers, io.BytesIO(raw_response))
    return _WireResponse(raw_response, status_code, headers, result.stderr)


def invoke_deepseek_json(work: Path, prompt: str, name: str, model: str, timeout: int,
                         image_paths: list[Path]) -> dict:
    work = Path(work)
    if Path(name).name != name:
        raise ValueError("judge invocation name must be a filename")
    api_key = os.environ.get("JUDGE_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
    if not api_key:
        raise JudgeUnmeasurable("auth", "JUDGE_API_KEY or DEEPSEEK_API_KEY is required for judgment")
    protocol = api_protocol()
    base_url = os.environ.get("JUDGE_BASE_URL") or os.environ.get("DEEPSEEK_BASE_URL", DEFAULT_BASE_URL)
    use_curl = os.environ.get("JUDGE_USE_CURL") == "1"
    content = [{"type": "text", "text": prompt}]
    images = []
    for index, path in enumerate(image_paths):
        path = Path(path).resolve()
        raw = path.read_bytes()
        mime = "image/jpeg" if path.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
        images.append({"index": index, "path": str(path), "name": path.name,
                       "mime": mime, "sha256": hashlib.sha256(raw).hexdigest()})
        encoded = base64.b64encode(raw).decode("ascii")
        content.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": encoded}}
                       if protocol == "anthropic" else
                       {"type": "image_url", "image_url": {"url": f"data:{mime};base64," + encoded}})
    parameters = generation_request_parameters(model)
    if protocol == "anthropic":
        payload = {"model": model, "system": SYSTEM_PROMPT,
                   "messages": [{"role": "user", "content": content}], **parameters}
    else:
        payload = {"model": model,
                   "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content}],
                   **parameters}
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    invocation_id = uuid4().hex
    invocation = work / "invocations" / invocation_id
    invocation.mkdir(parents=True, exist_ok=False)
    started = datetime.now(timezone.utc).isoformat()
    started_monotonic = time.monotonic()
    transport = os.environ.get("JUDGE_TRANSPORT") or (
        "anthropic-messages" if protocol == "anthropic" else
        "stepfun-openai-chat" if "stepfun" in base_url else TRANSPORT)
    if use_curl:
        transport += "-hard-timeout"
    process = {"schema": "judge-invocation/v1", "invocation_id": invocation_id, "name": name,
               "invocation": str(invocation.relative_to(work)), "transport": transport, "model": model,
               "endpoint_sha256": hashlib.sha256(base_url.encode()).hexdigest(),
               "reasoning_effort": ("disabled" if payload.get("thinking") == {"type": "disabled"}
                                      else payload["output_config"]["effort"] if protocol == "anthropic"
                                      else payload.get("reasoning_effort", "not_applicable")),
               "temperature": payload.get("temperature"), "max_output_tokens": payload["max_tokens"],
               "request_parameters": generation_parameters(payload, source="api_request"),
               "status": "running", "started_at": started,
               "request_sha256": hashlib.sha256(body).hexdigest(),
               "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(), "images": images}
    if protocol == "anthropic":
        process["api_protocol"] = protocol

    def save_json(suffix, value):
        _write(invocation / f"{suffix}.json", value)
        _write(work / f"{name}-{suffix}.json", value)  # Compatibility alias, never used for accepted provenance.

    def save_raw(suffix, raw):
        atomic_write_bytes(invocation / suffix, raw)
        atomic_write_bytes(work / f"{name}-{suffix}", raw)

    def retain_response(raw, status=None, headers=None):
        raw = bytes(raw)
        save_raw("response-wire.bin", raw)
        process.update(response_sha256=hashlib.sha256(raw).hexdigest(), http_status=status,
                       response_headers=_safe_headers(headers))
        save_json("process", process)

    def failed(error, status="failed"):
        process.update(status=status, finished_at=datetime.now(timezone.utc).isoformat(),
                       duration_seconds=time.monotonic() - started_monotonic,
                       error=f"{type(error).__name__}: {error}")
        save_json("process", process)

    atomic_write_bytes(invocation / "request.json", body)
    atomic_write_bytes(invocation / "prompt.txt", prompt.encode())
    save_json("process", process)
    request = urllib.request.Request(_request_url(base_url, protocol), data=body,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, method="POST")
    try:
        if use_curl:
            raw_response = _curl_response(request.full_url, body, api_key, timeout)
            retain_response(raw_response, getattr(raw_response, "status", 200), getattr(raw_response, "headers", {}))
            if getattr(raw_response, "stderr", b""):
                save_raw("transport-stderr.txt", raw_response.stderr)
        else:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw_response = response.read()
                retain_response(raw_response, getattr(response, "status", 200), getattr(response, "headers", {}))
        document = json.loads(raw_response)
        save_json("api-response", document)
        actual_model = document.get("model")
        process.update(actual_model=actual_model, usage=document.get("usage"))
        save_json("process", process)
        if actual_model != model:
            raise JudgeUnmeasurable("model_mismatch", f"Judge returned model {actual_model!r}, expected {model!r}")
        if protocol == "anthropic":
            answer = anthropic_response_text(document)
            finish_reason = document.get("stop_reason")
        else:
            choice = document["choices"][0]
            answer = choice["message"].get("content")
            finish_reason = choice.get("finish_reason")
        if isinstance(answer, str):
            save_raw("raw-response.txt", answer.encode())
            process["answer_sha256"] = hashlib.sha256(answer.encode()).hexdigest()
        if finish_reason == ("max_tokens" if protocol == "anthropic" else "length"):
            raise JudgeUnmeasurable("truncated", "Judge output reached its token limit")
        if not isinstance(answer, str):
            raise ValueError("DeepSeek response content must be text")
        if not answer.strip():
            raise ValueError(f"Judge returned empty JSON content; finish_reason={finish_reason!r}")
        parsed, envelope = parse_model_object(answer)
        if envelope is not None:
            save_json("parse-envelope", envelope)
        save_json("parsed", parsed)
        process.update(status="completed", finished_at=datetime.now(timezone.utc).isoformat(),
                       duration_seconds=time.monotonic() - started_monotonic,
                       parsed_sha256=object_sha256(parsed))
        save_json("process", process)
        return InvocationResult(parsed, invocation.relative_to(work))
    except urllib.error.HTTPError as error:
        raw = error.read()
        retain_response(raw, error.code, error.headers)
        try:
            document = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            document = None
        if isinstance(document, dict):
            save_json("api-response", document)
            # Error envelopes can still report consumed tokens and the actual model.
            # Preserve only provider fields; absent usage is unknown, never zero.
            if "model" in document:
                process["actual_model"] = document["model"]
            if "usage" in document:
                process["usage"] = document["usage"]
        detail = raw.decode("utf-8", errors="replace")
        infra = detect_infra_failure(detail)
        if error.code in {401, 402}:
            kind = "auth" if error.code == 401 else "quota"
        elif infra and infra[0] in {"auth", "quota", "access_denied"}:
            kind = infra[0]
        elif error.code == 429:
            kind = "rate_limit"
        else:
            kind = infra[0] if infra else "auth" if error.code == 403 else "service"
        failure = JudgeUnmeasurable(kind, f"Judge HTTP {error.code}: {detail[:4000]}")
        process.update(error_kind=kind, retryable=failure.retryable)
        if kind == "rate_limit":
            process["retry_delay_seconds"] = _retry_after_seconds(error.headers)
        failed(error)
        # Writers own the bounded attempt budget. Retain this as a failed HTTP
        # invocation, then back off before the caller can retry the same slot.
        # duration_seconds ends with finished_at; this separate wait is excluded.
        if process.get("retry_delay_seconds", 0):
            time.sleep(process["retry_delay_seconds"])
        raise failure from error
    except _TransportFailure as error:
        retain_response(error.raw, headers=error.headers)
        save_raw("transport-stderr.txt", error.stderr)
        failed(error)
        raise
    except (urllib.error.URLError, TimeoutError) as error:
        failed(error)
        raise JudgeUnmeasurable("service", f"Judge transport failed: {error}") from error
    except BaseException as error:
        partial = getattr(error, "partial", None)
        if isinstance(partial, bytes):
            retain_response(partial)
        failed(error, "cancelled" if not isinstance(error, Exception) else "failed")
        raise

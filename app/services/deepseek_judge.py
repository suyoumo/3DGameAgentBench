"""OpenAI-compatible judge JSON calls with auditable provider and model identity."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import urllib.error
import urllib.request

from app.services.model_json_envelope import parse_model_object
from app.services.scoring import JudgeUnmeasurable, detect_infra_failure

TRANSPORT = "deepseek-openai-chat"
DEFAULT_BASE_URL = "https://api.deepseek.com"
MAX_OUTPUT_TOKENS = 4096
SYSTEM_PROMPT = ("You are a strict evaluation worker. Return exactly one complete JSON object "
                 "matching the supplied schema. Do not include markdown or explanatory text.")


def _write(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _request_url(base_url: str) -> str:
    base_url = base_url.rstrip("/")
    return base_url if base_url.endswith("/chat/completions") else base_url + "/chat/completions"


def _curl_response(url: str, body: bytes, api_key: str, timeout: int):
    command = ["curl", "-sS", "--max-time", str(max(1, int(timeout))),
               "--connect-timeout", str(min(30, max(1, int(timeout)))),
               "-X", "POST", url,
               "-H", "Content-Type: application/json", "--data-binary", "@-",
               "-w", "\n%{http_code}"]
    try:
        # Keep credentials out of process listings; the temporary file is mode 0600.
        with tempfile.NamedTemporaryFile(mode="w+", encoding="utf-8") as headers:
            headers.write(f"Authorization: Bearer {api_key}\n")
            headers.flush()
            result = subprocess.run(command + ["-H", "@" + headers.name], input=body,
                                    capture_output=True, timeout=max(1, int(timeout)) + 15)
    except subprocess.TimeoutExpired as error:
        raise JudgeUnmeasurable("service", f"Judge hard timeout after {timeout}s") from error
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace")[:1000]
        raise JudgeUnmeasurable("service", f"Judge curl failed ({result.returncode}): {detail}")
    try:
        raw_response, status = result.stdout.rsplit(b"\n", 1)
        status_code = int(status)
    except (ValueError, AttributeError) as error:
        raise JudgeUnmeasurable("service", "Judge curl response has no HTTP status") from error
    if status_code >= 400:
        raise urllib.error.HTTPError(url, status_code, "judge http error", {},
                                     io.BytesIO(raw_response))
    return raw_response


def invoke_deepseek_json(work: Path, prompt: str, name: str, model: str, timeout: int,
                         image_paths: list[Path]) -> dict:
    api_key = os.environ.get("JUDGE_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
    if not api_key:
        raise JudgeUnmeasurable("auth", "JUDGE_API_KEY or DEEPSEEK_API_KEY is required for judgment")
    base_url = os.environ.get("JUDGE_BASE_URL") or os.environ.get("DEEPSEEK_BASE_URL", DEFAULT_BASE_URL)
    use_curl = os.environ.get("JUDGE_USE_CURL") == "1"
    content = [{"type": "text", "text": prompt}]
    image_hashes = {}
    for path in image_paths:
        path = Path(path).resolve()
        raw = path.read_bytes()
        image_hashes[path.name] = hashlib.sha256(raw).hexdigest()
        mime = "image/jpeg" if path.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
        content.append({"type": "image_url", "image_url": {
            "url": f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")}})
    max_output_tokens = int(os.environ.get("JUDGE_MAX_OUTPUT_TOKENS", MAX_OUTPUT_TOKENS))
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                     {"role": "user", "content": content}],
        "temperature": 0.0,
        "max_tokens": max_output_tokens,
        "response_format": {"type": "json_object"},
        "stream": False,
    }
    disable_thinking = os.environ.get("JUDGE_DISABLE_THINKING") == "1"
    if model.startswith("deepseek") or disable_thinking:
        payload["thinking"] = {"type": "disabled"}
    elif os.environ.get("JUDGE_REASONING_EFFORT"):
        payload["reasoning_effort"] = os.environ["JUDGE_REASONING_EFFORT"]
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    process_path = work / f"{name}-process.json"
    started = datetime.now(timezone.utc).isoformat()
    transport = os.environ.get("JUDGE_TRANSPORT") or (
        "stepfun-openai-chat" if "stepfun" in base_url else TRANSPORT)
    if use_curl:
        transport += "-hard-timeout"
    process = {
        "transport": transport,
        "model": model,
        "reasoning_effort": ("disabled" if model.startswith("deepseek") or os.environ.get("JUDGE_DISABLE_THINKING") == "1"
                              else os.environ.get("JUDGE_REASONING_EFFORT", "not_applicable")),
        "temperature": 0.0,
        "max_output_tokens": max_output_tokens,
        "status": "running",
        "started_at": started,
        "request_sha256": hashlib.sha256(body).hexdigest(),
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "image_sha256": image_hashes,
    }
    _write(process_path, process)
    request = urllib.request.Request(
        _request_url(base_url), data=body,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST")
    try:
        if use_curl:
            raw_response = _curl_response(request.full_url, body, api_key, timeout)
        else:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw_response = response.read()
        document = json.loads(raw_response)
        _write(work / f"{name}-api-response.json", document)
        actual_model = document.get("model")
        process.update(actual_model=actual_model, usage=document.get("usage"),
                       response_sha256=hashlib.sha256(raw_response).hexdigest())
        _write(process_path, process)
        if actual_model != model:
            raise JudgeUnmeasurable(
                "model_mismatch", f"Judge returned model {actual_model!r}, expected {model!r}")
        choice = document["choices"][0]
        if choice.get("finish_reason") == "length":
            raise JudgeUnmeasurable("truncated", "Judge output reached its token limit")
        answer = choice["message"]["content"]
        if not isinstance(answer, str):
            raise ValueError("DeepSeek response content must be text")
        if not answer.strip():
            raise ValueError(f"Judge returned empty JSON content; finish_reason={choice.get('finish_reason')!r}")
        # Raw provider text is not an accepted, identity-bound judgment cache.
        output = work / f"{name}-raw-response.txt"
        output.write_text(answer, encoding="utf-8")
        parsed, envelope = parse_model_object(answer)
        if envelope is not None:
            _write(work / f"{name}-parse-envelope.json", envelope)
        process.update(status="completed", finished_at=datetime.now(timezone.utc).isoformat(),
                       answer_sha256=hashlib.sha256(answer.encode("utf-8")).hexdigest())
        _write(process_path, process)
        return parsed
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:4000]
        process.update(status="failed", finished_at=datetime.now(timezone.utc).isoformat(),
                       http_status=error.code)
        _write(process_path, process)
        infra = detect_infra_failure(detail)
        if infra:
            raise JudgeUnmeasurable(*infra) from error
        kind = "auth" if error.code in {401, 403} else "quota" if error.code in {402, 429} else "service"
        raise JudgeUnmeasurable(kind, f"Judge HTTP {error.code}: {detail}") from error
    except (urllib.error.URLError, TimeoutError) as error:
        process.update(status="failed", finished_at=datetime.now(timezone.utc).isoformat(),
                       error=f"{type(error).__name__}: {error}")
        _write(process_path, process)
        raise JudgeUnmeasurable("service", f"Judge transport failed: {error}") from error
    except BaseException as error:
        process.update(status="failed", finished_at=datetime.now(timezone.utc).isoformat(),
                       error=f"{type(error).__name__}: {error}")
        _write(process_path, process)
        raise

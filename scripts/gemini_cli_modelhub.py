#!/usr/bin/env python3
"""Run Gemini CLI against the internal OpenAI-compatible ModelHub endpoint.

Gemini CLI speaks the native Google ``generateContent`` protocol.  ModelHub's
``/v2/crawl`` endpoint speaks OpenAI Chat Completions, so this wrapper starts a
loopback-only protocol bridge for the lifetime of one CLI process.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import ProxyHandler, Request, build_opener


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = ROOT.parent
DEFAULT_UPSTREAM = "https://aidp-i18ntt-sg.byteintl.net/api/modelhub/online/v2/crawl"
DEFAULT_MODEL = "gemini-3.1-p"
DEFAULT_CLI = WORKSPACE_ROOT / ".tools/gemini-cli/node_modules/.bin/gemini"
DEFAULT_CLI_HOME = WORKSPACE_ROOT / ".tools/gemini-home"
MODEL_PATH_RE = re.compile(
    r"/(?:v1|v1beta)/models/([^/:]+):(streamGenerateContent|generateContent|countTokens)$"
)


class BridgeConfig:
    def __init__(
        self,
        *,
        api_key: str,
        upstream_url: str,
        model: str,
        thinking_budget: int,
        timeout_seconds: float,
    ) -> None:
        self.api_key = api_key
        self.upstream_url = upstream_url
        self.model = model
        self.thinking_budget = thinking_budget
        self.timeout_seconds = timeout_seconds


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, separator, value = line.partition("=")
        if not separator:
            continue
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[key] = value
    return values


def _runtime_values() -> dict[str, str]:
    values = _read_env_file(ROOT / ".env")
    for key, value in os.environ.items():
        if key.startswith("ARENA_GEMINI_"):
            values[key] = value
    return values


def _api_key(values: dict[str, str]) -> str:
    direct = values.get("ARENA_GEMINI_API_KEY", "").strip()
    if direct:
        return direct
    source = values.get("ARENA_GEMINI_API_POOL_FILE", "").strip()
    if not source:
        raise RuntimeError(
            "Set ARENA_GEMINI_API_KEY or ARENA_GEMINI_API_POOL_FILE in the repository .env"
        )
    source_path = Path(source)
    if not source_path.is_absolute():
        source_path = (ROOT / source_path).resolve()
    pool_raw = _read_env_file(source_path).get("API_POOL", "")
    if not pool_raw:
        raise RuntimeError("API_POOL is missing from ARENA_GEMINI_API_POOL_FILE")
    try:
        pool = json.loads(pool_raw)
    except json.JSONDecodeError as error:
        raise RuntimeError("API_POOL is not valid JSON") from error
    api_name = values.get("ARENA_GEMINI_API_NAME", "primary").strip() or "primary"
    for entry in pool:
        if isinstance(entry, dict) and entry.get("name") == api_name:
            key = entry.get("api_key")
            if isinstance(key, str) and key:
                return key
    raise RuntimeError(f"API_POOL does not contain a usable entry named {api_name!r}")


def _plain_text(parts: object) -> str:
    if not isinstance(parts, list):
        return ""
    return "\n".join(
        part["text"]
        for part in parts
        if isinstance(part, dict) and isinstance(part.get("text"), str)
    )


def _json_schema(value: Any) -> Any:
    if isinstance(value, list):
        return [_json_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    normalized = {
        key: _json_schema(item)
        for key, item in value.items()
        if not key.startswith("$")
    }
    schema_type = normalized.get("type")
    if isinstance(schema_type, str):
        normalized["type"] = schema_type.lower()
    return normalized


def _openai_content(parts: list[dict[str, Any]]) -> str | list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for part in parts:
        text = part.get("text")
        if isinstance(text, str):
            items.append({"type": "text", "text": text})
            continue
        inline = part.get("inlineData")
        if isinstance(inline, dict) and isinstance(inline.get("data"), str):
            mime = inline.get("mimeType") or "application/octet-stream"
            items.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{inline['data']}"},
                }
            )
    if not items:
        return ""
    if all(item["type"] == "text" for item in items):
        return "\n".join(item["text"] for item in items)
    return items


def _messages(
    body: dict[str, Any],
    tool_call_states: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    system = body.get("systemInstruction")
    if isinstance(system, dict):
        text = _plain_text(system.get("parts"))
        if text:
            messages.append({"role": "system", "content": text})

    contents = body.get("contents")
    if not isinstance(contents, list):
        return messages
    for content in contents:
        if not isinstance(content, dict):
            continue
        role = "assistant" if content.get("role") == "model" else "user"
        parts = [part for part in content.get("parts", []) if isinstance(part, dict)]
        function_calls = [part["functionCall"] for part in parts if isinstance(part.get("functionCall"), dict)]
        function_responses = [part["functionResponse"] for part in parts if isinstance(part.get("functionResponse"), dict)]

        if function_calls:
            tool_calls = []
            round_tripped_signature = next(
                (
                    part["thoughtSignature"]
                    for part in parts
                    if isinstance(part.get("thoughtSignature"), str)
                    and part["thoughtSignature"]
                ),
                None,
            )
            signature = None
            for call in function_calls:
                name = str(call.get("name") or "tool")
                call_id = str(call.get("id") or f"call_{name}_{uuid.uuid4().hex[:12]}")
                state = None
                if tool_call_states:
                    state = tool_call_states.get(call_id)
                    if state is None and "__" in call_id:
                        state = tool_call_states.get(call_id.split("__", 1)[1])
                    if state is None:
                        state = tool_call_states.get(name)
                if state is not None:
                    stored_call = state.get("tool_call")
                    if isinstance(stored_call, dict):
                        tool_calls.append(json.loads(json.dumps(stored_call)))
                        stored_signature = state.get("message_signature")
                        if isinstance(stored_signature, str) and stored_signature:
                            signature = stored_signature
                        continue
                arguments = call.get("args") if isinstance(call.get("args"), dict) else {}
                tool_calls.append(
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": json.dumps(arguments, ensure_ascii=False, separators=(",", ":")),
                        },
                    }
                )
            assistant_message: dict[str, Any] = {
                "role": "assistant",
                "content": _openai_content(parts) or None,
                "tool_calls": tool_calls,
            }
            effective_signature = signature or round_tripped_signature
            if effective_signature is not None:
                assistant_message["signature"] = effective_signature
            messages.append(assistant_message)
            continue

        if function_responses:
            for response in function_responses:
                name = str(response.get("name") or "tool")
                payload = response.get("response", {})
                messages.append(
                    {
                        "role": "function",
                        "name": name,
                        "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    }
                )
            text_content = _openai_content(parts)
            if text_content:
                messages.append({"role": "user", "content": text_content})
            continue

        messages.append({"role": role, "content": _openai_content(parts)})
    return messages


def _tools(body: dict[str, Any]) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    for group in body.get("tools", []):
        if not isinstance(group, dict):
            continue
        for declaration in group.get("functionDeclarations", []):
            if not isinstance(declaration, dict) or not declaration.get("name"):
                continue
            function: dict[str, Any] = {
                "name": declaration["name"],
                "parameters": _json_schema(
                    declaration.get("parametersJsonSchema")
                    or declaration.get("parameters")
                    or {"type": "object"}
                ),
            }
            if declaration.get("description"):
                function["description"] = declaration["description"]
            tools.append({"type": "function", "function": function})
    return tools


def _upstream_payload(
    body: dict[str, Any],
    config: BridgeConfig,
    tool_call_states: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    generation = body.get("generationConfig") if isinstance(body.get("generationConfig"), dict) else {}
    thinking_config = generation.get("thinkingConfig") if isinstance(generation.get("thinkingConfig"), dict) else {}
    budget = thinking_config.get("thinkingBudget", config.thinking_budget)
    if not isinstance(budget, int):
        budget = config.thinking_budget
    payload: dict[str, Any] = {
        "stream": False,
        "model": config.model,
        "messages": _messages(body, tool_call_states),
        "max_tokens": generation.get("maxOutputTokens", 4096),
        "thinking": {
            "include_thoughts": bool(thinking_config.get("includeThoughts", False)),
            "budget_tokens": budget,
        },
    }
    if isinstance(generation.get("temperature"), (int, float)):
        payload["temperature"] = generation["temperature"]
    if isinstance(generation.get("topP"), (int, float)):
        payload["top_p"] = generation["topP"]
    tools = _tools(body)
    if tools:
        payload["tools"] = tools
        mode = (
            body.get("toolConfig", {})
            .get("functionCallingConfig", {})
            .get("mode")
        )
        if mode == "ANY":
            payload["tool_choice"] = "required"
        elif mode == "NONE":
            payload["tool_choice"] = "none"
    return payload


def _exposed_tool_call_id(tool_call: dict[str, Any], index: int) -> str:
    call_id = tool_call.get("id")
    if isinstance(call_id, str) and call_id:
        return call_id
    function = tool_call.get("function")
    name = function.get("name") if isinstance(function, dict) else "tool"
    return f"call_{name}_{index}"


def _gemini_response(upstream: dict[str, Any], model: str) -> dict[str, Any]:
    choice = (upstream.get("choices") or [{}])[0]
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    parts: list[dict[str, Any]] = []
    content = message.get("content")
    if isinstance(content, str) and content:
        parts.append({"text": content})
    elif isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append({"text": item["text"]})
    signature = message.get("signature")
    for index, tool_call in enumerate(message.get("tool_calls") or []):
        if not isinstance(tool_call, dict):
            continue
        function = tool_call.get("function")
        if not isinstance(function, dict) or not function.get("name"):
            continue
        raw_arguments = function.get("arguments") or "{}"
        try:
            arguments = json.loads(raw_arguments) if isinstance(raw_arguments, str) else raw_arguments
        except json.JSONDecodeError:
            arguments = {"raw": raw_arguments}
        part: dict[str, Any] = {
            "functionCall": {
                "id": _exposed_tool_call_id(tool_call, index),
                "name": function["name"],
                "args": arguments,
            }
        }
        tool_signature = tool_call.get("signature")
        effective_signature = tool_signature or signature
        if isinstance(effective_signature, str) and effective_signature:
            part["thoughtSignature"] = effective_signature
        parts.append(part)
    if not parts:
        parts.append({"text": ""})

    usage = upstream.get("usage") if isinstance(upstream.get("usage"), dict) else {}
    finish_reason = str(choice.get("finish_reason") or "stop").lower()
    response: dict[str, Any] = {
        "candidates": [
            {
                "content": {"role": "model", "parts": parts},
                "finishReason": "MAX_TOKENS" if finish_reason == "length" else "STOP",
                "index": 0,
            }
        ],
        "usageMetadata": {
            "promptTokenCount": usage.get("prompt_tokens", 0),
            "candidatesTokenCount": usage.get("completion_tokens", 0),
            "totalTokenCount": usage.get("total_tokens", 0),
        },
        "modelVersion": upstream.get("model") or model,
    }
    if isinstance(usage.get("reasoning_tokens"), int):
        response["usageMetadata"]["thoughtsTokenCount"] = usage["reasoning_tokens"]
    return response


def _upstream_url(base_url: str, api_key: str) -> str:
    split = urlsplit(base_url)
    query = dict(parse_qsl(split.query, keep_blank_values=True))
    query["ak"] = api_key
    return urlunsplit((split.scheme, split.netloc, split.path, urlencode(query), split.fragment))


class BridgeHandler(BaseHTTPRequestHandler):
    server: "BridgeServer"

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def _json(self, status: int, value: object) -> None:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler contract
        path = urlsplit(self.path).path
        match = MODEL_PATH_RE.fullmatch(path)
        if match is None:
            self._json(404, {"error": {"code": 404, "message": "unsupported bridge path"}})
            return
        if self.headers.get("x-goog-api-key") != "local-modelhub-bridge":
            self._json(401, {"error": {"code": 401, "message": "invalid bridge key"}})
            return
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0 or length > 16 * 1024 * 1024:
            self._json(413, {"error": {"code": 413, "message": "request too large"}})
            return
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._json(400, {"error": {"code": 400, "message": "invalid JSON"}})
            return
        operation = match.group(2)
        if operation == "countTokens":
            chars = len(_plain_text((body.get("contents") or [{}])[-1].get("parts", [])))
            self._json(200, {"totalTokens": max(1, (chars + 3) // 4)})
            return

        config = self.server.bridge_config
        request = Request(
            _upstream_url(config.upstream_url, config.api_key),
            data=json.dumps(
                _upstream_payload(body, config, self.server.tool_call_states),
                ensure_ascii=False,
            ).encode(),
            headers={
                "Content-Type": "application/json",
                "X-TT-LOGID": f"geminicli{uuid.uuid4().hex}",
            },
            method="POST",
        )
        try:
            with self.server.opener.open(request, timeout=config.timeout_seconds) as response:
                upstream = json.loads(response.read())
        except HTTPError as error:
            try:
                upstream_error = json.loads(error.read())
                message = upstream_error.get("error", {}).get("message") or "ModelHub request failed"
            except (json.JSONDecodeError, AttributeError):
                message = "ModelHub request failed"
            self._json(error.code, {"error": {"code": error.code, "message": message}})
            return
        except (URLError, TimeoutError, OSError):
            self._json(502, {"error": {"code": 502, "message": "ModelHub connection failed"}})
            return

        choice = (upstream.get("choices") or [{}])[0]
        message = choice.get("message") if isinstance(choice, dict) else None
        if isinstance(message, dict):
            for index, tool_call in enumerate(message.get("tool_calls") or []):
                function = tool_call.get("function") if isinstance(tool_call, dict) else None
                name = function.get("name") if isinstance(function, dict) else None
                if isinstance(name, str) and name:
                    state = {
                        "message_signature": message.get("signature"),
                        "tool_call": tool_call,
                    }
                    exposed_id = _exposed_tool_call_id(tool_call, index)
                    self.server.tool_call_states[exposed_id] = state
                    self.server.tool_call_states[f"{name}__{exposed_id}"] = state
                    self.server.tool_call_states[name] = state
        converted = _gemini_response(upstream, config.model)
        if operation == "streamGenerateContent":
            encoded = (
                "data: "
                + json.dumps(converted, ensure_ascii=False, separators=(",", ":"))
                + "\n\n"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)
            return
        self._json(200, converted)


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, config: BridgeConfig) -> None:
        super().__init__(("127.0.0.1", 0), BridgeHandler)
        self.bridge_config = config
        self.opener = build_opener(ProxyHandler({}))
        self.tool_call_states: dict[str, dict[str, Any]] = {}


def _ensure_cli_home(path: Path) -> None:
    settings_path = path / ".gemini" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    if not settings_path.exists():
        settings_path.write_text(
            json.dumps(
                {"security": {"auth": {"selectedType": "gemini-api-key"}}},
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )


def _cli_path(values: dict[str, str]) -> Path:
    configured = values.get("ARENA_GEMINI_CLI_BIN", "").strip()
    candidate = Path(configured) if configured else DEFAULT_CLI
    if not candidate.is_absolute():
        candidate = (ROOT / candidate).resolve()
    if not candidate.is_file():
        raise RuntimeError(
            "Gemini CLI is not installed; set ARENA_GEMINI_CLI_BIN or install the workspace-local CLI"
        )
    return candidate


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    values = _runtime_values()
    try:
        cli_path = _cli_path(values)
        if args in (["--version"], ["-v"], ["--help"], ["-h"]):
            direct_env = dict(os.environ)
            direct_env["PATH"] = os.pathsep.join(
                (
                    str(WORKSPACE_ROOT / ".tools/node/bin"),
                    str(cli_path.parent),
                    direct_env.get("PATH", ""),
                )
            )
            return subprocess.run(
                [str(cli_path), *args], env=direct_env, check=False
            ).returncode
        config = BridgeConfig(
            api_key=_api_key(values),
            upstream_url=values.get("ARENA_GEMINI_UPSTREAM_URL", DEFAULT_UPSTREAM),
            model=values.get("ARENA_GEMINI_MODEL", DEFAULT_MODEL),
            thinking_budget=int(values.get("ARENA_GEMINI_THINKING_BUDGET", "2000")),
            timeout_seconds=float(values.get("ARENA_GEMINI_TIMEOUT_SECONDS", "300")),
        )
    except (OSError, TypeError, ValueError, RuntimeError) as error:
        print(f"gemini-cli-modelhub: {error}", file=sys.stderr)
        return 2

    if "--model" not in args and "-m" not in args:
        args = ["--model", config.model, *args]
    cli_home_value = values.get("ARENA_GEMINI_CLI_HOME", "").strip()
    cli_home = Path(cli_home_value) if cli_home_value else DEFAULT_CLI_HOME
    if not cli_home.is_absolute():
        cli_home = (ROOT / cli_home).resolve()
    _ensure_cli_home(cli_home)

    server = BridgeServer(config)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    env = dict(os.environ)
    for key in (
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
        "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_GCA",
    ):
        env.pop(key, None)
    node_bin = WORKSPACE_ROOT / ".tools/node/bin"
    env.update(
        {
            "PATH": os.pathsep.join((str(node_bin), str(cli_path.parent), env.get("PATH", ""))),
            "GEMINI_API_KEY": "local-modelhub-bridge",
            "GEMINI_CLI_HOME": str(cli_home),
            "GOOGLE_GEMINI_BASE_URL": f"http://127.0.0.1:{server.server_port}",
            "GOOGLE_GENAI_API_VERSION": "v1beta",
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
        }
    )
    try:
        return subprocess.run([str(cli_path), *args], env=env, check=False).returncode
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())

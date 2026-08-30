import asyncio
import json
import logging
import os
import re
import signal
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Awaitable

from app.config import (
    HarnessSpec,
    get_harness_definition,
    get_harness_spec,
    settings,
    validate_generation_parameters,
)
from arena_runtime.harness_invocation import resolve_command

log = logging.getLogger(__name__)


def _parse_stream_line(line: str) -> str | None:
    """Parse a stream-json line from qwen CLI into human-readable progress text."""
    import json as _json
    line = line.strip()
    if not line or not line.startswith("{"):
        return line if line else None
    try:
        obj = _json.loads(line)
    except (ValueError, TypeError):
        return line[:200] if line else None

    msg_type = obj.get("type", "")
    subtype = obj.get("subtype", "")

    if msg_type == "system" and subtype == "init":
        model = obj.get("model", "?")
        return f"[init] model={model}, tools={len(obj.get('tools', []))}"

    if msg_type == "assistant":
        content = obj.get("message", {}).get("content", [])
        parts = []
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type", "")
            if btype == "text":
                text = block.get("text", "")
                if text:
                    parts.append(text[:150])
            elif btype == "tool_use":
                name = block.get("name", "?")
                inp = block.get("input", {})
                # Show tool name + key arg
                if name in ("write_file", "edit"):
                    path = inp.get("file_path", inp.get("path", ""))
                    parts.append(f"[tool] {name} → {path}")
                elif name == "run_shell_command":
                    cmd = inp.get("command", "")[:80]
                    parts.append(f"[tool] {name} → {cmd}")
                elif name in ("read_file", "grep_search", "glob"):
                    pattern = inp.get("file_path", inp.get("pattern", inp.get("path", "")))
                    parts.append(f"[tool] {name} → {pattern}")
                else:
                    parts.append(f"[tool] {name}")
        return " | ".join(parts) if parts else None

    if msg_type == "result":
        text = obj.get("result", "")
        duration = obj.get("duration_ms", 0)
        return f"[done] {duration/1000:.1f}s — {text[:100]}" if text else f"[done] {duration/1000:.1f}s"

    if msg_type == "tool_result":
        return None  # Skip tool results, too verbose

    return None


EXECUTION_PROMPT = """Build a complete, self-contained web app/game based on the user request below.

## CRITICAL: Output Directory
You MUST write ALL files to this EXACT directory (use absolute paths):
{sandbox_path}

The main file MUST be: {sandbox_path}/index.html
Do NOT write files anywhere else. Do NOT write to parent directories.

## Requirements
- The entry point MUST be index.html in the directory above
- Follow the technical stack stated in the user request (Three.js / Canvas 2D / DOM — as specified). Do NOT assume a stack the request did not ask for.
- The app must work when index.html is opened in a browser via HTTP
- Make the canvas/app fill the viewport (width: 100vw, height: 100vh, margin: 0)
- Include all necessary logic, controls, and visuals

## CRITICAL: Expose state for automated testing
You MUST expose a live state object for automated evaluation:
```javascript
window.__arena_state = {{ /* the fields the request specifies */ }};
```
Update window.__arena_state every frame (or on every state change) with the exact fields the request lists.
If your implementation uses Three.js, ALSO expose `window.__arena_scene = scene; window.__arena_camera = camera; window.__arena_renderer = renderer;`.

## Code Quality
- No syntax errors; handle window resize; use requestAnimationFrame for any animation loop
- If the app has controls, use standard WASD/arrow keys (and mouse only if the request requires it)

User request: {prompt}

IMPORTANT: Write ALL files to {sandbox_path}/. The main file must be {sandbox_path}/index.html."""

CONTINUE_PROMPT = """The previous attempt had issues. Here is the feedback:

{feedback}

Please fix the issues and ensure:
1. The file {sandbox_path}/index.html exists and is a complete, working HTML file
2. It uses the technical stack the original request specified — do NOT switch stacks
3. It exposes window.__arena_state with the fields the request lists (plus
   window.__arena_scene / __arena_camera / __arena_renderer if, and only if, it uses Three.js)
4. The game/scene works when opened in a browser

Write the fixed file to {sandbox_path}/index.html"""


# Track running processes for cancellation
_running_procs: dict[str, asyncio.subprocess.Process] = {}


def cancel_run(run_id: str) -> bool:
    """Cancel a running process. Returns True if found and killed."""
    proc = _running_procs.get(run_id)
    if proc and proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        return True
    return False


def _slugify(name: str) -> str:
    """Convert display name to filesystem-safe slug."""
    return re.sub(r'[^a-zA-Z0-9_-]', '_', name).strip('_')[:40]


def _object_child(parent: dict, key: str, source: str) -> dict:
    value = parent.setdefault(key, {})
    if not isinstance(value, dict):
        raise ValueError(f"{source}.{key} must be an object")
    return value


def apply_generation_parameters(
    harness_id: str,
    generation_config: dict | None,
    env: dict[str, str],
    sandbox_path: Path,
) -> None:
    """Apply validated per-run controls through each CLI's supported config channel."""
    if not generation_config:
        return

    max_tokens = generation_config.get("max_tokens")
    temperature = generation_config.get("temperature")
    error = validate_generation_parameters(
        harness_id, max_tokens=max_tokens, temperature=temperature,
    )
    if error:
        raise ValueError(error)
    if max_tokens is None and temperature is None:
        return

    spec = get_harness_spec(harness_id)
    if spec is None:
        raise ValueError(f"Unknown harness: {harness_id}")
    binary = spec.binary
    if binary == "qwen":
        # Qwen Code reads project-local settings from the working tree.  The
        # directory is hidden from generated-file accounting and persists for
        # continuation runs in the same sandbox.
        path = sandbox_path / ".qwen" / "settings.json"
        config = {}
        if path.exists():
            try:
                config = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ValueError(f"Cannot merge Qwen settings at {path}: {exc}") from exc
        if not isinstance(config, dict):
            raise ValueError(f"Qwen settings at {path} must contain a JSON object")
        model = _object_child(config, "model", "Qwen settings")
        generation = _object_child(model, "generationConfig", "Qwen settings.model")
        sampling = _object_child(generation, "samplingParams", "Qwen settings.model.generationConfig")
        if max_tokens is not None:
            sampling["max_tokens"] = max_tokens
        if temperature is not None:
            sampling["temperature"] = temperature
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config, indent=2), encoding="utf-8")
        return

    if binary == "opencode":
        inline = env.get("OPENCODE_CONFIG_CONTENT", "{}")
        try:
            config = json.loads(inline)
        except ValueError as exc:
            raise ValueError("OPENCODE_CONFIG_CONTENT must contain valid JSON") from exc
        if not isinstance(config, dict):
            raise ValueError("OPENCODE_CONFIG_CONTENT must contain a JSON object")
        if temperature is not None:
            agents = _object_child(config, "agent", "OpenCode config")
            build = _object_child(agents, "build", "OpenCode config.agent")
            build["temperature"] = temperature
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config, separators=(",", ":"))
        if max_tokens is not None:
            env["OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX"] = str(max_tokens)
        return

    if binary == "kimi":
        if max_tokens is not None:
            env["KIMI_MODEL_MAX_COMPLETION_TOKENS"] = str(max_tokens)
        if temperature is not None:
            env["KIMI_MODEL_TEMPERATURE"] = str(temperature)
        return

    # validate_generation_parameters rejects configured values for every other
    # binary, so reaching this branch would mean the capability table drifted.
    raise ValueError(f"No generation-parameter adapter for binary '{binary}'")


@dataclass(slots=True)
class HarnessInvocation:
    """Fully resolved command passed to the shared subprocess runner."""

    spec: HarnessSpec
    args: list[str]
    cwd: str
    env: dict[str, str]
    stdin_payload: bytes | None


def build_harness_invocation(
    harness_id: str,
    prompt: str,
    sandbox_path: Path,
    generation_config: dict | None = None,
) -> HarnessInvocation:
    spec = get_harness_spec(harness_id)
    definition = get_harness_definition(harness_id)
    if spec is None or definition is None or definition.evaluation is None:
        raise ValueError(f"Unknown harness: {harness_id}")

    sandbox_path.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["PATH"] = (
        f"{Path.home()}/.local/bin:{Path.home()}/.kimi-code/bin:/opt/homebrew/bin:"
        f"/usr/local/bin:/usr/bin:/bin:{env.get('PATH', '')}"
    )
    env["QWEN_CODE_SUPPRESS_YOLO_WARNING"] = "1"
    env.setdefault("QODER_MODEL_STREAM_IDLE_TIMEOUT_MS", "600000")
    apply_generation_parameters(harness_id, generation_config, env, sandbox_path)
    profile = definition.evaluation
    resolved = resolve_command(
        binary=definition.binary,
        argv=profile.argv,
        prompt_transport=profile.prompt_transport,
        prompt_flag=profile.prompt_flag,
        cwd_binding=profile.cwd_binding,
        cwd_flag=profile.cwd_flag,
        workspace=sandbox_path,
        prompt=prompt,
        env=env,
    )

    return HarnessInvocation(
        spec=spec,
        args=list(resolved.argv),
        cwd=str(resolved.cwd),
        env=resolved.env,
        stdin_payload=resolved.stdin_payload,
    )


def _append_tail(buffer: bytearray, data: bytes, limit: int) -> None:
    buffer.extend(data)
    if len(buffer) > limit:
        del buffer[:-limit]


def _workspace_signature(path: Path) -> tuple[tuple[str, int, int], ...]:
    """Cheap change signal for generated files; hidden/tool directories are excluded."""
    rows = []
    skip_dirs = {"node_modules", ".git", "__pycache__", ".venv"}
    for root, dirs, filenames in os.walk(path):
        dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
        for filename in filenames:
            if filename.startswith("."):
                continue
            file_path = Path(root) / filename
            try:
                stat = file_path.stat()
            except OSError:
                continue
            rows.append((str(file_path.relative_to(path)), stat.st_size, stat.st_mtime_ns))
    return tuple(sorted(rows))


async def _run_harness_process(
    invocation: HarnessInvocation,
    sandbox_path: Path,
    *,
    timeout: int | None,
    run_id: str | None,
    on_output: Callable[[str], Awaitable[None]] | None,
    before_signature: tuple[tuple[str, int, int], ...],
) -> dict:
    start = time.monotonic()
    metrics = {"tool_calls": 0, "stdout_lines": 0, "stderr_lines": 0}
    effective_timeout = timeout or settings.cli_timeout
    stdout_tail = bytearray()
    stderr_tail = bytearray()
    proc = None
    outcome = "failed"
    error = None
    exit_code = None

    try:
        proc = await asyncio.create_subprocess_exec(
            invocation.spec.binary,
            *invocation.args,
            cwd=invocation.cwd,
            stdin=asyncio.subprocess.PIPE if invocation.stdin_payload is not None else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=invocation.env,
            limit=8 * 1024 * 1024,
        )
        if run_id:
            _running_procs[run_id] = proc

        if invocation.stdin_payload is not None:
            proc.stdin.write(invocation.stdin_payload)
            await proc.stdin.drain()
            proc.stdin.close()

        async def read_stream(stream, is_stderr: bool) -> None:
            while True:
                line = await stream.readline()
                if not line:
                    break
                decoded = line.decode(errors="replace").rstrip("\n")
                if is_stderr:
                    metrics["stderr_lines"] += 1
                    _append_tail(stderr_tail, line, 4_000)
                    continue

                metrics["stdout_lines"] += 1
                _append_tail(stdout_tail, line, 8_000)
                if any(token in decoded for token in (
                    '"tool_use"', '"tool_result"', '"function"', '"type":"tool',
                )):
                    metrics["tool_calls"] += 1
                if on_output:
                    display = _parse_stream_line(decoded)
                    if display:
                        await on_output(display)

        await asyncio.wait_for(
            asyncio.gather(
                read_stream(proc.stdout, False),
                read_stream(proc.stderr, True),
                proc.wait(),
            ),
            timeout=effective_timeout,
        )
        exit_code = proc.returncode
        if exit_code == 0:
            outcome = "completed"
        else:
            error = f"CLI exited with code {exit_code}"
    except asyncio.TimeoutError:
        outcome = "timeout"
        error = f"CLI timed out after {effective_timeout}s"
        if proc and proc.returncode is None:
            proc.kill()
            await proc.wait()
            exit_code = proc.returncode
    except asyncio.CancelledError:
        outcome = "cancelled"
        error = "Cancelled by user"
        if proc and proc.returncode is None:
            proc.kill()
            await proc.wait()
            exit_code = proc.returncode
    except FileNotFoundError:
        outcome = "binary_missing"
        error = f"Binary '{invocation.spec.binary}' not found in PATH. Install it first."
    except Exception as exc:
        outcome = "failed"
        error = f"{type(exc).__name__}: {exc}"
        if proc and proc.returncode is None:
            proc.kill()
            await proc.wait()
            exit_code = proc.returncode
    finally:
        if run_id:
            _running_procs.pop(run_id, None)

    files = _list_files(sandbox_path)
    has_index = (sandbox_path / "index.html").is_file()
    after_signature = _workspace_signature(sandbox_path)
    artifact_changed = after_signature != before_signature
    success = outcome == "completed" and has_index
    stderr_text = bytes(stderr_tail).decode(errors="replace")
    if outcome == "completed" and not has_index:
        error = "No index.html generated"
    elif error and stderr_text:
        error = f"{error}. Stderr: {stderr_text[-500:]}"

    return {
        "success": success,
        "outcome": outcome,
        "exit_code": exit_code,
        "artifact_changed": artifact_changed,
        "error": error,
        "generation_time_ms": int((time.monotonic() - start) * 1000),
        "metrics": metrics,
        "files_created": files,
        "stdout_tail": bytes(stdout_tail).decode(errors="replace")[-2000:],
        "stderr_tail": stderr_text[-1000:],
    }


async def execute_harness(
    harness_id: str,
    prompt: str,
    sandbox_path: Path,
    timeout: int | None = None,
    run_id: str | None = None,
    on_output: Callable[[str], Awaitable[None]] | None = None,
    generation_config: dict | None = None,
) -> dict:
    abs_sandbox = str(sandbox_path.resolve())
    full_prompt = EXECUTION_PROMPT.format(prompt=prompt, sandbox_path=abs_sandbox)
    before_signature = _workspace_signature(sandbox_path)
    invocation = build_harness_invocation(
        harness_id, full_prompt, sandbox_path, generation_config,
    )
    log.info(f"Starting {harness_id} in {sandbox_path}")
    return await _run_harness_process(
        invocation,
        sandbox_path,
        timeout=timeout,
        run_id=run_id,
        on_output=on_output,
        before_signature=before_signature,
    )


async def continue_harness(
    harness_id: str,
    feedback: str,
    sandbox_path: Path,
    timeout: int | None = None,
    run_id: str | None = None,
    on_output: Callable[[str], Awaitable[None]] | None = None,
    generation_config: dict | None = None,
) -> dict:
    """Send a follow-up prompt to fix issues from a previous run."""
    abs_sandbox = str(sandbox_path.resolve())
    full_prompt = CONTINUE_PROMPT.format(feedback=feedback, sandbox_path=abs_sandbox)
    before_signature = _workspace_signature(sandbox_path)
    invocation = build_harness_invocation(
        harness_id, full_prompt, sandbox_path, generation_config,
    )
    log.info(f"Continuing {harness_id} in {sandbox_path}")
    return await _run_harness_process(
        invocation,
        sandbox_path,
        timeout=timeout,
        run_id=run_id,
        on_output=on_output,
        before_signature=before_signature,
    )


def _list_files(path: Path) -> list[str]:
    files = []
    skip_dirs = {"node_modules", ".git", "__pycache__", ".venv"}
    for root, dirs, filenames in os.walk(path):
        dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
        for f in filenames:
            if f.startswith("."):
                continue
            rel = os.path.relpath(os.path.join(root, f), path)
            files.append(rel)
            if len(files) >= 50:
                return sorted(files)
    return sorted(files)


async def check_binary_available(binary: str) -> bool:
    import shutil
    extended_path = f"{Path.home()}/.local/bin:{Path.home()}/.kimi-code/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:{os.environ.get('PATH', '')}"
    return shutil.which(binary, path=extended_path) is not None

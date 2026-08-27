"""Durable, ID-only round execution for frozen authoring lanes."""

import asyncio
import codecs
from collections import deque
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload

from arena_authoring.models import (
    AuthoringAttemptEvent,
    AuthoringCheckpoint,
    AuthoringLane,
    AuthoringLaneExecution,
    AuthoringLaneSet,
    AuthoringManualReviewCell,
    AuthoringManualReviewRevision,
    AuthoringRoundAttempt,
)
from arena_authoring.config import settings
from arena_authoring.services import acp_provider, authoring_adapters, authoring_checkpoints, authoring_lanes, cursor_cloud
from arena_authoring.services.harness_invocation import resolve_command
from arena_authoring.services.owned_process import OwnedProcessSpec, OwnedProcessTree, start_owned_process


class AuthoringExecutionError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class _LiveAttempt:
    def __init__(self) -> None:
        self.task = None
        self.tree: OwnedProcessTree | None = None
        self.remote: tuple[str, str, str] | None = None
        self.acp: acp_provider.AcpRunHandle | None = None
        self.log_snapshot: tuple[list[str], int, int, bool] = ([], 0, 0, False)


class _BoundedRedactingLogCollector:
    """Continuously drain untrusted output without retaining secrets or raw bulk."""

    def __init__(self, max_bytes: int, max_lines: int, redactions: list[str], line_sink=None) -> None:
        self.max_bytes = max_bytes
        self.max_lines = max_lines
        redaction_lines = {
            line
            for value in redactions
            if value
            for line in (value, *value.splitlines())
            if line
        }
        self.redactions = tuple(sorted(redaction_lines, key=len, reverse=True))
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._raw_line_tail = ""
        self._discarding_line = False
        self._lines: deque[str] = deque()
        self.line_count = 0
        self.byte_count = 0
        self.truncated = False
        self.line_sink = line_sink

    def feed(self, chunk: bytes) -> None:
        self._accept_text(self._decoder.decode(chunk, final=False))

    def finish(self) -> tuple[list[str], int, int, bool]:
        self._accept_text(self._decoder.decode(b"", final=True))
        if self._raw_line_tail and not self._discarding_line:
            self._append_line(self._redact(self._raw_line_tail.removesuffix("\r")))
        self._raw_line_tail = ""
        self._discarding_line = False
        return list(self._lines), self.line_count, self.byte_count, self.truncated

    def snapshot(self) -> tuple[list[str], int, int, bool]:
        """Return only fully redacted, complete lines accumulated so far."""
        return list(self._lines), self.line_count, self.byte_count, self.truncated

    def _redact(self, text: str) -> str:
        for value in self.redactions:
            text = text.replace(value, "[redacted]")
        return text

    def _accept_text(self, text: str) -> None:
        if self._discarding_line:
            if "\n" not in text:
                return
            _, text = text.split("\n", 1)
            self._discarding_line = False
        self._raw_line_tail += text
        while "\n" in self._raw_line_tail:
            line, self._raw_line_tail = self._raw_line_tail.split("\n", 1)
            self._append_line(self._redact(line.removesuffix("\r")))
        if len(self._raw_line_tail.encode("utf-8")) > self.max_bytes:
            self.line_count += 1
            self.truncated = True
            self._raw_line_tail = ""
            self._discarding_line = True

    def _append_line(self, line: str) -> None:
        self.line_count += 1
        if self.line_sink is not None:
            self.line_sink(line)
        size = len(line.encode("utf-8")) + 1
        if size > self.max_bytes:
            self.truncated = True
            return
        while self._lines and (len(self._lines) >= self.max_lines or self.byte_count + size > self.max_bytes):
            removed = self._lines.popleft()
            self.byte_count -= len(removed.encode("utf-8")) + 1
            self.truncated = True
        if self.byte_count + size > self.max_bytes:
            self.truncated = True
            return
        self._lines.append(line)
        self.byte_count += size


_LIVE_ATTEMPTS: dict[str, _LiveAttempt] = {}
_RUNNER_LOOP: asyncio.AbstractEventLoop | None = None
_RUNNER_READY = threading.Event()
_RUNNER_LOCK = threading.Lock()
_DSH_ASSISTANT_EVENT_TYPES = frozenset({"assistant/chunk", "assistant/message"})


class _InactivityHeartbeat:
    def __init__(self) -> None:
        self.last_activity = asyncio.get_running_loop().time()
        self.generation = 0
        self.changed = asyncio.Event()

    def touch(self) -> None:
        self.last_activity = asyncio.get_running_loop().time()
        self.generation += 1
        self.changed.set()


def _dsh_session_root(state_directory: Path, attempt_id: str) -> Path:
    root = (state_directory / "dsh-sessions" / attempt_id).resolve()
    if not root.is_relative_to(state_directory.resolve()):
        raise AuthoringExecutionError("workspace_invalid")
    return root


def _filesystem_path(path: Path) -> Path:
    resolved = path.resolve()
    if os.name == "nt" and not str(resolved).startswith("\\\\?\\"):
        return Path("\\\\?\\" + str(resolved))
    return resolved


async def _monitor_dsh_assistant_activity(root: Path, heartbeat: _InactivityHeartbeat) -> None:
    offsets: dict[Path, int] = {}
    tails: dict[Path, bytes] = {}
    scan_root = _filesystem_path(root)
    resolved_root = scan_root.resolve()
    while True:
        try:
            transcripts = list(scan_root.rglob("session.jsonl")) if scan_root.is_dir() and not scan_root.is_symlink() else []
        except OSError:
            transcripts = []
        for transcript in transcripts:
            try:
                if transcript.is_symlink() or not transcript.is_file() or not transcript.resolve().is_relative_to(resolved_root):
                    continue
                size = transcript.stat().st_size
                offset = offsets.get(transcript, 0)
                if size < offset:
                    offset, tails[transcript] = 0, b""
                with transcript.open("rb") as stream:
                    stream.seek(offset)
                    appended = stream.read()
                    offsets[transcript] = stream.tell()
            except OSError:
                continue
            if not appended:
                continue
            records = (tails.get(transcript, b"") + appended).split(b"\n")
            tails[transcript] = records.pop()
            for record in records:
                try:
                    event = json.loads(record)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if isinstance(event, dict) and event.get("type") in _DSH_ASSISTANT_EVENT_TYPES:
                    heartbeat.touch()
        await asyncio.sleep(0.2)


async def _wait_until_complete_or_inactive(completion, heartbeat: _InactivityHeartbeat, timeout: float) -> None:
    loop = asyncio.get_running_loop()
    while not completion.done():
        generation = heartbeat.generation
        remaining = heartbeat.last_activity + timeout - loop.time()
        if remaining <= 0:
            raise asyncio.TimeoutError
        heartbeat.changed.clear()
        if heartbeat.generation != generation:
            continue
        changed = asyncio.create_task(heartbeat.changed.wait())
        try:
            done, _ = await asyncio.wait(
                (completion, changed), timeout=remaining, return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            if not changed.done():
                changed.cancel()
            await asyncio.gather(changed, return_exceptions=True)
        if completion in done:
            await completion
            return
        if not done and heartbeat.generation == generation:
            raise asyncio.TimeoutError


def _execution_runner_loop() -> asyncio.AbstractEventLoop:
    """Keep detached attempts alive beyond an individual ASGI request scope."""
    global _RUNNER_LOOP
    with _RUNNER_LOCK:
        if _RUNNER_LOOP is None:
            _RUNNER_READY.clear()

            def run() -> None:
                global _RUNNER_LOOP
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                _RUNNER_LOOP = loop
                _RUNNER_READY.set()
                loop.run_forever()

            threading.Thread(target=run, name="authoring-execution-runner", daemon=True).start()
    _RUNNER_READY.wait()
    assert _RUNNER_LOOP is not None
    return _RUNNER_LOOP


def _submit_attempt(coroutine):
    return asyncio.run_coroutine_threadsafe(coroutine, _execution_runner_loop())


async def shutdown_authoring_execution() -> None:
    """Stop every owned tree before the control service releases its data paths."""
    live_attempts = list(_LIVE_ATTEMPTS.values())
    for live in live_attempts:
        if live.tree is not None:
            termination = asyncio.run_coroutine_threadsafe(live.tree.terminate_and_reap(), _execution_runner_loop())
            await asyncio.wrap_future(termination)
        if live.remote is not None:
            cancellation = asyncio.run_coroutine_threadsafe(cursor_cloud.cancel_remote(live.remote), _execution_runner_loop())
            try:
                await asyncio.wrap_future(cancellation)
            except Exception:
                pass
        if live.acp is not None:
            cancellation = asyncio.run_coroutine_threadsafe(live.acp.cancel(), _execution_runner_loop())
            try:
                await asyncio.wrap_future(cancellation)
            except Exception:
                pass
        if live.task is not None and not live.task.done():
            live.task.cancel()
    for live in live_attempts:
        if live.task is not None:
            try:
                await asyncio.wrap_future(live.task)
            except (asyncio.CancelledError, Exception):
                pass
    # concurrent.futures marks cancellation before the runner's finally block
    # has disposed its isolated SQLite handle; let that cleanup finish.
    await asyncio.sleep(0.1)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _lane_paths(lane_set_id: str, ordinal: int) -> tuple[Path, Path]:
    root = authoring_lanes._owned_root(lane_set_id) / f"lane-{ordinal}"
    workspace = (root / "workspace").resolve()
    checkpoints = (root / "checkpoints").resolve()
    if not workspace.is_relative_to(root.resolve()) or not checkpoints.is_relative_to(root.resolve()):
        raise AuthoringExecutionError("workspace_invalid")
    return workspace, checkpoints


def _lane_state_path(lane_set_id: str, ordinal: int) -> Path:
    root = authoring_lanes._owned_root(lane_set_id) / f"lane-{ordinal}"
    state = (root / "state").resolve()
    if not state.is_relative_to(root.resolve()):
        raise AuthoringExecutionError("workspace_invalid")
    return state


def _attempt_log_path(lane_set_id: str, ordinal: int, attempt_id: str) -> Path:
    root = authoring_lanes._owned_root(lane_set_id) / f"lane-{ordinal}"
    logs = (root / "logs").resolve()
    path = (logs / f"attempt-{attempt_id}.jsonl").resolve()
    if not logs.is_relative_to(root.resolve()) or not path.is_relative_to(logs):
        raise AuthoringExecutionError("workspace_invalid")
    return path


def _launch_workspace(workspace: Path) -> None:
    """Open an already-authorized local workspace without invoking a shell."""
    if os.name == "nt":
        os.startfile(str(workspace))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(workspace)], start_new_session=True)
    else:
        subprocess.Popen(["xdg-open", str(workspace)], start_new_session=True)


def _round_prompt(lane_set: AuthoringLaneSet, position: int) -> str:
    rounds = lane_set.frozen_snapshot_json.get("rounds", []) if isinstance(lane_set.frozen_snapshot_json, dict) else []
    for ordinal, round_data in enumerate(rounds, start=1):
        if isinstance(round_data, dict) and round_data.get("position", ordinal) == position and isinstance(round_data.get("prompt"), str):
            return round_data["prompt"]
    raise AuthoringExecutionError("round_not_found")


def _agent_history(lines: list) -> list[str]:
    messages: dict[str, str] = {}
    cursor_deltas: list[str] = []
    acp_messages: dict[str, str] = {}
    for index, line in enumerate(lines):
        if not isinstance(line, str):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        item = event.get("item") if isinstance(event, dict) else None
        if (
            isinstance(event, dict)
            and event.get("type") in {"item.started", "item.completed"}
            and isinstance(item, dict)
            and item.get("type") == "agent_message"
            and isinstance(item.get("text"), str)
            and item["text"].strip()
        ):
            messages[str(item.get("id") or f"event-{index}")] = item["text"].strip()
        if isinstance(event, dict) and event.get("type") == "assistant":
            message = event.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list):
                cursor_deltas.extend(
                    part["text"] for part in content
                    if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
                )
        if isinstance(event, dict) and event.get("type") == "acp_session_update":
            update = event.get("update")
            content = update.get("content") if isinstance(update, dict) else None
            if (
                isinstance(update, dict)
                and update.get("sessionUpdate") == "agent_message_chunk"
                and isinstance(content, dict)
                and content.get("type") == "text"
                and isinstance(content.get("text"), str)
            ):
                message_id = str(update.get("messageId") or "acp-agent-message")
                acp_messages[message_id] = acp_messages.get(message_id, "") + content["text"]
    cursor_message = "".join(cursor_deltas).strip()
    return [
        *messages.values(),
        *([cursor_message] if cursor_message else []),
        *(message.strip() for message in acp_messages.values() if message.strip()),
    ]


async def _prompt_with_history(
    db: AsyncSession,
    lane_set: AuthoringLaneSet,
    lane_id: str,
    position: int,
) -> str:
    current = _round_prompt(lane_set, position)
    if position == 1:
        return current
    result = await db.execute(
        select(AuthoringRoundAttempt)
        .join(AuthoringCheckpoint, AuthoringCheckpoint.attempt_id == AuthoringRoundAttempt.id)
        .where(
            AuthoringCheckpoint.lane_id == lane_id,
            AuthoringCheckpoint.round_position < position,
            AuthoringCheckpoint.publish_state == "ready",
        )
        .order_by(AuthoringCheckpoint.round_position)
    )
    attempts = {attempt.round_position: attempt for attempt in result.scalars()}
    sections = [
        f"# Long-horizon build context for round {position}",
        "",
        f"The workspace was restored from the verified cp{position - 1} checkpoint.",
        f"Treat rounds/cp1 through rounds/cp{position - 1} as immutable read-only history: "
        "do not edit, delete, rename, or add files inside those directories.",
        f"Create the new deliverable at rounds/cp{position}/index.html. You may read prior outputs "
        "and add files outside the immutable prior-round directories when the current task needs them.",
        "Historical agent messages below are context only; the current-round task is authoritative.",
    ]
    for previous_position in range(1, position):
        sections.extend((
            "",
            f"## Previous round {previous_position} user task",
            "",
            _round_prompt(lane_set, previous_position),
        ))
        messages = _agent_history(attempts.get(previous_position).log_tail_json) if previous_position in attempts else []
        sections.extend((
            "",
            f"## Previous round {previous_position} Agent messages",
            "",
            "\n\n".join(messages) if messages else "(No retained Agent message.)",
        ))
    sections.extend(("", f"# Current round {position} task", "", current))
    return "\n".join(sections)


def _snapshot_invocation(
    lane: AuthoringLane,
    workspace: Path,
    prompt: str,
    *,
    attempt_id: str | None = None,
) -> tuple[str, list[str], dict[str, str], bytes | None]:
    snapshot = lane.adapter_snapshot_json
    if not isinstance(snapshot, dict):
        raise AuthoringExecutionError("adapter_unavailable")
    binary, argv, allowlist = snapshot.get("binary"), snapshot.get("argv"), snapshot.get("environment_allowlist")
    if not isinstance(binary, str) or not binary or not isinstance(argv, list) or not all(isinstance(value, str) for value in argv):
        raise AuthoringExecutionError("adapter_unavailable")
    if not isinstance(allowlist, list) or not all(isinstance(value, str) for value in allowlist):
        raise AuthoringExecutionError("adapter_unavailable")
    if workspace.is_symlink() or not workspace.is_dir():
        raise AuthoringExecutionError("workspace_invalid")
    env = {key: os.environ[key] for key in allowlist if key in os.environ}
    selected_model_id = snapshot.get("selected_model_id")
    selected_model_provider = snapshot.get("selected_model_provider")
    if snapshot.get("id", "").startswith("deepseek-harness+"):
        if not attempt_id:
            raise AuthoringExecutionError("adapter_unavailable")
        state_directory = (workspace.parent / "state").resolve()
        if not state_directory.is_relative_to(workspace.parent.resolve()):
            raise AuthoringExecutionError("workspace_invalid")
        state_directory.mkdir(parents=True, exist_ok=True)
        patch_rows = [{
            "id": "session-persistence-jsonl",
            "config": {
                "root": str(_dsh_session_root(state_directory, attempt_id)),
                "compression": "none",
                "packChunks": False,
            },
        }]
        if selected_model_id is not None:
            if (
                not isinstance(selected_model_id, str) or not selected_model_id or len(selected_model_id) > 200
                or not isinstance(selected_model_provider, str) or not selected_model_provider or len(selected_model_provider) > 200
                or any(ord(character) < 32 for character in selected_model_id + selected_model_provider)
            ):
                raise AuthoringExecutionError("adapter_unavailable")
            patch_rows.append({
                "id": "agent-default-model",
                "config": {"provider": selected_model_provider, "model": selected_model_id},
            })
        dsh_patch = state_directory / f"dsh-attempt-{attempt_id}.patch.yml"
        temporary = state_directory / f".{dsh_patch.name}-{os.getpid()}.tmp"
        temporary.write_text(json.dumps(patch_rows, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, dsh_patch)
        argv = [*argv, "--patch", str(dsh_patch)]
    explicit_parameters = {
        name: item["value"]
        for name, item in lane.generation_parameters_json.items()
        if isinstance(item, dict) and item.get("source") == "explicit" and "value" in item
    }
    if explicit_parameters and snapshot.get("id") != "builtin-python":
        from arena_authoring.services.generation_parameters import apply_generation_parameters

        apply_generation_parameters(snapshot["id"], explicit_parameters, env, workspace)
    try:
        resolved = resolve_command(
            binary=binary,
            argv=argv,
            prompt_transport=snapshot.get("prompt_transport"),
            prompt_flag=snapshot.get("prompt_flag"),
            cwd_binding=snapshot.get("cwd_binding"),
            cwd_flag=snapshot.get("cwd_flag"),
            workspace=workspace,
            prompt=prompt,
            env=env,
        )
    except (TypeError, ValueError) as error:
        raise AuthoringExecutionError("adapter_unavailable") from error
    binary, argv = authoring_adapters.resolve_authoring_command(resolved.binary, resolved.argv, resolved.env)
    return binary, list(argv), resolved.env, resolved.stdin_payload


async def _run_owned_process(
    binary: str,
    argv: list[str],
    workspace: Path,
    env: dict[str, str],
    stdin: bytes | None,
    on_tree=None,
    on_output=None,
    line_sink=None,
    assistant_activity_root: Path | None = None,
) -> tuple[int | None, list[str], int, int, bool]:
    """Run one explicitly-owned tree and expose it only to its live attempt."""
    spec = OwnedProcessSpec(
        binary=binary,
        argv=tuple(argv),
        cwd=workspace,
        env=env,
        stdin=stdin,
        wall_timeout_seconds=settings.authoring_attempt_wall_timeout_seconds,
        log_max_bytes=settings.authoring_log_max_bytes,
    )
    tree = await start_owned_process(spec)
    if on_tree is not None:
        on_tree(tree)
    process = tree.process
    assert process.stdout is not None and process.stderr is not None and process.stdin is not None
    if stdin is not None:
        process.stdin.write(stdin)
        await process.stdin.drain()
    process.stdin.close()
    prompt_secret = stdin.decode("utf-8", errors="replace") if stdin is not None else None
    collector = _BoundedRedactingLogCollector(
        spec.log_max_bytes,
        spec.log_max_lines,
        [*env.values(), str(workspace.resolve()), binary, *argv]
        + ([prompt_secret] if prompt_secret else []),
        line_sink=line_sink,
    )
    heartbeat = _InactivityHeartbeat()

    async def drain(stream) -> None:
        while chunk := await stream.read(4096):
            collector.feed(chunk)
            if assistant_activity_root is None:
                heartbeat.touch()
            if on_output is not None:
                on_output(collector.snapshot())

    readers = [asyncio.create_task(drain(process.stdout)), asyncio.create_task(drain(process.stderr))]
    activity_monitor = (
        asyncio.create_task(_monitor_dsh_assistant_activity(assistant_activity_root, heartbeat))
        if assistant_activity_root is not None
        else None
    )
    completion = asyncio.gather(process.wait(), *readers)
    timed_out = False
    try:
        await _wait_until_complete_or_inactive(completion, heartbeat, spec.wall_timeout_seconds)
    except asyncio.TimeoutError:
        timed_out = True
        await asyncio.shield(tree.terminate_and_reap())
        await asyncio.gather(completion, return_exceptions=True)
    except asyncio.CancelledError:
        await asyncio.shield(tree.terminate_and_reap())
        await asyncio.gather(completion, return_exceptions=True)
        raise
    finally:
        if activity_monitor is not None:
            activity_monitor.cancel()
            await asyncio.gather(activity_monitor, return_exceptions=True)
        for reader in readers:
            if not reader.done():
                reader.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        if not tree._closed:
            await tree.close()
        if on_tree is not None:
            on_tree(None)
    lines, line_count, byte_count, truncated = collector.finish()
    if on_output is not None:
        on_output((lines, line_count, byte_count, truncated))
    return (None if timed_out else process.returncode, lines, line_count, byte_count, truncated)


def _publish_checkpoint(workspace: Path, checkpoints: Path, attempt: AuthoringRoundAttempt) -> tuple[str, str, str, str, int]:
    try:
        publication = authoring_checkpoints.publish_checkpoint(workspace, checkpoints, attempt, attempt.lane_id)
    except authoring_checkpoints.CheckpointPublicationError as error:
        raise AuthoringExecutionError(error.code) from error
    return publication.id, publication.manifest_sha256, publication.artifact_sha256, publication.entry_path, publication.file_count


def _checkpoint_path(checkpoints: Path, checkpoint: AuthoringCheckpoint) -> Path:
    return checkpoints / f"cp-{checkpoint.round_position}-{checkpoint.attempt_id}"


def _verify_checkpoint(checkpoints: Path, checkpoint: AuthoringCheckpoint) -> bool:
    return authoring_checkpoints.verify_checkpoint(checkpoints, checkpoint).valid


def _round_output_state(root: Path, position: int) -> list[tuple[str, int, str]] | None:
    output = root / "rounds" / f"cp{position}"
    if not output.exists():
        return None
    if output.is_symlink() or not output.is_dir():
        return [("<invalid-round-output>", -1, "")]
    state = []
    for path in sorted(output.rglob("*")):
        if path.is_symlink() or not path.is_file():
            if path.is_symlink():
                return [("<invalid-round-output>", -1, "")]
            continue
        payload = path.read_bytes()
        state.append((path.relative_to(output).as_posix(), len(payload), _hash_bytes(payload)))
    return state


def _previous_round_outputs_unchanged(
    workspace: Path,
    predecessor_root: Path,
    round_position: int,
) -> bool:
    for position in range(1, round_position):
        expected = _round_output_state(predecessor_root, position)
        if expected is not None and _round_output_state(workspace, position) != expected:
            return False
    return True


def _promote_workspace(workspace: Path, replacement: Path) -> None:
    state = workspace.parent / "state"
    state.mkdir(exist_ok=True)
    backup = state / f"{workspace.name}.backup-{uuid.uuid4().hex}"
    workspace_moved = False
    try:
        if workspace.exists():
            os.replace(workspace, backup)
            workspace_moved = True
        try:
            os.replace(replacement, workspace)
        except OSError:
            # Windows can reject a directory replacement briefly even after the destination was
            # moved away. Copying from the verified staging tree keeps the old workspace in backup
            # until the new one is complete, so a failed rebuild never strands the lane root.
            shutil.copytree(replacement, workspace)
            shutil.rmtree(replacement)
    except Exception:
        if workspace_moved:
            if workspace.exists():
                shutil.rmtree(workspace, ignore_errors=True)
            try:
                os.replace(backup, workspace)
            except OSError:
                shutil.copytree(backup, workspace)
                shutil.rmtree(backup, ignore_errors=True)
        raise
    else:
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
    finally:
        if replacement.exists():
            shutil.rmtree(replacement, ignore_errors=True)


def _restore_checkpoint(workspace: Path, checkpoints: Path, checkpoint: AuthoringCheckpoint, *, seed: bool = False) -> None:
    source = _checkpoint_path(checkpoints, checkpoint)
    if not _verify_checkpoint(checkpoints, checkpoint):
        raise AuthoringExecutionError("checkpoint_invalid")
    state = workspace.parent / "state"
    state.mkdir(exist_ok=True)
    replacement = state / f"{workspace.name}.restore-{uuid.uuid4().hex}"
    try:
        shutil.copytree(source, replacement, ignore=shutil.ignore_patterns(".manifest.json"))
        if seed:
            authoring_lanes.seed_lane_workspace(replacement)
        _promote_workspace(workspace, replacement)
    finally:
        if replacement.exists():
            shutil.rmtree(replacement, ignore_errors=True)


def _reset_workspace(workspace: Path) -> None:
    state = workspace.parent / "state"
    state.mkdir(exist_ok=True)
    replacement = state / f"{workspace.name}.reset-{uuid.uuid4().hex}"
    try:
        replacement.mkdir()
        authoring_lanes.seed_lane_workspace(replacement)
        _promote_workspace(workspace, replacement)
    finally:
        if replacement.exists():
            shutil.rmtree(replacement, ignore_errors=True)


async def _append_event(db: AsyncSession, attempt: AuthoringRoundAttempt, event_type: str, generation: int, *, from_status: str | None = None, to_status: str | None = None, reason_code: str | None = None) -> None:
    sequence = (await db.scalar(select(func.count(AuthoringAttemptEvent.id)).where(AuthoringAttemptEvent.attempt_id == attempt.id))) + 1
    db.add(AuthoringAttemptEvent(attempt_id=attempt.id, sequence=sequence, event_type=event_type, from_status=from_status, to_status=to_status, reason_code=reason_code, state_generation=generation))


async def _load_lane(db: AsyncSession, draft_id: str, lane_set_id: str, lane_id: str) -> tuple[AuthoringLaneSet, AuthoringLane]:
    result = await db.execute(
        select(AuthoringLaneSet)
        .where(AuthoringLaneSet.id == lane_set_id, AuthoringLaneSet.draft_id == draft_id)
        .options(
            selectinload(AuthoringLaneSet.lanes).selectinload(AuthoringLane.execution),
        )
    )
    lane_set = result.unique().scalar_one_or_none()
    lane = next((item for item in lane_set.lanes if item.id == lane_id), None) if lane_set else None
    if lane_set is None or lane is None:
        raise AuthoringExecutionError("not_found")
    return lane_set, lane


def _runner_sessions(db: AsyncSession):
    """Give the detached runner a fresh session, never the request session."""
    if db.bind is None:
        raise AuthoringExecutionError("runner_unavailable")
    engine = create_async_engine(str(db.bind.url))
    return async_sessionmaker(engine, expire_on_commit=False), engine


async def _set_running(db: AsyncSession, lane_id: str, attempt_id: str, owner_token: str, generation: int) -> bool:
    claimed = await db.execute(
        update(AuthoringLaneExecution)
        .where(
            AuthoringLaneExecution.lane_id == lane_id,
            AuthoringLaneExecution.active_attempt_id == attempt_id,
            AuthoringLaneExecution.state_generation == generation,
            AuthoringLaneExecution.status == "starting",
        )
        .values(status="running")
    )
    attempt = await db.execute(
        update(AuthoringRoundAttempt)
        .where(
            AuthoringRoundAttempt.id == attempt_id,
            AuthoringRoundAttempt.owner_token == owner_token,
            AuthoringRoundAttempt.status == "starting",
        )
        .values(status="running")
    )
    if claimed.rowcount != 1 or attempt.rowcount != 1:
        await db.rollback()
        return False
    await db.commit()
    return True


async def _claim_publication(db: AsyncSession, lane_id: str, attempt_id: str, owner_token: str, generation: int) -> bool:
    claimed = await db.execute(
        update(AuthoringLaneExecution)
        .where(
            AuthoringLaneExecution.lane_id == lane_id,
            AuthoringLaneExecution.active_attempt_id == attempt_id,
            AuthoringLaneExecution.state_generation == generation,
            AuthoringLaneExecution.status.in_(("starting", "running")),
        )
        .values(status="publishing")
    )
    attempt = await db.execute(
        update(AuthoringRoundAttempt)
        .where(
            AuthoringRoundAttempt.id == attempt_id,
            AuthoringRoundAttempt.owner_token == owner_token,
            AuthoringRoundAttempt.status.in_(("starting", "running")),
        )
        .values(status="publishing")
    )
    if claimed.rowcount != 1 or attempt.rowcount != 1:
        await db.rollback()
        return False
    await db.commit()
    return True


async def _write_terminal(
    db: AsyncSession,
    *,
    lane_id: str,
    attempt_id: str,
    owner_token: str,
    generation: int,
    status: str,
    reason: str | None,
    next_round_position: int | None = None,
    checkpoint: AuthoringCheckpoint | None = None,
    process_result: tuple[int | None, list[str], int, int, bool] | None = None,
) -> bool:
    """The only terminal writer: its owner-token/generation CAS chooses the winner."""
    execution_values = {
        "status": status,
        "active_attempt_id": None,
        "state_generation": AuthoringLaneExecution.state_generation + 1,
    }
    if next_round_position is not None:
        execution_values["next_round_position"] = next_round_position
    claimed = await db.execute(
        update(AuthoringLaneExecution)
        .where(
            AuthoringLaneExecution.lane_id == lane_id,
            AuthoringLaneExecution.active_attempt_id == attempt_id,
            AuthoringLaneExecution.state_generation == generation,
            AuthoringLaneExecution.status.in_(("starting", "running", "publishing")),
        )
        .values(**execution_values)
    )
    if claimed.rowcount != 1:
        await db.rollback()
        return False
    attempt_values = {"status": status, "terminal_reason": reason, "finished_at": _now()}
    if process_result is not None:
        exit_code, lines, line_count, byte_count, truncated = process_result
        attempt_values.update({
            "exit_code": exit_code,
            "log_tail_json": lines,
            "log_line_count": line_count,
            "log_byte_count": byte_count,
            "log_truncated": truncated,
        })
    updated_attempt = await db.execute(
        update(AuthoringRoundAttempt)
        .where(
            AuthoringRoundAttempt.id == attempt_id,
            AuthoringRoundAttempt.owner_token == owner_token,
            AuthoringRoundAttempt.status.in_(("starting", "running", "publishing")),
        )
        .values(**attempt_values)
    )
    if updated_attempt.rowcount != 1:
        await db.rollback()
        return False
    attempt = await db.scalar(select(AuthoringRoundAttempt).where(AuthoringRoundAttempt.id == attempt_id))
    execution = await db.scalar(select(AuthoringLaneExecution).where(AuthoringLaneExecution.lane_id == lane_id))
    if attempt is None or execution is None:
        await db.rollback()
        return False
    if checkpoint is not None:
        db.add(checkpoint)
    await _append_event(
        db,
        attempt,
        "published" if checkpoint is not None else "terminal",
        execution.state_generation,
        from_status="running",
        to_status=status,
        reason_code=reason,
    )
    await db.commit()
    return True


async def _run_attempt(
    sessions,
    engine,
    *,
    lane_id: str,
    attempt_id: str,
    owner_token: str,
    generation: int,
    workspace: Path,
    checkpoints: Path,
    binary: str,
    argv: list[str],
    env: dict[str, str],
    stdin: bytes | None,
    execution_mode: str,
    prompt: str,
    state_directory: Path,
    adapter_identity: str,
    acp_model_id: str | None,
    acp_mode_id: str | None,
    selected_model_id: str | None,
    round_position: int,
    predecessor_checkpoint_id: str | None,
    prompt_sha256: str,
    full_log_path: Path,
) -> None:
    live = _LIVE_ATTEMPTS[attempt_id]
    # A failed round is diagnosed from its exit code and bounded log, so the terminal write keeps
    # whatever the process produced before the failure instead of only its reason code.
    result: tuple[int | None, list[str], int, int, bool] | None = None
    full_log = None
    try:
        full_log_path.parent.mkdir(parents=True, exist_ok=True)
        full_log = full_log_path.open("x", encoding="utf-8", newline="\n")

        def write_full_log(line: str) -> None:
            assert full_log is not None
            full_log.write(line + "\n")
            full_log.flush()

        write_full_log(json.dumps({
            "type": "arena_user_message",
            "role": "user",
            "round_position": round_position,
            "content": prompt,
        }, ensure_ascii=False))
        async with sessions() as db:
            if not await _set_running(db, lane_id, attempt_id, owner_token, generation):
                return

        def set_tree(tree: OwnedProcessTree | None) -> None:
            live.tree = tree

        def set_output(snapshot: tuple[list[str], int, int, bool]) -> None:
            live.log_snapshot = snapshot

        if execution_mode == "cursor_cloud":
            def set_remote(remote: tuple[str, str, str] | None) -> None:
                live.remote = remote

            try:
                arguments = (
                    workspace, prompt, round_position,
                    settings.authoring_checkpoint_max_bytes,
                    settings.authoring_log_max_bytes,
                    set_output, set_remote,
                )
                result = (
                    await cursor_cloud.run_round(*arguments, model_id=selected_model_id)
                    if selected_model_id is not None
                    else await cursor_cloud.run_round(*arguments)
                )
            except cursor_cloud.CursorCloudError as error:
                raise AuthoringExecutionError(error.code) from error
        elif execution_mode == "acp_process":
            collector = _BoundedRedactingLogCollector(
                settings.authoring_log_max_bytes,
                200,
                [*env.values(), str(workspace.resolve()), binary, *argv, prompt],
                line_sink=write_full_log,
            )

            def record_event(event: dict) -> None:
                collector.feed((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
                set_output(collector.snapshot())

            def set_acp(handle: acp_provider.AcpRunHandle | None) -> None:
                live.acp = handle

            try:
                await acp_provider.run_round(
                    binary=binary,
                    argv=argv,
                    workspace=workspace,
                    state_directory=state_directory,
                    env=env,
                    prompt=prompt,
                    round_position=round_position,
                    adapter_identity=adapter_identity,
                    model_id=acp_model_id,
                    mode_id=acp_mode_id,
                    wall_timeout_seconds=settings.authoring_attempt_wall_timeout_seconds,
                    log_max_bytes=settings.authoring_log_max_bytes,
                    on_event=record_event,
                    on_handle=set_acp,
                )
                lines, line_count, byte_count, truncated = collector.finish()
                result = (0, lines, line_count, byte_count, truncated)
                set_output((lines, line_count, byte_count, truncated))
            except acp_provider.AcpProviderError as error:
                lines, line_count, byte_count, truncated = collector.finish()
                result = (
                    None if error.code == "wall_timeout" else 1,
                    lines,
                    line_count,
                    byte_count,
                    truncated,
                )
                set_output((lines, line_count, byte_count, truncated))
                raise AuthoringExecutionError(error.code) from error
        else:
            assistant_activity_root = (
                _dsh_session_root(state_directory, attempt_id)
                if adapter_identity.startswith("deepseek-harness+")
                else None
            )
            result = await _run_owned_process(
                binary,
                argv,
                workspace,
                env,
                stdin,
                on_tree=set_tree,
                on_output=set_output,
                line_sink=write_full_log,
                assistant_activity_root=assistant_activity_root,
            )
        if execution_mode == "cursor_cloud":
            for line in result[1]:
                write_full_log(line)
        exit_code = result[0]
        if exit_code is None:
            raise AuthoringExecutionError("wall_timeout")
        if exit_code != 0:
            raise AuthoringExecutionError("process_failed")
        async with sessions() as db:
            if predecessor_checkpoint_id is not None:
                predecessor = await db.scalar(select(AuthoringCheckpoint).where(
                    AuthoringCheckpoint.id == predecessor_checkpoint_id,
                    AuthoringCheckpoint.lane_id == lane_id,
                    AuthoringCheckpoint.publish_state == "ready",
                ))
                verification = authoring_checkpoints.verify_checkpoint(checkpoints, predecessor) if predecessor else None
                if verification is None or not verification.valid or verification.root is None:
                    raise AuthoringExecutionError("checkpoint_invalid")
                if not _previous_round_outputs_unchanged(workspace, verification.root, round_position):
                    _restore_checkpoint(workspace, checkpoints, predecessor, seed=True)
                    raise AuthoringExecutionError("previous_round_modified")
            if not await _claim_publication(db, lane_id, attempt_id, owner_token, generation):
                return
            attempt = await db.scalar(select(AuthoringRoundAttempt).where(AuthoringRoundAttempt.id == attempt_id))
            if attempt is None:
                return
            checkpoint_id, manifest_sha, artifact_sha, entry_path, file_count = _publish_checkpoint(workspace, checkpoints, attempt)
            checkpoint = AuthoringCheckpoint(
                id=checkpoint_id,
                lane_id=lane_id,
                round_position=round_position,
                attempt_id=attempt_id,
                predecessor_checkpoint_id=predecessor_checkpoint_id,
                prompt_sha256=prompt_sha256,
                manifest_sha256=manifest_sha,
                artifact_sha256=artifact_sha,
                entry_path=entry_path,
                file_count=file_count,
                publish_state="ready",
            )
            await _write_terminal(
                db,
                lane_id=lane_id,
                attempt_id=attempt_id,
                owner_token=owner_token,
                generation=generation,
                status="succeeded",
                reason=None,
                next_round_position=round_position + 1,
                checkpoint=checkpoint,
                process_result=result,
            )
    except asyncio.CancelledError:
        raise
    except AuthoringExecutionError as error:
        if execution_mode == "acp_process":
            acp_provider.clear_session_state(state_directory)
        async with sessions() as db:
            await _write_terminal(
                db,
                lane_id=lane_id,
                attempt_id=attempt_id,
                owner_token=owner_token,
                generation=generation,
                status="timed_out" if error.code == "wall_timeout" else "failed",
                reason=error.code,
                process_result=result,
            )
    except Exception:
        async with sessions() as db:
            await _write_terminal(
                db,
                lane_id=lane_id,
                attempt_id=attempt_id,
                owner_token=owner_token,
                generation=generation,
                status="failed",
                reason="runner_failed",
                process_result=result,
            )
    finally:
        if full_log is not None:
            full_log.close()
        _LIVE_ATTEMPTS.pop(attempt_id, None)
        await engine.dispose()


async def start_round_attempt(db: AsyncSession, draft_id: str, lane_set_id: str, lane_id: str, round_position: int, expected_draft_revision: int, expected_state_generation: int, *, workspace_prepared: bool = False) -> dict:
    lane_set, lane = await _load_lane(db, draft_id, lane_set_id, lane_id)
    if lane_set.draft_revision != expected_draft_revision:
        raise AuthoringExecutionError("stale_revision")
    if lane_set.initialization_state != "ready" or round_position < 1:
        raise AuthoringExecutionError("lane_unavailable")
    spec = authoring_adapters.get_authoring_adapter_spec(lane.adapter_id)
    if spec is None:
        raise AuthoringExecutionError("adapter_unavailable")
    availability = await authoring_adapters.authoring_adapter_status(spec)
    if not availability.eligible or not availability.version:
        raise AuthoringExecutionError("adapter_unavailable")
    execution = lane.execution or AuthoringLaneExecution(lane_id=lane.id)
    if lane.execution is None:
        db.add(execution)
        await db.flush()
    if execution.state_generation != expected_state_generation or execution.status not in {"ready", "succeeded", "failed", "cancelled", "timed_out", "interrupted"} or execution.next_round_position != round_position:
        raise AuthoringExecutionError("stale_state")
    prompt = await _prompt_with_history(db, lane_set, lane.id, round_position)
    ordinal = (await db.scalar(select(func.count(AuthoringRoundAttempt.id)).where(AuthoringRoundAttempt.lane_id == lane.id, AuthoringRoundAttempt.round_position == round_position))) + 1
    predecessor = (await db.scalar(select(AuthoringCheckpoint).where(AuthoringCheckpoint.lane_id == lane.id, AuthoringCheckpoint.round_position == round_position - 1))) if round_position > 1 else None
    workspace, checkpoints = _lane_paths(lane_set.id, lane.ordinal)
    state_directory = _lane_state_path(lane_set.id, lane.ordinal)
    if not workspace_prepared:
        try:
            if round_position == 1:
                _reset_workspace(workspace)
            elif predecessor is None:
                raise AuthoringExecutionError("predecessor_missing")
            else:
                _restore_checkpoint(workspace, checkpoints, predecessor, seed=True)
        except AuthoringExecutionError as error:
            if round_position == 1 or error.code != "checkpoint_invalid":
                raise
            execution.status, execution.active_attempt_id, execution.blocking_reason_code = "blocked", None, "checkpoint_invalid"
            await db.commit()
            raise
        except OSError as error:
            raise AuthoringExecutionError("workspace_invalid") from error
    attempt = AuthoringRoundAttempt(lane_id=lane.id, round_position=round_position, attempt_ordinal=ordinal, status="starting", predecessor_checkpoint_id=predecessor.id if predecessor else None, prompt_sha256=_hash_bytes(prompt.encode("utf-8")), adapter_id=lane.adapter_id, adapter_version=lane.adapter_version, generation_parameters_json=lane.generation_parameters_json, environment_policy_id=lane.environment_policy_id, owner_token=secrets.token_hex(16), started_at=_now())
    db.add(attempt)
    await db.flush()
    execution.status, execution.active_attempt_id, execution.state_generation = "starting", attempt.id, execution.state_generation + 1
    await _append_event(db, attempt, "admitted", execution.state_generation, to_status="starting")
    snapshot = lane.adapter_snapshot_json if isinstance(lane.adapter_snapshot_json, dict) else {}
    execution_mode = snapshot.get("execution_mode", "local_process")
    if execution_mode == "cursor_cloud":
        binary, argv, env, stdin = "", [], {}, None
    elif execution_mode == "local_process":
        binary, argv, env, stdin = _snapshot_invocation(lane, workspace, prompt, attempt_id=attempt.id)
    elif execution_mode == "acp_process":
        binary, argv, env, _ = _snapshot_invocation(lane, workspace, "", attempt_id=attempt.id)
        stdin = None
    else:
        raise AuthoringExecutionError("adapter_unavailable")
    await db.commit()
    live = _LiveAttempt()
    _LIVE_ATTEMPTS[attempt.id] = live
    runner_sessions, runner_engine = _runner_sessions(db)
    live.task = _submit_attempt(_run_attempt(
        runner_sessions,
        runner_engine,
        lane_id=lane.id,
        attempt_id=attempt.id,
        owner_token=attempt.owner_token,
        generation=execution.state_generation,
        workspace=workspace,
        checkpoints=checkpoints,
        binary=binary,
        argv=argv,
        env=env,
        stdin=stdin,
        execution_mode=execution_mode,
        prompt=prompt,
        state_directory=state_directory,
        adapter_identity=f"{lane.adapter_id}@{lane.adapter_version}",
        acp_model_id=snapshot.get("acp_model_id"),
        acp_mode_id=snapshot.get("acp_mode_id"),
        selected_model_id=snapshot.get("selected_model_id"),
        round_position=round_position,
        predecessor_checkpoint_id=attempt.predecessor_checkpoint_id,
        prompt_sha256=attempt.prompt_sha256,
        full_log_path=_attempt_log_path(lane_set.id, lane.ordinal, attempt.id),
    ))
    return {"attempt_id": attempt.id, "state_generation": execution.state_generation}


async def retry_attempt(db: AsyncSession, draft_id: str, lane_set_id: str, attempt_id: str, expected_draft_revision: int, expected_state_generation: int) -> dict:
    attempt = await db.scalar(select(AuthoringRoundAttempt).where(AuthoringRoundAttempt.id == attempt_id))
    if attempt is None or attempt.status not in {"failed", "cancelled", "timed_out", "interrupted"}:
        raise AuthoringExecutionError("stale_state")
    lane_set, lane = await _load_lane(db, draft_id, lane_set_id, attempt.lane_id)
    return await start_round_attempt(db, draft_id, lane_set.id, lane.id, attempt.round_position, expected_draft_revision, expected_state_generation)


async def resume_lane(db: AsyncSession, draft_id: str, lane_set_id: str, lane_id: str, expected_draft_revision: int, expected_state_generation: int) -> dict:
    lane_set, lane = await _load_lane(db, draft_id, lane_set_id, lane_id)
    execution = lane.execution
    if execution is None:
        raise AuthoringExecutionError("stale_state")
    return await start_round_attempt(db, draft_id, lane_set.id, lane.id, execution.next_round_position, expected_draft_revision, expected_state_generation)


async def rebuild_round(
    db: AsyncSession,
    draft_id: str,
    lane_set_id: str,
    lane_id: str,
    round_position: int,
    predecessor_checkpoint_id: str | None,
    expected_draft_revision: int,
    expected_state_generation: int,
) -> dict:
    """Rewind the current checkpoint chain, then start one new attempt from the chosen base."""
    lane_set, lane = await _load_lane(db, draft_id, lane_set_id, lane_id)
    execution = lane.execution
    if lane_set.draft_revision != expected_draft_revision:
        raise AuthoringExecutionError("stale_revision")
    if execution is None or execution.state_generation != expected_state_generation:
        raise AuthoringExecutionError("stale_state")
    if execution.status not in {"ready", "succeeded", "failed", "cancelled", "timed_out", "interrupted"}:
        raise AuthoringExecutionError("stale_state")
    _round_prompt(lane_set, round_position)

    predecessor = None
    if round_position == 1:
        if predecessor_checkpoint_id is not None:
            raise AuthoringExecutionError("predecessor_mismatch")
    else:
        predecessor = await db.scalar(select(AuthoringCheckpoint).where(
            AuthoringCheckpoint.id == predecessor_checkpoint_id,
            AuthoringCheckpoint.lane_id == lane.id,
            AuthoringCheckpoint.round_position == round_position - 1,
            AuthoringCheckpoint.publish_state == "ready",
        ))
        if predecessor is None:
            raise AuthoringExecutionError("predecessor_mismatch")
        _, checkpoints_root = _lane_paths(lane_set.id, lane.ordinal)
        if not _verify_checkpoint(checkpoints_root, predecessor):
            raise AuthoringExecutionError("checkpoint_invalid")

    spec = authoring_adapters.get_authoring_adapter_spec(lane.adapter_id)
    if spec is None:
        raise AuthoringExecutionError("adapter_unavailable")
    availability = await authoring_adapters.authoring_adapter_status(spec)
    if not availability.eligible or not availability.version:
        raise AuthoringExecutionError("adapter_unavailable")

    stale_checkpoint_ids = select(AuthoringCheckpoint.id).where(
        AuthoringCheckpoint.lane_id == lane.id,
        AuthoringCheckpoint.round_position >= round_position,
    )
    stale_cell_ids = select(AuthoringManualReviewCell.id).where(
        AuthoringManualReviewCell.checkpoint_id.in_(stale_checkpoint_ids)
    )
    await db.execute(delete(AuthoringManualReviewRevision).where(
        AuthoringManualReviewRevision.cell_id.in_(stale_cell_ids)
    ))
    await db.execute(delete(AuthoringManualReviewCell).where(
        AuthoringManualReviewCell.checkpoint_id.in_(stale_checkpoint_ids)
    ))
    await db.execute(delete(AuthoringCheckpoint).where(
        AuthoringCheckpoint.lane_id == lane.id,
        AuthoringCheckpoint.round_position >= round_position,
    ))
    rewound = await db.execute(
        update(AuthoringLaneExecution)
        .where(
            AuthoringLaneExecution.lane_id == lane.id,
            AuthoringLaneExecution.state_generation == expected_state_generation,
            AuthoringLaneExecution.status.in_(("ready", "succeeded", "failed", "cancelled", "timed_out", "interrupted")),
        )
        .values(
            status="ready",
            next_round_position=round_position,
            active_attempt_id=None,
            blocking_reason_code=None,
            state_generation=AuthoringLaneExecution.state_generation + 1,
        )
    )
    if rewound.rowcount != 1:
        await db.rollback()
        raise AuthoringExecutionError("stale_state")
    workspace, checkpoints_root = _lane_paths(lane_set.id, lane.ordinal)
    try:
        if predecessor is not None:
            _restore_checkpoint(workspace, checkpoints_root, predecessor, seed=True)
        else:
            _reset_workspace(workspace)
    except (AuthoringExecutionError, OSError) as error:
        await db.rollback()
        if isinstance(error, AuthoringExecutionError):
            raise
        raise AuthoringExecutionError("workspace_invalid") from error
    return await start_round_attempt(
        db, draft_id, lane_set.id, lane.id, round_position,
        expected_draft_revision, expected_state_generation + 1, workspace_prepared=True,
    )


async def open_lane_workspace(db: AsyncSession, draft_id: str, lane_set_id: str, lane_id: str) -> dict:
    lane_set, lane = await _load_lane(db, draft_id, lane_set_id, lane_id)
    workspace, _ = _lane_paths(lane_set.id, lane.ordinal)
    if not workspace.is_dir() or workspace.is_symlink():
        raise AuthoringExecutionError("workspace_unavailable")
    try:
        _launch_workspace(workspace)
    except OSError as error:
        raise AuthoringExecutionError("workspace_open_failed") from error
    return {"opened": True}


async def cancel_attempt(db: AsyncSession, draft_id: str, lane_set_id: str, attempt_id: str, expected_draft_revision: int, expected_state_generation: int) -> dict:
    attempt = await db.scalar(select(AuthoringRoundAttempt).where(AuthoringRoundAttempt.id == attempt_id))
    if attempt is None:
        raise AuthoringExecutionError("not_found")
    lane_set, lane = await _load_lane(db, draft_id, lane_set_id, attempt.lane_id)
    execution = lane.execution
    if lane_set.draft_revision != expected_draft_revision or execution is None:
        raise AuthoringExecutionError("stale_state")
    claimed = await db.execute(
        update(AuthoringLaneExecution)
        .where(
            AuthoringLaneExecution.lane_id == lane.id,
            AuthoringLaneExecution.active_attempt_id == attempt.id,
            AuthoringLaneExecution.state_generation == expected_state_generation,
            AuthoringLaneExecution.status.in_(("starting", "running")),
        )
        .values(status="cancelled", active_attempt_id=None, state_generation=AuthoringLaneExecution.state_generation + 1)
    )
    updated_attempt = await db.execute(
        update(AuthoringRoundAttempt)
        .where(
            AuthoringRoundAttempt.id == attempt.id,
            AuthoringRoundAttempt.owner_token == attempt.owner_token,
            AuthoringRoundAttempt.status.in_(("starting", "running")),
        )
        .values(status="cancelled", terminal_reason="cancelled", finished_at=_now())
    )
    if claimed.rowcount != 1 or updated_attempt.rowcount != 1:
        await db.rollback()
        raise AuthoringExecutionError("stale_state")
    await db.refresh(execution)
    await db.refresh(attempt)
    await _append_event(db, attempt, "cancelled", execution.state_generation, from_status="running", to_status="cancelled", reason_code="cancelled")
    await db.commit()
    live = _LIVE_ATTEMPTS.get(attempt.id)
    if live is not None:
        if live.tree is not None:
            termination = asyncio.run_coroutine_threadsafe(live.tree.terminate_and_reap(), _execution_runner_loop())
            await asyncio.wrap_future(termination)
        if live.remote is not None:
            cancellation = asyncio.run_coroutine_threadsafe(cursor_cloud.cancel_remote(live.remote), _execution_runner_loop())
            try:
                await asyncio.wrap_future(cancellation)
            except Exception:
                pass
        if live.acp is not None:
            cancellation = asyncio.run_coroutine_threadsafe(live.acp.cancel(), _execution_runner_loop())
            try:
                await asyncio.wrap_future(cancellation)
            except Exception:
                pass
        if live.task is not None and not live.task.done():
            live.task.cancel()
    workspace, checkpoints = _lane_paths(lane_set.id, lane.ordinal)
    if attempt.round_position > 1:
        predecessor = await db.scalar(
            select(AuthoringCheckpoint).where(
                AuthoringCheckpoint.lane_id == lane.id,
                AuthoringCheckpoint.round_position == attempt.round_position - 1,
            )
        )
        if predecessor is None:
            raise AuthoringExecutionError("predecessor_missing")
        _restore_checkpoint(workspace, checkpoints, predecessor, seed=True)
    else:
        _reset_workspace(workspace)
    return {"attempt_id": attempt.id, "state_generation": execution.state_generation}


async def recover_authoring_execution(db: AsyncSession) -> None:
    """Rebuild lane truth from durable rows and immutable checkpoint bytes."""
    await authoring_checkpoints.recover_checkpoint_publications(
        db,
        lambda lane_set_id, ordinal: _lane_paths(lane_set_id, ordinal)[1],
    )
    result = await db.execute(select(AuthoringLane).options(
        selectinload(AuthoringLane.execution),
        selectinload(AuthoringLane.attempts).selectinload(AuthoringRoundAttempt.events),
        selectinload(AuthoringLane.checkpoints),
        selectinload(AuthoringLane.lane_set),
    ))
    for lane in result.unique().scalars():
        execution = lane.execution
        if execution is None:
            continue
        workspace, checkpoints = _lane_paths(lane.lane_set_id, lane.ordinal)
        required = next((checkpoint for checkpoint in lane.checkpoints if checkpoint.round_position == execution.next_round_position - 1), None)
        if required is not None and not _verify_checkpoint(checkpoints, required):
            if execution.status != "blocked" or execution.blocking_reason_code != "checkpoint_invalid":
                execution.status, execution.active_attempt_id, execution.blocking_reason_code = "blocked", None, "checkpoint_invalid"
                active = next((item for item in lane.attempts if item.id == execution.active_attempt_id), None)
                if active is not None:
                    await _append_event(db, active, "recovery_blocked", execution.state_generation, reason_code="checkpoint_invalid")
            continue
        latest_attempt = lane.attempts[-1] if lane.attempts else None
        legacy_index_attempt = (
            latest_attempt
            if execution.status == "failed"
            and execution.active_attempt_id is None
            and latest_attempt is not None
            and latest_attempt.status == "failed"
            and latest_attempt.exit_code == 0
            and latest_attempt.terminal_reason == "index_missing"
            and latest_attempt.round_position == execution.next_round_position
            and not any(item.round_position == latest_attempt.round_position for item in lane.checkpoints)
            and (
                latest_attempt.round_position == 1
                or required is not None and latest_attempt.predecessor_checkpoint_id == required.id
            )
            else None
        )
        if legacy_index_attempt is not None:
            try:
                checkpoint_id, manifest_sha, artifact_sha, entry_path, file_count = _publish_checkpoint(
                    workspace, checkpoints, legacy_index_attempt,
                )
            except AuthoringExecutionError:
                pass
            else:
                db.add(AuthoringCheckpoint(
                    id=checkpoint_id,
                    lane_id=lane.id,
                    round_position=legacy_index_attempt.round_position,
                    attempt_id=legacy_index_attempt.id,
                    predecessor_checkpoint_id=legacy_index_attempt.predecessor_checkpoint_id,
                    prompt_sha256=legacy_index_attempt.prompt_sha256,
                    manifest_sha256=manifest_sha,
                    artifact_sha256=artifact_sha,
                    entry_path=entry_path,
                    file_count=file_count,
                    publish_state="ready",
                ))
                legacy_index_attempt.status = "succeeded"
                legacy_index_attempt.terminal_reason = None
                execution.status = "succeeded"
                execution.blocking_reason_code = None
                execution.next_round_position = legacy_index_attempt.round_position + 1
                execution.state_generation += 1
                await _append_event(
                    db,
                    legacy_index_attempt,
                    "recovery_published",
                    execution.state_generation,
                    from_status="failed",
                    to_status="succeeded",
                    reason_code="legacy_index_missing",
                )
                continue
        if execution.status in {"starting", "running", "publishing", "cancelling"}:
            attempt = next((item for item in lane.attempts if item.id == execution.active_attempt_id), None)
            if attempt is None:
                attempt = next((item for item in reversed(lane.attempts) if item.status in {"starting", "running", "publishing", "cancelling"}), None)
            adopted = next((item for item in lane.checkpoints if attempt is not None and item.attempt_id == attempt.id), None)
            if attempt is not None and adopted is not None and _verify_checkpoint(checkpoints, adopted):
                attempt.status, attempt.finished_at = "succeeded", _now()
                execution.status, execution.active_attempt_id, execution.next_round_position, execution.state_generation = "succeeded", None, adopted.round_position + 1, execution.state_generation + 1
                await _append_event(db, attempt, "recovery_published", execution.state_generation, to_status="succeeded")
                continue
            if attempt is not None and attempt.status in {"starting", "running", "publishing", "cancelling"}:
                attempt.status, attempt.terminal_reason, attempt.finished_at = "interrupted", "interrupted", _now()
                execution.status, execution.active_attempt_id, execution.state_generation = "interrupted", None, execution.state_generation + 1
                await _append_event(db, attempt, "recovery_interrupted", execution.state_generation, to_status="interrupted", reason_code="interrupted")
    await db.commit()


def _attempt_projection(item: AuthoringRoundAttempt) -> dict:
    return {"id": item.id, "round_position": item.round_position, "attempt_ordinal": item.attempt_ordinal, "status": item.status, "prompt_sha256": item.prompt_sha256, "exit_code": item.exit_code, "terminal_reason": item.terminal_reason, "bounded_log": {"line_count": item.log_line_count, "byte_count": item.log_byte_count, "truncated": item.log_truncated}, "log_tail": item.log_tail_json, "created_at": item.created_at, "started_at": item.started_at, "finished_at": item.finished_at}


def _checkpoint_projection(item: AuthoringCheckpoint) -> dict:
    return {"id": item.id, "attempt_id": item.attempt_id, "round_position": item.round_position, "prompt_sha256": item.prompt_sha256, "manifest_sha256": item.manifest_sha256, "artifact_sha256": item.artifact_sha256, "entry_path": item.entry_path, "file_count": item.file_count, "publish_state": item.publish_state, "published_at": item.published_at}


async def get_execution_projection(db: AsyncSession, draft_id: str, lane_set_id: str) -> dict:
    statement = select(AuthoringLaneSet).where(
        AuthoringLaneSet.id == lane_set_id,
        AuthoringLaneSet.draft_id == draft_id,
    ).options(
        selectinload(AuthoringLaneSet.lanes).selectinload(AuthoringLane.execution),
        selectinload(AuthoringLaneSet.lanes).selectinload(AuthoringLane.attempts).selectinload(AuthoringRoundAttempt.events),
        selectinload(AuthoringLaneSet.lanes).selectinload(AuthoringLane.checkpoints),
    )
    result = await db.execute(statement)
    lane_set = result.unique().scalar_one_or_none()
    if lane_set is None:
        raise AuthoringExecutionError("not_found")
    terminal_states = {"succeeded", "failed", "cancelled", "timed_out", "interrupted"}
    active_states = {"starting", "running", "publishing", "cancelling"}
    inconsistent = any(
        lane.execution is not None
        and lane.execution.status in terminal_states
        and lane.attempts
        and (
            lane.attempts[-1].status in active_states
            or lane.attempts[-1].status != lane.execution.status
            or lane.execution.status != "succeeded" and lane.attempts[-1].terminal_reason is None
        )
        for lane in lane_set.lanes
    )
    if inconsistent:
        # The select-in loaders issue separate reads. A very fast process can commit between them,
        # exposing a terminal Lane with the preceding Attempt snapshot. Start a fresh read snapshot
        # and replace identity-map values before returning a public projection.
        await db.rollback()
        result = await db.execute(statement.execution_options(populate_existing=True))
        lane_set = result.unique().scalar_one_or_none()
        if lane_set is None:
            raise AuthoringExecutionError("not_found")
    lanes = []
    for lane in sorted(lane_set.lanes, key=lambda item: item.ordinal):
        execution = lane.execution or AuthoringLaneExecution(lane_id=lane.id, status="ready", next_round_position=1, state_generation=0)
        blocked = execution.blocking_reason_code == "checkpoint_invalid"
        action = (
            ["refresh_state"] if blocked
            else ["cancel"] if execution.status in {"starting", "running"}
            else ["refresh_state"] if execution.status == "publishing"
            else ["retry"] if execution.status in {"failed", "cancelled", "timed_out", "interrupted"}
            else ["start"]
        )
        origin = settings.preview_origin or f"http://{settings.preview_host}:{settings.preview_port}"
        checkpoints_root = _lane_paths(lane_set.id, lane.ordinal)[1]
        checkpoints = []
        for checkpoint in lane.checkpoints:
            projection = _checkpoint_projection(checkpoint)
            if checkpoint.publish_state == "ready" and _verify_checkpoint(checkpoints_root, checkpoint):
                # The stored entry is either the root entry name or `cp{int}/{entry name}`, already
                # normalized by publication and required to be a manifest member, so it is appended
                # verbatim; encoding the separator would break the route's path converter.
                projection["preview_url"] = f"{origin}/authoring-checkpoints/{lane_set.id}/{lane.id}/{checkpoint.id}/{checkpoint.entry_path}"
            checkpoints.append(projection)
        ready = next((item for item in reversed(checkpoints) if item.get("preview_url")), None)
        attempts = []
        for item in reversed(lane.attempts):
            projection = _attempt_projection(item)
            live = _LIVE_ATTEMPTS.get(item.id) if item.id == execution.active_attempt_id else None
            if live is not None and item.status in {"starting", "running", "publishing"}:
                lines, line_count, byte_count, truncated = live.log_snapshot
                projection["log_tail"] = lines
                projection["bounded_log"] = {
                    "line_count": line_count,
                    "byte_count": byte_count,
                    "truncated": truncated,
                }
            attempts.append(projection)
        lanes.append({"lane_id": lane.id, "status": execution.status, "next_round_position": execution.next_round_position, "state_generation": execution.state_generation, "active_attempt_id": execution.active_attempt_id, "attempts": attempts, "checkpoints": checkpoints, "available_actions": action, "blocking_reason": {"code": "checkpoint_invalid", "message": "Checkpoint verification failed. Restore the verified checkpoint before continuing."} if blocked else None, "preview_url": ready["preview_url"] if ready else None})
    return {"lane_set_id": lane_set.id, "draft_id": lane_set.draft_id, "draft_revision": lane_set.draft_revision, "lanes": lanes}

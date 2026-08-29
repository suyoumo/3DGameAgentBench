"""Arena-owned ACP client for trusted local agent servers."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
from typing import Any, Callable

from acp import PROTOCOL_VERSION, Client, RequestError, connect_to_agent, text_block
from acp.schema import (
    AllowedOutcome,
    ClientCapabilities,
    DeclineElicitationResponse,
    DeniedOutcome,
    ElicitationMode,
    EnvVariable,
    Implementation,
    PermissionOption,
    ReadTextFileResponse,
    RequestPermissionResponse,
    SessionConfigOptionSelect,
    TerminalOutputResponse,
)

from arena_authoring.services.owned_process import OwnedProcessSpec, OwnedProcessTree, start_owned_process


class AcpProviderError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class AcpRunHandle:
    """The current turn's cancellable view of a lane-owned ACP session."""

    def __init__(self, session: "_AcpSession") -> None:
        self._session = session
        self.tree = session.tree
        self.connection = session.connection
        self.session_id = session.session_id

    async def cancel(self) -> None:
        await self._session.cancel()


class _ArenaAcpClient(Client):
    """Capture every structured update and apply Arena's permission policy."""

    def __init__(self, emit: Callable[[dict[str, Any]], None]) -> None:
        self._emit = emit

    def set_event_sink(self, emit: Callable[[dict[str, Any]], None]) -> None:
        self._emit = emit

    async def request_permission(
        self,
        session_id: str,
        tool_call,
        options: list[PermissionOption],
        **kwargs: Any,
    ) -> RequestPermissionResponse:
        selected = next((option for option in options if option.kind == "allow_once"), None)
        self._emit({
            "type": "acp_permission",
            "session_id": session_id,
            "tool_call": tool_call.model_dump(mode="json", by_alias=True),
            "decision": selected.kind if selected is not None else "cancelled",
        })
        outcome = (
            AllowedOutcome(outcome="selected", option_id=selected.option_id)
            if selected is not None
            else DeniedOutcome(outcome="cancelled")
        )
        return RequestPermissionResponse(outcome=outcome)

    async def session_update(self, session_id: str, update, **kwargs: Any) -> None:
        self._emit({
            "type": "acp_session_update",
            "session_id": session_id,
            "update": update.model_dump(mode="json", by_alias=True),
        })

    async def write_text_file(self, session_id: str, path: str, content: str, **kwargs: Any):
        raise RequestError.method_not_found("fs/write_text_file")

    async def read_text_file(
        self,
        session_id: str,
        path: str,
        line: int | None = None,
        limit: int | None = None,
        **kwargs: Any,
    ) -> ReadTextFileResponse:
        raise RequestError.method_not_found("fs/read_text_file")

    async def create_terminal(
        self,
        session_id: str,
        command: str,
        args: list[str] | None = None,
        env: list[EnvVariable] | None = None,
        cwd: str | None = None,
        output_byte_limit: int | None = None,
        **kwargs: Any,
    ):
        raise RequestError.method_not_found("terminal/create")

    async def terminal_output(self, session_id: str, terminal_id: str, **kwargs: Any) -> TerminalOutputResponse:
        raise RequestError.method_not_found("terminal/output")

    async def release_terminal(self, session_id: str, terminal_id: str, **kwargs: Any):
        raise RequestError.method_not_found("terminal/release")

    async def wait_for_terminal_exit(self, session_id: str, terminal_id: str, **kwargs: Any):
        raise RequestError.method_not_found("terminal/wait_for_exit")

    async def kill_terminal(self, session_id: str, terminal_id: str, **kwargs: Any):
        raise RequestError.method_not_found("terminal/kill")

    async def create_elicitation(
        self,
        message: str,
        mode: ElicitationMode,
        **kwargs: Any,
    ) -> DeclineElicitationResponse:
        self._emit({"type": "acp_elicitation", "message": message, "decision": "decline"})
        return DeclineElicitationResponse(action="decline")

    async def complete_elicitation(self, elicitation_id: str, **kwargs: Any) -> None:
        self._emit({"type": "acp_elicitation_complete", "elicitation_id": elicitation_id})

    async def ext_method(self, method: str, params: dict) -> dict:
        raise RequestError.method_not_found(method)

    async def ext_notification(self, method: str, params: dict) -> None:
        raise RequestError.method_not_found(method)

    def on_connect(self, conn) -> None:
        return None


def _state_file(state_directory: Path) -> Path:
    return state_directory / "acp-session.json"


def _read_session_id(
    state_directory: Path,
    adapter_identity: str,
    expected_round_position: int,
) -> str | None:
    path = _state_file(state_directory)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        payload.get("adapter_identity") != adapter_identity
        or payload.get("round_position") != expected_round_position
    ):
        return None
    session_id = payload.get("session_id")
    return session_id if isinstance(session_id, str) and session_id else None


def _write_session_id(
    state_directory: Path,
    adapter_identity: str,
    session_id: str,
    round_position: int,
) -> None:
    state_directory.mkdir(parents=True, exist_ok=True)
    destination = _state_file(state_directory)
    temporary = state_directory / f".{destination.name}-{os.getpid()}.tmp"
    temporary.write_text(json.dumps({
        "adapter_identity": adapter_identity,
        "session_id": session_id,
        "round_position": round_position,
    }), encoding="utf-8")
    os.replace(temporary, destination)


def _select_values(option: SessionConfigOptionSelect) -> set[str]:
    values: set[str] = set()
    for item in option.options:
        if hasattr(item, "value"):
            values.add(item.value)
        else:
            values.update(child.value for child in item.options)
    return values


def _select_choices(option: SessionConfigOptionSelect) -> tuple[tuple[str, str], ...]:
    choices: list[tuple[str, str]] = []
    for item in option.options:
        if hasattr(item, "value"):
            choices.append((item.value, item.name))
        else:
            choices.extend((child.value, child.name) for child in item.options)
    return tuple(choices)


async def discover_models(
    *,
    binary: str,
    argv: tuple[str, ...],
    cwd: Path,
    env: dict[str, str],
    timeout_seconds: int = 15,
) -> tuple[tuple[str, str], ...]:
    """Read one ACP server's current model config without starting a prompt."""
    tree = await start_owned_process(OwnedProcessSpec(
        binary=binary,
        argv=argv,
        cwd=cwd,
        env=env,
        wall_timeout_seconds=timeout_seconds,
        log_max_bytes=64 * 1024,
    ))
    process = tree.process
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None

    async def drain_stderr() -> None:
        while await process.stderr.read(4096):
            pass

    stderr_reader = asyncio.create_task(drain_stderr())
    connection = None
    try:
        connection = connect_to_agent(_ArenaAcpClient(lambda _event: None), process.stdin, process.stdout)

        async def inspect_session() -> tuple[tuple[str, str], ...]:
            await connection.initialize(
                protocol_version=PROTOCOL_VERSION,
                client_capabilities=ClientCapabilities(),
                client_info=Implementation(name="threejs-arena", title="Three.js Arena", version="0.1.0"),
            )
            response = await connection.new_session(cwd=str(cwd.resolve()), mcp_servers=[])
            options = [
                option for option in (response.config_options or [])
                if isinstance(option, SessionConfigOptionSelect)
                and (option.id == "model" or option.category == "model")
            ]
            seen: set[str] = set()
            choices: list[tuple[str, str]] = []
            for option in options:
                for value, name in _select_choices(option):
                    if value and value not in seen:
                        seen.add(value)
                        choices.append((value, name or value))
            return tuple(choices[:256])

        return await asyncio.wait_for(inspect_session(), timeout=timeout_seconds)
    finally:
        if connection is not None:
            with contextlib.suppress(Exception):
                await connection.close()
        if not tree._closed:
            with contextlib.suppress(Exception):
                await tree.terminate_and_reap()
        if not stderr_reader.done():
            stderr_reader.cancel()
        await asyncio.gather(stderr_reader, return_exceptions=True)


async def _configure_session(connection, session_id: str, response, model_id: str | None, mode_id: str | None) -> None:
    if model_id is not None:
        model_options = [
            option for option in (response.config_options or [])
            if isinstance(option, SessionConfigOptionSelect)
            and (option.id == "model" or option.category == "model")
        ]
        option = next((item for item in model_options if model_id in _select_values(item)), None)
        if option is None:
            raise AcpProviderError("acp_model_unavailable")
        if option.current_value != model_id:
            await connection.set_config_option(
                config_id=option.id,
                session_id=session_id,
                value=model_id,
            )
    if mode_id is not None:
        modes = response.modes
        if modes is None or mode_id not in {mode.id for mode in modes.available_modes}:
            raise AcpProviderError("acp_mode_unavailable")
        if modes.current_mode_id != mode_id:
            await connection.set_session_mode(session_id=session_id, mode_id=mode_id)


class _AcpSession:
    """One ACP child, connection, and native conversation owned by one Lane."""

    def __init__(
        self,
        *,
        tree: OwnedProcessTree,
        client: _ArenaAcpClient,
        connection,
        session_id: str,
        workspace: Path,
        adapter_identity: str,
        round_position: int,
    ) -> None:
        self.tree = tree
        self.client = client
        self.connection = connection
        self.session_id = session_id
        self.workspace = workspace.resolve()
        self.adapter_identity = adapter_identity
        self.round_position = round_position
        self.stderr_reader: asyncio.Task | None = None
        self.closed = False

    def emit(self, event: dict[str, Any]) -> None:
        self.client._emit(event)

    async def cancel(self) -> None:
        if not self.closed:
            with contextlib.suppress(Exception):
                await self.connection.cancel(session_id=self.session_id)

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.client.set_event_sink(lambda _event: None)
        with contextlib.suppress(Exception):
            await self.connection.close()
        if not self.tree._closed:
            with contextlib.suppress(Exception):
                await self.tree.terminate_and_reap()
        if self.stderr_reader is not None and not self.stderr_reader.done():
            self.stderr_reader.cancel()
        if self.stderr_reader is not None:
            await asyncio.gather(self.stderr_reader, return_exceptions=True)


_SESSIONS: dict[str, _AcpSession] = {}


async def _start_session(
    *,
    binary: str,
    argv: list[str],
    workspace: Path,
    state_directory: Path,
    env: dict[str, str],
    round_position: int,
    adapter_identity: str,
    model_id: str | None,
    mode_id: str | None,
    wall_timeout_seconds: int,
    log_max_bytes: int,
    resume_interrupted: bool,
) -> _AcpSession:
    tree = await start_owned_process(OwnedProcessSpec(
        binary=binary,
        argv=tuple(argv),
        cwd=workspace,
        env=env,
        wall_timeout_seconds=wall_timeout_seconds,
        log_max_bytes=log_max_bytes,
    ))
    process = tree.process
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    client = _ArenaAcpClient(lambda _event: None)
    connection = connect_to_agent(client, process.stdin, process.stdout)
    session: _AcpSession | None = None
    try:
        initialized = await connection.initialize(
            protocol_version=PROTOCOL_VERSION,
            client_capabilities=ClientCapabilities(),
            client_info=Implementation(name="threejs-arena", title="Three.js Arena", version="0.1.0"),
        )
        saved_session_id = None
        if resume_interrupted:
            saved_session_id = _read_session_id(
                state_directory,
                adapter_identity,
                round_position,
            )
        if saved_session_id is None:
            saved_session_id = _read_session_id(
                state_directory,
                adapter_identity,
                round_position - 1,
            )
        if saved_session_id is not None:
            capabilities = initialized.agent_capabilities
            if capabilities is None or not capabilities.load_session:
                raise AcpProviderError("acp_session_resume_unsupported")
            response = await connection.load_session(
                cwd=str(workspace.resolve()),
                session_id=saved_session_id,
                mcp_servers=[],
            )
            session_id = saved_session_id
        else:
            if round_position != 1:
                raise AcpProviderError("acp_session_missing")
            response = await connection.new_session(cwd=str(workspace.resolve()), mcp_servers=[])
            session_id = response.session_id
        await _configure_session(connection, session_id, response, model_id, mode_id)
        session = _AcpSession(
            tree=tree,
            client=client,
            connection=connection,
            session_id=session_id,
            workspace=workspace,
            adapter_identity=adapter_identity,
            round_position=round_position - 1,
        )

        async def drain_stderr() -> None:
            while chunk := await process.stderr.read(4096):
                session.emit({"type": "acp_stderr", "text": chunk.decode("utf-8", errors="replace")})

        session.stderr_reader = asyncio.create_task(drain_stderr())
        return session
    except Exception:
        if session is not None:
            await session.close()
        else:
            with contextlib.suppress(Exception):
                await connection.close()
            if not tree._closed:
                with contextlib.suppress(Exception):
                    await tree.terminate_and_reap()
        raise


async def shutdown_sessions() -> None:
    """Close every Lane-owned ACP process on plugin shutdown."""
    sessions = list(_SESSIONS.values())
    _SESSIONS.clear()
    await asyncio.gather(*(session.close() for session in sessions), return_exceptions=True)


async def run_round(
    *,
    binary: str,
    argv: list[str],
    workspace: Path,
    state_directory: Path,
    env: dict[str, str],
    prompt: str,
    round_position: int,
    adapter_identity: str,
    model_id: str | None,
    mode_id: str | None,
    wall_timeout_seconds: int,
    log_max_bytes: int,
    on_event: Callable[[dict[str, Any]], None],
    on_handle: Callable[[AcpRunHandle | None], None],
    resume_interrupted: bool = False,
) -> str:
    """Send one prompt on the Lane's live native ACP conversation."""
    key = str(state_directory.resolve())
    session = _SESSIONS.get(key)
    try:
        if session is not None and (
            session.closed
            or session.adapter_identity != adapter_identity
            or session.workspace != workspace.resolve()
            or session.round_position not in (
                {round_position - 1, round_position}
                if resume_interrupted
                else {round_position - 1}
            )
        ):
            _SESSIONS.pop(key, None)
            await session.close()
            session = None
        if session is None:
            session = await _start_session(
                binary=binary,
                argv=argv,
                workspace=workspace,
                state_directory=state_directory,
                env=env,
                round_position=round_position,
                adapter_identity=adapter_identity,
                model_id=model_id,
                mode_id=mode_id,
                wall_timeout_seconds=wall_timeout_seconds,
                log_max_bytes=log_max_bytes,
                resume_interrupted=resume_interrupted,
            )
            _SESSIONS[key] = session
        session.client.set_event_sink(on_event)
        handle = AcpRunHandle(session)
        on_handle(handle)
        result = await asyncio.wait_for(
            session.connection.prompt(session_id=session.session_id, prompt=[text_block(prompt)]),
            timeout=wall_timeout_seconds,
        )
        on_event({
            "type": "acp_turn_complete",
            "session_id": session.session_id,
            "stop_reason": result.stop_reason,
        })
        if result.stop_reason == "cancelled":
            raise AcpProviderError("process_failed")
        session.round_position = round_position
        _write_session_id(
            state_directory,
            adapter_identity,
            session.session_id,
            round_position,
        )
        return result.stop_reason
    except asyncio.TimeoutError as error:
        if session is not None:
            await asyncio.shield(session.cancel())
        raise AcpProviderError("wall_timeout") from error
    except asyncio.CancelledError:
        if session is not None:
            await asyncio.shield(session.cancel())
        raise
    except AcpProviderError:
        raise
    except Exception as error:
        if session is not None:
            _SESSIONS.pop(key, None)
            await session.close()
        raise AcpProviderError("acp_request_failed") from error
    finally:
        if session is not None and not session.closed:
            session.client.set_event_sink(lambda _event: None)
        on_handle(None)

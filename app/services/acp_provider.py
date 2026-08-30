"""Arena-owned ACP client for trusted local agent servers."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any, Callable

from acp import PROTOCOL_VERSION, RequestError, connect_to_agent, text_block
from acp.schema import ClientCapabilities, Implementation

from arena_runtime.acp import (
    AcpProviderError,
    ArenaAcpClient as _ArenaAcpClient,
    clear_session_state,
    configure_session as _configure_session,
    discover_models,
    read_session_id as _read_session_id,
    write_session_id as _write_session_id,
)

from arena_runtime.owned_process import OwnedProcessSpec, OwnedProcessTree, start_owned_process


class AcpRunHandle:
    """The only live ACP resources cancellation is allowed to reach."""

    def __init__(self, tree: OwnedProcessTree) -> None:
        self.tree = tree
        self.connection = None
        self.session_id: str | None = None

    async def cancel(self) -> None:
        if self.connection is not None and self.session_id is not None:
            with contextlib.suppress(Exception):
                await self.connection.cancel(session_id=self.session_id)
        if not self.tree._closed:
            await self.tree.terminate_and_reap()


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
) -> str:
    """Run exactly one user prompt through an ACP server and retain its session ID."""
    spec = OwnedProcessSpec(
        binary=binary,
        argv=tuple(argv),
        cwd=workspace,
        env=env,
        wall_timeout_seconds=wall_timeout_seconds,
        log_max_bytes=log_max_bytes,
    )
    tree = await start_owned_process(spec)
    handle = AcpRunHandle(tree)
    on_handle(handle)
    process = tree.process
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None

    async def drain_stderr() -> None:
        while chunk := await process.stderr.read(4096):
            on_event({"type": "acp_stderr", "text": chunk.decode("utf-8", errors="replace")})

    stderr_reader = asyncio.create_task(drain_stderr())
    connection = None
    try:
        connection = connect_to_agent(_ArenaAcpClient(on_event), process.stdin, process.stdout)
        handle.connection = connection
        initialized = await connection.initialize(
            protocol_version=PROTOCOL_VERSION,
            client_capabilities=ClientCapabilities(),
            client_info=Implementation(name="threejs-arena", title="Three.js Arena", version="0.1.0"),
        )
        saved_session_id = _read_session_id(
            state_directory,
            adapter_identity,
            round_position - 1,
            consume=True,
        )
        response = None
        if saved_session_id and initialized.agent_capabilities and initialized.agent_capabilities.load_session:
            try:
                response = await connection.load_session(
                    cwd=str(workspace.resolve()),
                    session_id=saved_session_id,
                    mcp_servers=[],
                )
                session_id = saved_session_id
            except RequestError:
                response = None
        if response is None:
            created = await connection.new_session(cwd=str(workspace.resolve()), mcp_servers=[])
            response = created
            session_id = created.session_id
        handle.session_id = session_id
        await _configure_session(connection, session_id, response, model_id, mode_id)
        result = await asyncio.wait_for(
            connection.prompt(session_id=session_id, prompt=[text_block(prompt)]),
            timeout=wall_timeout_seconds,
        )
        on_event({
            "type": "acp_turn_complete",
            "session_id": session_id,
            "stop_reason": result.stop_reason,
        })
        if result.stop_reason == "cancelled":
            raise AcpProviderError("process_failed")
        _write_session_id(
            state_directory,
            adapter_identity,
            session_id,
            round_position,
        )
        return result.stop_reason
    except asyncio.TimeoutError as error:
        await asyncio.shield(handle.cancel())
        raise AcpProviderError("wall_timeout") from error
    except asyncio.CancelledError:
        await asyncio.shield(handle.cancel())
        raise
    except AcpProviderError:
        raise
    except Exception as error:
        raise AcpProviderError("acp_request_failed") from error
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
        on_handle(None)

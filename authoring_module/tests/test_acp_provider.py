import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from acp.schema import (
    AgentCapabilities,
    AgentMessageChunk,
    AllowedOutcome,
    InitializeResponse,
    LoadSessionResponse,
    NewSessionResponse,
    PermissionOption,
    PromptResponse,
    SessionConfigOptionSelect,
    SessionConfigSelectOption,
    SessionMode,
    SessionModeState,
    TextContentBlock,
    ToolCallProgress,
)
from arena_authoring.services import acp_runtime as runtime_acp

from arena_authoring.services import acp_provider


def _session_response(response_type, session_id: str | None = None):
    values = {
        "modes": SessionModeState(
            current_mode_id="agent",
            available_modes=[
                SessionMode(id="agent", name="Agent"),
                SessionMode(id="agent-full-access", name="Agent Full Access"),
            ],
        ),
        "config_options": [SessionConfigOptionSelect(
            type="select",
            id="model",
            name="Model",
            category="model",
            current_value="gpt-5.5",
            options=[
                SessionConfigSelectOption(value="gpt-5.5", name="GPT-5.5"),
                SessionConfigSelectOption(value="gpt-5.6-sol", name="GPT-5.6-Sol"),
            ],
        )],
    }
    if session_id is not None:
        values["session_id"] = session_id
    return response_type(**values)


class _FakeTree:
    def __init__(self):
        stderr = asyncio.StreamReader()
        stderr.feed_eof()
        self.process = SimpleNamespace(stdin=object(), stdout=object(), stderr=stderr)
        self._closed = False

    async def terminate_and_reap(self):
        self._closed = True


class _FakeConnection:
    def __init__(self, client, *, load: bool):
        self.client = client
        self.load = load
        self.new_calls = 0
        self.load_calls = []
        self.prompts = []
        self.config_calls = []
        self.mode_calls = []
        self.closed = False

    async def initialize(self, **kwargs):
        return InitializeResponse(
            protocol_version=1,
            agent_capabilities=AgentCapabilities(load_session=True),
        )

    async def new_session(self, **kwargs):
        self.new_calls += 1
        return _session_response(NewSessionResponse, "session-1")

    async def load_session(self, **kwargs):
        self.load_calls.append(kwargs["session_id"])
        if not self.load:
            raise AssertionError("load_session must not be called")
        return _session_response(LoadSessionResponse)

    async def set_config_option(self, **kwargs):
        self.config_calls.append(kwargs)

    async def set_session_mode(self, **kwargs):
        self.mode_calls.append(kwargs)

    async def prompt(self, **kwargs):
        self.prompts.append(kwargs)
        await self.client.session_update(
            kwargs["session_id"],
            AgentMessageChunk(
                session_update="agent_message_chunk",
                message_id="message-1",
                content=TextContentBlock(type="text", text="built"),
            ),
        )
        return PromptResponse(stop_reason="end_turn", usage={"inputTokens": 10, "outputTokens": 2, "totalTokens": 12})

    async def close(self):
        self.closed = True


class AcpProviderTests(unittest.TestCase):
    def test_model_discovery_reads_session_config_without_prompting(self):
        async def exercise():
            tree = _FakeTree()
            connection = _FakeConnection(None, load=False)
            with patch.object(runtime_acp, "start_owned_process", new=AsyncMock(return_value=tree)), patch.object(
                runtime_acp, "connect_to_agent", return_value=connection,
            ):
                choices = await acp_provider.discover_models(
                    binary="agent",
                    argv=("acp",),
                    cwd=Path.cwd(),
                    env={"PATH": "safe"},
                )
            self.assertEqual(choices, (("gpt-5.5", "GPT-5.5"), ("gpt-5.6-sol", "GPT-5.6-Sol")))
            self.assertEqual(connection.prompts, [])
            self.assertTrue(tree._closed)

        asyncio.run(exercise())

    def test_permission_policy_records_and_selects_allow_once(self):
        events = []
        client = acp_provider._ArenaAcpClient(events.append)
        response = asyncio.run(client.request_permission(
            "session-1",
            ToolCallProgress(
                session_update="tool_call_update",
                tool_call_id="tool-1",
                title="write file",
            ),
            [
                PermissionOption(option_id="reject", name="Reject", kind="reject_once"),
                PermissionOption(option_id="allow", name="Allow", kind="allow_once"),
            ],
        ))
        self.assertIsInstance(response.outcome, AllowedOutcome)
        self.assertEqual(response.outcome.option_id, "allow")
        self.assertEqual(events[0]["decision"], "allow_once")

    def test_codex_api_error_cannot_be_reported_as_successful_end_turn(self):
        async def exercise():
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                tree = _FakeTree()

                async def failed_prompt(connection, **kwargs):
                    connection.client._emit({
                        "type": "acp_session_update",
                        "update": {"content": {"type": "text", "text": json.dumps({
                            "type": "error", "status": 400,
                            "error": {"message": "The 'gpt-6-astra' model requires a newer version of Codex."},
                        })}},
                    })
                    return PromptResponse(stop_reason="end_turn")

                with patch.object(acp_provider, "start_owned_process", new=AsyncMock(return_value=tree)), patch.object(
                    acp_provider, "connect_to_agent", side_effect=lambda client, *_: _FakeConnection(client, load=False),
                ), patch.object(_FakeConnection, "prompt", new=failed_prompt):
                    try:
                        with self.assertRaises(acp_provider.AcpProviderError) as caught:
                            await acp_provider.run_round(
                                binary="agent", argv=["acp"], workspace=root,
                                state_directory=root / "state", env={}, prompt="parse",
                                round_position=1, adapter_identity="codex-test",
                                model_id="gpt-5.5", mode_id="agent-full-access",
                                wall_timeout_seconds=5, log_max_bytes=8192,
                                on_event=lambda event: None, on_handle=lambda handle: None,
                            )
                        self.assertEqual(caught.exception.code, "codex_upgrade_required")
                    finally:
                        await acp_provider.shutdown_sessions()
        asyncio.run(exercise())

    def test_capacity_message_cannot_be_reported_as_successful_end_turn(self):
        async def exercise():
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                tree = _FakeTree()

                async def capacity_prompt(connection, **kwargs):
                    connection.client._emit({
                        "type": "acp_session_update",
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": "Selected model is at capacity. Please try a different model.\n\n"},
                        },
                    })
                    return PromptResponse(stop_reason="end_turn")

                with patch.object(acp_provider, "start_owned_process", new=AsyncMock(return_value=tree)), patch.object(
                    acp_provider, "connect_to_agent", side_effect=lambda client, *_: _FakeConnection(client, load=False),
                ), patch.object(_FakeConnection, "prompt", new=capacity_prompt):
                    try:
                        with self.assertRaises(acp_provider.AcpProviderError) as caught:
                            await acp_provider.run_round(
                                binary="agent", argv=["acp"], workspace=root,
                                state_directory=root / "state", env={}, prompt="parse",
                                round_position=1, adapter_identity="codex-test",
                                model_id="gpt-5.5", mode_id="agent-full-access",
                                wall_timeout_seconds=5, log_max_bytes=8192,
                                on_event=lambda event: None, on_handle=lambda handle: None,
                            )
                        self.assertEqual(caught.exception.code, "model_at_capacity")
                    finally:
                        await acp_provider.shutdown_sessions()
        asyncio.run(exercise())

    def test_rounds_share_one_live_native_session(self):
        async def exercise():
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                workspace = root / "workspace"
                state = root / "state"
                workspace.mkdir()
                events = []
                handles = []
                connections = []
                tree = _FakeTree()

                def connect(client, stdin, stdout):
                    connection = _FakeConnection(client, load=False)
                    connections.append(connection)
                    return connection

                with patch.object(acp_provider, "start_owned_process", new=AsyncMock(return_value=tree)) as start, patch.object(
                    acp_provider, "connect_to_agent", new=connect,
                ):
                    for position, prompt in ((1, "round one"), (2, "round two"), (3, "round three")):
                        stop_reason = await acp_provider.run_round(
                            binary="agent",
                            argv=["acp"],
                            workspace=workspace,
                            state_directory=state,
                            env={"PATH": "safe"},
                            prompt=prompt,
                            round_position=position,
                            adapter_identity="codex-acp+gpt-5.6-sol@1.6.2",
                            model_id="gpt-5.6-sol",
                            mode_id="agent-full-access",
                            wall_timeout_seconds=5,
                            log_max_bytes=8192,
                            on_event=events.append,
                            on_handle=handles.append,
                        )
                        self.assertEqual(stop_reason, "end_turn")

                    self.assertEqual(start.await_count, 1)
                    self.assertFalse(tree._closed)
                    await acp_provider.shutdown_sessions()

                state_payload = json.loads((state / "acp-session.json").read_text(encoding="utf-8"))
                self.assertEqual(state_payload["session_id"], "session-1")
                self.assertEqual(state_payload["round_position"], 3)
                self.assertEqual(connections[0].new_calls, 1)
                self.assertEqual(connections[0].load_calls, [])
                self.assertEqual(connections[0].prompts[0]["prompt"][0].text, "round one")
                self.assertEqual(connections[0].prompts[1]["prompt"][0].text, "round two")
                self.assertEqual(connections[0].prompts[2]["prompt"][0].text, "round three")
                self.assertEqual(connections[0].config_calls[0]["value"], "gpt-5.6-sol")
                self.assertEqual(connections[0].mode_calls[0]["mode_id"], "agent-full-access")
                self.assertTrue(any(event.get("type") == "acp_session_update" for event in events))
                completions = [event for event in events if event.get("type") == "acp_turn_complete"]
                self.assertEqual([event["usage"]["totalTokens"] for event in completions], [12, 12, 12])
                self.assertIsNone(handles[-1])
                self.assertTrue(tree._closed)
                self.assertTrue(connections[0].closed)

        asyncio.run(exercise())

    def test_process_restart_loads_the_native_session(self):
        async def exercise():
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                workspace = root / "workspace"
                state = root / "state"
                workspace.mkdir()
                connections = []
                trees = [_FakeTree(), _FakeTree(), _FakeTree()]

                def connect(client, stdin, stdout):
                    connection = _FakeConnection(client, load=bool(connections))
                    connections.append(connection)
                    return connection

                async def run(position, prompt, *, resume_interrupted=False):
                    return await acp_provider.run_round(
                        binary="agent",
                        argv=["acp"],
                        workspace=workspace,
                        state_directory=state,
                        env={"PATH": "safe"},
                        prompt=prompt,
                        round_position=position,
                        adapter_identity="agent-acp+model@1.0",
                        model_id="gpt-5.6-sol",
                        mode_id="agent-full-access",
                        wall_timeout_seconds=5,
                        log_max_bytes=8192,
                        on_event=lambda _event: None,
                        on_handle=lambda _handle: None,
                        resume_interrupted=resume_interrupted,
                    )

                with patch.object(acp_provider, "start_owned_process", new=AsyncMock(side_effect=trees)), patch.object(
                    acp_provider, "connect_to_agent", new=connect,
                ):
                    self.assertEqual(await run(1, "round one"), "end_turn")
                    await acp_provider.shutdown_sessions()
                    self.assertEqual(await run(2, "round two"), "end_turn")
                    await acp_provider.shutdown_sessions()
                    self.assertEqual(
                        await run(2, "continue round two", resume_interrupted=True),
                        "end_turn",
                    )
                    await acp_provider.shutdown_sessions()

                self.assertEqual(len(connections), 3)
                self.assertEqual(connections[0].new_calls, 1)
                self.assertEqual(connections[1].new_calls, 0)
                self.assertEqual(connections[1].load_calls, ["session-1"])
                self.assertEqual(connections[1].prompts[0]["prompt"][0].text, "round two")
                self.assertEqual(connections[2].load_calls, ["session-1"])
                self.assertEqual(connections[2].prompts[0]["prompt"][0].text, "continue round two")

        asyncio.run(exercise())

    def test_fresh_later_round_discards_saved_session_and_creates_a_new_one(self):
        async def exercise():
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                workspace = root / "workspace"
                state = root / "state"
                workspace.mkdir()
                connections = []
                trees = [_FakeTree(), _FakeTree()]

                def connect(client, stdin, stdout):
                    connection = _FakeConnection(client, load=False)
                    connections.append(connection)
                    return connection

                async def run(position, prompt, *, fresh_session=False):
                    return await acp_provider.run_round(
                        binary="agent",
                        argv=["acp"],
                        workspace=workspace,
                        state_directory=state,
                        env={"PATH": "safe"},
                        prompt=prompt,
                        round_position=position,
                        adapter_identity="agent-acp+model@1.0",
                        model_id="gpt-5.6-sol",
                        mode_id="agent-full-access",
                        wall_timeout_seconds=5,
                        log_max_bytes=8192,
                        on_event=lambda _event: None,
                        on_handle=lambda _handle: None,
                        fresh_session=fresh_session,
                    )

                with patch.object(acp_provider, "start_owned_process", new=AsyncMock(side_effect=trees)) as start, patch.object(
                    acp_provider, "connect_to_agent", new=connect,
                ):
                    self.assertEqual(await run(1, "round one"), "end_turn")
                    self.assertEqual(await run(2, "rebuilt round two", fresh_session=True), "end_turn")
                    await acp_provider.shutdown_sessions()

                self.assertEqual(start.await_count, 2)
                self.assertTrue(connections[0].closed)
                self.assertEqual(connections[0].load_calls, [])
                self.assertEqual(connections[1].new_calls, 1)
                self.assertEqual(connections[1].load_calls, [])
                self.assertEqual(connections[1].prompts[0]["prompt"][0].text, "rebuilt round two")
                state_payload = json.loads((state / "acp-session.json").read_text(encoding="utf-8"))
                self.assertEqual(state_payload["round_position"], 2)

        asyncio.run(exercise())

    def test_fresh_rebuilt_session_can_resume_after_interruption_before_first_reply(self):
        class InterruptingConnection(_FakeConnection):
            async def prompt(self, **kwargs):
                self.prompts.append(kwargs)
                raise asyncio.CancelledError

        async def exercise():
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                workspace = root / "workspace"
                state = root / "state"
                workspace.mkdir()
                connections = []
                trees = [_FakeTree(), _FakeTree()]

                def connect(client, stdin, stdout):
                    connection = (
                        InterruptingConnection(client, load=False)
                        if not connections else _FakeConnection(client, load=True)
                    )
                    connections.append(connection)
                    return connection

                async def run(*, fresh_session=False, resume_interrupted=False):
                    return await acp_provider.run_round(
                        binary="agent",
                        argv=["acp"],
                        workspace=workspace,
                        state_directory=state,
                        env={"PATH": "safe"},
                        prompt="rebuilt round two",
                        round_position=2,
                        adapter_identity="agent-acp+model@1.0",
                        model_id="gpt-5.6-sol",
                        mode_id="agent-full-access",
                        wall_timeout_seconds=5,
                        log_max_bytes=8192,
                        on_event=lambda _event: None,
                        on_handle=lambda _handle: None,
                        fresh_session=fresh_session,
                        resume_interrupted=resume_interrupted,
                    )

                with patch.object(
                    acp_provider, "start_owned_process", new=AsyncMock(side_effect=trees),
                ), patch.object(acp_provider, "connect_to_agent", new=connect):
                    with self.assertRaises(asyncio.CancelledError):
                        await run(fresh_session=True)
                    await acp_provider.shutdown_sessions()
                    self.assertEqual(await run(resume_interrupted=True), "end_turn")
                    await acp_provider.shutdown_sessions()

                self.assertEqual(connections[1].load_calls, ["session-1"])
                self.assertEqual(connections[1].new_calls, 0)

        asyncio.run(exercise())


if __name__ == "__main__":
    unittest.main()

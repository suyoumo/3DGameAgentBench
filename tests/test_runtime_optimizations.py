import asyncio
import hashlib
import json
import os
import signal
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from arena_runtime.harness_invocation import resolve_command
from arena_runtime.owned_process import OwnedProcessTree
from fastapi import BackgroundTasks, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import (
    HARNESS_PRESETS,
    HarnessSpec,
    get_harness_definition,
    harness_supports_sessions,
    settings,
)
from app.database import Base
from app.main import app, preview_app
from app.models import EvalTask, JudgeResult, ModelRun
from app.routers.eval_router import (
    _continuation_claims,
    _continue_in_background,
    _task_to_response,
    continue_run,
    list_evals,
)
from app.routers.suite_router import get_suite_results
from app.services.executor import (
    HarnessCancelled,
    HarnessCapturePaths,
    HarnessInvocation,
    _run_harness_process,
    _workspace_signature,
    build_harness_invocation,
    cancel_run,
    continue_harness,
    find_qoder_session_file,
    is_run_active,
    qoder_session_exists,
)
from app.services.orchestrator import (
    EVENT_QUEUE_MAX,
    _load_task_criteria,
    _task_events,
    _visible_file_sizes,
    emit_event,
    get_event_queue,
)


class RuntimeOptimizationTests(unittest.TestCase):
    def _capture_paths(self, sandbox: Path) -> HarnessCapturePaths:
        root = sandbox / ".capture"
        return HarnessCapturePaths(
            invocation_path=root / "invocation.json",
            effective_prompt_path=root / "prompt.txt",
            stdout_path=root / "stdout.bin",
            stderr_path=root / "stderr.bin",
        )

    def _run_process(
        self,
        code: str,
        sandbox: Path,
        timeout: float,
        *,
        capture: HarnessCapturePaths | None = None,
        on_output=None,
        env: dict[str, str] | None = None,
        binary: str | None = None,
    ) -> dict:
        spec = HarnessSpec(
            id="test",
            display_name="test",
            binary=binary or sys.executable,
            args_template=(),
            stdin_prompt=False,
        )
        invocation = HarnessInvocation(
            spec=spec,
            args=["-c", code],
            cwd=str(sandbox),
            env=env or os.environ.copy(),
            stdin_payload=None,
        )
        return asyncio.run(_run_harness_process(
            invocation,
            sandbox,
            timeout=timeout,
            run_id=None,
            on_output=on_output,
            before_signature=_workspace_signature(sandbox),
            capture=capture,
            effective_prompt="effective test prompt",
        ))

    def test_timeout_cannot_report_an_old_index_as_success(self):
        with tempfile.TemporaryDirectory() as directory:
            sandbox = Path(directory)
            (sandbox / "index.html").write_text("old", encoding="utf-8")
            result = self._run_process("import time; time.sleep(1)", sandbox, 0.05)

        self.assertFalse(result["success"])
        self.assertEqual(result["outcome"], "timeout")
        self.assertFalse(result["artifact_changed"])

    def test_capture_none_preserves_the_legacy_result_shape(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self._run_process("pass", Path(directory), 2)

        self.assertNotIn("capture", result)
        self.assertEqual(result["metrics"]["stdout_bytes"], 0)
        self.assertEqual(result["metrics"]["stderr_bytes"], 0)

    def test_capture_keeps_streams_complete_separate_and_owner_only(self):
        with tempfile.TemporaryDirectory() as directory:
            sandbox = Path(directory)
            capture = self._capture_paths(sandbox)
            stdout = b"first line\n" + b"x" * (9 * 1024 * 1024) + b"\ninvalid:\xff"
            stderr = b"err-one\nerr-two"
            secret = "value-that-must-not-be-recorded"
            env = os.environ.copy()
            env["CAPTURE_SECRET_TOKEN"] = secret
            code = (
                "import os; from pathlib import Path; "
                "Path('index.html').write_text('ok'); "
                "os.write(1,b'first line\\n'); "
                "os.write(1,b'x'*(9*1024*1024)); "
                "os.write(1,b'\\ninvalid:\\xff'); "
                "os.write(2,b'err-one\\nerr-two')"
            )
            result = self._run_process(
                code, sandbox, 10, capture=capture, env=env,
            )

            self.assertEqual(capture.stdout_path.read_bytes(), stdout)
            self.assertEqual(capture.stderr_path.read_bytes(), stderr)
            self.assertEqual(capture.effective_prompt_path.read_text(), "effective test prompt")
            invocation = json.loads(capture.invocation_path.read_text())
            self.assertEqual(invocation["binary"], sys.executable)
            self.assertEqual(invocation["argv"], ["-c", code])
            self.assertEqual(invocation["cwd"], str(sandbox))
            self.assertEqual(invocation["stdin_bytes"], 0)
            self.assertEqual(
                invocation["stdin_sha256"], hashlib.sha256(b"").hexdigest(),
            )
            self.assertNotIn("CAPTURE_SECRET_TOKEN", invocation["env_keys"])
            self.assertIn(
                "CAPTURE_SECRET_TOKEN", invocation["omitted_sensitive_env_keys"],
            )
            self.assertNotIn(secret, capture.invocation_path.read_text())
            for path in (
                capture.invocation_path,
                capture.effective_prompt_path,
                capture.stdout_path,
                capture.stderr_path,
            ):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertFalse(Path(f"{path}.partial").exists())

        self.assertEqual(result["outcome"], "completed")
        self.assertEqual(result["metrics"]["stdout_bytes"], len(stdout))
        self.assertEqual(result["metrics"]["stderr_bytes"], len(stderr))
        self.assertEqual(result["metrics"]["stdout_lines"], 3)
        self.assertEqual(result["metrics"]["stderr_lines"], 2)
        self.assertEqual(result["capture"]["stdout"]["sha256"], hashlib.sha256(stdout).hexdigest())
        self.assertEqual(result["capture"]["stderr"]["sha256"], hashlib.sha256(stderr).hexdigest())
        self.assertTrue(all(item["complete"] for item in result["capture"].values()))

    def test_chunk_line_framing_and_invalid_utf8_keep_output_callbacks(self):
        outputs = []

        async def on_output(line):
            outputs.append(line)

        with tempfile.TemporaryDirectory() as directory:
            sandbox = Path(directory)
            code = (
                "import os,time; "
                "os.write(1,b'hello '); time.sleep(.05); "
                "os.write(1,b'world\\nlast\\xff')"
            )
            result = self._run_process(code, sandbox, 2, on_output=on_output)

        self.assertEqual(result["outcome"], "completed")
        self.assertEqual(result["metrics"]["stdout_lines"], 2)
        self.assertEqual(outputs, ["hello world", "last\ufffd"])

    def test_output_callback_failure_does_not_truncate_capture(self):
        async def on_output(_line):
            raise RuntimeError("display failed")

        with tempfile.TemporaryDirectory() as directory:
            sandbox = Path(directory)
            capture = self._capture_paths(sandbox)
            result = self._run_process(
                "import os; os.write(1, b'first\\nsecond\\nthird\\n')",
                sandbox,
                2,
                capture=capture,
                on_output=on_output,
            )

            self.assertEqual(
                capture.stdout_path.read_bytes(), b"first\nsecond\nthird\n"
            )
            self.assertTrue(result["capture"]["stdout"]["complete"])

        self.assertEqual(result["outcome"], "failed")
        self.assertIn("display failed", result["error"])
        self.assertEqual(result["metrics"]["stdout_lines"], 3)

    def test_nonzero_timeout_and_spawn_failure_finalize_capture(self):
        cases = (
            ("import os; os.write(1,b'before-exit'); raise SystemExit(7)", 2, None, "failed"),
            ("import os,time; os.write(2,b'before-timeout'); time.sleep(10)", .05, None, "timeout"),
            ("pass", 2, "/definitely/missing/harness-binary", "binary_missing"),
        )
        for index, (code, timeout, binary, outcome) in enumerate(cases):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as directory:
                sandbox = Path(directory)
                capture = self._capture_paths(sandbox)
                result = self._run_process(
                    code, sandbox, timeout, capture=capture, binary=binary,
                )
                self.assertEqual(result["outcome"], outcome)
                self.assertTrue(result["capture"]["stdout"]["complete"])
                self.assertTrue(result["capture"]["stderr"]["complete"])
                self.assertFalse(Path(f"{capture.stdout_path}.partial").exists())
                self.assertFalse(Path(f"{capture.stderr_path}.partial").exists())
                if index == 0:
                    self.assertEqual(capture.stdout_path.read_bytes(), b"before-exit")
                    self.assertEqual(result["exit_code"], 7)
                elif index == 1:
                    self.assertEqual(capture.stderr_path.read_bytes(), b"before-timeout")
                else:
                    self.assertEqual(capture.stdout_path.read_bytes(), b"")
                    self.assertEqual(capture.stderr_path.read_bytes(), b"")

    def test_cancelled_process_drains_and_finalizes_capture(self):
        async def scenario():
            with tempfile.TemporaryDirectory() as directory:
                sandbox = Path(directory)
                capture = self._capture_paths(sandbox)
                spec = HarnessSpec(
                    id="test", display_name="test", binary=sys.executable,
                    args_template=(), stdin_prompt=False,
                )
                invocation = HarnessInvocation(
                    spec=spec,
                    args=["-c", "import os,time; os.write(1,b'before-cancel'); time.sleep(10)"],
                    cwd=str(sandbox), env=os.environ.copy(), stdin_payload=None,
                )
                task = asyncio.create_task(_run_harness_process(
                    invocation,
                    sandbox,
                    timeout=30,
                    run_id="capture-cancel",
                    on_output=None,
                    before_signature=_workspace_signature(sandbox),
                    capture=capture,
                    effective_prompt="cancel prompt",
                ))
                for _ in range(1000):
                    if (
                        is_run_active("capture-cancel")
                        and Path(f"{capture.stdout_path}.partial").exists()
                        and Path(f"{capture.stdout_path}.partial").stat().st_size
                    ):
                        break
                    await asyncio.sleep(.001)
                await cancel_run("capture-cancel")
                with self.assertRaises(HarnessCancelled):
                    await task
                return (
                    capture.stdout_path.read_bytes(),
                    Path(f"{capture.stdout_path}.partial").exists(),
                    Path(f"{capture.stderr_path}.partial").exists(),
                )

        stdout, stdout_partial, stderr_partial = asyncio.run(scenario())
        self.assertEqual(stdout, b"before-cancel")
        self.assertFalse(stdout_partial)
        self.assertFalse(stderr_partial)

    def test_unrelated_file_cannot_mark_an_old_page_as_changed(self):
        with tempfile.TemporaryDirectory() as directory:
            sandbox = Path(directory)
            (sandbox / "index.html").write_text("old", encoding="utf-8")
            result = self._run_process(
                "from pathlib import Path; Path('notes.txt').write_text('new')",
                sandbox,
                2,
            )

        self.assertTrue(result["success"])
        self.assertFalse(result["artifact_changed"])

    def test_harness_invocation_has_one_typed_adapter(self):
        with tempfile.TemporaryDirectory() as directory:
            invocation = build_harness_invocation(
                "qwencli+qwen3.7-plus",
                "make a game",
                Path(directory),
            )

        self.assertEqual(invocation.spec.id, "qwencli+qwen3.7-plus")
        self.assertEqual(invocation.spec.binary, "qwen")
        self.assertEqual(invocation.args[invocation.args.index("-p") + 1], "make a game")
        self.assertIsNone(invocation.stdin_payload)

    def test_qoder_session_invocation_uses_explicit_start_and_resume_flags(self):
        session_id = "12345678-1234-4234-8234-123456789abc"
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            started = build_harness_invocation(
                "qodercli+qwen3.8-max-1m",
                "first",
                workspace,
                session_id=session_id,
                session_mode="start",
            )
            resumed = build_harness_invocation(
                "qodercli+qwen3.8-max-1m",
                "second",
                workspace,
                session_id=session_id,
                session_mode="resume",
            )

        self.assertEqual(
            started.args[-4:], ["--session-id", session_id, "--", "first"]
        )
        self.assertEqual(resumed.args[-4:], ["-r", session_id, "--", "second"])
        self.assertNotIn("-r", started.args)
        self.assertNotIn("--session-id", resumed.args)
        self.assertEqual(started.args.count("first"), 1)
        self.assertEqual(resumed.args.count("second"), 1)

    def test_qoder_1m_profile_is_explicit_and_session_capable(self):
        definition = get_harness_definition("qodercli+qwen3.8-max-1m")

        self.assertIsNotNone(definition)
        self.assertTrue(harness_supports_sessions("qodercli+qwen3.8-max-1m"))
        self.assertEqual(definition.evaluation.session_start_flag, "--session-id")
        self.assertEqual(definition.evaluation.session_resume_flag, "-r")
        self.assertIn("Qwen3.8-Max", definition.evaluation.argv)
        self.assertEqual(
            definition.evaluation.argv[
                definition.evaluation.argv.index("--context-window") + 1
            ],
            "1000000",
        )

    def test_qoder_session_evidence_is_bound_to_uuid_and_workspace(self):
        session_id = "12345678-1234-4234-8234-123456789abc"
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            workspace = home / "workspace"
            workspace.mkdir()
            session_dir = home / ".qoder" / "projects" / "project"
            session_dir.mkdir(parents=True)
            (session_dir / f"{session_id}.jsonl").write_text(
                json.dumps({
                    "type": "workspace-directories",
                    "sessionId": session_id,
                    "directories": [str(workspace.resolve())],
                }) + "\n",
                encoding="utf-8",
            )

            with patch("app.services.executor.Path.home", return_value=home):
                self.assertTrue(qoder_session_exists(session_id, workspace))
                self.assertFalse(qoder_session_exists(session_id, home / "other"))
                self.assertFalse(qoder_session_exists("not-a-uuid", workspace))

    def test_qoder_session_finder_requires_matching_unique_regular_file(self):
        session_id = "12345678-1234-4234-8234-123456789abc"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            workspace.mkdir()
            projects = root / "projects"
            first = projects / "first" / f"{session_id}.jsonl"
            first.parent.mkdir(parents=True)
            first.write_text(json.dumps({
                "sessionId": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "directories": [str(workspace.resolve())],
            }) + "\n" + json.dumps({
                "sessionId": session_id,
                "directories": [str(workspace.resolve())],
            }), encoding="utf-8")
            self.assertIsNone(find_qoder_session_file(session_id, workspace, projects))

            first.write_text(json.dumps({
                "sessionId": session_id,
                "directories": [str(workspace.resolve())],
            }) + "\n", encoding="utf-8")
            self.assertEqual(
                find_qoder_session_file(session_id, workspace, projects), first,
            )

            symlink = projects / "linked" / f"{session_id}.jsonl"
            symlink.parent.mkdir()
            symlink.symlink_to(first)
            self.assertEqual(
                find_qoder_session_file(session_id, workspace, projects), first,
            )

            duplicate = projects / "duplicate" / f"{session_id}.jsonl"
            duplicate.parent.mkdir()
            duplicate.write_text(first.read_text(), encoding="utf-8")
            self.assertIsNone(find_qoder_session_file(session_id, workspace, projects))
            self.assertIsNone(find_qoder_session_file(session_id.upper(), workspace, projects))

    def test_session_arguments_are_paired_and_rejected_for_unsupported_harnesses(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            with self.assertRaisesRegex(ValueError, "provided together"):
                build_harness_invocation(
                    "qodercli+qwen3.8-max-1m",
                    "prompt",
                    workspace,
                    session_id="session-only",
                )
            with self.assertRaisesRegex(ValueError, "does not support session mode"):
                build_harness_invocation(
                    "codex+gpt-5.5",
                    "prompt",
                    workspace,
                    session_id="session",
                    session_mode="start",
                )

    def test_raw_continuation_prompt_is_not_wrapped_or_global(self):
        async def scenario() -> tuple[HarnessInvocation, HarnessInvocation]:
            result = {
                "success": True,
                "generation_time_ms": 1,
                "metrics": {},
                "files_created": ["index.html"],
            }
            with tempfile.TemporaryDirectory() as directory:
                workspace = Path(directory)
                with patch(
                    "app.services.executor._run_harness_process",
                    new=AsyncMock(return_value=result),
                ) as runner:
                    await continue_harness(
                        "qodercli+qwen3.8-max-1m",
                        "RAW_FOLLOW_UP",
                        workspace,
                        session_id="12345678-1234-4234-8234-123456789abc",
                        session_mode="resume",
                        prompt_template=None,
                    )
                    raw_call = runner.await_args_list[-1]
                    raw_invocation = raw_call.args[0]
                    self.assertEqual(raw_call.kwargs["effective_prompt"], "RAW_FOLLOW_UP")
                    self.assertIsNone(raw_call.kwargs["capture"])
                    await continue_harness(
                        "qodercli+qwen3.8-max-1m",
                        "DEFAULT_FOLLOW_UP",
                        workspace,
                    )
                    default_call = runner.await_args_list[-1]
                    default_invocation = default_call.args[0]
                    self.assertIn(
                        "DEFAULT_FOLLOW_UP", default_call.kwargs["effective_prompt"],
                    )
                return raw_invocation, default_invocation

        raw_invocation, default_invocation = asyncio.run(scenario())
        self.assertEqual(raw_invocation.args[-1], "RAW_FOLLOW_UP")
        self.assertIn("The previous attempt had issues", default_invocation.args[-1])
        self.assertIn("DEFAULT_FOLLOW_UP", default_invocation.args[-1])

    def test_web_continuation_resumes_qoder_with_model_run_id(self):
        class SessionContext:
            def __init__(self, run):
                self.run = run

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, model, run_id):
                return self.run

            async def commit(self):
                return None

        run = ModelRun(
            id="12345678-1234-4234-8234-123456789abc",
            task_id="task",
            model="qodercli+qwen3.8-max-1m",
            display_name="Qoder",
            generation_time_ms=0,
            metrics_json={
                "session": {
                    "id": "12345678-1234-4234-8234-123456789abc",
                    "protocol": "native_cli",
                    "established": True,
                    "last_action": "start",
                }
            },
        )
        result = {
            "success": True,
            "generation_time_ms": 1,
            "metrics": {},
            "files_created": ["index.html"],
        }

        async def scenario():
            with (
                patch("app.routers.eval_router.async_session", new=lambda: SessionContext(run)),
                patch(
                    "app.routers.eval_router.continue_harness",
                    new=AsyncMock(return_value=result),
                ) as continuation,
                patch("app.routers.eval_router.emit_event", new=AsyncMock()),
            ):
                await _continue_in_background(
                    "task",
                    run.id,
                    run.model,
                    30,
                    None,
                    True,
                )
                native_call = continuation.await_args_list[-1]
                await _continue_in_background(
                    "task",
                    run.id,
                    run.model,
                    30,
                    None,
                    False,
                )
                legacy_call = continuation.await_args_list[-1]
                run.status = "cancelled"
                await _continue_in_background(
                    "task",
                    run.id,
                    run.model,
                    30,
                    None,
                    False,
                )
                return native_call, legacy_call

        native_call, legacy_call = asyncio.run(scenario())
        self.assertEqual(native_call.kwargs["session_id"], run.id)
        self.assertEqual(native_call.kwargs["session_mode"], "resume")
        self.assertNotIn("session_id", legacy_call.kwargs)
        self.assertNotIn("session_mode", legacy_call.kwargs)
        self.assertEqual(run.metrics_json["session"]["last_action"], "resume")
        self.assertEqual(run.status, "cancelled")

    def test_web_continue_rejects_live_run_but_reclaims_stale_status(self):
        run = ModelRun(
            id="run",
            task_id="task",
            model="qodercli+qwen3.8-max-1m",
            display_name="Qoder",
            status="running",
        )
        task = EvalTask(id="task", prompt="build", cli_timeout=30)

        class Session:
            async def get(self, model, item_id):
                return run if model is ModelRun else task

            async def commit(self):
                return None

        with (
            patch("app.routers.eval_router.is_run_active", return_value=True),
            self.assertRaises(HTTPException) as raised,
        ):
            asyncio.run(continue_run("task", "run", BackgroundTasks(), Session()))
        self.assertEqual(raised.exception.status_code, 409)

        background = BackgroundTasks()
        with patch("app.routers.eval_router.is_run_active", return_value=False):
            result = asyncio.run(continue_run("task", "run", background, Session()))
        try:
            self.assertEqual(result, {"status": "continuing"})
            self.assertEqual(len(background.tasks), 1)
        finally:
            _continuation_claims.discard("run")

    def test_cancellation_before_process_start_prevents_spawn(self):
        async def scenario():
            with tempfile.TemporaryDirectory() as directory:
                sandbox = Path(directory)
                spec = HarnessSpec(
                    id="test",
                    display_name="test",
                    binary=sys.executable,
                    args_template=(),
                    stdin_prompt=False,
                )
                invocation = HarnessInvocation(
                    spec=spec,
                    args=["-c", "pass"],
                    cwd=str(sandbox),
                    env=os.environ.copy(),
                    stdin_payload=None,
                )
                await cancel_run("queued-cancel", allow_pending=True)
                with patch(
                    "app.services.executor.start_owned_process",
                    new=AsyncMock(),
                ) as start:
                    with self.assertRaises(HarnessCancelled):
                        await _run_harness_process(
                            invocation,
                            sandbox,
                            timeout=30,
                            run_id="queued-cancel",
                            on_output=None,
                            before_signature=_workspace_signature(sandbox),
                        )
                    start.assert_not_awaited()

        asyncio.run(scenario())
        self.assertFalse(is_run_active("queued-cancel"))

    def test_cancelled_harness_process_propagates_cancellation(self):
        async def scenario():
            with tempfile.TemporaryDirectory() as directory:
                sandbox = Path(directory)
                spec = HarnessSpec(
                    id="test",
                    display_name="test",
                    binary=sys.executable,
                    args_template=(),
                    stdin_prompt=False,
                )
                invocation = HarnessInvocation(
                    spec=spec,
                    args=["-c", "import time; time.sleep(10)"],
                    cwd=str(sandbox),
                    env=os.environ.copy(),
                    stdin_payload=None,
                )
                task = asyncio.create_task(
                    _run_harness_process(
                        invocation,
                        sandbox,
                        timeout=30,
                        run_id="cancel-test",
                        on_output=None,
                        before_signature=_workspace_signature(sandbox),
                    )
                )
                for _ in range(1000):
                    if is_run_active("cancel-test"):
                        break
                    await asyncio.sleep(0)
                self.assertTrue(is_run_active("cancel-test"))
                task.cancel()
                await task

        with self.assertRaises(asyncio.CancelledError):
            asyncio.run(scenario())
        self.assertFalse(is_run_active("cancel-test"))

    @unittest.skipIf(os.name == "nt", "POSIX process-group behavior")
    def test_owned_process_reaps_group_after_leader_exit(self):
        process = Mock(pid=12345, returncode=0)
        process.wait = AsyncMock(return_value=0)
        tree = OwnedProcessTree(process)

        with (
            patch("arena_runtime.owned_process.os.killpg") as kill_group,
            patch("arena_runtime.owned_process.asyncio.sleep", new=AsyncMock()),
        ):
            asyncio.run(tree.terminate_tree())

        self.assertEqual(
            [call.args[1] for call in kill_group.call_args_list],
            [signal.SIGTERM, signal.SIGKILL],
        )

    def test_shared_resolver_supports_every_prompt_and_workspace_strategy(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            stdin = resolve_command(
                binary="fixture", argv=("run",), prompt_transport="stdin", prompt_flag=None,
                cwd_binding="workspace", cwd_flag=None, workspace=workspace, prompt="one", env={"A": "1"},
            )
            appended = resolve_command(
                binary="fixture", argv=("run", "--"), prompt_transport="argv_append", prompt_flag=None,
                cwd_binding="argument", cwd_flag="--dir", workspace=workspace, prompt="two", env={},
            )
            flagged = resolve_command(
                binary="fixture", argv=("-p", "--json"), prompt_transport="argv_after_flag", prompt_flag="-p",
                cwd_binding="workspace", cwd_flag=None, workspace=workspace, prompt="three", env={},
            )

        self.assertEqual(stdin.stdin_payload, b"one")
        self.assertEqual(appended.argv, ("--dir", str(workspace.resolve()), "run", "--", "two"))
        self.assertEqual(flagged.argv, ("-p", "three", "--json"))

    def test_deepseek_headless_uses_workspace_and_one_positional_task(self):
        with tempfile.TemporaryDirectory() as directory:
            invocation = build_harness_invocation(
                "deepseek-harness+headless",
                "build the game",
                Path(directory),
            )
        self.assertEqual(invocation.spec.binary, "dsh")
        self.assertEqual(invocation.args, ["--profile", "headless", "build the game"])
        self.assertIsNone(invocation.stdin_payload)

    def test_every_evaluator_preset_resolves_one_prompt_without_a_shell(self):
        with tempfile.TemporaryDirectory() as directory:
            for harness_id in HARNESS_PRESETS:
                with self.subTest(harness_id=harness_id):
                    invocation = build_harness_invocation(
                        harness_id,
                        "UNIQUE_PROMPT",
                        Path(directory) / harness_id.replace("+", "_"),
                    )
                    occurrences = invocation.args.count("UNIQUE_PROMPT")
                    if invocation.stdin_payload is not None:
                        occurrences += invocation.stdin_payload.decode().count("UNIQUE_PROMPT")
                    self.assertEqual(occurrences, 1)
                    self.assertEqual(Path(invocation.cwd), Path(invocation.cwd).resolve())

    def test_completed_process_requires_index_and_reports_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            sandbox = Path(directory)
            result = self._run_process(
                "from pathlib import Path; Path('index.html').write_text('new')",
                sandbox,
                2,
            )

        self.assertTrue(result["success"])
        self.assertEqual(result["outcome"], "completed")
        self.assertTrue(result["artifact_changed"])

    def test_event_queue_is_bounded_without_a_consumer(self):
        async def scenario():
            task_id = "bounded-events"
            _task_events.pop(task_id, None)
            for index in range(EVENT_QUEUE_MAX + 25):
                await emit_event(task_id, {"phase": "model_output", "index": index})
            queue = get_event_queue(task_id)
            events = [queue.get_nowait() for _ in range(queue.qsize())]
            _task_events.pop(task_id, None)
            return events

        events = asyncio.run(scenario())
        self.assertEqual(len(events), EVENT_QUEUE_MAX)
        self.assertEqual(events[-1]["index"], EVENT_QUEUE_MAX + 24)

    def test_file_snapshot_prunes_dependency_trees(self):
        with tempfile.TemporaryDirectory() as directory:
            sandbox = Path(directory)
            (sandbox / "src").mkdir()
            (sandbox / "src" / "game.js").write_text("ok", encoding="utf-8")
            (sandbox / "node_modules" / "pkg").mkdir(parents=True)
            (sandbox / "node_modules" / "pkg" / "large.js").write_text("skip", encoding="utf-8")
            snapshot = _visible_file_sizes(sandbox)

        self.assertIn(str(Path("src") / "game.js"), snapshot)
        self.assertFalse(any("node_modules" in path for path in snapshot))

    def test_existing_criteria_are_reused_without_generation(self):
        criteria = [{"id": "c1", "description": "works"}]
        task = EvalTask(prompt="build", judge_model="judge", criteria_json=criteria)

        async def scenario():
            with patch(
                "app.services.orchestrator.generate_criteria",
                new=AsyncMock(side_effect=AssertionError("must not regenerate")),
            ):
                return await _load_task_criteria(task)

        self.assertEqual(asyncio.run(scenario()), criteria)

    def test_list_and_detail_queries_are_bounded(self):
        async def scenario():
            engine = create_async_engine("sqlite+aiosqlite:///:memory:")
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)

            statements = []

            def count_selects(_conn, _cursor, statement, _parameters, _context, _many):
                if statement.lstrip().upper().startswith("SELECT"):
                    statements.append(statement)

            event.listen(engine.sync_engine, "before_cursor_execute", count_selects)
            try:
                async with sessions() as session:
                    task = EvalTask(
                        prompt="test",
                        judge_model="judge",
                        suite_id="query-suite",
                        status="completed",
                        criteria_json=[{"id": "c1", "description": "works"}],
                    )
                    session.add(task)
                    await session.flush()
                    for index in range(3):
                        run = ModelRun(
                            task_id=task.id,
                            model="test",
                            display_name=f"run {index}",
                            status="completed",
                            score=1.0,
                        )
                        session.add(run)
                        await session.flush()
                        session.add(JudgeResult(
                            run_id=run.id,
                            criterion_id="c1",
                            passed=True,
                            evidence_type="agent_judgment",
                        ))
                    await session.commit()

                    statements.clear()
                    items = await list_evals(session)
                    list_query_count = len(statements)

                    statements.clear()
                    detail = await _task_to_response(task, session)
                    detail_query_count = len(statements)

                    statements.clear()
                    suite_results = await get_suite_results("query-suite", session)
                    suite_query_count = len(statements)
            finally:
                event.remove(engine.sync_engine, "before_cursor_execute", count_selects)
                await engine.dispose()

            return (
                items,
                detail,
                suite_results,
                list_query_count,
                detail_query_count,
                suite_query_count,
            )

        items, detail, suite_results, list_count, detail_count, suite_count = asyncio.run(scenario())
        self.assertEqual(items[0].run_count, 3)
        self.assertEqual(items[0].completed_count, 3)
        self.assertEqual(len(detail.runs), 3)
        self.assertEqual(len(suite_results), 3)
        self.assertEqual(list_count, 1)
        self.assertEqual(detail_count, 2)
        self.assertEqual(suite_count, 1)

    def test_generated_content_is_only_on_preview_app(self):
        with tempfile.TemporaryDirectory() as directory:
            original_sandbox = settings.sandbox_dir
            settings.sandbox_dir = Path(directory)
            try:
                run_dir = settings.sandbox_dir / "task" / "run"
                run_dir.mkdir(parents=True)
                (run_dir / "index.html").write_text("<script>window.ok=true</script>", encoding="utf-8")

                preview_response = TestClient(preview_app).get(
                    "/sandbox/task/run/index.html",
                    headers={"Origin": "null"},
                )
                control_response = TestClient(app).get("/sandbox/task/run/index.html")
            finally:
                settings.sandbox_dir = original_sandbox

        self.assertEqual(preview_response.status_code, 200)
        self.assertEqual(preview_response.headers["access-control-allow-origin"], "*")
        self.assertEqual(control_response.status_code, 404)

    def test_iframes_do_not_restore_same_origin(self):
        source = (Path(__file__).parent.parent / "app" / "static" / "app.js").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("allow-same-origin", source)
        self.assertIn("previewUrl", source)

    def test_expected_indexes_are_declared(self):
        names = {
            index.name
            for table in Base.metadata.sorted_tables
            for index in table.indexes
        }
        self.assertTrue({
            "ix_eval_tasks_suite_status_created",
            "ix_model_runs_task_status",
            "ix_model_runs_model_status",
            "ix_judge_results_run_evidence",
        }.issubset(names))


if __name__ == "__main__":
    unittest.main()

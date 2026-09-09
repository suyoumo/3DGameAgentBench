import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.config import HARNESS_PRESETS
from scripts import run_archive_tasks as runner


class FakeServer:
    def __init__(self):
        self.shutdown_called = False
        self.close_called = False

    def shutdown(self):
        self.shutdown_called = True

    def server_close(self):
        self.close_called = True


class ArchiveRunnerTests(unittest.TestCase):
    def make_task(
        self, root: Path, rounds: int = 2, name: str = "archive-task"
    ) -> Path:
        task = root / name
        task.mkdir(parents=True)
        for number in range(1, rounds + 1):
            (task / f"c{number}_model_input.md").write_text(
                f"round {number}", encoding="utf-8"
            )
        return task

    def provenance(self, task: Path, harness: str = "qodercli+qwen3.8-max-1m") -> dict:
        prompts = runner.natural_prompts(task)
        return {
            "harness": harness,
            "display_name": "QoderCLI + Qwen3.8-Max (1M)",
            "binary": "/tmp/qodercli",
            "cli_version": "test",
            "argv": ["--print", "--context-window", "1000000"],
            "session_mode": "same",
            "session_start_flag": "--session-id",
            "session_resume_flag": "-r",
            "git": {"head": "test", "dirty": False},
            "runner_sha256": "runner",
            "protocol_sha256": "protocol",
            "run_config": {
                "out_root": "/tmp/out",
                "gen_timeout": 60,
                "retries": 1,
                "max_interrupt_resumes": 1,
                "max_concurrency": 20,
                "browser_concurrency": 4,
            },
            "command": ["python", "scripts/run_archive_tasks.py"],
            "inputs": {task.name: runner.input_manifest(task, prompts)},
        }

    @staticmethod
    def result(*, outcome: str = "completed", changed: bool = True) -> dict:
        return {
            "success": outcome == "completed",
            "outcome": outcome,
            "exit_code": 0 if outcome == "completed" else -9,
            "artifact_changed": changed,
            "error": None if outcome == "completed" else "timed out",
            "generation_time_ms": 10,
            "files_created": ["index.html"],
            "stdout_tail": "",
            "stderr_tail": "",
        }

    @staticmethod
    def stop_server(server):
        server.shutdown()
        server.server_close()

    def run_with_mocks(self, coroutine, *, smoke=None):
        fake_server = FakeServer()
        smoke_result = smoke or {
            "alive": True,
            "reason": "ok",
            "frames": 2,
            "draw_calls": 2,
            "errors": [],
            "console_errors": [],
        }
        with (
            patch.object(runner, "serve_dir", return_value=(fake_server, 8765)),
            patch.object(runner, "stop", side_effect=self.stop_server),
            patch.object(
                runner, "smoke_check", new=AsyncMock(return_value=smoke_result)
            ),
            patch.object(runner, "screenshot", new=AsyncMock()),
        ):
            result = asyncio.run(coroutine)
        self.assertTrue(fake_server.shutdown_called)
        self.assertTrue(fake_server.close_called)
        return result

    def test_same_session_starts_once_then_resumes_each_later_round(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root)
            out = root / "out"

            async def start(*args, **kwargs):
                (args[2] / "index.html").write_text("round one", encoding="utf-8")
                return self.result()

            async def resume(*args, **kwargs):
                (args[2] / "index.html").write_text("round two", encoding="utf-8")
                return self.result()

            with (
                patch.object(
                    runner, "execute_harness", new=AsyncMock(side_effect=start)
                ) as execute,
                patch.object(
                    runner, "continue_harness", new=AsyncMock(side_effect=resume)
                ) as follow_up,
            ):
                report = self.run_with_mocks(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        1,
                        self.provenance(task),
                        resume=False,
                        session_mode="same",
                    )
                )

            session_id = report["session_id"]
            self.assertEqual(execute.await_args.kwargs["session_mode"], "start")
            self.assertEqual(execute.await_args.kwargs["session_id"], session_id)
            self.assertEqual(follow_up.await_args.kwargs["session_mode"], "resume")
            self.assertEqual(follow_up.await_args.kwargs["session_id"], session_id)
            self.assertIsNone(follow_up.await_args.kwargs["prompt_template"])
            self.assertEqual(
                [record["attempts"][0]["action"] for record in report["rounds"]],
                ["start", "resume"],
            )
            self.assertEqual(report["status"], "complete")

    def test_fake_cli_runs_start_then_resume_across_real_subprocesses(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root)
            out = root / "out"
            fake_cli = root / "fake-qodercli"
            fake_cli.write_text(
                f"""#!{sys.executable}
import pathlib
import sys

args = sys.argv[1:]
if "--session-id" in args:
    flag = "--session-id"
    session_id = args[args.index(flag) + 1]
    state = pathlib.Path(f".session-{{session_id}}")
    if state.exists():
        raise SystemExit(42)
    state.write_text("remembered", encoding="utf-8")
    pathlib.Path("index.html").write_text("round-one", encoding="utf-8")
elif "-r" in args:
    flag = "-r"
    session_id = args[args.index(flag) + 1]
    state = pathlib.Path(f".session-{{session_id}}")
    if not state.exists():
        raise SystemExit(43)
    pathlib.Path("index.html").write_text(
        "round-two:" + state.read_text(encoding="utf-8"), encoding="utf-8"
    )
else:
    raise SystemExit(44)
""",
                encoding="utf-8",
            )
            fake_cli.chmod(0o755)
            harness = "test+session-cli"
            preset = {
                "display_name": "Fake session CLI",
                "binary": str(fake_cli),
                "args_template": [],
                "stdin_prompt": False,
                "session_start_flag": "--session-id",
                "session_resume_flag": "-r",
            }
            provenance = self.provenance(task, harness=harness)
            provenance["binary"] = str(fake_cli)
            provenance["argv"] = []

            with patch.dict(HARNESS_PRESETS, {harness: preset}, clear=False):
                report = self.run_with_mocks(
                    runner.run_task(
                        task,
                        harness,
                        out,
                        30,
                        0,
                        provenance,
                        resume=False,
                        session_mode="same",
                    )
                )

            generated = out / task.name / "ws" / "index.html"
            self.assertEqual(
                generated.read_text(encoding="utf-8"), "round-two:remembered"
            )
            self.assertEqual(
                [record["attempts"][0]["action"] for record in report["rounds"]],
                ["start", "resume"],
            )
            self.assertTrue(
                all(
                    record["attempts"][0]["exit_code"] == 0
                    for record in report["rounds"]
                )
            )

    def test_round_one_retry_resumes_and_receives_crash_feedback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=1)
            out = root / "out"

            async def start(*args, **kwargs):
                (args[2] / "index.html").write_text("broken", encoding="utf-8")
                return self.result()

            async def resume(*args, **kwargs):
                self.assertIn("DOES NOT RUN", args[1])
                (args[2] / "index.html").write_text("fixed", encoding="utf-8")
                return self.result()

            dead = {
                "alive": False,
                "reason": "page crashed",
                "frames": 0,
                "draw_calls": 0,
                "errors": ["boom"],
                "console_errors": [],
            }
            alive = {
                "alive": True,
                "reason": "ok",
                "frames": 2,
                "draw_calls": 2,
                "errors": [],
                "console_errors": [],
            }
            with (
                patch.object(runner, "serve_dir", return_value=(FakeServer(), 8765)),
                patch.object(runner, "stop", side_effect=self.stop_server),
                patch.object(runner, "screenshot", new=AsyncMock()),
                patch.object(
                    runner, "smoke_check", new=AsyncMock(side_effect=[dead, alive])
                ),
                patch.object(
                    runner, "execute_harness", new=AsyncMock(side_effect=start)
                ) as execute,
                patch.object(
                    runner, "continue_harness", new=AsyncMock(side_effect=resume)
                ) as follow_up,
            ):
                report = asyncio.run(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        1,
                        self.provenance(task),
                        resume=False,
                        session_mode="same",
                    )
                )

            self.assertEqual(execute.await_count, 1)
            self.assertEqual(follow_up.await_count, 1)
            self.assertEqual(
                [attempt["action"] for attempt in report["rounds"][0]["attempts"]],
                ["start", "resume"],
            )
            self.assertEqual(report["status"], "complete")

    def test_fresh_mode_never_adds_session_arguments(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root)
            out = root / "out"
            provenance = self.provenance(task)
            provenance["session_mode"] = "fresh"

            async def generate(*args, **kwargs):
                path = args[2] / "index.html"
                path.write_text(
                    path.read_text() + "x" if path.exists() else "x", encoding="utf-8"
                )
                return self.result()

            with (
                patch.object(
                    runner, "execute_harness", new=AsyncMock(side_effect=generate)
                ) as execute,
                patch.object(
                    runner, "continue_harness", new=AsyncMock(side_effect=generate)
                ) as follow_up,
            ):
                report = self.run_with_mocks(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        1,
                        provenance,
                        resume=False,
                        session_mode="fresh",
                    )
                )

            self.assertNotIn("session_id", execute.await_args.kwargs)
            self.assertNotIn("session_mode", follow_up.await_args.kwargs)
            self.assertEqual(
                follow_up.await_args.kwargs["prompt_template"], runner.CONTINUE_NEUTRAL
            )
            self.assertEqual(report["session_id"], None)
            self.assertEqual(
                [record["attempts"][0]["action"] for record in report["rounds"]],
                ["execute", "continue"],
            )

    def test_timeout_requires_a_changed_live_artifact(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=1)
            out = root / "out"

            async def timeout_with_change(*args, **kwargs):
                (args[2] / "index.html").write_text("usable", encoding="utf-8")
                return self.result(outcome="timeout", changed=True)

            with (
                patch.object(runner, "qoder_session_exists", return_value=True),
                patch.object(
                    runner,
                    "execute_harness",
                    new=AsyncMock(side_effect=timeout_with_change),
                ),
            ):
                report = self.run_with_mocks(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        0,
                        self.provenance(task),
                        resume=False,
                        session_mode="same",
                    )
                )

            self.assertTrue(report["rounds"][0]["timeout_accepted"])
            self.assertEqual(report["status"], "complete")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=1)
            out = root / "out"
            workspace = out / task.name / "ws"
            workspace.mkdir(parents=True)
            (workspace / "index.html").write_text("stale", encoding="utf-8")

            async def timeout_with_stale_page(*args, **kwargs):
                (args[2] / "unused.js").write_text("unused", encoding="utf-8")
                return self.result(outcome="timeout", changed=True)

            smoke = AsyncMock(return_value={"alive": True})
            with (
                patch.object(runner, "serve_dir", return_value=(FakeServer(), 8765)),
                patch.object(runner, "stop", side_effect=self.stop_server),
                patch.object(runner, "smoke_check", new=smoke),
                patch.object(runner, "screenshot", new=AsyncMock()),
                patch.object(
                    runner,
                    "execute_harness",
                    new=AsyncMock(side_effect=timeout_with_stale_page),
                ),
            ):
                report = asyncio.run(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        0,
                        self.provenance(task),
                        resume=False,
                        session_mode="same",
                    )
                )

            smoke.assert_not_awaited()
            self.assertEqual(report["status"], "complete_with_failures")
            self.assertEqual(report["rounds"][0]["status"], "failed")
            self.assertEqual(report["summary"]["rounds_processed"], 1)

    def test_completed_live_no_op_is_recorded_and_next_round_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=2)
            out = root / "out"

            async def start(*args, **kwargs):
                (args[2] / "index.html").write_text("already complete", encoding="utf-8")
                return self.result()

            async def no_op(*args, **kwargs):
                return self.result(changed=False)

            with (
                patch.object(runner, "execute_harness", new=AsyncMock(side_effect=start)),
                patch.object(
                    runner, "continue_harness", new=AsyncMock(side_effect=no_op)
                ) as follow_up,
            ):
                report = self.run_with_mocks(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        0,
                        self.provenance(task),
                        resume=False,
                        session_mode="same",
                    )
                )

            self.assertEqual(follow_up.await_count, 1)
            self.assertEqual(report["status"], "complete")
            self.assertTrue(report["rounds"][1]["no_op"])
            self.assertEqual(report["summary"]["no_op_rounds"], 1)
            self.assertEqual(report["summary"]["rounds_processed"], 2)

    def test_recoverable_failed_round_does_not_abort_later_prompts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=2)
            out = root / "out"

            async def missing_artifact(*args, **kwargs):
                return self.result()

            async def recover(*args, **kwargs):
                (args[2] / "index.html").write_text("recovered", encoding="utf-8")
                return self.result()

            with (
                patch.object(
                    runner, "execute_harness", new=AsyncMock(side_effect=missing_artifact)
                ),
                patch.object(
                    runner, "continue_harness", new=AsyncMock(side_effect=recover)
                ) as follow_up,
            ):
                report = self.run_with_mocks(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        0,
                        self.provenance(task),
                        resume=False,
                        session_mode="same",
                    )
                )

            self.assertEqual(follow_up.await_count, 1)
            self.assertEqual(
                [record["status"] for record in report["rounds"]],
                ["failed", "complete"],
            )
            self.assertEqual(report["status"], "complete_with_failures")
            self.assertEqual(report["summary"]["rounds_failed"], 1)
            self.assertEqual(report["summary"]["rounds_processed"], 2)

    def test_failed_finalized_round_is_skipped_when_resuming(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=2)
            out = root / "out"
            provenance = self.provenance(task)

            async def missing_artifact(*args, **kwargs):
                return self.result()

            async def interrupt(*args, **kwargs):
                raise asyncio.CancelledError

            with (
                patch.object(
                    runner, "execute_harness", new=AsyncMock(side_effect=missing_artifact)
                ),
                patch.object(
                    runner, "continue_harness", new=AsyncMock(side_effect=interrupt)
                ),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    self.run_with_mocks(
                        runner.run_task(
                            task,
                            "qodercli+qwen3.8-max-1m",
                            out,
                            60,
                            0,
                            provenance,
                            resume=False,
                            session_mode="same",
                        )
                    )

            async def finish(*args, **kwargs):
                (args[2] / "index.html").write_text("round two", encoding="utf-8")
                return self.result()

            with (
                patch.object(runner, "qoder_session_exists", return_value=True),
                patch.object(runner, "execute_harness", new=AsyncMock()) as execute,
                patch.object(
                    runner, "continue_harness", new=AsyncMock(side_effect=finish)
                ) as follow_up,
            ):
                report = self.run_with_mocks(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        0,
                        provenance,
                        resume=True,
                        session_mode="same",
                    )
                )

            execute.assert_not_awaited()
            self.assertEqual(follow_up.await_count, 1)
            self.assertEqual(
                [record["status"] for record in report["rounds"]],
                ["failed", "complete"],
            )

    def test_non_retryable_infrastructure_aborts_later_prompts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=2)
            out = root / "out"

            async def fail(*args, **kwargs):
                return self.result(outcome="failed", changed=False)

            with (
                patch.object(runner, "classify_infra", return_value=("auth", "denied")),
                patch.object(runner, "execute_harness", new=AsyncMock(side_effect=fail)),
                patch.object(runner, "continue_harness", new=AsyncMock()) as follow_up,
            ):
                report = self.run_with_mocks(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        1,
                        self.provenance(task),
                        resume=False,
                        session_mode="same",
                    )
                )

            follow_up.assert_not_awaited()
            self.assertEqual(report["status"], "failed")
            self.assertEqual(len(report["rounds"]), 1)
            self.assertTrue(report["rounds"][0]["chain_aborted"])

    def test_nested_c_numbered_prompts_are_supported(self):
        with tempfile.TemporaryDirectory() as directory:
            task = Path(directory) / "flight"
            prompt_dir = task / "prompts"
            prompt_dir.mkdir(parents=True)
            for number in range(1, 4):
                (prompt_dir / f"C{number}.md").write_text(
                    f"round {number}", encoding="utf-8"
                )

            prompts = runner.natural_prompts(task)

            self.assertEqual([path.name for path in prompts], ["C1.md", "C2.md", "C3.md"])

    def test_stale_timeout_is_failed_but_next_round_still_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=2)
            out = root / "out"
            workspace = out / task.name / "ws"
            workspace.mkdir(parents=True)
            (workspace / "index.html").write_text("stale", encoding="utf-8")

            async def timeout_without_index_change(*args, **kwargs):
                (args[2] / "unused.js").write_text("unused", encoding="utf-8")
                return self.result(outcome="timeout", changed=True)

            async def recover(*args, **kwargs):
                (args[2] / "index.html").write_text("next round", encoding="utf-8")
                return self.result()

            with (
                patch.object(runner, "qoder_session_exists", return_value=True),
                patch.object(
                    runner,
                    "execute_harness",
                    new=AsyncMock(side_effect=timeout_without_index_change),
                ),
                patch.object(
                    runner, "continue_harness", new=AsyncMock(side_effect=recover)
                ) as follow_up,
            ):
                report = self.run_with_mocks(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        0,
                        self.provenance(task),
                        resume=False,
                        session_mode="same",
                    )
                )

            self.assertEqual(follow_up.await_count, 1)
            self.assertEqual(
                [record["status"] for record in report["rounds"]],
                ["failed", "complete"],
            )
            self.assertFalse(report["rounds"][0]["timeout_accepted"])
            self.assertEqual(report["status"], "complete_with_failures")

    def test_timed_out_start_without_session_retries_same_uuid_as_start(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=1)
            out = root / "out"
            provenance = self.provenance(task)
            calls = 0

            async def start(*args, **kwargs):
                nonlocal calls
                calls += 1
                (args[2] / "index.html").write_text(
                    f"attempt-{calls}", encoding="utf-8"
                )
                return self.result(
                    outcome="timeout" if calls == 1 else "completed",
                    changed=True,
                )

            with (
                patch.object(runner, "qoder_session_exists", return_value=False),
                patch.object(
                    runner, "execute_harness", new=AsyncMock(side_effect=start)
                ) as execute,
                patch.object(runner, "continue_harness", new=AsyncMock()) as follow_up,
            ):
                report = self.run_with_mocks(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        1,
                        provenance,
                        resume=False,
                        session_mode="same",
                    )
                )

            follow_up.assert_not_awaited()
            self.assertEqual(execute.await_count, 2)
            self.assertEqual(
                [attempt["action"] for attempt in report["rounds"][0]["attempts"]],
                ["start", "start"],
            )
            self.assertEqual(
                {call.kwargs["session_id"] for call in execute.await_args_list},
                {report["session_id"]},
            )

    def test_interrupted_initial_call_probes_existing_session_before_resuming(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=1)
            out = root / "out"
            provenance = self.provenance(task)

            with patch.object(
                runner,
                "execute_harness",
                new=AsyncMock(side_effect=asyncio.CancelledError),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    self.run_with_mocks(
                        runner.run_task(
                            task,
                            "qodercli+qwen3.8-max-1m",
                            out,
                            60,
                            0,
                            provenance,
                            resume=False,
                            session_mode="same",
                        )
                    )

            interrupted = json.loads((out / task.name / "report.json").read_text())
            session_id = interrupted["session_id"]
            self.assertFalse(interrupted["session_established"])

            async def resume(*args, **kwargs):
                (args[2] / "index.html").write_text("resumed", encoding="utf-8")
                return self.result()

            with (
                patch.object(runner, "qoder_session_exists", return_value=True),
                patch.object(runner, "execute_harness", new=AsyncMock()) as execute,
                patch.object(
                    runner, "continue_harness", new=AsyncMock(side_effect=resume)
                ) as follow_up,
            ):
                report = self.run_with_mocks(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        0,
                        provenance,
                        resume=True,
                        session_mode="same",
                    )
                )

            execute.assert_not_awaited()
            self.assertEqual(follow_up.await_args.kwargs["session_id"], session_id)
            self.assertEqual(follow_up.await_args.kwargs["session_mode"], "resume")
            self.assertEqual(report["status"], "complete")

    def test_interrupted_initial_call_recreates_only_when_session_is_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=1)
            out = root / "out"
            provenance = self.provenance(task)

            with patch.object(
                runner,
                "execute_harness",
                new=AsyncMock(side_effect=asyncio.CancelledError),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    self.run_with_mocks(
                        runner.run_task(
                            task,
                            "qodercli+qwen3.8-max-1m",
                            out,
                            60,
                            0,
                            provenance,
                            resume=False,
                            session_mode="same",
                        )
                    )

            interrupted = json.loads((out / task.name / "report.json").read_text())
            session_id = interrupted["session_id"]

            async def restart(*args, **kwargs):
                (args[2] / "index.html").write_text("restarted", encoding="utf-8")
                return self.result()

            with (
                patch.object(runner, "qoder_session_exists", return_value=False),
                patch.object(
                    runner, "execute_harness", new=AsyncMock(side_effect=restart)
                ) as execute,
                patch.object(runner, "continue_harness", new=AsyncMock()) as follow_up,
            ):
                report = self.run_with_mocks(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        0,
                        provenance,
                        resume=True,
                        session_mode="same",
                    )
                )

            follow_up.assert_not_awaited()
            self.assertEqual(execute.await_args.kwargs["session_id"], session_id)
            self.assertEqual(execute.await_args.kwargs["session_mode"], "start")
            self.assertEqual(report["status"], "complete")

    def test_interrupted_round_resumes_without_restarting_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root)
            out = root / "out"
            provenance = self.provenance(task)

            async def start(*args, **kwargs):
                (args[2] / "index.html").write_text("round one", encoding="utf-8")
                return self.result()

            with (
                patch.object(
                    runner, "execute_harness", new=AsyncMock(side_effect=start)
                ),
                patch.object(
                    runner,
                    "continue_harness",
                    new=AsyncMock(side_effect=asyncio.CancelledError),
                ),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    self.run_with_mocks(
                        runner.run_task(
                            task,
                            "qodercli+qwen3.8-max-1m",
                            out,
                            60,
                            0,
                            provenance,
                            resume=False,
                            session_mode="same",
                        )
                    )

            interrupted = json.loads((out / task.name / "report.json").read_text())
            self.assertEqual(interrupted["status"], "interrupted")
            session_id = interrupted["session_id"]

            async def resume(*args, **kwargs):
                (args[2] / "index.html").write_text("round two", encoding="utf-8")
                return self.result()

            with (
                patch.object(runner, "qoder_session_exists", return_value=True),
                patch.object(runner, "execute_harness", new=AsyncMock()) as execute,
                patch.object(
                    runner, "continue_harness", new=AsyncMock(side_effect=resume)
                ) as follow_up,
            ):
                report = self.run_with_mocks(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        0,
                        provenance,
                        resume=True,
                        session_mode="same",
                    )
                )

            execute.assert_not_awaited()
            self.assertEqual(follow_up.await_args.kwargs["session_mode"], "resume")
            self.assertEqual(follow_up.await_args.kwargs["session_id"], session_id)
            self.assertEqual(report["status"], "complete")
            self.assertEqual(len(report["rounds"][1]["attempts"]), 2)

    def test_resume_finalizes_a_verified_attempt_without_spending_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=1)
            out = root / "out"
            provenance = self.provenance(task)

            async def start(*args, **kwargs):
                (args[2] / "index.html").write_text("complete", encoding="utf-8")
                return self.result()

            with patch.object(
                runner, "execute_harness", new=AsyncMock(side_effect=start)
            ):
                report = self.run_with_mocks(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        0,
                        provenance,
                        resume=False,
                        session_mode="same",
                    )
                )

            task_out = out / task.name
            snapshot = task_out / report["rounds"][0].pop("snapshot")
            snapshot.unlink()
            report["rounds"][0].pop("snapshot_sha256")
            report["rounds"][0]["status"] = "running"
            report["status"] = "interrupted"
            runner.atomic_write_json(task_out / "report.json", report)

            with (
                patch.object(runner, "qoder_session_exists", return_value=True),
                patch.object(runner, "execute_harness", new=AsyncMock()) as execute,
                patch.object(runner, "continue_harness", new=AsyncMock()) as follow_up,
            ):
                resumed = self.run_with_mocks(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        0,
                        provenance,
                        resume=True,
                        session_mode="same",
                    )
                )

            execute.assert_not_awaited()
            follow_up.assert_not_awaited()
            self.assertEqual(resumed["status"], "complete")
            self.assertEqual(len(resumed["rounds"][0]["attempts"]), 1)

    def test_completed_resume_makes_no_model_call_and_detects_snapshot_tampering(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=1)
            out = root / "out"
            provenance = self.provenance(task)

            async def start(*args, **kwargs):
                (args[2] / "index.html").write_text("complete", encoding="utf-8")
                return self.result()

            with patch.object(
                runner, "execute_harness", new=AsyncMock(side_effect=start)
            ):
                original = self.run_with_mocks(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        0,
                        provenance,
                        resume=False,
                        session_mode="same",
                    )
                )

            with (
                patch.object(runner, "qoder_session_exists", return_value=True),
                patch.object(runner, "execute_harness", new=AsyncMock()) as execute,
                patch.object(runner, "continue_harness", new=AsyncMock()) as follow_up,
            ):
                resumed = asyncio.run(
                    runner.run_task(
                        task,
                        "qodercli+qwen3.8-max-1m",
                        out,
                        60,
                        0,
                        provenance,
                        resume=True,
                        session_mode="same",
                    )
                )
            execute.assert_not_awaited()
            follow_up.assert_not_awaited()
            self.assertEqual(resumed["run_id"], original["run_id"])

            snapshot = out / task.name / original["rounds"][0]["snapshot"]
            snapshot.write_text("tampered", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "snapshot mismatch"):
                runner.load_or_create_report(
                    task,
                    "qodercli+qwen3.8-max-1m",
                    "same",
                    out / task.name,
                    provenance,
                    resume=True,
                )

    def test_completed_report_requires_all_rounds_and_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=1)
            task_out = root / "out" / task.name
            task_out.mkdir(parents=True)
            provenance = self.provenance(task)
            report = runner.new_report(
                task,
                "qodercli+qwen3.8-max-1m",
                "same",
                provenance,
            )
            report["status"] = "complete"
            runner.atomic_write_json(task_out / "report.json", report)

            with self.assertRaisesRegex(ValueError, "incomplete rounds"):
                runner.load_or_create_report(
                    task,
                    "qodercli+qwen3.8-max-1m",
                    "same",
                    task_out,
                    provenance,
                    resume=True,
                )

    def test_parallel_tasks_receive_distinct_sessions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = self.make_task(root / "first", rounds=1)
            second = self.make_task(root / "second", rounds=1, name="archive-task-2")
            out = root / "out"
            first_provenance = self.provenance(first)
            second_provenance = self.provenance(second)
            provenance = {
                **first_provenance,
                "inputs": {
                    **first_provenance["inputs"],
                    **second_provenance["inputs"],
                },
            }

            async def start(*args, **kwargs):
                (args[2] / "index.html").write_text("ok", encoding="utf-8")
                await asyncio.sleep(0)
                return self.result()

            async def scenario():
                with (
                    patch.object(
                        runner,
                        "serve_dir",
                        side_effect=lambda *args: (FakeServer(), 8765),
                    ),
                    patch.object(runner, "stop", side_effect=self.stop_server),
                    patch.object(
                        runner,
                        "smoke_check",
                        new=AsyncMock(
                            return_value={
                                "alive": True,
                                "reason": "ok",
                                "frames": 2,
                                "draw_calls": 2,
                                "errors": [],
                                "console_errors": [],
                            }
                        ),
                    ),
                    patch.object(runner, "screenshot", new=AsyncMock()),
                    patch.object(
                        runner, "execute_harness", new=AsyncMock(side_effect=start)
                    ),
                ):
                    return await asyncio.gather(
                        runner.run_task(
                            first,
                            "qodercli+qwen3.8-max-1m",
                            out,
                            60,
                            0,
                            provenance,
                            resume=False,
                            session_mode="same",
                        ),
                        runner.run_task(
                            second,
                            "qodercli+qwen3.8-max-1m",
                            out,
                            60,
                            0,
                            provenance,
                            resume=False,
                            session_mode="same",
                        ),
                    )

            reports = asyncio.run(scenario())
            self.assertNotEqual(reports[0]["session_id"], reports[1]["session_id"])
            self.assertEqual(reports[0]["rounds"][0]["attempts"][0]["action"], "start")
            self.assertEqual(reports[1]["rounds"][0]["attempts"][0]["action"], "start")

    def test_resume_rejects_old_schema_and_changed_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=1)
            task_out = root / "out" / task.name
            task_out.mkdir(parents=True)
            report_path = task_out / "report.json"
            report_path.write_text('{"schema_version": 0}', encoding="utf-8")
            provenance = self.provenance(task)

            with self.assertRaisesRegex(ValueError, "unsupported report schema"):
                runner.load_or_create_report(
                    task,
                    "qodercli+qwen3.8-max-1m",
                    "same",
                    task_out,
                    provenance,
                    resume=True,
                )

            report = runner.new_report(
                task,
                "qodercli+qwen3.8-max-1m",
                "same",
                provenance,
            )
            runner.atomic_write_json(report_path, report)
            changed_protocol = {**provenance, "protocol_sha256": "changed"}
            with self.assertRaisesRegex(ValueError, "protocol_sha256"):
                runner.load_or_create_report(
                    task,
                    "qodercli+qwen3.8-max-1m",
                    "same",
                    task_out,
                    changed_protocol,
                    resume=True,
                )

            (task / "c1_model_input.md").write_text("changed", encoding="utf-8")
            changed = self.provenance(task)
            with self.assertRaisesRegex(ValueError, "inputs"):
                runner.load_or_create_report(
                    task,
                    "qodercli+qwen3.8-max-1m",
                    "same",
                    task_out,
                    changed,
                    resume=True,
                )

    def test_input_staging_rejects_prompt_changed_after_preflight(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=1)
            prompts = runner.natural_prompts(task)
            manifest = runner.input_manifest(task, prompts)
            prompts[0].write_text("changed after preflight", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "changed after preflight"):
                runner.stage_inputs(
                    task,
                    prompts,
                    root / "artifacts",
                    root / "workspace",
                    manifest,
                    prepare_assets=True,
                )

    @unittest.skipIf(os.name == "nt", "symlink setup differs on Windows")
    def test_preflight_rejects_symlinked_resume_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root / "input", rounds=1)
            out = root / "out"
            task_out = out / task.name
            task_out.mkdir(parents=True)
            external = root / "external"
            external.mkdir()
            (task_out / "ws").symlink_to(external, target_is_directory=True)

            with patch.object(runner.shutil, "which", return_value="/bin/true"):
                with self.assertRaisesRegex(ValueError, "must not contain symlinks"):
                    asyncio.run(
                        runner.preflight(
                            [task],
                            "qodercli+qwen3.8-max-1m",
                            "same",
                            out,
                            resume=True,
                            check_browser=False,
                        )
                    )

    def test_report_is_owner_only_and_diagnostics_are_redacted(self):
        with tempfile.TemporaryDirectory() as directory:
            report_path = Path(directory) / "report.json"
            with patch.dict(os.environ, {"SERVICE_API_TOKEN": "secret-value"}):
                redacted = runner.redact_diagnostic(
                    "Authorization: Bearer abc.def secret-value token=raw-token",
                    500,
                )
            runner.atomic_write_json(report_path, {"diagnostic": redacted})

            self.assertNotIn("secret-value", redacted)
            self.assertNotIn("abc.def", redacted)
            self.assertNotIn("raw-token", redacted)
            self.assertEqual(report_path.stat().st_mode & 0o777, 0o600)

    def test_task_output_lock_rejects_concurrent_writer(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "task" / ".run.lock"
            first = runner.TaskOutputLock(path)
            second = runner.TaskOutputLock(path)
            first.acquire()
            try:
                with self.assertRaisesRegex(RuntimeError, "already locked"):
                    second.acquire()
            finally:
                first.release()
            second.acquire()
            second.release()

    def test_resume_preflight_allows_tasks_that_never_started(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tasks = [
                self.make_task(root / f"input-{index}", rounds=1, name=f"task-{index}")
                for index in range(2)
            ]
            out = root / "out"
            run_config = {
                "out_root": str(out.resolve()),
                "gen_timeout": 60,
                "retries": 1,
                "max_interrupt_resumes": 1,
                "max_concurrency": 20,
                "browser_concurrency": 4,
                "trusted_input_acknowledged": True,
            }

            async def scenario():
                with (
                    patch.object(runner.shutil, "which", return_value="/usr/bin/true"),
                    patch.object(runner, "command_output", return_value="test"),
                ):
                    initial = await runner.preflight(
                        tasks,
                        "qodercli+qwen3.8-max-1m",
                        "same",
                        out,
                        resume=False,
                        run_config=run_config,
                        check_browser=False,
                    )
                    out.mkdir()
                    runner.atomic_write_json(
                        out / "run.json", runner.batch_manifest(initial)
                    )
                    return await runner.preflight(
                        tasks,
                        "qodercli+qwen3.8-max-1m",
                        "same",
                        out,
                        resume=True,
                        run_config=run_config,
                        check_browser=False,
                    )

            resumed = asyncio.run(scenario())
            self.assertEqual(set(resumed["inputs"]), {task.name for task in tasks})

    def test_main_bounds_task_concurrency_and_writes_batch_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tasks = [
                self.make_task(root / f"input-{index}", rounds=1, name=f"task-{index}")
                for index in range(4)
            ]
            out = root / "out"
            active = 0
            peak = 0

            async def fake_preflight(
                task_dirs, harness, session_mode, out_root, **kwargs
            ):
                first = self.provenance(task_dirs[0], harness=harness)
                first["session_mode"] = session_mode
                first["run_config"] = kwargs["run_config"]
                first["inputs"] = {
                    task.name: runner.input_manifest(task, runner.natural_prompts(task))
                    for task in task_dirs
                }
                return first

            async def fake_run_task(task_dir, *args, **kwargs):
                nonlocal active, peak
                active += 1
                peak = max(peak, active)
                await asyncio.sleep(0.01)
                active -= 1
                return {
                    "summary": {
                        "rounds_total": 1,
                        "rounds_completed": 1,
                    }
                }

            argv = [
                "run_archive_tasks.py",
                "--session-mode",
                "same",
                "--max-concurrency",
                "2",
                "--out",
                str(out),
                "--allow-unsafe-local-agent",
            ]
            for task in tasks:
                argv.extend(["--task", str(task)])
            with (
                patch.object(sys, "argv", argv),
                patch.object(
                    runner, "preflight", new=AsyncMock(side_effect=fake_preflight)
                ),
                patch.object(
                    runner, "run_task", new=AsyncMock(side_effect=fake_run_task)
                ),
            ):
                exit_code = asyncio.run(runner.main())

            self.assertEqual(exit_code, 0)
            self.assertEqual(peak, 2)
            manifest = json.loads((out / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(set(manifest["inputs"]), {task.name for task in tasks})
            self.assertEqual(manifest["run_config"]["gen_timeout"], 14400)

    def test_preflight_rejects_same_session_for_unsupported_harness(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.make_task(root, rounds=1)
            with self.assertRaisesRegex(ValueError, "does not support same-session"):
                asyncio.run(
                    runner.preflight(
                        [task],
                        "codex+gpt-5.5",
                        "same",
                        root / "out",
                        resume=False,
                        check_browser=False,
                    )
                )


if __name__ == "__main__":
    unittest.main()

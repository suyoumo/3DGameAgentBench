import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import HARNESS_PRESETS, HarnessSpec, settings
from app.database import Base
from app.main import app, preview_app
from app.models import EvalTask, JudgeResult, ModelRun
from app.routers.eval_router import _task_to_response, list_evals
from app.routers.suite_router import get_suite_results
from app.services.executor import (
    HarnessInvocation,
    _run_harness_process,
    _workspace_signature,
    build_harness_invocation,
)
from arena_runtime.harness_invocation import resolve_command
from app.services.orchestrator import (
    EVENT_QUEUE_MAX,
    _load_task_criteria,
    _task_events,
    _visible_file_sizes,
    emit_event,
    get_event_queue,
)


class RuntimeOptimizationTests(unittest.TestCase):
    def _run_process(self, code: str, sandbox: Path, timeout: float) -> dict:
        spec = HarnessSpec(
            id="test",
            display_name="test",
            binary=sys.executable,
            args_template=(),
            stdin_prompt=False,
        )
        invocation = HarnessInvocation(
            spec=spec,
            args=["-c", code],
            cwd=str(sandbox),
            env=os.environ.copy(),
            stdin_payload=None,
        )
        return asyncio.run(_run_harness_process(
            invocation,
            sandbox,
            timeout=timeout,
            run_id=None,
            on_output=None,
            before_signature=_workspace_signature(sandbox),
        ))

    def test_timeout_cannot_report_an_old_index_as_success(self):
        with tempfile.TemporaryDirectory() as directory:
            sandbox = Path(directory)
            (sandbox / "index.html").write_text("old", encoding="utf-8")
            result = self._run_process("import time; time.sleep(1)", sandbox, 0.05)

        self.assertFalse(result["success"])
        self.assertEqual(result["outcome"], "timeout")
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

import contextlib
import io
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from app.services.archive_package_v3 import verify_checkpoint, verify_package
from scripts import backfill_archive_v3 as backfill
from scripts.run_archive_tasks import build_id_for_harness, sha256_file, sha256_tree


class BackfillArchiveV3Tests(unittest.TestCase):
    def make_schema2_output(
        self,
        root: Path,
        *,
        name: str = "task-one",
        include_second_runtime: bool = True,
        include_history: bool = True,
    ) -> tuple[Path, Path, Path, str]:
        task_output = root / "sources" / name
        artifacts = task_output / "artifacts"
        workspace = task_output / "ws"
        artifacts.mkdir(parents=True)
        workspace.mkdir()

        (workspace / "index.html").write_text("round two", encoding="utf-8")
        (workspace / "game.js").write_text("game two", encoding="utf-8")
        (artifacts / "round01_prompt.md").write_text("make round one", encoding="utf-8")
        (artifacts / "round02_prompt.md").write_text("make round two", encoding="utf-8")
        (artifacts / "round01_index.html").write_text("round one", encoding="utf-8")
        (artifacts / "round02_index.html").write_text("round two", encoding="utf-8")
        (artifacts / "round01.png").write_bytes(b"round-one-png")
        (artifacts / "round02.png").write_bytes(b"round-two-png")

        round_one_tree = root / "round-one-tree"
        round_one_tree.mkdir()
        (round_one_tree / "index.html").write_text("round one", encoding="utf-8")
        (round_one_tree / "game.js").write_text("game one", encoding="utf-8")
        round_one_hash = sha256_tree(round_one_tree)
        round_two_hash = sha256_tree(workspace)

        session_id = str(uuid.uuid4())
        history = root / "home" / ".qoder" / "file-history" / session_id
        history.mkdir(parents=True)
        (history / "game-one.backup").write_text("game one", encoding="utf-8")
        attachment = Path(tempfile.gettempdir()) / f"backfill-{uuid.uuid4().hex}.png"
        attachment.write_bytes(b"trace-image")
        self.addCleanup(lambda: attachment.unlink(missing_ok=True))

        events = [
            {
                "type": "session",
                "sessionId": session_id,
                "directories": [str(workspace.resolve())],
            },
            {
                "type": "compact",
                "trigger": "threshold",
                "preTokens": 900,
                "postTokens": 300,
                "messagesSummarized": 3,
            },
            {"type": "runtime-config", "timestamp": "2026-01-01T00:00:01Z"},
            {
                "type": "user",
                "uuid": "user-one",
                "userType": "external",
                "origin": {"kind": "human"},
                "humanInput": {"text": "make round one"},
                "message": {"role": "user", "content": "make round one"},
            },
            {"type": "assistant-message", "role": "assistant", "uuid": "assistant-one"},
        ]
        if include_second_runtime:
            events.append(
                {"type": "runtime-config", "timestamp": "2026-01-01T00:01:01Z"}
            )
        if include_history:
            events.append(
                {
                    "type": "file-history-snapshot",
                    "snapshot": {
                        "trackedFileBackups": {
                            str((workspace / "game.js").resolve()): {
                                "backupFileName": "game-one.backup",
                                "exists": True,
                            }
                        }
                    },
                }
            )
        events.extend(
            [
                {
                    "type": "user",
                    "uuid": "user-two",
                    "userType": "external",
                    "origin": {"kind": "human"},
                    "humanInput": {"text": "make round two"},
                    "message": {"role": "user", "content": "make round two"},
                },
                {"type": "last-prompt", "promptId": "prompt-two"},
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "name": "Read",
                                "input": {"file_path": str(attachment)},
                            }
                        ],
                    },
                    "remote": "https://example.invalid/missing.png",
                },
                {
                    "type": "usage",
                    "usage": {"inputTokens": 10, "outputTokens": 5, "totalTokens": 15},
                },
                {"type": "assistant-message", "role": "assistant", "uuid": "assistant-two"},
            ]
        )
        if include_second_runtime:
            events.append(
                {"type": "runtime-config", "timestamp": "2026-01-01T00:01:01Z"}
            )
        session = root / f"{session_id}.jsonl"
        session.write_bytes(b"".join(json.dumps(event).encode() + b"\n" for event in events))

        report = {
            "schema_version": 2,
            "run_id": str(uuid.uuid4()),
            "task": name,
            "task_dir": str((root / "inputs" / name).resolve()),
            "harness": "qodercli+qwen3.8-max-1m",
            "session_mode": "same",
            "session_id": session_id,
            "session_established": True,
            "status": "complete",
            "inputs": {
                "task_dir": str((root / "inputs" / name).resolve()),
                "prompts": [
                    {
                        "round": 1,
                        "file": "c1_model_input.md",
                        "sha256": sha256_file(artifacts / "round01_prompt.md"),
                    },
                    {
                        "round": 2,
                        "file": "c2_model_input.md",
                        "sha256": sha256_file(artifacts / "round02_prompt.md"),
                    },
                ],
                "assets_sha256": None,
            },
            "rounds": [
                {
                    "round": 1,
                    "prompt_file": "c1_model_input.md",
                    "prompt_sha256": sha256_file(artifacts / "round01_prompt.md"),
                    "status": "complete",
                    "snapshot": "artifacts/round01_index.html",
                    "snapshot_sha256": sha256_file(artifacts / "round01_index.html"),
                    "screenshot": "artifacts/round01.png",
                    "workspace_sha256": round_one_hash,
                    "smoke": {"alive": True, "reason": "ok"},
                    "attempts": [
                        {
                            "attempt": 1,
                            "action": "start",
                            "status": "finished",
                            "started_at": "2026-01-01T00:00:00+00:00",
                            "finished_at": "2026-01-01T00:01:00+00:00",
                            "outcome": "completed",
                            "stdout_tail": "first stdout tail",
                            "stderr_tail": "",
                            "metrics": {"tool_calls": 2},
                            "smoke": {"alive": True, "reason": "ok"},
                        }
                    ],
                },
                {
                    "round": 2,
                    "prompt_file": "c2_model_input.md",
                    "prompt_sha256": sha256_file(artifacts / "round02_prompt.md"),
                    "status": "complete",
                    "snapshot": "artifacts/round02_index.html",
                    "snapshot_sha256": sha256_file(artifacts / "round02_index.html"),
                    "screenshot": "artifacts/round02.png",
                    "workspace_sha256": round_two_hash,
                    "smoke": {"alive": True, "reason": "ok"},
                    "attempts": [
                        {
                            "attempt": 1,
                            "action": "resume",
                            "status": "finished",
                            "started_at": "2026-01-01T00:01:00+00:00",
                            "finished_at": "2026-01-01T00:02:00+00:00",
                            "outcome": "completed",
                            "stdout_tail": "second stdout tail",
                            "stderr_tail": "second stderr tail",
                            "metrics": {"tool_calls": 3},
                            "smoke": {"alive": True, "reason": "ok"},
                        }
                    ],
                },
            ],
        }
        (task_output / "report.json").write_text(json.dumps(report), encoding="utf-8")
        return task_output, session, root / "home", session_id

    def test_backfill_reconstructs_full_package_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task_output, session, home, _ = self.make_schema2_output(root)
            output_root = root / "packages"
            baseline = backfill.snapshot_source(task_output)

            with patch.dict(os.environ, {"HOME": str(home)}):
                result = backfill.backfill_task(
                    task_output,
                    output_root / task_output.name,
                    session_file=session,
                )

            package = output_root / task_output.name / "archive-v3"
            self.assertEqual(result["status"], "generated")
            self.assertEqual(result["attempts"], 2)
            self.assertEqual(result["checkpoints_exact"], 2)
            self.assertEqual(result["checkpoints_partial"], 0)
            self.assertEqual(result["missing_attachments"], 0)
            verify_package(package)
            self.assertEqual(backfill.snapshot_source(task_output), baseline)

            logs = package / "builds" / build_id_for_harness("qodercli+qwen3.8-max-1m") / "logs"
            first_trace = logs / "round-01" / "attempt-01" / "native-trace.jsonl"
            second_trace = logs / "round-02" / "attempt-01" / "native-trace.jsonl"
            full_trace = package / "builds" / build_id_for_harness("qodercli+qwen3.8-max-1m") / "sessions" / "native-session.jsonl"
            self.assertEqual(first_trace.read_bytes() + second_trace.read_bytes(), full_trace.read_bytes())
            self.assertIn(b'"type": "compact"', first_trace.read_bytes())
            self.assertFalse(first_trace.stat().st_mode & 0o077)
            self.assertTrue((logs / "round-01" / "attempt-01" / "stdout.tail.log").is_file())
            self.assertFalse((logs / "round-01" / "attempt-01" / "stdout.log").exists())
            invocation = json.loads(
                (logs / "round-02" / "attempt-01" / "invocation.json").read_text()
            )
            self.assertEqual(invocation["capture"], "reconstructed")
            self.assertEqual(invocation["confidence"], "high")
            self.assertEqual(invocation["prompts"]["effective"], "inferred_from_source")

            evidence = package / "builds" / build_id_for_harness("qodercli+qwen3.8-max-1m") / "evidence" / "round-02" / "attempt-01"
            self.assertTrue((evidence / "formal-round.png").is_file())
            attachments = json.loads((evidence / "attachments.json").read_text())
            self.assertEqual(
                [item["status"] for item in attachments["attachments"]],
                ["reconstructed"],
            )
            first_checkpoint = package / "builds" / build_id_for_harness("qodercli+qwen3.8-max-1m") / "checkpoints" / "cp01" / "game"
            second_checkpoint = package / "builds" / build_id_for_harness("qodercli+qwen3.8-max-1m") / "checkpoints" / "cp02" / "game"
            verify_checkpoint(first_checkpoint)
            verify_checkpoint(second_checkpoint)
            self.assertEqual((first_checkpoint / "game.js").read_text(), "game one")
            self.assertEqual((first_checkpoint / "index.html").read_text(), "round one")

            package_json = json.loads((package / "package.json").read_text())
            self.assertEqual(package_json["generation_mode"], "backfill")
            self.assertFalse(package_json["confidentiality"]["distribution_safe"])
            self.assertEqual(package_json["confidentiality"]["native_traces"], "confidential")
            with patch.dict(os.environ, {"HOME": str(home)}):
                repeated = backfill.backfill_task(
                    task_output,
                    output_root / task_output.name,
                    session_file=session,
                )
            self.assertEqual(repeated["status"], "already_complete")

            (task_output / "ws" / "game.js").write_text(
                "source changed after package", encoding="utf-8"
            )
            with patch.dict(os.environ, {"HOME": str(home)}):
                with self.assertRaisesRegex(
                    backfill.BackfillError,
                    "source_snapshot_mismatch",
                ):
                    backfill.backfill_task(
                        task_output,
                        output_root / task_output.name,
                        session_file=session,
                    )

    def test_verify_detects_semantic_trace_gap(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task_output, session, home, _ = self.make_schema2_output(root)
            output_root = root / "packages"
            with patch.dict(os.environ, {"HOME": str(home)}):
                backfill.backfill_task(
                    task_output,
                    output_root / task_output.name,
                    session_file=session,
                )
            package = output_root / task_output.name / "archive-v3"
            build = json.loads(
                (package / "builds" / build_id_for_harness("qodercli+qwen3.8-max-1m") / "build.json").read_text()
            )
            second = build["attempts"][1]
            invocation_path = package / second["logs"] / "invocation.json"
            invocation = json.loads(invocation_path.read_text())
            invocation["byte_range"]["start"] += 1
            invocation_path.write_text(json.dumps(invocation), encoding="utf-8")

            with self.assertRaisesRegex(backfill.BackfillError, "session_trace_gap"):
                backfill._verify_backfilled_trace_chain(package, build)

    def test_boundary_count_mismatch_and_missing_history_degrade(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task_output, session, home, _ = self.make_schema2_output(
                root, include_second_runtime=False, include_history=False
            )
            output_root = root / "packages"
            with patch.dict(os.environ, {"HOME": str(home)}):
                result = backfill.backfill_task(
                    task_output,
                    output_root / task_output.name,
                    session_file=session,
                )

            self.assertEqual(result["boundary_status"], "inferred")
            self.assertEqual(result["checkpoints_exact"], 1)
            self.assertEqual(result["checkpoints_partial"], 1)
            self.assertTrue(any("boundaries inferred" in item for item in result["warnings"]))
            package = output_root / task_output.name / "archive-v3"
            invocation = json.loads(
                (
                    package
                    / "builds"
                    / build_id_for_harness("qodercli+qwen3.8-max-1m")
                    / "logs"
                    / "round-01"
                    / "attempt-01"
                    / "invocation.json"
                ).read_text()
            )
            self.assertEqual(invocation["capture"], "inferred")
            build = json.loads((package / "builds" / build_id_for_harness("qodercli+qwen3.8-max-1m") / "build.json").read_text())
            self.assertEqual(build["checkpoints"][0]["completeness"], "partial")
            self.assertTrue(build["checkpoints"][0]["hash_mismatches"])

    def test_dry_run_discovery_verify_only_and_source_safety(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task_output, session, home, _ = self.make_schema2_output(root)
            output_root = root / "packages"

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout), patch.dict(os.environ, {"HOME": str(home)}):
                code = backfill.main(
                    [
                        "--discover-root",
                        str((root / "sources").resolve()),
                        "--output-root",
                        str(output_root.resolve()),
                        "--session-file",
                        str(session.resolve()),
                        "--dry-run",
                    ]
                )
            payload = json.loads(stdout.getvalue())
            self.assertEqual(code, 0)
            self.assertEqual(payload["tasks"][0]["status"], "planned")
            self.assertFalse(output_root.exists())

            with patch.dict(os.environ, {"HOME": str(home)}):
                backfill.backfill_task(
                    task_output,
                    output_root / task_output.name,
                    session_file=session,
                )
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = backfill.main(
                    [
                        "--task-output",
                        str(task_output.resolve()),
                        "--output-root",
                        str(output_root.resolve()),
                        "--verify-only",
                    ]
                )
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(stdout.getvalue())["tasks"][0]["status"], "verified")

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = backfill.main(
                    [
                        "--task-output",
                        str(task_output.resolve()),
                        "--output-root",
                        str(task_output.parent.resolve()),
                    ]
                )
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(stderr.getvalue())["error"], "output_root_overlaps_source")

    def test_prompt_tampering_is_rejected_and_partial_stage_is_cleaned(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task_output, session, home, _ = self.make_schema2_output(root)
            prompt = task_output / "artifacts" / "round01_prompt.md"
            prompt.write_text("tampered prompt", encoding="utf-8")
            container = root / "packages" / task_output.name

            with patch.dict(os.environ, {"HOME": str(home)}):
                with self.assertRaisesRegex(backfill.BackfillError, "prompt_hash_mismatch"):
                    backfill.backfill_task(
                        task_output,
                        container,
                        session_file=session,
                    )

            self.assertFalse((container / backfill.PACKAGE_STAGE_NAME).exists())
            self.assertFalse((container / backfill.PACKAGE_FINAL_NAME).exists())

    @unittest.skipIf(os.name == "nt", "symlink behavior differs on Windows")
    def test_output_container_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task_output, _session, _home, _ = self.make_schema2_output(root)
            output = root / "packages"
            outside = root / "outside"
            output.mkdir()
            outside.mkdir()
            (output / task_output.name).symlink_to(outside, target_is_directory=True)

            with self.assertRaisesRegex(backfill.BackfillError, "output_container_symlink"):
                backfill._validate_separation([task_output], output)

    def test_multiple_attempts_in_one_round_are_sliced_in_order(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task_output, session, home, _ = self.make_schema2_output(root)
            report_path = task_output / "report.json"
            report = json.loads(report_path.read_text())
            retry = report["rounds"][1]["attempts"][0]
            retry["attempt"] = 2
            report["rounds"] = [report["rounds"][0]]
            report["inputs"]["prompts"] = [report["inputs"]["prompts"][0]]
            report["rounds"][0]["attempts"].append(retry)
            (task_output / "artifacts" / "round01_index.html").write_text(
                "round two", encoding="utf-8"
            )
            report["rounds"][0]["snapshot_sha256"] = sha256_file(
                task_output / "artifacts" / "round01_index.html"
            )
            report["rounds"][0]["workspace_sha256"] = sha256_tree(task_output / "ws")
            report_path.write_text(json.dumps(report), encoding="utf-8")

            output_root = root / "packages"
            with patch.dict(os.environ, {"HOME": str(home)}):
                result = backfill.backfill_task(
                    task_output,
                    output_root / task_output.name,
                    session_file=session,
                )

            self.assertEqual(result["attempts"], 2)
            logs = output_root / task_output.name / "archive-v3" / "builds" / build_id_for_harness("qodercli+qwen3.8-max-1m") / "logs"
            first = logs / "round-01" / "attempt-01" / "native-trace.jsonl"
            second = logs / "round-01" / "attempt-02" / "native-trace.jsonl"
            self.assertTrue(first.is_file())
            self.assertTrue(second.is_file())
            self.assertIn(b'user-one', first.read_bytes())
            self.assertIn(b'user-two', second.read_bytes())

    def test_batch_continues_after_one_task_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "first"
            second = root / "second"
            first.mkdir()
            second.mkdir()
            output = root / "packages"
            stdout = io.StringIO()
            with (
                contextlib.redirect_stdout(stdout),
                patch.object(
                    backfill,
                    "backfill_task",
                    side_effect=[
                        {
                            "task": "first",
                            "status": "generated",
                            "rounds": 2,
                            "attempts": 2,
                            "warnings": [],
                        },
                        backfill.BackfillError("damaged_source"),
                    ],
                ),
            ):
                code = backfill.main(
                    [
                        "--task-output",
                        str(first.resolve()),
                        "--task-output",
                        str(second.resolve()),
                        "--output-root",
                        str(output.resolve()),
                    ]
                )
            payload = json.loads(stdout.getvalue())
            self.assertEqual(code, 2)
            self.assertEqual(payload["status"], "partial")
            self.assertEqual(payload["summary"]["failures"], 1)
            self.assertEqual([item["status"] for item in payload["tasks"]], ["generated", "error"])

    def test_existing_unverified_package_and_stage_are_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task_output, session, home, _ = self.make_schema2_output(root)
            container = root / "packages" / task_output.name
            container.mkdir(parents=True)
            stage = container / ".archive-v3.inprogress"
            stage.mkdir()
            marker = stage / "keep.txt"
            marker.write_text("keep", encoding="utf-8")
            with patch.dict(os.environ, {"HOME": str(home)}):
                with self.assertRaisesRegex(backfill.BackfillError, "stage_exists_resume_refused"):
                    backfill.backfill_task(task_output, container, session_file=session)
            self.assertEqual(marker.read_text(), "keep")


if __name__ == "__main__":
    unittest.main()

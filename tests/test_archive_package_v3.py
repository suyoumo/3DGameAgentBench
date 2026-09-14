import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from app.services import archive_package_v3 as archive


class ArchivePackageV3Tests(unittest.TestCase):
    def test_atomic_json_is_canonical_and_owner_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "value.json"
            archive.atomic_write_json(target, {"z": 1, "é": 2}, root=root)

            self.assertEqual(target.read_bytes(), b'{"z":1,"\xc3\xa9":2}')
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_walk_excludes_dependencies_and_rejects_case_collisions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "index.html").write_text("ok", encoding="utf-8")
            (root / "node_modules").mkdir()
            (root / "node_modules" / "ignored.js").write_text("ignored")
            self.assertEqual(
                [item[0] for item in archive.walk_regular_files(root)],
                ["index.html"],
            )
            (root / "INDEX.HTML").write_text("collision", encoding="utf-8")
            names = {path.name for path in root.iterdir()}
            if {"index.html", "INDEX.HTML"}.issubset(names):
                with self.assertRaisesRegex(
                    archive.ArchivePackageV3Error, "case_collision"
                ):
                    archive.walk_regular_files(root)

    @unittest.skipIf(os.name == "nt", "symlink behavior differs on Windows")
    def test_walk_rejects_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "real").write_text("ok")
            (root / "link").symlink_to(root / "real")
            with self.assertRaisesRegex(archive.ArchivePackageV3Error, "special_file"):
                archive.walk_regular_files(root)

    def test_find_qoder_session_requires_unique_matching_regular_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            projects = root / "projects"
            workspace.mkdir()
            session_id = str(uuid.uuid4())
            first = projects / "one" / f"{session_id}.jsonl"
            first.parent.mkdir(parents=True)
            first.write_text(
                json.dumps(
                    {
                        "sessionId": session_id,
                        "directories": [str(workspace.resolve())],
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            self.assertEqual(
                archive.find_qoder_session_file(session_id, workspace, projects), first
            )

            second = projects / "two" / f"{session_id}.jsonl"
            second.parent.mkdir()
            second.write_bytes(first.read_bytes())
            with self.assertRaisesRegex(archive.ArchivePackageV3Error, "session_ambiguous"):
                archive.find_qoder_session_file(session_id, workspace, projects)

    def test_session_slice_starts_at_zero_when_file_was_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session = root / "session.jsonl"
            baseline = archive.snapshot_session_file(session)
            session.write_bytes(b'{"type":"session"}\n')

            captured = archive.capture_session_slice(
                session, root / "slice.jsonl", baseline, root=root
            )

            self.assertEqual((captured.start, captured.end), (0, session.stat().st_size))
            self.assertEqual((root / "slice.jsonl").read_bytes(), session.read_bytes())

    def test_session_slice_is_fixed_and_rejects_truncate_replace_and_prefix_change(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session = root / "session.jsonl"
            prefix = b'{"type":"session"}\n'
            suffix = b'{"type":"assistant"}\n'
            session.write_bytes(prefix)
            baseline = archive.snapshot_session_file(session)
            session.write_bytes(prefix + suffix + b'{"type":"later"}\n')
            captured = archive.write_session_slice(
                session,
                root / "slice.jsonl",
                end=len(prefix + suffix),
                start_snapshot=baseline,
                root=root,
            )
            self.assertEqual((root / "slice.jsonl").read_bytes(), suffix)
            self.assertEqual((captured.start, captured.end), (len(prefix), len(prefix + suffix)))

            truncated = archive.snapshot_session_file(session)
            session.write_bytes(prefix)
            with self.assertRaisesRegex(archive.ArchivePackageV3Error, "session_truncated"):
                archive.capture_session_slice(
                    session, root / "truncated.jsonl", truncated, root=root
                )

            session.write_bytes(prefix)
            replaced = archive.snapshot_session_file(session)
            replacement = root / "replacement"
            replacement.write_bytes(prefix + suffix)
            os.replace(replacement, session)
            with self.assertRaisesRegex(archive.ArchivePackageV3Error, "session_replaced"):
                archive.capture_session_slice(
                    session, root / "replaced.jsonl", replaced, root=root
                )

            changed = archive.snapshot_session_file(session)
            original_stat = session.stat()
            altered = b"X" + session.read_bytes()[1:]
            session.write_bytes(altered)
            os.utime(
                session,
                ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns),
            )
            with self.assertRaisesRegex(archive.ArchivePackageV3Error, "session_prefix_mismatch"):
                archive.capture_session_slice(
                    session, root / "changed.jsonl", changed, root=root
                )

    def test_parse_qoder_compaction_usage_and_semantic_anchors(self):
        events = [
            {
                "type": "user-message",
                "role": "user",
                "uuid": "external-user",
                "promptId": "p-1",
                "content": "secret prompt",
            },
            {
                "type": "compact",
                "trigger": "threshold",
                "preTokens": 800,
                "postTokens": 300,
                "messagesSummarized": 4,
            },
            {
                "type": "usage",
                "usage": {
                    "inputTokens": 600,
                    "outputTokens": 100,
                    "totalTokens": 700,
                },
                "contextWindow": 1000,
            },
            {"type": "tool_use", "toolUse": {"name": "Read"}},
            {"type": "tool_result", "toolResult": {"ok": True}},
            {
                "type": "file-history-snapshot",
                "snapshotId": "snapshot-1",
                "content": "file body",
            },
            {
                "type": "assistant-message",
                "role": "assistant",
                "uuid": "assistant-1",
                "finishReason": "stop",
                "content": "secret response",
            },
            {"type": "future-event", "text": "secret", "retained": 42},
        ]
        payload = "\n".join(json.dumps(item) for item in events) + "\n{broken\n"

        parsed = archive.parse_qoder_jsonl(payload)

        self.assertEqual(parsed["parse_errors"][0]["line"], 9)
        self.assertEqual(
            parsed["compact_boundaries"][0],
            {
                "line": 2,
                "trigger": "threshold",
                "preTokens": 800,
                "postTokens": 300,
                "messagesSummarized": 4,
            },
        )
        self.assertEqual(parsed["usage"]["totals"]["total_tokens"], 700)
        self.assertEqual(parsed["context_ratio"], {"final": 0.7, "max": 0.7})
        anchors = parsed["semantic_anchors"]
        self.assertEqual(anchors["external_users"][0]["promptId"], "p-1")
        self.assertEqual(anchors["terminal_assistant"]["uuid"], "assistant-1")
        self.assertEqual(anchors["tool_use_count"], 1)
        self.assertEqual(anchors["tool_result_count"], 1)
        self.assertEqual(len(anchors["file_history_snapshots"]), 1)
        unknown = parsed["unknown_events"][0]
        self.assertEqual(unknown["event_type"], "future-event")
        self.assertEqual(unknown["keys"], ["retained", "text", "type"])
        self.assertNotIn("event", unknown)
        self.assertNotIn("secret", json.dumps(parsed))

    def test_checkpoint_is_immutable_verified_and_reuses_unchanged_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            checkpoints = root / "checkpoints"
            workspace.mkdir()
            (workspace / "index.html").write_text("round one", encoding="utf-8")
            (workspace / "game.js").write_text("stable", encoding="utf-8")

            first = archive.publish_checkpoint(
                workspace, checkpoints, "cp1", metadata={"round": 1}
            )
            first_root = Path(first["path"])
            self.assertEqual(first["entry_path"], "index.html")
            self.assertFalse(first_root.stat().st_mode & 0o222)
            self.assertFalse((first_root / "game.js").stat().st_mode & 0o222)
            archive.verify_checkpoint(first_root)

            (workspace / "index.html").write_text("round two", encoding="utf-8")
            second = archive.publish_checkpoint(
                workspace,
                checkpoints,
                "cp2",
                metadata={"round": 2},
                previous_checkpoint=first_root,
            )
            second_root = Path(second["path"])
            self.assertNotEqual(
                (first_root / "game.js").stat().st_ino,
                (second_root / "game.js").stat().st_ino,
            )
            self.assertEqual(
                (first_root / "game.js").read_bytes(),
                (second_root / "game.js").read_bytes(),
            )
            self.assertNotEqual(
                (first_root / "index.html").stat().st_ino,
                (second_root / "index.html").stat().st_ino,
            )

            manifest_path = second_root / archive.CHECKPOINT_MANIFEST_NAME
            os.chmod(manifest_path, 0o644)
            manifest_path.write_bytes(manifest_path.read_bytes() + b" ")
            with self.assertRaises(archive.ArchivePackageV3Error):
                archive.verify_checkpoint(second_root)

    def test_finalize_package_excludes_manifest_and_marker_and_detects_tampering(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage = root / archive.PACKAGE_STAGE_NAME
            stage.mkdir()
            (stage / archive.PACKAGE_STAGE_NAME).write_text("owned", encoding="utf-8")
            (stage / "run.json").write_text('{"ok":true}', encoding="utf-8")

            result = archive.finalize_package(stage, metadata={"run_id": "run-1"})
            final = root / archive.PACKAGE_FINAL_NAME
            self.assertEqual(Path(result["path"]), final)
            manifest = json.loads((final / archive.PACKAGE_MANIFEST_NAME).read_bytes())
            self.assertEqual([item["path"] for item in manifest["files"]], ["run.json"])
            self.assertFalse((final / archive.PACKAGE_STAGE_NAME).exists())
            archive.verify_package(final)

            (final / "run.json").write_text("tampered", encoding="utf-8")
            with self.assertRaisesRegex(
                archive.ArchivePackageV3Error, "package_verification_failed"
            ):
                archive.verify_package(final)

    def test_package_verification_rejects_unmanifested_excluded_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage = root / archive.PACKAGE_STAGE_NAME
            stage.mkdir()
            (stage / "run.json").write_text("ok", encoding="utf-8")
            archive.finalize_package(stage)
            final = root / archive.PACKAGE_FINAL_NAME
            injected = final / "node_modules"
            injected.mkdir()
            (injected / "hidden.js").write_text("not manifested", encoding="utf-8")

            with self.assertRaisesRegex(
                archive.ArchivePackageV3Error,
                "excluded_directory_present",
            ):
                archive.verify_package(final)

    def test_artifact_reference_has_explicit_provenance_fields(self):
        reference = archive.artifact_reference(
            "reconstructed",
            completeness=0.75,
            confidence="medium",
            source_refs=["sessions/round-1.jsonl"],
            notes=["tail unavailable"],
        )
        self.assertEqual(
            set(reference),
            {"status", "completeness", "confidence", "source_refs", "notes"},
        )
        with self.assertRaisesRegex(archive.ArchivePackageV3Error, "artifact_state_invalid"):
            archive.artifact_reference(
                "guessed", completeness=False, confidence="low"
            )


if __name__ == "__main__":
    unittest.main()

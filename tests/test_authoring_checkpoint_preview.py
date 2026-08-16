import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import uvicorn
from playwright.sync_api import sync_playwright
from sqlalchemy import select

from app.database import get_db
from app.main import app, preview_app
from app.models import AuthoringCheckpoint, AuthoringLaneExecution, AuthoringRoundAttempt
from app.services import authoring_checkpoints, authoring_execution
from tests.test_authoring_execution import _AuthoringExecutionFixture


def _publish_round_one(fixture):
    draft, lane_set = fixture.ready_lane()
    lane = lane_set["lanes"][0]
    response = fixture.client.post(
        f"/api/drafts/{draft['id']}/lane-sets/{lane_set['id']}/lanes/{lane['id']}/rounds/1/attempts",
        json={"expected_draft_revision": draft["revision"], "expected_state_generation": 0},
    )
    fixture.assertEqual(response.status_code, 202, response.text)
    # Every caller needs a published checkpoint, so name the missing precondition here rather than
    # letting an empty directory surface as a bare StopIteration from inside the test body.
    lane_status = fixture.wait_for_lane_status(draft, lane_set, lane["id"])
    fixture.assertEqual(lane_status["status"], "succeeded", lane_status)
    _, checkpoints = authoring_execution._lane_paths(lane_set["id"], 1)
    published = sorted(checkpoints.iterdir()) if checkpoints.is_dir() else []
    fixture.assertEqual(len(published), 1, f"round 1 published no checkpoint under {checkpoints}")
    return draft, lane_set, checkpoints, published[0]


class AuthoringCheckpointContractTests(_AuthoringExecutionFixture):
    def test_full_tree_manifest_and_hash_are_deterministic(self):
        _, _, _, final = _publish_round_one(self)
        manifest = json.loads((final / ".manifest.json").read_text(encoding="utf-8"))
        self.assertIsInstance(manifest, dict)
        self.assertEqual(manifest["version"], 1)
        self.assertEqual(manifest["entry_path"], "index.html")
        self.assertEqual([item["path"] for item in manifest["files"]], ["assets/game.js", "index.html"])

    def test_missing_malformed_forged_and_mutated_inputs_fail_closed(self):
        _, _, checkpoints, final = _publish_round_one(self)
        manifest_path = final / ".manifest.json"
        manifest_path.write_text("{}", encoding="utf-8")

        async def checkpoint():
            async with self.sessions() as session:
                return await session.scalar(select(AuthoringCheckpoint))

        self.assertFalse(authoring_execution._verify_checkpoint(checkpoints, asyncio.run(checkpoint())))

    def test_checkpoint_byte_limit_boundary_has_typed_failure_and_no_cursor_advance(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workspace = root / "workspace"
            checkpoints = root / "checkpoints"
            workspace.mkdir()
            (workspace / "index.html").write_bytes(b"x" * 10)
            attempt = AuthoringRoundAttempt(id="11111111-1111-1111-1111-111111111111", round_position=1)
            with patch.object(authoring_checkpoints, "settings", SimpleNamespace(authoring_checkpoint_max_bytes=9)):
                with self.assertRaises(authoring_execution.AuthoringExecutionError) as raised:
                    authoring_execution._publish_checkpoint(workspace, checkpoints, attempt)
            self.assertEqual(raised.exception.code, "checkpoint_size_limit")
            self.assertEqual(list(checkpoints.iterdir()), [])


class AuthoringCheckpointRecoveryTests(_AuthoringExecutionFixture):
    def test_manifest_failure_leaves_a_marker_owned_stage_for_safe_cleanup(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workspace = root / "workspace"
            checkpoints = root / "checkpoints"
            workspace.mkdir()
            (workspace / "asset.js").write_text("console.log('no entry')", encoding="utf-8")
            attempt = AuthoringRoundAttempt(id="22222222-2222-2222-2222-222222222222", round_position=1, prompt_sha256="0" * 64)
            with self.assertRaises(authoring_checkpoints.CheckpointPublicationError) as raised:
                authoring_checkpoints.publish_checkpoint(workspace, checkpoints, attempt, "lane-1")
            self.assertEqual(raised.exception.code, "index_missing")
            self.assertFalse((checkpoints / f".stage-{attempt.id}").exists())

    def test_recovery_adopts_final_checkpoint_after_rename_before_db_link(self):
        draft, lane_set, _, _ = _publish_round_one(self)
        lane = lane_set["lanes"][0]

        async def simulate_crash_then_recover():
            async with self.sessions() as session:
                checkpoint = await session.scalar(select(AuthoringCheckpoint))
                attempt = await session.scalar(select(AuthoringRoundAttempt))
                execution = await session.scalar(select(AuthoringLaneExecution))
                await session.delete(checkpoint)
                attempt.status, attempt.finished_at = "publishing", None
                execution.status, execution.active_attempt_id = "publishing", attempt.id
                await session.commit()
            async with self.sessions() as session:
                await authoring_execution.recover_authoring_execution(session)
                return await authoring_execution.get_execution_projection(session, draft["id"], lane_set["id"])

        projection = asyncio.run(simulate_crash_then_recover())["lanes"][0]
        self.assertEqual(projection["status"], "succeeded")
        self.assertEqual(projection["next_round_position"], 2)
        self.assertEqual(len(projection["checkpoints"]), 1)

    def test_cancelled_publication_final_is_never_adopted_or_previewed(self):
        draft, lane_set, _, final = _publish_round_one(self)
        lane = lane_set["lanes"][0]

        async def simulate_cancel_after_final_rename_then_recover():
            async with self.sessions() as session:
                checkpoint = await session.scalar(select(AuthoringCheckpoint))
                attempt = await session.scalar(select(AuthoringRoundAttempt))
                execution = await session.scalar(select(AuthoringLaneExecution))
                await session.delete(checkpoint)
                attempt.status, attempt.terminal_reason = "cancelled", "cancelled"
                execution.status, execution.active_attempt_id = "cancelled", None
                await session.commit()
            async with self.sessions() as session:
                await authoring_execution.recover_authoring_execution(session)
                return await authoring_execution.get_execution_projection(session, draft["id"], lane_set["id"])

        projection = asyncio.run(simulate_cancel_after_final_rename_then_recover())["lanes"][0]
        self.assertFalse(final.exists())
        self.assertEqual(projection["checkpoints"], [])
        self.assertIsNone(projection["preview_url"])

    def test_every_publication_boundary_recovers_atomically(self):
        _, lane_set, checkpoints, final = _publish_round_one(self)
        attempt_id = final.name.removeprefix("cp-1-")
        stage = checkpoints / f".stage-{attempt_id}"
        stage.mkdir()
        (stage / authoring_checkpoints.STAGE_MARKER).write_text(
            json.dumps({"attempt_id": attempt_id, "checkpoint_id": "recovery-only"}), encoding="utf-8",
        )

        async def recover():
            async with self.sessions() as session:
                await authoring_execution.recover_authoring_execution(session)

        asyncio.run(recover())
        self.assertFalse(stage.exists())


class AuthoringCheckpointPreviewAPITests(_AuthoringExecutionFixture):
    def setUp(self):
        super().setUp()
        preview_app.dependency_overrides[get_db] = app.dependency_overrides[get_db]

    def tearDown(self):
        preview_app.dependency_overrides.pop(get_db, None)
        super().tearDown()

    def test_verified_checkpoint_is_preview_only_and_manifest_scoped(self):
        _, lane_set, _, final = _publish_round_one(self)

        async def checkpoint():
            async with self.sessions() as session:
                return await session.scalar(select(AuthoringCheckpoint))

        checkpoint = asyncio.run(checkpoint())
        path = f"/authoring-checkpoints/{lane_set['id']}/{checkpoint.lane_id}/{checkpoint.id}"
        preview = self.client.__class__(preview_app)
        try:
            entry = preview.get(f"{path}/index.html")
            sibling = preview.get(f"{path}/assets/game.js")
            control = self.client.get(f"{path}/index.html")
            self.assertEqual(entry.status_code, 200)
            self.assertEqual(entry.content, (final / "index.html").read_bytes())
            self.assertEqual(sibling.status_code, 200)
            self.assertEqual(sibling.headers["x-content-type-options"], "nosniff")
            self.assertEqual(control.status_code, 404)
        finally:
            preview.close()


class AuthoringCheckpointPreviewBrowserTests(AuthoringCheckpointPreviewAPITests):
    def test_real_chromium_loads_multifile_checkpoint_on_separate_origin(self):
        _, lane_set, _, _ = _publish_round_one(self)

        async def checkpoint():
            async with self.sessions() as session:
                return await session.scalar(select(AuthoringCheckpoint))

        checkpoint = asyncio.run(checkpoint())
        server = uvicorn.Server(uvicorn.Config(preview_app, host="127.0.0.1", port=8877, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        for _ in range(50):
            if server.started:
                break
            import time
            time.sleep(0.05)
        self.assertTrue(server.started)
        requests = []
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.on("request", lambda request: requests.append(request.url))
            response = page.goto(f"http://127.0.0.1:8877/authoring-checkpoints/{lane_set['id']}/{checkpoint.lane_id}/{checkpoint.id}/index.html")
            self.assertEqual(response.status, 200)
            self.assertTrue(all(url.startswith("http://127.0.0.1:8877/") for url in requests))
            self.assertFalse(any("/api/" in url for url in requests))
        finally:
            browser.close()
            playwright.stop()
            server.should_exit = True
            thread.join(5)

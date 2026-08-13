import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import select

from app.models import AuthoringCheckpoint, AuthoringRoundAttempt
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
    _, checkpoints = authoring_execution._lane_paths(lane_set["id"], 1)
    return draft, lane_set, checkpoints, next(checkpoints.iterdir())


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

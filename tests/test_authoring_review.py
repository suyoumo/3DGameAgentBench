import asyncio
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import get_db
from app.main import app
from app.models import (
    AuthoringCheckpoint,
    AuthoringLane,
    AuthoringLaneSet,
    AuthoringRoundAttempt,
    Base,
    DraftTask,
)


class AuthoringReviewTracerTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        database_path = Path(self.temporary_directory.name) / "review.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

        async def setup_database():
            async with self.engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)

        async def override_get_db():
            async with self.sessions() as session:
                yield session

        asyncio.run(setup_database())
        app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(app)
        asyncio.run(self._seed_review_target())

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.pop(get_db, None)
        asyncio.run(self.engine.dispose())
        self.temporary_directory.cleanup()

    async def _seed_review_target(self):
        frozen_snapshot = {
            "id": "draft-1",
            "revision": 3,
            "rounds": [{
                "id": "round-1",
                "position": 0,
                "scoring_points": [{
                    "id": "point-1",
                    "point_id": "P-1",
                    "category": "new",
                    "operation": "Move the avatar",
                    "expected_result": "The avatar reaches the platform.",
                }],
            }],
        }
        async with self.sessions.begin() as session:
            session.add(DraftTask(id="draft-1", title="Frozen review draft", revision=3, validation_status="ready"))
            session.add(AuthoringLaneSet(
                id="lane-set-1",
                draft_id="draft-1",
                draft_revision=3,
                frozen_snapshot_json=frozen_snapshot,
            ))
            session.add(AuthoringLane(
                id="lane-1",
                lane_set_id="lane-set-1",
                ordinal=1,
                label="Lane 1",
                adapter_id="fixture-adapter",
                adapter_version="fixture 1.0",
                adapter_snapshot_json={},
                environment_policy_id="fixture-policy",
                workspace_namespace="workspace-1",
                state_namespace="state-1",
                log_namespace="log-1",
                checkpoint_namespace="checkpoint-namespace-1",
            ))
            session.add(AuthoringRoundAttempt(
                id="attempt-1",
                lane_id="lane-1",
                round_position=1,
                attempt_ordinal=1,
                prompt_sha256="p" * 64,
                adapter_id="fixture-adapter",
                adapter_version="fixture 1.0",
                environment_policy_id="fixture-policy",
                owner_token="owner-token",
            ))
            session.add(AuthoringCheckpoint(
                id="checkpoint-1",
                lane_id="lane-1",
                round_position=1,
                attempt_id="attempt-1",
                prompt_sha256="p" * 64,
                manifest_sha256="m" * 64,
                artifact_sha256="a" * 64,
                entry_path="index.html",
                file_count=1,
                publish_state="ready",
            ))

    def test_save_one_original_round_cell_and_reload_provenance(self):
        path = (
            "/api/drafts/draft-1/lane-sets/lane-set-1/review/cells/"
            "lane-1/1/checkpoint-1/point-1/original_round"
        )
        response = self.client.post(path, json={
            "reviewer_display_name": "  Ada Lovelace  ",
            "verdict": "untested",
            "note": "Checkpoint loads after the fixture run.",
            "expected_generation": 0,
        })
        self.assertEqual(response.status_code, 201, response.text)
        saved = response.json()
        self.assertEqual(saved["generation"], 1)
        self.assertEqual(saved["latest_revision"]["reviewer_display_name"], "Ada Lovelace")
        self.assertEqual(saved["latest_revision"]["verdict"], "untested")
        self.assertEqual(saved["original_round_id"], "round-1")
        self.assertEqual(saved["artifact_sha256"], "a" * 64)
        self.assertEqual(saved["manifest_sha256"], "m" * 64)
        self.assertEqual(saved["adapter_id"], "fixture-adapter")
        self.assertEqual(saved["adapter_version"], "fixture 1.0")
        self.assertTrue(saved["scoring_point_content_sha256"])

        reopened = self.client.get("/api/drafts/draft-1/lane-sets/lane-set-1/review")
        self.assertEqual(reopened.status_code, 200, reopened.text)
        cell = reopened.json()["lanes"][0]["cells"][0]
        self.assertEqual(cell["id"], saved["id"])
        self.assertEqual(cell["generation"], 1)
        self.assertEqual(cell["latest_revision"], saved["latest_revision"])
        self.assertEqual(cell["review_scope"], "original_round")


class AuthoringReviewIdentityInvariantTests(unittest.TestCase):
    pass

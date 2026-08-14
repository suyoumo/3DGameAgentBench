import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
from app.schemas import AuthoringManualVerdictWriteRequest
from app.services import authoring_review


class AuthoringReviewTracerTests(unittest.TestCase):
    draft_id = "00000000-0000-0000-0000-000000000001"
    lane_set_id = "00000000-0000-0000-0000-000000000002"
    lane_id = "00000000-0000-0000-0000-000000000003"
    checkpoint_id = "00000000-0000-0000-0000-000000000004"
    attempt_id = "00000000-0000-0000-0000-000000000005"
    round_id = "00000000-0000-0000-0000-000000000006"
    point_id = "00000000-0000-0000-0000-000000000007"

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
            "id": self.draft_id,
            "revision": 3,
            "rounds": [{
                "id": self.round_id,
                "position": 0,
                "scoring_points": [{
                    "id": self.point_id,
                    "point_id": "P-1",
                    "category": "new",
                    "operation": "Move the avatar",
                    "expected_result": "The avatar reaches the platform.",
                }],
            }],
        }
        async with self.sessions.begin() as session:
            session.add(DraftTask(id=self.draft_id, title="Frozen review draft", revision=3, validation_status="ready"))
            session.add(AuthoringLaneSet(
                id=self.lane_set_id,
                draft_id=self.draft_id,
                draft_revision=3,
                frozen_snapshot_json=frozen_snapshot,
            ))
            session.add(AuthoringLane(
                id=self.lane_id,
                lane_set_id=self.lane_set_id,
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
                id=self.attempt_id,
                lane_id=self.lane_id,
                round_position=1,
                attempt_ordinal=1,
                prompt_sha256="p" * 64,
                adapter_id="fixture-adapter",
                adapter_version="fixture 1.0",
                environment_policy_id="fixture-policy",
                owner_token="owner-token",
            ))
            session.add(AuthoringCheckpoint(
                id=self.checkpoint_id,
                lane_id=self.lane_id,
                round_position=1,
                attempt_id=self.attempt_id,
                prompt_sha256="p" * 64,
                manifest_sha256="m" * 64,
                artifact_sha256="a" * 64,
                entry_path="index.html",
                file_count=1,
                publish_state="ready",
            ))

    def test_save_one_original_round_cell_and_reload_provenance(self):
        path = (
            f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/review/cells/"
            f"{self.lane_id}/1/{self.checkpoint_id}/{self.point_id}/original_round"
        )
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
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
            self.assertEqual(saved["original_round_id"], self.round_id)
            self.assertEqual(saved["artifact_sha256"], "a" * 64)
            self.assertEqual(saved["manifest_sha256"], "m" * 64)
            self.assertEqual(saved["adapter_id"], "fixture-adapter")
            self.assertEqual(saved["adapter_version"], "fixture 1.0")
            self.assertTrue(saved["scoring_point_content_sha256"])

            reopened = self.client.get(f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/review")
            self.assertEqual(reopened.status_code, 200, reopened.text)
            cell = reopened.json()["lanes"][0]["cells"][0]
            self.assertEqual(cell["id"], saved["id"])
            self.assertEqual(cell["generation"], 1)
            self.assertEqual(cell["latest_revision"], saved["latest_revision"])
            self.assertEqual(cell["review_scope"], "original_round")


class AuthoringReviewIdentityInvariantTests(AuthoringReviewTracerTests):
    second_lane_id = "00000000-0000-0000-0000-000000000008"
    second_attempt_id = "00000000-0000-0000-0000-000000000009"
    second_checkpoint_id = "00000000-0000-0000-0000-000000000010"

    async def _seed_second_lane(self):
        async with self.sessions.begin() as session:
            session.add(AuthoringLane(
                id=self.second_lane_id,
                lane_set_id=self.lane_set_id,
                ordinal=2,
                label="Lane 2",
                adapter_id="fixture-adapter-two",
                adapter_version="fixture 2.0",
                adapter_snapshot_json={},
                environment_policy_id="fixture-policy",
                workspace_namespace="workspace-2",
                state_namespace="state-2",
                log_namespace="log-2",
                checkpoint_namespace="checkpoint-namespace-2",
            ))
            session.add(AuthoringRoundAttempt(
                id=self.second_attempt_id,
                lane_id=self.second_lane_id,
                round_position=1,
                attempt_ordinal=1,
                prompt_sha256="q" * 64,
                adapter_id="fixture-adapter-two",
                adapter_version="fixture 2.0",
                environment_policy_id="fixture-policy",
                owner_token="owner-token-two",
            ))
            session.add(AuthoringCheckpoint(
                id=self.second_checkpoint_id,
                lane_id=self.second_lane_id,
                round_position=1,
                attempt_id=self.second_attempt_id,
                prompt_sha256="q" * 64,
                manifest_sha256="n" * 64,
                artifact_sha256="b" * 64,
                entry_path="index.html",
                file_count=1,
                publish_state="ready",
            ))

    def test_one_and_two_lane_projection_retains_unsaved_cell_identity_dimensions(self):
        asyncio.run(self._seed_second_lane())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            response = self.client.get(f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/review")
        self.assertEqual(response.status_code, 200, response.text)
        lanes = response.json()["lanes"]
        self.assertEqual([lane["ordinal"] for lane in lanes], [1, 2])
        self.assertEqual([len(lane["cells"]) for lane in lanes], [1, 1])
        first_cell, second_cell = (lane["cells"][0] for lane in lanes)
        self.assertIsNone(first_cell["id"])
        self.assertEqual(first_cell["generation"], 0)
        self.assertIsNone(first_cell["latest_revision"])
        self.assertEqual(first_cell["review_scope"], "original_round")
        self.assertNotEqual(first_cell["artifact_sha256"], second_cell["artifact_sha256"])


class AuthoringManualVerdictTests(AuthoringReviewTracerTests):
    def _path(self) -> str:
        return (
            f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/review/cells/"
            f"{self.lane_id}/1/{self.checkpoint_id}/{self.point_id}/original_round"
        )

    def test_append_only_cas_single_winner_and_failed_save_preserves_truth(self):
        async def run_concurrent_writers():
            original_resolve = authoring_review._resolve_review_target
            barrier = asyncio.Barrier(2)

            async def held_target(*args, **kwargs):
                target = await original_resolve(*args, **kwargs)
                await barrier.wait()
                return target

            async def writer(reviewer: str):
                async with self.sessions() as session:
                    return await authoring_review.save_manual_verdict(
                        session,
                        self.draft_id,
                        self.lane_set_id,
                        self.lane_id,
                        1,
                        self.checkpoint_id,
                        self.point_id,
                        "original_round",
                        AuthoringManualVerdictWriteRequest(
                            reviewer_display_name=reviewer,
                            verdict="pass",
                            note="simultaneous save",
                            expected_generation=0,
                        ),
                    )

            with patch("app.services.authoring_review._resolve_review_target", side_effect=held_target), patch(
                "app.services.authoring_execution._verify_checkpoint", return_value=True,
            ):
                return await asyncio.gather(writer("Writer one"), writer("Writer two"), return_exceptions=True)

        results = asyncio.run(run_concurrent_writers())
        winners = [item for item in results if isinstance(item, dict)]
        losers = [item for item in results if isinstance(item, authoring_review.AuthoringReviewError)]
        self.assertEqual(len(winners), 1, results)
        self.assertEqual(len(losers), 1, results)
        self.assertEqual(losers[0].code, "stale_generation")

        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            reopened = self.client.get(f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/review")
        self.assertEqual(reopened.status_code, 200, reopened.text)
        cell = reopened.json()["lanes"][0]["cells"][0]
        self.assertEqual(cell["generation"], 1)
        self.assertEqual([revision["generation"] for revision in cell["history"]], [1])

    def test_history_is_newest_first_and_saved_untested_is_persisted(self):
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            before = self.client.get(f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/review")
            self.assertEqual(before.status_code, 200, before.text)
            self.assertEqual(before.json()["lanes"][0]["cells"][0]["generation"], 0)
            self.assertIsNone(before.json()["lanes"][0]["cells"][0]["latest_revision"])

            first = self.client.post(self._path(), json={
                "reviewer_display_name": "Ada",
                "verdict": "untested",
                "note": "deliberately reviewed",
                "expected_generation": 0,
            })
            self.assertEqual(first.status_code, 201, first.text)
            second = self.client.post(self._path(), json={
                "reviewer_display_name": "Grace",
                "verdict": "fail",
                "note": "second immutable verdict",
                "expected_generation": 1,
            })
        self.assertEqual(second.status_code, 201, second.text)
        self.assertEqual(second.json()["generation"], 2)
        self.assertEqual(
            [revision["generation"] for revision in second.json()["history"]],
            [2, 1],
        )
        self.assertEqual(second.json()["history"][1]["verdict"], "untested")

    def test_forced_post_claim_failure_rolls_back_before_retry(self):
        async def failed_save():
            async with self.sessions() as session:
                with patch("app.services.authoring_review._after_manual_review_claim", side_effect=RuntimeError("forced failure")), patch(
                    "app.services.authoring_execution._verify_checkpoint", return_value=True,
                ):
                    with self.assertRaisesRegex(RuntimeError, "forced failure"):
                        await authoring_review.save_manual_verdict(
                            session,
                            self.draft_id,
                            self.lane_set_id,
                            self.lane_id,
                            1,
                            self.checkpoint_id,
                            self.point_id,
                            "original_round",
                            AuthoringManualVerdictWriteRequest(
                                reviewer_display_name="Ada",
                                verdict="pass",
                                note="must not persist",
                                expected_generation=0,
                            ),
                        )

        asyncio.run(failed_save())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            reopened = self.client.get(f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/review")
        self.assertEqual(reopened.status_code, 200, reopened.text)
        cell = reopened.json()["lanes"][0]["cells"][0]
        self.assertEqual(cell["generation"], 0)
        self.assertIsNone(cell["latest_revision"])
        self.assertEqual(cell["history"], [])

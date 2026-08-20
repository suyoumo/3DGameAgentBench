import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import func, select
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
    JudgeResult,
    ModelRun,
)
from app.schemas import AuthoringManualVerdictWriteRequest
from app.services import authoring_review


PLAY_OWNER_TESTS = {
    "PLAY-01": "AuthoringReviewEligibilityTests.test_exact_verified_target_projects_only_its_server_issued_preview",
    "PLAY-02": "AuthoringReviewIdentityInvariantTests.test_one_and_two_lane_projection_retains_unsaved_cell_identity_dimensions",
    "PLAY-03": "AuthoringManualVerdictTests.test_append_only_cas_single_winner_and_failed_save_preserves_truth",
    "PLAY-04": "AuthoringReviewProvenanceTests.test_saved_provenance_comes_from_the_frozen_lane_set_snapshot",
    "PLAY-05": "AuthoringReviewProjectionTests.test_two_lanes_project_one_ordered_cell_per_frozen_point",
    "PLAY-06": "AuthoringRegressionChecklistTests.test_final_round_appends_each_prior_point_against_its_exact_final_checkpoint",
    "PLAY-07": "AuthoringEvidenceSeparationTests.test_manual_writes_leave_legacy_tables_unchanged_and_project_empty_evidence",
}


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


class AuthoringReviewEligibilityTests(AuthoringReviewTracerTests):
    def _review_path(self, **query: str | int) -> str:
        values = {
            "lane_id": self.lane_id,
            "round_position": 1,
            "checkpoint_id": self.checkpoint_id,
        }
        values.update(query)
        return (
            f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/review?"
            f"lane_id={values['lane_id']}&round_position={values['round_position']}&"
            f"checkpoint_id={values['checkpoint_id']}"
        )

    def test_exact_verified_target_projects_only_its_server_issued_preview(self):
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            response = self.client.get(self._review_path())
        self.assertEqual(response.status_code, 200, response.text)
        projection = response.json()
        self.assertEqual(projection["active_key"]["lane_id"], self.lane_id)
        self.assertEqual(projection["active_key"]["round_position"], 1)
        self.assertEqual(projection["active_key"]["checkpoint_id"], self.checkpoint_id)
        self.assertEqual(projection["active_key"]["artifact_sha256"], "a" * 64)
        # The review tab is the scoring surface, so its active key has to carry the selected
        # checkpoint's own entry or the author cannot load the artifact they are scoring.
        self.assertEqual(projection["active_key"]["entry_path"], "index.html")
        self.assertTrue(projection["selected_preview_url"].endswith(f"/{self.checkpoint_id}/index.html"))
        self.assertEqual(len(projection["ordinary_rows"]), 1)
        self.assertEqual(len(projection["ordinary_rows"][0]["cells"]), 1)

    def test_invalid_selected_checkpoint_returns_only_safe_blocking_recovery(self):
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            response = self.client.get(self._review_path(checkpoint_id="00000000-0000-0000-0000-000000000099"))
        self.assertEqual(response.status_code, 409, response.text)
        blocked = response.json()["detail"]
        self.assertEqual(blocked["code"], "checkpoint_not_ready")
        self.assertEqual(blocked["recovery_actions"], ["refresh", "return_to_execution"])
        self.assertNotIn("preview_url", blocked)


class AuthoringReviewProjectionTests(AuthoringReviewIdentityInvariantTests):
    def _review_path(self) -> str:
        return (
            f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/review?"
            f"lane_id={self.lane_id}&round_position=1&checkpoint_id={self.checkpoint_id}"
        )

    def test_two_lanes_project_one_ordered_cell_per_frozen_point(self):
        asyncio.run(self._seed_second_lane())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            response = self.client.get(self._review_path())
        self.assertEqual(response.status_code, 200, response.text)
        projection = response.json()
        self.assertEqual([lane["ordinal"] for lane in projection["lanes"]], [1, 2])
        row = projection["ordinary_rows"][0]
        self.assertEqual(row["point"]["id"], self.point_id)
        self.assertEqual([cell["lane_id"] for cell in row["cells"]], [self.lane_id, self.second_lane_id])
        self.assertEqual([cell["checkpoint_id"] for cell in row["cells"]], [self.checkpoint_id, self.second_checkpoint_id])
        self.assertEqual([cell["review_scope"] for cell in row["cells"]], ["original_round", "original_round"])


class AuthoringRegressionChecklistTests(AuthoringReviewTracerTests):
    final_round_id = "00000000-0000-0000-0000-000000000011"
    final_point_id = "00000000-0000-0000-0000-000000000012"
    final_attempt_id = "00000000-0000-0000-0000-000000000013"
    final_checkpoint_id = "00000000-0000-0000-0000-000000000014"

    async def _seed_final_round(self):
        async with self.sessions.begin() as session:
            lane_set = await session.get(AuthoringLaneSet, self.lane_set_id)
            lane_set.frozen_snapshot_json = {
                **lane_set.frozen_snapshot_json,
                "rounds": [*lane_set.frozen_snapshot_json["rounds"], {
                    "id": self.final_round_id,
                    "position": 1,
                    "scoring_points": [{
                        "id": self.final_point_id,
                        "point_id": "P-2",
                        "category": "new",
                        "operation": "Open the gate",
                        "expected_result": "The gate opens.",
                    }],
                }],
            }
            session.add(AuthoringRoundAttempt(
                id=self.final_attempt_id,
                lane_id=self.lane_id,
                round_position=2,
                attempt_ordinal=1,
                prompt_sha256="r" * 64,
                adapter_id="fixture-adapter",
                adapter_version="fixture 1.0",
                environment_policy_id="fixture-policy",
                owner_token="owner-token-final",
            ))
            session.add(AuthoringCheckpoint(
                id=self.final_checkpoint_id,
                lane_id=self.lane_id,
                round_position=2,
                attempt_id=self.final_attempt_id,
                prompt_sha256="r" * 64,
                manifest_sha256="o" * 64,
                artifact_sha256="c" * 64,
                entry_path="index.html",
                file_count=1,
                publish_state="ready",
            ))

    def _review_path(self) -> str:
        return (
            f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/review?"
            f"lane_id={self.lane_id}&round_position=2&checkpoint_id={self.final_checkpoint_id}"
        )

    def _cell_path(self, round_position: int, checkpoint_id: str, point_id: str, scope: str) -> str:
        return (
            f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/review/cells/"
            f"{self.lane_id}/{round_position}/{checkpoint_id}/{point_id}/{scope}"
        )

    def test_final_round_appends_each_prior_point_against_its_exact_final_checkpoint(self):
        asyncio.run(self._seed_final_round())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            response = self.client.get(self._review_path())
        self.assertEqual(response.status_code, 200, response.text)
        projection = response.json()
        self.assertEqual([row["point"]["id"] for row in projection["ordinary_rows"]], [self.final_point_id])
        self.assertEqual([row["point"]["id"] for row in projection["final_regression_rows"]], [self.point_id])
        regression_cell = projection["final_regression_rows"][0]["cells"][0]
        self.assertEqual(regression_cell["checkpoint_id"], self.final_checkpoint_id)
        self.assertEqual(regression_cell["review_scope"], "final_regression")

    def test_regression_save_keeps_original_round_head_and_history_separate(self):
        asyncio.run(self._seed_final_round())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            original = self.client.post(self._cell_path(1, self.checkpoint_id, self.point_id, "original_round"), json={
                "reviewer_display_name": "Ada",
                "verdict": "pass",
                "note": "works at original checkpoint",
                "expected_generation": 0,
            })
            regression = self.client.post(self._cell_path(2, self.final_checkpoint_id, self.point_id, "final_regression"), json={
                "reviewer_display_name": "Ada",
                "verdict": "fail",
                "note": "regressed at final checkpoint",
                "expected_generation": 0,
            })
        self.assertEqual(original.status_code, 201, original.text)
        self.assertEqual(regression.status_code, 201, regression.text)
        self.assertNotEqual(original.json()["id"], regression.json()["id"])
        self.assertEqual(original.json()["latest_revision"]["verdict"], "pass")
        self.assertEqual(regression.json()["latest_revision"]["verdict"], "fail")

    def test_non_final_checkpoint_cannot_save_final_regression_scope(self):
        asyncio.run(self._seed_final_round())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            response = self.client.post(self._cell_path(1, self.checkpoint_id, self.point_id, "final_regression"), json={
                "reviewer_display_name": "Ada",
                "verdict": "fail",
                "note": "must be rejected",
                "expected_generation": 0,
            })
        self.assertEqual(response.status_code, 422, response.text)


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


class AuthoringReviewProvenanceTests(AuthoringReviewTracerTests):
    def _path(self, **replacements: str) -> str:
        values = {
            "draft_id": self.draft_id,
            "lane_set_id": self.lane_set_id,
            "lane_id": self.lane_id,
            "checkpoint_id": self.checkpoint_id,
            "point_id": self.point_id,
            "scope": "original_round",
        }
        values.update(replacements)
        return (
            f"/api/drafts/{values['draft_id']}/lane-sets/{values['lane_set_id']}/review/cells/"
            f"{values['lane_id']}/1/{values['checkpoint_id']}/{values['point_id']}/{values['scope']}"
        )

    def test_forged_provenance_and_cross_product_paths_do_not_create_a_cell(self):
        payload = {
            "reviewer_display_name": "Ada",
            "verdict": "pass",
            "note": "safe plain text",
            "expected_generation": 0,
            "artifact_sha256": "forged",
        }
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            forged = self.client.post(self._path(), json=payload)
            wrong_lane = self.client.post(self._path(lane_id="00000000-0000-0000-0000-000000000099"), json={
                key: value for key, value in payload.items() if key != "artifact_sha256"
            })
            projection = self.client.get(f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/review")
        self.assertEqual(forged.status_code, 422, forged.text)
        self.assertIn(wrong_lane.status_code, {404, 409, 422}, wrong_lane.text)
        cell = projection.json()["lanes"][0]["cells"][0]
        self.assertEqual(cell["generation"], 0)
        self.assertIsNone(cell["latest_revision"])

    def test_saved_provenance_comes_from_the_frozen_lane_set_snapshot(self):
        async def mutate_live_draft():
            async with self.sessions.begin() as session:
                draft = await session.get(DraftTask, self.draft_id)
                draft.title = "Mutated live draft <script>alert(1)</script>"

        asyncio.run(mutate_live_draft())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            saved = self.client.post(self._path(), json={
                "reviewer_display_name": "Ada",
                "verdict": "pass",
                "note": "frozen source only",
                "expected_generation": 0,
            })
        self.assertEqual(saved.status_code, 201, saved.text)
        self.assertEqual(saved.json()["original_round_id"], self.round_id)
        self.assertEqual(saved.json()["artifact_sha256"], "a" * 64)
        self.assertTrue(saved.json()["scoring_point_content_sha256"])


class AuthoringReviewAdversarialBoundaryTests(AuthoringReviewProvenanceTests):
    def test_unicode_boundaries_and_hostile_text_are_validated_before_mutation(self):
        cases = [
            ({"reviewer_display_name": " ", "verdict": "pass", "note": "", "expected_generation": 0}, 422),
            ({"reviewer_display_name": "a" * 121, "verdict": "pass", "note": "", "expected_generation": 0}, 422),
            ({"reviewer_display_name": "a" * 120, "verdict": "pass", "note": "<img src=x onerror=alert(1)>", "expected_generation": 0}, 201),
            ({"reviewer_display_name": "Ada", "verdict": "pass", "note": "n" * 2001, "expected_generation": 1}, 422),
            ({"reviewer_display_name": "Ada", "verdict": "judge", "note": "", "expected_generation": 1}, 422),
        ]
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            for payload, expected_status in cases:
                response = self.client.post(self._path(), json=payload)
                self.assertEqual(response.status_code, expected_status, response.text)
        self.assertEqual(response.json()["detail"][0]["type"], "literal_error")


class AuthoringEvidenceSeparationTests(AuthoringReviewTracerTests):
    async def _legacy_counts(self) -> tuple[int, int]:
        async with self.sessions() as session:
            return (
                await session.scalar(select(func.count()).select_from(ModelRun)),
                await session.scalar(select(func.count()).select_from(JudgeResult)),
            )

    def test_manual_writes_leave_legacy_tables_unchanged_and_project_empty_evidence(self):
        before = asyncio.run(self._legacy_counts())
        path = (
            f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/review/cells/"
            f"{self.lane_id}/1/{self.checkpoint_id}/{self.point_id}/original_round"
        )
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            saved = self.client.post(path, json={
                "reviewer_display_name": "Ada",
                "verdict": "untested",
                "note": "manual evidence stays separate",
                "expected_generation": 0,
            })
        self.assertEqual(saved.status_code, 201, saved.text)
        self.assertEqual(asyncio.run(self._legacy_counts()), before)
        self.assertEqual(saved.json().get("evidence"), {
            "source": "automated_evidence",
            "status": "暂无已关联证据",
            "items": [],
        })


class AuthoringReviewPhaseClosureTests(AuthoringReviewTracerTests):
    def _path(self) -> str:
        return (
            f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/review/cells/"
            f"{self.lane_id}/1/{self.checkpoint_id}/{self.point_id}/original_round"
        )

    def test_play_contracts_have_collected_behavioral_owners(self):
        self.assertEqual(
            set(PLAY_OWNER_TESTS),
            {"PLAY-01", "PLAY-02", "PLAY-03", "PLAY-04", "PLAY-05", "PLAY-06", "PLAY-07"},
        )
        source = Path(__file__).read_text(encoding="utf-8")
        for owner in PLAY_OWNER_TESTS.values():
            class_name, method_name = owner.split(".")
            self.assertIn(f"class {class_name}", source)
            self.assertIn(f"def {method_name}", source)

    def test_public_projection_keeps_manual_and_legacy_state_separate(self):
        before = asyncio.run(self._legacy_counts_for_closure())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            response = self.client.post(self._path(), json={"reviewer_display_name": "Ada", "verdict": "pass", "note": "closure", "expected_generation": 0})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(asyncio.run(self._legacy_counts_for_closure()), before)

    async def _legacy_counts_for_closure(self):
        async with self.sessions() as session:
            return (await session.scalar(select(func.count()).select_from(ModelRun)), await session.scalar(select(func.count()).select_from(JudgeResult)))

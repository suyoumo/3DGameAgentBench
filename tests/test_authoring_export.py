import asyncio
import json
import hashlib
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import func, select

from app.models import AuthoringCheckpoint, AuthoringExportVersion, JudgeResult, ModelRun
from app.services import authoring_checkpoints, authoring_exports
from tests.test_authoring_review import AuthoringRegressionChecklistTests, AuthoringReviewIdentityInvariantTests


class AuthoringExportTracerTests(AuthoringRegressionChecklistTests):
    def _export_path(self, suffix: str = "") -> str:
        return (
            f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/export{suffix}"
        )

    def _save_complete_review(self) -> None:
        original = self.client.post(self._cell_path(1, self.checkpoint_id, self.point_id, "original_round"), json={
            "reviewer_display_name": "Ada",
            "verdict": "pass",
            "note": "original review",
            "expected_generation": 0,
        })
        ordinary = self.client.post(self._cell_path(2, self.final_checkpoint_id, self.final_point_id, "original_round"), json={
            "reviewer_display_name": "Ada",
            "verdict": "pass",
            "note": "final round review",
            "expected_generation": 0,
        })
        regression = self.client.post(self._cell_path(2, self.final_checkpoint_id, self.point_id, "final_regression"), json={
            "reviewer_display_name": "Ada",
            "verdict": "pass",
            "note": "final regression review",
            "expected_generation": 0,
        })
        self.assertEqual(original.status_code, 201, original.text)
        self.assertEqual(ordinary.status_code, 201, ordinary.text)
        self.assertEqual(regression.status_code, 201, regression.text)

    def test_complete_one_lane_preflights_freezes_and_reloads_same_version(self):
        asyncio.run(self._seed_final_round())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            self._save_complete_review()
            preflight = self.client.post(self._export_path("/preflight"), json={
                "selected_lane_ids": [self.lane_id],
            })
        self.assertEqual(preflight.status_code, 200, preflight.text)
        self.assertEqual(preflight.json()["state"], "ready_to_freeze")
        fingerprint = preflight.json()["source_fingerprint_sha256"]

        frozen = self.client.post(self._export_path("/freeze"), json={
            "selected_lane_ids": [self.lane_id],
            "expected_source_fingerprint": fingerprint,
        })
        self.assertEqual(frozen.status_code, 201, frozen.text)
        self.assertEqual(frozen.json()["state"], "frozen")

        reopened = self.client.get(self._export_path(f"/{frozen.json()['id']}"))
        self.assertEqual(reopened.status_code, 200, reopened.text)
        self.assertEqual(reopened.json()["id"], frozen.json()["id"])
        self.assertEqual(reopened.json()["source_fingerprint_sha256"], fingerprint)


class AuthoringExportCandidateTests(AuthoringExportTracerTests):
    """The lane inventory shown before selection is server-authoritative."""

    def _candidates(self):
        return self.client.get(self._export_path("/candidates"))

    async def _invalidate_final_checkpoint(self):
        async with self.sessions.begin() as session:
            checkpoint = await session.get(AuthoringCheckpoint, self.final_checkpoint_id)
            checkpoint.publish_state = "invalid"

    def test_complete_lane_is_selectable_with_public_identity_and_full_coverage(self):
        asyncio.run(self._seed_final_round())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            self._save_complete_review()
            response = self._candidates()
        self.assertEqual(response.status_code, 200, response.text)
        candidates = response.json()["candidates"]
        self.assertEqual(len(candidates), 1)
        self.assertEqual(set(candidates[0]), {
            "lane_id", "ordinal", "adapter_id", "adapter_version",
            "ready_round_positions", "total_rounds", "selectable", "reason", "return_action",
        })
        self.assertEqual(candidates[0]["lane_id"], self.lane_id)
        self.assertEqual(candidates[0]["ordinal"], 1)
        self.assertTrue(candidates[0]["selectable"])
        self.assertIsNone(candidates[0]["reason"])
        self.assertIsNone(candidates[0]["return_action"])
        self.assertEqual(candidates[0]["ready_round_positions"], [1, 2])
        self.assertEqual(candidates[0]["total_rounds"], 2)

    def test_unsaved_review_disables_the_lane_with_a_review_return_action(self):
        asyncio.run(self._seed_final_round())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            response = self._candidates()
        self.assertEqual(response.status_code, 200, response.text)
        candidate = response.json()["candidates"][0]
        self.assertFalse(candidate["selectable"])
        self.assertEqual(candidate["reason"], "review_unsaved")
        self.assertEqual(candidate["return_action"], "return_to_review")
        self.assertEqual(candidate["ready_round_positions"], [1, 2])

    def test_missing_checkpoint_disables_the_lane_with_an_execution_return_action(self):
        asyncio.run(self._seed_final_round())
        asyncio.run(self._invalidate_final_checkpoint())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            response = self._candidates()
        self.assertEqual(response.status_code, 200, response.text)
        candidate = response.json()["candidates"][0]
        self.assertFalse(candidate["selectable"])
        self.assertEqual(candidate["reason"], "checkpoint_not_ready")
        self.assertEqual(candidate["return_action"], "return_to_execution")
        self.assertEqual(candidate["ready_round_positions"], [1])

    def test_projection_never_exposes_lane_namespaces_or_paths(self):
        asyncio.run(self._seed_final_round())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            response = self._candidates()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("namespace", response.text)
        self.assertNotIn("workspace", response.text)


class AuthoringExportVersionIdentityTests(AuthoringExportTracerTests):
    """A frozen version carries the identity the workspace has to display."""

    def test_frozen_version_reports_its_freeze_timestamp_and_no_archive_yet(self):
        asyncio.run(self._seed_final_round())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            self._save_complete_review()
            preflight = self.client.post(self._export_path("/preflight"), json={"selected_lane_ids": [self.lane_id]})
            frozen = self.client.post(self._export_path("/freeze"), json={
                "selected_lane_ids": [self.lane_id],
                "expected_source_fingerprint": preflight.json()["source_fingerprint_sha256"],
            })
        self.assertEqual(frozen.status_code, 201, frozen.text)
        payload = frozen.json()
        self.assertTrue(payload["frozen_at"])
        self.assertIsNone(payload["ready_at"])
        self.assertIsNone(payload["archive_sha256"])
        self.assertIsNone(payload["download_name"])


class AuthoringExportPreflightInvariantTests(AuthoringExportTracerTests):
    def _preflight(self, lane_ids=None):
        return self.client.post(self._export_path("/preflight"), json={
            "selected_lane_ids": lane_ids if lane_ids is not None else [self.lane_id],
        })

    def _freeze(self, fingerprint: str):
        return self.client.post(self._export_path("/freeze"), json={
            "selected_lane_ids": [self.lane_id],
            "expected_source_fingerprint": fingerprint,
        })

    def test_preflight_reports_typed_lane_count_blocker_without_freezing(self):
        asyncio.run(self._seed_final_round())
        response = self._preflight([])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["state"], "blocked")
        self.assertEqual(response.json()["blockers"][0]["code"], "lane_count_invalid")

    def test_same_fingerprint_reopens_once_and_changed_review_preserves_old_source(self):
        asyncio.run(self._seed_final_round())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            self._save_complete_review()
            preflight = self._preflight()
        self.assertEqual(preflight.status_code, 200, preflight.text)
        first = self._freeze(preflight.json()["source_fingerprint_sha256"])
        second = self._freeze(preflight.json()["source_fingerprint_sha256"])
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(second.status_code, 201, second.text)
        self.assertEqual(first.json()["id"], second.json()["id"])
        old_source = first.json()["frozen_source"]

        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            changed = self.client.post(self._cell_path(1, self.checkpoint_id, self.point_id, "original_round"), json={
                "reviewer_display_name": "Grace",
                "verdict": "fail",
                "note": "changed head",
                "expected_generation": 1,
            })
            drifted = self._preflight()
        self.assertEqual(changed.status_code, 201, changed.text)
        self.assertEqual(drifted.status_code, 200, drifted.text)
        self.assertNotEqual(drifted.json()["source_fingerprint_sha256"], first.json()["source_fingerprint_sha256"])
        reopened = self.client.get(self._export_path(f"/{first.json()['id']}"))
        self.assertEqual(reopened.status_code, 200, reopened.text)
        self.assertEqual(reopened.json()["frozen_source"], old_source)

    def test_saved_untested_warns_but_is_freezable_and_evaluator_rows_are_unchanged(self):
        asyncio.run(self._seed_final_round())

        async def legacy_counts():
            async with self.sessions() as session:
                return (
                    await session.scalar(select(func.count()).select_from(ModelRun)),
                    await session.scalar(select(func.count()).select_from(JudgeResult)),
                )

        before = asyncio.run(legacy_counts())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            self._save_complete_review()
            saved_untested = self.client.post(self._cell_path(1, self.checkpoint_id, self.point_id, "original_round"), json={
                "reviewer_display_name": "Ada",
                "verdict": "untested",
                "note": "deliberately reviewed",
                "expected_generation": 1,
            })
            preflight = self._preflight()
        self.assertEqual(saved_untested.status_code, 201, saved_untested.text)
        self.assertEqual(preflight.json()["state"], "ready_to_freeze")
        self.assertEqual([item["code"] for item in preflight.json()["warnings"]], ["review_untested"])
        frozen = self._freeze(preflight.json()["source_fingerprint_sha256"])
        self.assertEqual(frozen.status_code, 201, frozen.text)
        self.assertEqual(asyncio.run(legacy_counts()), before)
        self.assertNotIn("owner-token", json.dumps(frozen.json(), ensure_ascii=False))

    def test_same_fingerprint_has_exactly_one_durable_version(self):
        asyncio.run(self._seed_final_round())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            self._save_complete_review()
            preflight = self._preflight()
        fingerprint = preflight.json()["source_fingerprint_sha256"]
        self.assertEqual(self._freeze(fingerprint).status_code, 201)
        self.assertEqual(self._freeze(fingerprint).status_code, 201)

        async def count_versions():
            async with self.sessions() as session:
                return await session.scalar(select(func.count()).select_from(AuthoringExportVersion))

        self.assertEqual(asyncio.run(count_versions()), 1)


class AuthoringExportTwoLaneTests(AuthoringReviewIdentityInvariantTests):
    def _export_path(self, suffix: str = "") -> str:
        return f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/export{suffix}"

    def _review_path(self, lane_id: str, checkpoint_id: str) -> str:
        return (
            f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/review/cells/"
            f"{lane_id}/1/{checkpoint_id}/{self.point_id}/original_round"
        )

    def test_two_lane_freeze_uses_server_ordinal_order_not_request_order(self):
        asyncio.run(self._seed_second_lane())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            for lane_id, checkpoint_id in ((self.lane_id, self.checkpoint_id), (self.second_lane_id, self.second_checkpoint_id)):
                saved = self.client.post(self._review_path(lane_id, checkpoint_id), json={
                    "reviewer_display_name": "Ada",
                    "verdict": "pass",
                    "note": "reviewed",
                    "expected_generation": 0,
                })
                self.assertEqual(saved.status_code, 201, saved.text)
            preflight = self.client.post(self._export_path("/preflight"), json={
                "selected_lane_ids": [self.second_lane_id, self.lane_id],
            })
        self.assertEqual(preflight.status_code, 200, preflight.text)
        self.assertEqual(preflight.json()["state"], "ready_to_freeze")
        frozen = self.client.post(self._export_path("/freeze"), json={
            "selected_lane_ids": [self.second_lane_id, self.lane_id],
            "expected_source_fingerprint": preflight.json()["source_fingerprint_sha256"],
        })
        self.assertEqual(frozen.status_code, 201, frozen.text)
        self.assertEqual(frozen.json()["selected_lane_ids"], [self.lane_id, self.second_lane_id])
        self.assertEqual([lane["id"] for lane in frozen.json()["frozen_source"]["lanes"]], [self.lane_id, self.second_lane_id])


class AuthoringExportArchiveTracerTests(AuthoringExportTracerTests):
    def test_frozen_version_builds_byte_identical_complete_verified_zip(self):
        asyncio.run(self._seed_final_round())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            self._save_complete_review()
            preflight = self.client.post(self._export_path("/preflight"), json={"selected_lane_ids": [self.lane_id]})
        self.assertEqual(preflight.status_code, 200, preflight.text)
        frozen = self.client.post(self._export_path("/freeze"), json={
            "selected_lane_ids": [self.lane_id],
            "expected_source_fingerprint": preflight.json()["source_fingerprint_sha256"],
        })
        self.assertEqual(frozen.status_code, 201, frozen.text)

        checkpoint_roots = {}
        for position, checkpoint_id, attempt_id in (
            (1, self.checkpoint_id, self.attempt_id),
            (2, self.final_checkpoint_id, self.final_attempt_id),
        ):
            root = Path(self.temporary_directory.name) / f"checkpoint-{position}"
            root.mkdir()
            payload = f"fixture-game-{position}".encode("utf-8")
            (root / "index.html").write_bytes(payload)
            files = [{"path": "index.html", "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}]
            (root / ".manifest.json").write_bytes(json.dumps({"files": files}, sort_keys=True, separators=(",", ":")).encode("utf-8"))
            checkpoint_roots[checkpoint_id] = root

        def verified_checkpoint(_checkpoints, checkpoint):
            return authoring_checkpoints.CheckpointVerification(True, checkpoint_roots[checkpoint.id])

        def lane_paths(_lane_set_id, _ordinal):
            return Path(self.temporary_directory.name) / "workspace", Path(self.temporary_directory.name) / "checkpoints"

        with patch.object(authoring_exports.settings, "sandbox_dir", Path(self.temporary_directory.name) / "exports"), patch(
            "app.services.authoring_exports.authoring_execution._lane_paths", lane_paths,
        ), patch("app.services.authoring_exports.authoring_checkpoints.verify_checkpoint", verified_checkpoint):
            built = self.client.post(self._export_path(f"/{frozen.json()['id']}/build"))
            first_download = self.client.get(self._export_path(f"/{frozen.json()['id']}/download"))
            rebuilt = self.client.post(self._export_path(f"/{frozen.json()['id']}/build"))
            second_download = self.client.get(self._export_path(f"/{frozen.json()['id']}/download"))
        self.assertEqual(built.status_code, 200, built.text)
        self.assertEqual(first_download.status_code, 200, first_download.text)
        self.assertIn("author-kit-", first_download.headers["content-disposition"])
        self.assertEqual(rebuilt.status_code, 200, rebuilt.text)
        self.assertEqual(first_download.content, second_download.content)

        with zipfile.ZipFile(__import__("io").BytesIO(first_download.content)) as archive:
            names = archive.namelist()
            self.assertEqual(names, sorted(names))
            self.assertIn("task/task.json", names)
            self.assertIn("task/prompts.md", names)
            self.assertIn("task/scoring-points.json", names)
            self.assertIn("comparison/merged-comparison.md", names)
            self.assertIn("comparison/automated-evidence.json", names)
            self.assertIn("lanes/lane-1/cp1/manifest.json", names)
            self.assertIn("lanes/lane-1/cp2/manifest.json", names)
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["version"], 1)
            for entry in manifest["files"]:
                payload = archive.read(entry["path"])
                self.assertEqual(entry["size"], len(payload))
                self.assertEqual(entry["sha256"], hashlib.sha256(payload).hexdigest())
            prompts = archive.read("task/prompts.md").decode("utf-8")
            self.assertEqual(prompts.count("## Round"), 2)
            entry_count = len(manifest["files"])
        for response in (built, rebuilt):
            payload = response.json()
            self.assertEqual(payload["manifest_entry_count"], entry_count)
            self.assertEqual(payload["download_name"], f"author-kit-{payload['id'][:12]}.zip")
            self.assertTrue(payload["ready_at"])
            self.assertIsNone(payload["failure_code"])


class AuthoringExportArchiveSecurityTests(unittest.TestCase):
    def test_unsafe_names_and_source_links_fail_closed(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            secret = root / ".env"
            secret.write_text("PRIVATE=never-export", encoding="utf-8")
            with self.assertRaises(authoring_exports.AuthoringExportError) as raised:
                authoring_exports._read_verified_file(root, ".env", len(secret.read_bytes()), hashlib.sha256(secret.read_bytes()).hexdigest())
            self.assertEqual(raised.exception.code, "artifact_unsafe")
            self.assertFalse(authoring_exports._safe_relative_path("../outside"))
            self.assertFalse(authoring_exports._safe_relative_path("C:/outside"))
            self.assertFalse(authoring_exports._safe_relative_path("folder\\outside"))


class AuthoringExportPublicationRecoveryTests(AuthoringExportTracerTests):
    def test_recovery_adopts_a_verified_post_rename_archive(self):
        async def seed_building_version():
            async with self.sessions() as session:
                version = AuthoringExportVersion(
                    draft_id=self.draft_id,
                    lane_set_id=self.lane_set_id,
                    draft_revision=3,
                    source_fingerprint_sha256="f" * 64,
                    selected_lane_ids_json=[],
                    frozen_source_json={"task": {"id": self.draft_id, "revision": 3, "rounds": []}, "lanes": [], "review_heads": []},
                    state="building",
                    state_generation=1,
                )
                session.add(version)
                await session.commit()
                return version

        version = asyncio.run(seed_building_version())
        export_root = Path(self.temporary_directory.name) / "recovery-exports"
        with patch.object(authoring_exports.settings, "sandbox_dir", export_root):
            authoring_exports._build_archive_sync(version, [])
            asyncio.run(authoring_exports.recover_export_publications(self.sessions))

            async def recovered_state():
                async with self.sessions() as session:
                    return await session.get(AuthoringExportVersion, version.id)

            recovered = asyncio.run(recovered_state())
        self.assertEqual(recovered.state, "ready")
        self.assertTrue(recovered.download_name.startswith("author-kit-"))

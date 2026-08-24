import asyncio
import io
import json
import hashlib
import tempfile
import unittest
import zipfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import func, select

from app.models import (
    AuthoringCheckpoint,
    AuthoringExportVersion,
    AuthoringLane,
    AuthoringRoundAttempt,
    JudgeResult,
    ModelRun,
)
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
    def _freeze_single_lane(self) -> str:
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
        return frozen.json()["id"]

    def _checkpoint_roots(self, extra: dict[str, bytes] | None = None) -> dict[str, Path]:
        roots = {}
        for position, checkpoint_id in ((1, self.checkpoint_id), (2, self.final_checkpoint_id)):
            root = Path(self.temporary_directory.name) / f"checkpoint-{position}"
            root.mkdir()
            payloads = {"index.html": f"fixture-game-{position}".encode("utf-8"), **(extra or {})}
            files = []
            for relative in sorted(payloads):
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(payloads[relative])
                files.append({
                    "path": relative, "size": len(payloads[relative]),
                    "sha256": hashlib.sha256(payloads[relative]).hexdigest(),
                })
            (root / ".manifest.json").write_bytes(json.dumps({"files": files}, sort_keys=True, separators=(",", ":")).encode("utf-8"))
            roots[checkpoint_id] = root
        return roots

    def _export_environment(self, roots: dict[str, Path]):
        def verified_checkpoint(_checkpoints, checkpoint):
            return authoring_checkpoints.CheckpointVerification(True, roots[checkpoint.id])

        def lane_paths(_lane_set_id, _ordinal):
            return Path(self.temporary_directory.name) / "workspace", Path(self.temporary_directory.name) / "checkpoints"

        stack = ExitStack()
        stack.enter_context(patch.object(authoring_exports.settings, "sandbox_dir", Path(self.temporary_directory.name) / "exports"))
        stack.enter_context(patch("app.services.authoring_exports.authoring_execution._lane_paths", lane_paths))
        stack.enter_context(patch("app.services.authoring_exports.authoring_checkpoints.verify_checkpoint", verified_checkpoint))
        return stack

    def test_frozen_version_builds_byte_identical_complete_verified_zip(self):
        version_id = self._freeze_single_lane()
        with self._export_environment(self._checkpoint_roots()):
            built = self.client.post(self._export_path(f"/{version_id}/build"))
            first_download = self.client.get(self._export_path(f"/{version_id}/download"))
            rebuilt = self.client.post(self._export_path(f"/{version_id}/build"))
            second_download = self.client.get(self._export_path(f"/{version_id}/download"))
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

    async def _reopen_for_rebuild(self, version_id: str) -> None:
        async with self.sessions.begin() as session:
            version = await session.get(AuthoringExportVersion, version_id)
            version.state = "frozen"
            version.state_generation += 1

    def test_a_discarded_archive_rebuilds_into_the_same_bytes(self):
        version_id = self._freeze_single_lane()
        with self._export_environment(self._checkpoint_roots()):
            self.assertEqual(self.client.post(self._export_path(f"/{version_id}/build")).status_code, 200)
            first = self.client.get(self._export_path(f"/{version_id}/download"))
            # A ready version short-circuits to re-verification, so the archive is discarded to
            # force the packaging path to run a second time from the same frozen source.
            archive_path = authoring_exports._archive_path(version_id)
            self.assertTrue(archive_path.is_file())
            archive_path.unlink()
            asyncio.run(self._reopen_for_rebuild(version_id))
            rebuilt = self.client.post(self._export_path(f"/{version_id}/build"))
            second = self.client.get(self._export_path(f"/{version_id}/download"))
            self.assertTrue(archive_path.is_file())
        self.assertEqual(rebuilt.status_code, 200, rebuilt.text)
        self.assertEqual(first.content, second.content)
        self.assertEqual(hashlib.sha256(second.content).hexdigest(), rebuilt.json()["archive_sha256"])
        self.assertEqual(first.headers["content-disposition"], second.headers["content-disposition"])

    def test_a_corrupted_published_archive_can_be_rebuilt(self):
        version_id = self._freeze_single_lane()
        with self._export_environment(self._checkpoint_roots()):
            self.assertEqual(self.client.post(self._export_path(f"/{version_id}/build")).status_code, 200)
            original = self.client.get(self._export_path(f"/{version_id}/download")).content
            archive_path = authoring_exports._archive_path(version_id)
            archive_path.write_bytes(b"corrupt")
            detected = self.client.post(self._export_path(f"/{version_id}/build"))
            self.assertFalse(archive_path.exists())
            retried = self.client.post(self._export_path(f"/{version_id}/build"))
            recovered = self.client.get(self._export_path(f"/{version_id}/download"))
        self.assertNotEqual(detected.status_code, 200)
        self.assertEqual(retried.status_code, 200, retried.text)
        self.assertIsNone(retried.json()["failure_code"])
        self.assertEqual(recovered.content, original)

    def test_an_unexpected_build_failure_leaves_the_version_retryable(self):
        version_id = self._freeze_single_lane()
        roots = self._checkpoint_roots()
        with self._export_environment(roots):
            with patch("app.services.authoring_exports._build_archive_sync", side_effect=OSError("disk full")):
                stranded = self.client.post(self._export_path(f"/{version_id}/build"))
            retried = self.client.post(self._export_path(f"/{version_id}/build"))
        self.assertNotEqual(stranded.status_code, 200)
        self.assertEqual(retried.status_code, 200, retried.text)
        self.assertEqual(retried.json()["state"], "ready")

    def test_a_swapped_but_self_consistent_archive_is_refused(self):
        version_id = self._freeze_single_lane()
        with self._export_environment(self._checkpoint_roots()):
            self.assertEqual(self.client.post(self._export_path(f"/{version_id}/build")).status_code, 200)
            archive_path = authoring_exports._archive_path(version_id)
            authentic = archive_path.read_bytes()
            # A planted archive that verifies against itself and names the right version, but is
            # not the file this version published and does not carry its frozen fingerprint.
            with zipfile.ZipFile(io.BytesIO(authentic)) as source:
                members = {name: source.read(name) for name in source.namelist() if name != "manifest.json"}
            members["task/prompts.md"] = b"# forged\n"
            files = [
                {"path": name, "size": len(members[name]), "sha256": hashlib.sha256(members[name]).hexdigest()}
                for name in sorted(members)
            ]
            members["manifest.json"] = authoring_exports._canonical_json({
                "version": 1, "export_version_id": version_id,
                "source_fingerprint_sha256": "0" * 64, "files": files,
            })
            planted = io.BytesIO()
            with zipfile.ZipFile(planted, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for name in sorted(members):
                    archive.writestr(authoring_exports._zip_info(name), members[name])
            archive_path.write_bytes(planted.getvalue())
            download = self.client.get(self._export_path(f"/{version_id}/download"))
        self.assertNotEqual(download.status_code, 200)
        self.assertEqual(download.json()["detail"]["code"], "archive_verification_failed")

    def test_tooling_residue_is_dropped_while_game_content_ships(self):
        version_id = self._freeze_single_lane()
        residue = {
            ".env": b"PRIVATE=never-export",
            ".git/config": b"[core]\n",
            "tools/node_modules/three/three.module.js": b"vendored",
            "data/levels.json": b'{"levels":1}',
        }
        with self._export_environment(self._checkpoint_roots(residue)):
            built = self.client.post(self._export_path(f"/{version_id}/build"))
            download = self.client.get(self._export_path(f"/{version_id}/download"))
        self.assertEqual(built.status_code, 200, built.text)
        self.assertNotIn(b"PRIVATE=never-export", download.content)
        with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
            names = archive.namelist()
            self.assertIn("lanes/lane-1/cp1/game/data/levels.json", names)
            self.assertIn("lanes/lane-1/cp1/game/index.html", names)
            for dropped in (".env", ".git/", "node_modules"):
                self.assertFalse([name for name in names if dropped in name], dropped)
            excluded = json.loads(archive.read("lanes/lane-1/cp1/excluded.json"))
            self.assertEqual(excluded["checkpoint_id"], self.checkpoint_id)
            self.assertEqual(
                [(entry["path"], entry["reason"]) for entry in excluded["excluded"]],
                [(".env", ".env"), (".git/config", ".git"), ("tools/node_modules/three/three.module.js", "node_modules")],
            )
            manifest = json.loads(archive.read("lanes/lane-1/cp1/manifest.json"))
            listed = {entry["path"] for entry in manifest["files"]}
            self.assertEqual(listed - {item["path"] for item in excluded["excluded"]}, {"index.html", "data/levels.json"})
            root = json.loads(archive.read("manifest.json"))
            self.assertEqual({entry["path"] for entry in root["files"]}, set(names) - {"manifest.json"})


class AuthoringExportJourneyTests(AuthoringExportTracerTests):
    """One- and two-lane multi-round journeys through the real preflight/freeze/build/download path."""

    second_lane_id = "00000000-0000-0000-0000-000000000008"
    second_attempt_id = "00000000-0000-0000-0000-000000000009"
    second_checkpoint_id = "00000000-0000-0000-0000-000000000010"
    second_final_attempt_id = "00000000-0000-0000-0000-000000000015"
    second_final_checkpoint_id = "00000000-0000-0000-0000-000000000016"

    async def _seed_second_lane_rounds(self):
        async with self.sessions.begin() as session:
            session.add(AuthoringLane(
                id=self.second_lane_id, lane_set_id=self.lane_set_id, ordinal=2, label="Lane 2",
                adapter_id="second-adapter", adapter_version="second 2.0", adapter_snapshot_json={},
                environment_policy_id="fixture-policy", workspace_namespace="workspace-2",
                state_namespace="state-2", log_namespace="log-2", checkpoint_namespace="checkpoint-namespace-2",
            ))
            for position, attempt_id, checkpoint_id in (
                (1, self.second_attempt_id, self.second_checkpoint_id),
                (2, self.second_final_attempt_id, self.second_final_checkpoint_id),
            ):
                session.add(AuthoringRoundAttempt(
                    id=attempt_id, lane_id=self.second_lane_id, round_position=position, attempt_ordinal=1,
                    prompt_sha256=f"{position}" * 64, adapter_id="second-adapter", adapter_version="second 2.0",
                    environment_policy_id="fixture-policy", owner_token=f"owner-token-2-{position}",
                ))
                session.add(AuthoringCheckpoint(
                    id=checkpoint_id, lane_id=self.second_lane_id, round_position=position, attempt_id=attempt_id,
                    prompt_sha256=f"{position}" * 64, manifest_sha256="d" * 64, artifact_sha256="e" * 64,
                    entry_path="index.html", file_count=1, publish_state="ready",
                ))

    def _journey_cell_path(self, lane_id: str, position: int, checkpoint_id: str, point_id: str, scope: str) -> str:
        return (
            f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/review/cells/"
            f"{lane_id}/{position}/{checkpoint_id}/{point_id}/{scope}"
        )

    def _save_journey_reviews(self, lane_count: int) -> None:
        lanes = [(self.lane_id, self.checkpoint_id, self.final_checkpoint_id)]
        if lane_count == 2:
            lanes.append((self.second_lane_id, self.second_checkpoint_id, self.second_final_checkpoint_id))
        for lane_id, first_checkpoint, final_checkpoint in lanes:
            for position, checkpoint_id, point_id, scope in (
                (1, first_checkpoint, self.point_id, "original_round"),
                (2, final_checkpoint, self.final_point_id, "original_round"),
                (2, final_checkpoint, self.point_id, "final_regression"),
            ):
                saved = self.client.post(self._journey_cell_path(lane_id, position, checkpoint_id, point_id, scope), json={
                    "reviewer_display_name": "Ada",
                    "verdict": "pass",
                    "note": f"{scope} 观察备注",
                    "expected_generation": 0,
                })
                self.assertEqual(saved.status_code, 201, saved.text)

    def _journey_checkpoint_roots(self, lane_count: int) -> dict:
        checkpoints = [(1, self.checkpoint_id), (2, self.final_checkpoint_id)]
        if lane_count == 2:
            checkpoints += [(3, self.second_checkpoint_id), (4, self.second_final_checkpoint_id)]
        roots = {}
        for ordinal, checkpoint_id in checkpoints:
            root = Path(self.temporary_directory.name) / f"journey-checkpoint-{ordinal}"
            root.mkdir()
            payload = f"fixture-game-{ordinal}".encode("utf-8")
            (root / "index.html").write_bytes(payload)
            files = [{"path": "index.html", "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}]
            (root / ".manifest.json").write_bytes(json.dumps({"files": files}, sort_keys=True, separators=(",", ":")).encode("utf-8"))
            roots[checkpoint_id] = root
        return roots

    def run_journey(self, lane_count: int) -> dict:
        """Drive the product path end to end and return the version, archive bytes and handoff contract."""
        asyncio.run(self._seed_final_round())
        lane_ids = [self.lane_id]
        if lane_count == 2:
            asyncio.run(self._seed_second_lane_rounds())
            lane_ids.append(self.second_lane_id)
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            self._save_journey_reviews(lane_count)
            candidates = self.client.get(self._export_path("/candidates"))
            preflight = self.client.post(self._export_path("/preflight"), json={"selected_lane_ids": lane_ids})
        draft = self.client.get(f"/api/drafts/{self.draft_id}")
        for response in (candidates, draft):
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(preflight.status_code, 200, preflight.text)
        self.assertEqual(preflight.json()["state"], "ready_to_freeze")
        frozen = self.client.post(self._export_path("/freeze"), json={
            "selected_lane_ids": lane_ids,
            "expected_source_fingerprint": preflight.json()["source_fingerprint_sha256"],
        })
        self.assertEqual(frozen.status_code, 201, frozen.text)
        version_id = frozen.json()["id"]
        roots = self._journey_checkpoint_roots(lane_count)

        def verified_checkpoint(_checkpoints, checkpoint):
            return authoring_checkpoints.CheckpointVerification(True, roots[checkpoint.id])

        def lane_paths(_lane_set_id, _ordinal):
            return Path(self.temporary_directory.name) / "workspace", Path(self.temporary_directory.name) / "checkpoints"

        async def handoff():
            async with self.sessions() as session:
                return await authoring_exports.get_export_handoff(session, self.draft_id, self.lane_set_id, version_id)

        with patch.object(authoring_exports.settings, "sandbox_dir", Path(self.temporary_directory.name) / "exports"), patch(
            "app.services.authoring_exports.authoring_execution._lane_paths", lane_paths,
        ), patch("app.services.authoring_exports.authoring_checkpoints.verify_checkpoint", verified_checkpoint):
            built = self.client.post(self._export_path(f"/{version_id}/build"))
            downloaded = self.client.get(self._export_path(f"/{version_id}/download"))
            contract = asyncio.run(handoff())
        self.assertEqual(built.status_code, 200, built.text)
        self.assertEqual(downloaded.status_code, 200, downloaded.text)

        return {
            "draft": draft.json(),
            "candidates": candidates.json(),
            "preflight": preflight.json(),
            "frozen": frozen.json(),
            "version": built.json(),
            "archive": downloaded.content,
            "download_name": built.json()["download_name"],
            "download_path": self._export_path(f"/{version_id}/download"),
            "handoff": contract,
            "lane_ids": lane_ids,
        }

    def _assert_verifiable_author_kit(self, journey: dict, lane_count: int) -> None:
        version = journey["version"]
        self.assertEqual(version["state"], "ready")
        self.assertEqual(hashlib.sha256(journey["archive"]).hexdigest(), version["archive_sha256"])
        self.assertEqual(version["download_name"], f"author-kit-{version['id'][:12]}.zip")
        with zipfile.ZipFile(io.BytesIO(journey["archive"])) as archive:
            names = archive.namelist()
            manifest = json.loads(archive.read("manifest.json"))
            comparison = archive.read("comparison/merged-comparison.md").decode("utf-8")
        self.assertEqual(names, sorted(names))
        self.assertEqual(len(manifest["files"]), version["manifest_entry_count"])
        for ordinal in range(1, lane_count + 1):
            self.assertIn(f"lanes/lane-{ordinal}/cp1/manifest.json", names)
            self.assertIn(f"lanes/lane-{ordinal}/cp2/manifest.json", names)
            self.assertIn(f"lanes/lane-{ordinal}/provenance.json", names)
        self.assertEqual(comparison.count("Round 1"), 1)
        self.assertEqual(comparison.count("Round 2"), 1)
        # Preflight forces a final-regression verdict per lane, so the package has to show it instead of
        # presenting only the per-round cells.
        self.assertEqual(comparison.count("## Final regression"), 1)
        self.assertEqual(comparison.count("final_regression 观察备注"), lane_count)
        payload = json.dumps(journey["handoff"], ensure_ascii=False)
        for secret in ("owner-token", "workspace-1", "workspace-2", "state-1", "checkpoint-namespace-1", str(self.temporary_directory.name)):
            self.assertNotIn(secret, payload)
            self.assertNotIn(secret.encode("utf-8"), journey["archive"])

    def test_one_lane_journey_downloads_a_verifiable_author_kit(self):
        journey = self.run_journey(1)
        self._assert_verifiable_author_kit(journey, 1)
        self.assertEqual(journey["handoff"]["version_id"], journey["version"]["id"])

    def test_two_lane_journey_downloads_a_verifiable_author_kit_for_both_lanes(self):
        journey = self.run_journey(2)
        self._assert_verifiable_author_kit(journey, 2)
        self.assertEqual(journey["version"]["selected_lane_ids"], [self.lane_id, self.second_lane_id])
        self.assertEqual([lane["ordinal"] for lane in journey["handoff"]["lanes"]], [1, 2])


def reference_author_kit(lane_count: int) -> dict:
    """Produce a real Author-Kit through the product path so other suites can assert on true archive bytes."""
    case = AuthoringExportJourneyTests("test_one_lane_journey_downloads_a_verifiable_author_kit")
    case.setUp()
    try:
        return case.run_journey(lane_count)
    finally:
        case.tearDown()


def reference_preflight_findings() -> dict:
    """Validate two incomplete sources so closure evidence reads real reports instead of restating the code."""
    case = AuthoringExportJourneyTests("test_one_lane_journey_downloads_a_verifiable_author_kit")
    case.setUp()
    try:
        asyncio.run(case._seed_final_round())

        async def break_final_checkpoint():
            async with case.sessions.begin() as session:
                checkpoint = await session.get(AuthoringCheckpoint, case.final_checkpoint_id)
                checkpoint.publish_state = "invalid"

        async def count_versions():
            async with case.sessions() as session:
                return await session.scalar(select(func.count()).select_from(AuthoringExportVersion))

        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            unreviewed = case.client.post(case._export_path("/preflight"), json={"selected_lane_ids": [case.lane_id]})
            case._save_journey_reviews(1)
            asyncio.run(break_final_checkpoint())
            broken = case.client.post(case._export_path("/preflight"), json={"selected_lane_ids": [case.lane_id]})
        return {
            "unreviewed": unreviewed.json(),
            "broken_checkpoint": broken.json(),
            "versions": asyncio.run(count_versions()),
        }
    finally:
        case.tearDown()


EXPT_OWNER_LEDGER = (
    {
        "id": "EXPT-01",
        "statement": "An author can export a task into the author-kit directory layout with task metadata, per-round prompts, scoring tables, harness configuration, and checkpoint references.",
        "evidence": "author_kit_layout",
        "owners": (
            "tests.test_authoring_export.AuthoringExportArchiveTracerTests.test_frozen_version_builds_byte_identical_complete_verified_zip",
            "tests.test_authoring_export.AuthoringExportJourneyTests.test_two_lane_journey_downloads_a_verifiable_author_kit_for_both_lanes",
        ),
    },
    {
        "id": "EXPT-02",
        "statement": "An author can export a merged comparison document whose harness columns contain manual verdicts and notes for every scoring point.",
        "evidence": "merged_comparison_columns",
        "owners": (
            "tests.test_authoring_export.AuthoringExportJourneyTests.test_two_lane_journey_downloads_a_verifiable_author_kit_for_both_lanes",
            "tests.test_authoring_export_browser.AuthoringExportEndToEndTests.test_two_lane_journey_downloads_and_verifies_the_real_author_kit",
        ),
    },
    {
        "id": "EXPT-03",
        "statement": "An author can export successful cp1 through cpN artifacts per harness without mixing files between checkpoints.",
        "evidence": "unmixed_checkpoints",
        "owners": (
            "tests.test_authoring_export.AuthoringExportJourneyTests.test_two_lane_journey_downloads_a_verifiable_author_kit_for_both_lanes",
        ),
    },
    {
        "id": "EXPT-04",
        "statement": "An author can download a submission ZIP with a manifest and deterministic exclusion rules for caches, temporary files, credentials, and runtime state.",
        "evidence": "manifested_download",
        "owners": (
            "tests.test_authoring_export.AuthoringExportArchiveSecurityTests.test_unsafe_names_and_source_links_fail_closed",
            "tests.test_authoring_export.AuthoringExportJourneyTests.test_one_lane_journey_downloads_a_verifiable_author_kit",
            "tests.test_authoring_export_browser.AuthoringExportEndToEndTests.test_one_lane_journey_downloads_and_verifies_the_real_author_kit",
        ),
    },
    {
        "id": "EXPT-05",
        "statement": "Export validation reports missing rounds, missing checkpoints, unreviewed scoring points, and incomplete final regression checks before packaging.",
        "evidence": "validation_before_packaging",
        "owners": (
            "tests.test_authoring_export.AuthoringExportPreflightInvariantTests.test_preflight_reports_typed_lane_count_blocker_without_freezing",
            "tests.test_authoring_export.AuthoringExportCandidateTests.test_missing_checkpoint_disables_the_lane_with_an_execution_return_action",
            "tests.test_authoring_export.AuthoringExportCandidateTests.test_unsaved_review_disables_the_lane_with_a_review_return_action",
        ),
    },
    {
        "id": "EXPT-06",
        "statement": "After validation, an author can freeze an immutable task version referencing one or two reviewed demonstration lanes and hand it to New Eval without treating demonstration verdicts as results for the newly evaluated model.",
        "evidence": "handoff_without_demonstration_results",
        "owners": (
            "tests.test_authoring_export_handoff.AuthoringExportHandoffTracerTests.test_ready_version_returns_safe_read_only_handoff",
            "tests.test_authoring_export_handoff.AuthoringExportEvalAdmissionTests.test_version_backed_eval_uses_frozen_contract_and_fresh_runs",
            "tests.test_authoring_export_browser.AuthoringExportEndToEndTests.test_handoff_carries_the_version_without_demonstration_results",
        ),
    },
)


class AuthoringExportRequirementClosureTests(unittest.TestCase):
    """Every v1 export requirement maps to executed owners and to live evidence from a real Author-Kit."""

    @classmethod
    def setUpClass(cls):
        cls.journey = reference_author_kit(2)
        cls.findings = reference_preflight_findings()
        with zipfile.ZipFile(io.BytesIO(cls.journey["archive"])) as archive:
            cls.names = archive.namelist()
            cls.members = {name: archive.read(name) for name in cls.names}

    @staticmethod
    def _resolve_owner(owner: str):
        module_name, class_name, method_name = owner.rsplit(".", 2)
        owning_class = getattr(__import__(module_name, fromlist=[class_name]), class_name)
        if not issubclass(owning_class, unittest.TestCase):
            raise TypeError(f"{owner} does not name a test case")
        method = getattr(owning_class, method_name)
        if not callable(method):
            raise TypeError(f"{owner} does not name a test method")
        return method

    def _evidence_author_kit_layout(self):
        task = json.loads(self.members["task/task.json"])
        self.assertEqual(task["id"], self.journey["draft"]["id"])
        self.assertEqual(task["revision"], self.journey["draft"]["revision"])
        self.assertEqual([round_item["position"] for round_item in task["rounds"]], [1, 2])
        self.assertEqual(self.members["task/prompts.md"].decode("utf-8").count("## Round"), 2)
        scoring = json.loads(self.members["task/scoring-points.json"])
        self.assertEqual([entry["round_position"] for entry in scoring], [1, 2])
        self.assertTrue(all(entry["scoring_points"] for entry in scoring))
        for ordinal in (1, 2):
            provenance = json.loads(self.members[f"lanes/lane-{ordinal}/provenance.json"])
            self.assertEqual(provenance["lane_ordinal"], ordinal)
            self.assertTrue(provenance["adapter_id"])
            self.assertTrue(provenance["adapter_version"])
            self.assertIn("generation_parameters", provenance)
            for position in (1, 2):
                reference = json.loads(self.members[f"lanes/lane-{ordinal}/cp{position}/manifest.json"])
                self.assertTrue(reference["files"])

    def _evidence_merged_comparison_columns(self):
        comparison = self.members["comparison/merged-comparison.md"].decode("utf-8")
        scoring = json.loads(self.members["task/scoring-points.json"])
        heads = self.journey["frozen"]["frozen_source"]["review_heads"]
        regression_points = {item["scoring_point_id"] for item in heads if item["scope"] == "final_regression"}
        headers = [line for line in comparison.splitlines() if line.startswith("| Scoring point |")]
        rows = [
            line for line in comparison.splitlines()
            if line.startswith("| ") and not line.startswith("| Scoring point |") and not line.startswith("| --- |")
        ]
        self.assertTrue(regression_points)
        self.assertIn("## Final regression", comparison)
        self.assertEqual(len(headers), len(scoring) + 1)
        self.assertTrue(all(header.count("Lane ") == 2 for header in headers))
        self.assertEqual(len(rows), sum(len(entry["scoring_points"]) for entry in scoring) + len(regression_points))
        for row in rows:
            cells = [cell.strip() for cell in row.strip("|").split("|")]
            self.assertEqual(len(cells), 3)
            for cell in cells[1:]:
                self.assertTrue(cell.startswith("pass;"))
                self.assertIn("观察备注", cell)
                self.assertIn("Ada", cell)
                self.assertIn("checkpoint ", cell)

    def _evidence_unmixed_checkpoints(self):
        seen = {}
        for ordinal in (1, 2):
            for position in (1, 2):
                manifest = json.loads(self.members[f"lanes/lane-{ordinal}/cp{position}/manifest.json"])
                self.assertEqual([entry["path"] for entry in manifest["files"]], ["index.html"])
                payload = self.members[f"lanes/lane-{ordinal}/cp{position}/game/index.html"]
                self.assertEqual(hashlib.sha256(payload).hexdigest(), manifest["files"][0]["sha256"])
                seen[(ordinal, position)] = payload
        self.assertEqual(len(set(seen.values())), 4)

    def _evidence_manifested_download(self):
        manifest = json.loads(self.members["manifest.json"])
        listed = {entry["path"] for entry in manifest["files"]}
        self.assertEqual(set(self.names) - {"manifest.json"}, listed - {"manifest.json"})
        for entry in manifest["files"]:
            self.assertEqual(entry["size"], len(self.members[entry["path"]]))
            self.assertEqual(entry["sha256"], hashlib.sha256(self.members[entry["path"]]).hexdigest())
        for excluded in (".env", "node_modules", "__pycache__", ".git/", ".DS_Store", "owner_token"):
            self.assertFalse([name for name in self.names if excluded in name])
        self.assertEqual(
            hashlib.sha256(self.journey["archive"]).hexdigest(),
            self.journey["version"]["archive_sha256"],
        )

    def _evidence_validation_before_packaging(self):
        unreviewed = self.findings["unreviewed"]
        broken = self.findings["broken_checkpoint"]
        self.assertEqual(unreviewed["state"], "blocked")
        self.assertEqual(broken["state"], "blocked")
        codes = {issue["code"] for issue in unreviewed["blockers"]}
        self.assertIn("review_unsaved", codes)
        self.assertIn("final_regression_unsaved", codes)
        self.assertIn("checkpoint_not_ready", {issue["code"] for issue in broken["blockers"]})
        self.assertEqual(self.findings["versions"], 0)

    def _evidence_handoff_without_demonstration_results(self):
        handoff = self.journey["handoff"]
        self.assertEqual(handoff["version_id"], self.journey["version"]["id"])
        self.assertEqual([lane["ordinal"] for lane in handoff["lanes"]], [1, 2])
        payload = json.dumps(handoff, ensure_ascii=False)
        for demonstration in ("verdict", "note", "reviewer", "review_heads", "观察备注", "Ada"):
            self.assertNotIn(demonstration, payload)

    def test_the_ledger_covers_every_v1_export_requirement_in_order(self):
        self.assertEqual(
            [row["id"] for row in EXPT_OWNER_LEDGER],
            [f"EXPT-0{number}" for number in range(1, 7)],
        )
        for row in EXPT_OWNER_LEDGER:
            self.assertTrue(row["statement"].endswith("."))
            self.assertTrue(row["owners"])

    def test_every_requirement_owner_resolves_to_a_real_test_method(self):
        for row in EXPT_OWNER_LEDGER:
            for owner in row["owners"]:
                with self.subTest(requirement=row["id"], owner=owner):
                    self.assertTrue(callable(self._resolve_owner(owner)))

    def test_the_owner_resolver_rejects_a_requirement_whose_owner_is_missing(self):
        for missing in (
            "tests.test_authoring_export.AuthoringExportJourneyTests.test_owner_that_was_never_written",
            "tests.test_authoring_export.RequirementOwnerThatWasNeverWritten.test_one_lane_journey_downloads_a_verifiable_author_kit",
            "tests.test_authoring_export.EXPT_OWNER_LEDGER.test_one_lane_journey_downloads_a_verifiable_author_kit",
        ):
            with self.subTest(owner=missing), self.assertRaises((AttributeError, TypeError)):
                self._resolve_owner(missing)

    def test_every_requirement_has_live_evidence_in_the_real_author_kit(self):
        for row in EXPT_OWNER_LEDGER:
            with self.subTest(requirement=row["id"]):
                getattr(self, f"_evidence_{row['evidence']}")()


class AuthoringExportArchiveSecurityTests(unittest.TestCase):
    def test_unsafe_names_and_source_links_fail_closed(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            secret = root / ".env"
            secret.write_text("PRIVATE=never-export", encoding="utf-8")
            with self.assertRaises(authoring_exports.AuthoringExportError) as raised:
                authoring_exports._read_verified_file(root, "../outside", 1, "0" * 64)
            self.assertEqual(raised.exception.code, "artifact_unsafe")
            self.assertEqual(authoring_exports._excluded_reason(".env"), ".env")
            self.assertEqual(authoring_exports._excluded_reason("tools/node_modules/three.js"), "node_modules")
            self.assertEqual(authoring_exports._excluded_reason(".GIT/config"), ".git")
            for content in ("index.html", "data/levels.json", "assets/cache/atlas.png", "state/save.json"):
                self.assertIsNone(authoring_exports._excluded_reason(content), content)
            self.assertFalse(authoring_exports._safe_relative_path("../outside"))
            self.assertFalse(authoring_exports._safe_relative_path("C:/outside"))
            self.assertFalse(authoring_exports._safe_relative_path("folder\\outside"))


class AuthoringExportStartupWiringTests(unittest.TestCase):
    """A recovery pass nothing calls cannot recover anything, and no service-level test can see that."""

    def test_startup_runs_every_authoring_recovery_pass(self):
        from app import main

        recoveries = []

        def record(name):
            async def run(*args, **_kwargs):
                recoveries.append(name)
            return run

        async def start_and_stop():
            with tempfile.TemporaryDirectory() as temporary_directory:
                root = Path(temporary_directory)
                with patch.object(main.settings, "sandbox_dir", root / "sandbox"), patch.object(
                    main.settings, "data_dir", root / "data",
                ), patch.object(main.settings, "preview_server_enabled", False), patch.object(
                    main, "init_db", record("init_db"),
                ), patch.object(main, "recover_authoring_lane_provisioning", record("lanes")), patch.object(
                    main, "recover_authoring_execution", record("execution"),
                ), patch.object(main.authoring_batch, "recover_batches", record("batches")), patch.object(
                    main, "recover_export_publications", record("exports"),
                ), patch.object(
                    main.authoring_execution, "shutdown_authoring_execution", record("shutdown"),
                ):
                    async with main.lifespan(main.app):
                        pass

        asyncio.run(start_and_stop())
        self.assertEqual(recoveries, ["init_db", "lanes", "execution", "batches", "exports", "shutdown"])


class AuthoringExportPublicationRecoveryTests(AuthoringExportTracerTests):
    def _seed_building_version(self) -> AuthoringExportVersion:
        async def seed():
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

        return asyncio.run(seed())

    def test_recovery_reopens_a_version_whose_build_died_before_publication(self):
        version = self._seed_building_version()
        export_root = Path(self.temporary_directory.name) / "interrupted-exports"
        with patch.object(authoring_exports.settings, "sandbox_dir", export_root):
            stage = authoring_exports._stage_path(version)
            stage.mkdir(parents=True)
            (stage / authoring_exports.ARCHIVE_STAGE_MARKER).write_bytes(
                authoring_exports._canonical_json(authoring_exports._stage_identity(version)),
            )
            asyncio.run(authoring_exports.recover_export_publications(self.sessions))

            async def recovered_state():
                async with self.sessions() as session:
                    return await session.get(AuthoringExportVersion, version.id)

            recovered = asyncio.run(recovered_state())
            self.assertFalse(stage.exists())
        self.assertEqual(recovered.state, "frozen")
        self.assertEqual(recovered.failure_code, "archive_interrupted")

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

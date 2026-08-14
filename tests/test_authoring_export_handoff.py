import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select

from app.models import EvalTask, JudgeResult, ModelRun
from app.services import authoring_exports
from tests.test_authoring_export import AuthoringExportTracerTests


class AuthoringExportHandoffTracerTests(AuthoringExportTracerTests):
    def _export_path(self, suffix: str = "") -> str:
        return (
            f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/export{suffix}"
        )

    def _freeze_ready_version(self, *, tamper: bool = False) -> str:
        asyncio.run(self._seed_final_round())
        with patch("app.services.authoring_execution._verify_checkpoint", return_value=True):
            self._save_complete_review()
            preflight = self.client.post(
                self._export_path("/preflight"),
                json={"selected_lane_ids": [self.lane_id]},
            )
        self.assertEqual(preflight.status_code, 200, preflight.text)
        frozen = self.client.post(
            self._export_path("/freeze"),
            json={
                "selected_lane_ids": [self.lane_id],
                "expected_source_fingerprint": preflight.json()["source_fingerprint_sha256"],
            },
        )
        self.assertEqual(frozen.status_code, 201, frozen.text)

        async def mark_ready() -> None:
            async with self.sessions() as session:
                version = await session.get(
                    authoring_exports.AuthoringExportVersion,
                    frozen.json()["id"],
                )
                version.state = "ready"
                version.download_name = "author-kit-safe.zip"
                if tamper:
                    version.frozen_source_json = {
                        **version.frozen_source_json,
                        "private_launch": "DO_NOT_DISCLOSE",
                    }
                await session.commit()

        asyncio.run(mark_ready())
        return frozen.json()["id"]

    def test_ready_version_returns_safe_read_only_handoff(self):
        version_id = self._freeze_ready_version()

        async def counts() -> tuple[int, int, int]:
            async with self.sessions() as session:
                return (
                    await session.scalar(select(func.count()).select_from(EvalTask)),
                    await session.scalar(select(func.count()).select_from(ModelRun)),
                    await session.scalar(select(func.count()).select_from(JudgeResult)),
                )

        async def handoff():
            async with self.sessions() as session:
                return await authoring_exports.get_export_handoff(
                    session,
                    self.draft_id,
                    self.lane_set_id,
                    version_id,
                )

        before = asyncio.run(counts())
        with patch(
            "app.services.authoring_exports.resolve_export_download",
            new_callable=AsyncMock,
            return_value=(Path("author-kit-safe.zip"), "author-kit-safe.zip"),
        ) as resolve_archive:
            handoff = asyncio.run(handoff())
        self.assertEqual(asyncio.run(counts()), before)
        resolve_archive.assert_awaited_once()
        self.assertEqual(handoff["version_id"], version_id)
        self.assertIn("source_fingerprint_sha256", handoff)
        self.assertIn("task", handoff)
        self.assertIn("lanes", handoff)
        self.assertNotIn("private_launch", json.dumps(handoff, ensure_ascii=False))
        self.assertNotIn("frozen_source", handoff)

    def test_non_ready_or_wrong_aggregate_version_has_typed_recovery(self):
        version_id = self._freeze_ready_version()

        async def resolve(draft_id: str, lane_set_id: str):
            async with self.sessions() as session:
                return await authoring_exports.get_export_handoff(
                    session,
                    draft_id,
                    lane_set_id,
                    version_id,
                )

        with self.assertRaises(authoring_exports.AuthoringExportError) as raised:
            asyncio.run(resolve("wrong-draft", self.lane_set_id))
        self.assertEqual(raised.exception.code, "not_found")

    def test_tampered_source_is_rejected_without_disclosure(self):
        version_id = self._freeze_ready_version(tamper=True)

        async def handoff():
            async with self.sessions() as session:
                return await authoring_exports.get_export_handoff(
                    session,
                    self.draft_id,
                    self.lane_set_id,
                    version_id,
                )

        with patch(
            "app.services.authoring_exports.resolve_export_download",
            new_callable=AsyncMock,
            return_value=(Path("author-kit-safe.zip"), "author-kit-safe.zip"),
        ):
            with self.assertRaises(authoring_exports.AuthoringExportError) as raised:
                asyncio.run(handoff())
        self.assertEqual(raised.exception.code, "stale_fingerprint")


if __name__ == "__main__":
    unittest.main()

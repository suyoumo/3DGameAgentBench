import asyncio
import json
import tomllib
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from arena_authoring.services import authoring_exports
from arena_authoring.plugin import descriptor
from arena_authoring.schemas import PluginManifestResponse
from tests.test_authoring_export import AuthoringExportTracerTests


class AuthoringExportHandoffTracerTests(AuthoringExportTracerTests):
    def _export_path(self, suffix: str = "") -> str:
        return f"/api/drafts/{self.draft_id}/lane-sets/{self.lane_set_id}/export{suffix}"

    def _freeze_ready_version(self, *, tamper: bool = False) -> str:
        asyncio.run(self._seed_final_round())
        with patch("arena_authoring.services.authoring_execution._verify_checkpoint", return_value=True):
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
                version = await session.get(authoring_exports.AuthoringExportVersion, frozen.json()["id"])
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

        async def handoff():
            async with self.sessions() as session:
                return await authoring_exports.get_export_handoff(
                    session,
                    self.draft_id,
                    self.lane_set_id,
                    version_id,
                )

        with patch(
            "arena_authoring.services.authoring_exports.resolve_export_download",
            new_callable=AsyncMock,
            return_value=(Path("author-kit-safe.zip"), "author-kit-safe.zip"),
        ) as resolve_archive:
            payload = asyncio.run(handoff())
        resolve_archive.assert_awaited_once()
        self.assertEqual(payload["version_id"], version_id)
        self.assertIn("source_fingerprint_sha256", payload)
        self.assertIn("task", payload)
        self.assertIn("lanes", payload)
        self.assertNotIn("private_launch", json.dumps(payload, ensure_ascii=False))
        self.assertNotIn("frozen_source", payload)

    def test_plugin_api_returns_verified_evaluation_handoff(self):
        version_id = self._freeze_ready_version()
        path = (
            f"/api/plugin/v1/handoffs/{self.draft_id}/"
            f"{self.lane_set_id}/{version_id}"
        )
        with patch(
            "arena_authoring.services.authoring_exports.resolve_export_download",
            new_callable=AsyncMock,
            return_value=(Path("author-kit-safe.zip"), "author-kit-safe.zip"),
        ):
            response = self.client.get(path)

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["version_id"], version_id)
        self.assertTrue(payload["evaluation_contract"]["display_title"])
        self.assertIn("Round 1:", payload["evaluation_contract"]["prompt"])
        self.assertTrue(payload["evaluation_contract"]["criteria"])

    def test_non_ready_or_wrong_aggregate_version_has_typed_recovery(self):
        version_id = self._freeze_ready_version()

        async def resolve(draft_id: str, lane_set_id: str):
            async with self.sessions() as session:
                return await authoring_exports.get_export_handoff(session, draft_id, lane_set_id, version_id)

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
            "arena_authoring.services.authoring_exports.resolve_export_download",
            new_callable=AsyncMock,
            return_value=(Path("author-kit-safe.zip"), "author-kit-safe.zip"),
        ):
            with self.assertRaises(authoring_exports.AuthoringExportError) as raised:
                asyncio.run(handoff())
        self.assertEqual(raised.exception.code, "stale_fingerprint")


class AuthoringExportHandoffContractTests(unittest.TestCase):
    def test_package_exposes_lightweight_plugin_descriptor(self):
        root = Path(__file__).resolve().parents[1]
        package = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(
            package["project"]["entry-points"]["arena.plugins"]["authoring"],
            "arena_authoring.plugin:descriptor",
        )
        manifest = descriptor()
        self.assertEqual(manifest["id"], "arena-authoring")
        self.assertEqual(manifest["kind"], "sidecar-webapp")
        self.assertEqual(manifest["protocol_version"], 1)
        self.assertEqual(manifest["data_dir_name"], "authoring")
        self.assertEqual(manifest["sandbox_dir_name"], "authoring")
        PluginManifestResponse.model_validate(manifest)

    def test_frontend_uses_host_event_instead_of_eval_database_coupling(self):
        root = Path(__file__).resolve().parents[1]
        source = (root / "arena_authoring" / "static" / "app.js").read_text(encoding="utf-8")
        models = (root / "arena_authoring" / "models.py").read_text(encoding="utf-8")
        self.assertIn("arena-authoring:handoff", source)
        self.assertIn("export_version_id", source)
        self.assertIn("new URL(document.referrer).origin", source)
        self.assertNotIn("postMessage({type: 'arena-authoring:handoff', ...detail}, '*')", source)
        self.assertNotIn("class EvalTask", models)
        self.assertNotIn("EvalTaskAuthoringSource", models)

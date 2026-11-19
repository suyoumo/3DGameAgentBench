import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Base, EvalTaskPluginSource
from app.plugin_host import discover_plugins
from app.routers.eval_router import create_eval
from app.schemas import CreateEvalRequest


CONTRACT = {
    "display_title": "Plugin task",
    "prompt": "Round 1:\nBuild a scene",
    "criteria": [{
        "id": "point-1",
        "description": "create — scene renders",
        "check_type": "visual",
        "verification_hint": "create",
    }],
}


class AuthoringPluginEvalTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        database = Path(self.temporary_directory.name) / "arena.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{database}")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

        async def create_tables():
            async with self.engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)

        asyncio.run(create_tables())

    def tearDown(self):
        asyncio.run(self.engine.dispose())
        self.temporary_directory.cleanup()

    @staticmethod
    def source(plugin_id: str = "arena-authoring") -> dict:
        return {
            "plugin_id": plugin_id,
            "draft_id": "draft-1",
            "lane_set_id": "lanes-1",
            "version_id": "version-1",
            "source_fingerprint_sha256": "a" * 64,
        }

    def test_eval_uses_plugin_contract_and_persists_generic_provenance(self):
        async def admit():
            async with self.sessions() as session:
                request = CreateEvalRequest(
                    scoring_mode="legacy",
                    authoring_source=self.source(),
                    harness_pairs=[{
                        "harness_id": "kimi+kimi-k3",
                        "display_name": "Fresh Kimi",
                    }],
                )
                response = await create_eval(request, BackgroundTasks(), session)
                provenance = (await session.execute(select(EvalTaskPluginSource))).scalar_one()
                return response, provenance

        with patch(
            "app.routers.eval_router.plugin_registry.resolve_handoff",
            new_callable=AsyncMock,
            return_value=CONTRACT,
        ) as resolve:
            response, provenance = asyncio.run(admit())

        resolve.assert_awaited_once()
        self.assertEqual(response.prompt, CONTRACT["prompt"])
        self.assertEqual(response.display_title, CONTRACT["display_title"])
        self.assertEqual(provenance.plugin_id, "arena-authoring")
        self.assertEqual(provenance.source_version_id, "version-1")
        self.assertEqual(provenance.source_fingerprint_sha256, "a" * 64)

    def test_unknown_plugin_is_rejected_before_database_mutation(self):
        async def admit():
            async with self.sessions() as session:
                request = CreateEvalRequest(
                    scoring_mode="legacy",
                    authoring_source=self.source("unknown"),
                    harness_pairs=[{
                        "harness_id": "kimi+kimi-k3",
                        "display_name": "Fresh Kimi",
                    }],
                )
                await create_eval(request, BackgroundTasks(), session)

        with self.assertRaises(HTTPException) as raised:
            asyncio.run(admit())
        self.assertEqual(raised.exception.status_code, 422)


class AuthoringPluginBoundaryTests(unittest.TestCase):
    def test_entry_point_discovers_standalone_module(self):
        manifest = discover_plugins()["arena-authoring"]
        self.assertEqual(manifest["kind"], "sidecar-webapp")
        self.assertEqual(manifest["protocol_version"], 1)

    def test_root_frontend_is_an_iframe_host_not_an_authoring_copy(self):
        root = Path(__file__).resolve().parents[1]
        index = (root / "app" / "static" / "index.html").read_text(encoding="utf-8")
        host = (root / "app" / "static" / "plugin_host.js").read_text(encoding="utf-8")
        main = (root / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn('id="authoring-plugin-frame"', index)
        self.assertNotIn('id="draft-workspace"', index)
        self.assertIn("event.origin !== authoringPluginOrigin", host)
        self.assertNotIn("postMessage", host)
        self.assertNotIn("authoring_router", main)

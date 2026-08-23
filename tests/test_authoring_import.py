import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import AuthoringAdapterSpec
from app.database import Base, get_db
from app.main import app
from app.services import authoring_imports


class AuthoringImportAPITests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        database_path = Path(self.temporary_directory.name) / "authoring-import.db"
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
        self.draft = self.client.post("/api/drafts").json()

    @staticmethod
    def adapter(adapter_id="fixture-import"):
        return AuthoringAdapterSpec(
            id=adapter_id,
            display_name="Fixture Import",
            kind="local_trusted",
            binary="fixture-cli",
            argv=("run",),
            prompt_transport="stdin",
            cwd_binding="workspace",
            environment_policy_id="fixture-policy",
            environment_allowlist=("PATH",),
            version_probe_argv=("--version",),
            generation_parameters={},
            capabilities={"filesystem": True, "network": False},
        )

    @staticmethod
    def imported_document():
        return {
            "title": "Imported fighter task",
            "rounds": [{
                "turn_type": "build" if index == 1 else "add",
                "prompt": f"Round {index} requirement",
                "scoring_points": [{
                    "point_id": f"fighter-r{index}-p01",
                    "category": "new",
                    "operation": f"Operate round {index}",
                    "expected_result": f"Observe round {index}",
                }],
            } for index in range(1, 6)],
        }

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.pop(get_db, None)
        asyncio.run(self.engine.dispose())
        self.temporary_directory.cleanup()

    def test_import_rejects_unknown_adapter_without_mutating_draft(self):
        response = self.client.post(
            f"/api/drafts/{self.draft['id']}/import-preview",
            json={
                "base_revision": self.draft["revision"],
                "adapter_id": "missing-adapter",
                "source_text": "# Round 1\nBuild a game.",
            },
        )

        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.json()["detail"]["code"], "adapter_unavailable")
        reopened = self.client.get(f"/api/drafts/{self.draft['id']}").json()
        self.assertEqual(reopened["revision"], self.draft["revision"])
        self.assertEqual(reopened["rounds"], self.draft["rounds"])

    def test_import_rejects_stale_revision_before_launch(self):
        response = self.client.post(
            f"/api/drafts/{self.draft['id']}/import-preview",
            json={
                "base_revision": self.draft["revision"] + 1,
                "adapter_id": "codex+gpt-5.6-sol",
                "source_text": "# Round 1\nBuild a game.",
            },
        )

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["detail"]["code"], "stale_revision")

    def test_import_uses_selected_adapter_and_returns_unsaved_strict_document(self):
        captured = {}

        async def write_result(spec, workspace):
            captured["adapter_id"] = spec.id
            captured["workspace"] = workspace
            captured["source"] = (workspace / "source.md").read_text(encoding="utf-8")
            (workspace / "draft.json").write_text(
                json.dumps(self.imported_document()), encoding="utf-8"
            )

        spec = self.adapter()
        availability = SimpleNamespace(eligible=True, version="fixture 1.0")
        sandbox = Path(self.temporary_directory.name) / "sandbox"
        with patch.object(authoring_imports.settings, "sandbox_dir", sandbox), patch.object(
            authoring_imports.authoring_adapters, "get_authoring_adapter_spec", return_value=spec
        ), patch.object(
            authoring_imports.authoring_adapters,
            "authoring_adapter_status",
            new=AsyncMock(return_value=availability),
        ), patch.object(authoring_imports, "_run_adapter", new=write_result):
            response = self.client.post(
                f"/api/drafts/{self.draft['id']}/import-preview",
                json={
                    "base_revision": self.draft["revision"],
                    "adapter_id": spec.id,
                    "source_text": "# Round 1\nA large imported task document.",
                },
            )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["adapter_id"], spec.id)
        self.assertEqual(body["adapter_version"], "fixture 1.0")
        self.assertEqual(body["title"], "Imported fighter task")
        self.assertEqual(len(body["rounds"]), 5)
        self.assertEqual(body["rounds"][4]["scoring_points"][0]["point_id"], "fighter-r5-p01")
        self.assertEqual(captured["adapter_id"], spec.id)
        self.assertEqual(captured["source"], "# Round 1\nA large imported task document.")
        self.assertFalse(captured["workspace"].exists())
        reopened = self.client.get(f"/api/drafts/{self.draft['id']}").json()
        self.assertEqual(reopened["revision"], self.draft["revision"])
        self.assertEqual(reopened["rounds"], self.draft["rounds"])

    def test_import_rejects_harness_output_with_extra_fields(self):
        async def write_invalid_result(spec, workspace):
            document = self.imported_document()
            document["unexpected"] = "not allowed"
            (workspace / "draft.json").write_text(json.dumps(document), encoding="utf-8")

        spec = self.adapter()
        availability = SimpleNamespace(eligible=True, version="fixture 1.0")
        sandbox = Path(self.temporary_directory.name) / "sandbox"
        with patch.object(authoring_imports.settings, "sandbox_dir", sandbox), patch.object(
            authoring_imports.authoring_adapters, "get_authoring_adapter_spec", return_value=spec
        ), patch.object(
            authoring_imports.authoring_adapters,
            "authoring_adapter_status",
            new=AsyncMock(return_value=availability),
        ), patch.object(authoring_imports, "_run_adapter", new=write_invalid_result):
            response = self.client.post(
                f"/api/drafts/{self.draft['id']}/import-preview",
                json={
                    "base_revision": self.draft["revision"],
                    "adapter_id": spec.id,
                    "source_text": "# Round 1\nA large imported task document.",
                },
            )

        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["detail"]["code"], "invalid_output")


if __name__ == "__main__":
    unittest.main()

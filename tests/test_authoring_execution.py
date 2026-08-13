import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import AuthoringAdapterSpec
from app.database import Base, get_db
from app.main import app
from app.services.authoring_adapters import AuthoringAdapterProbe
from app.services.authoring_lanes import settings as lane_settings


class _AuthoringExecutionFixture(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{self.root / 'execution.db'}")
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
        self.sandbox_patch = patch.object(lane_settings, "sandbox_dir", self.root / "sandbox")
        self.sandbox_patch.start()
        self.record_path = self.root / "harness-record.json"
        self.script_path = self.root / "fixture_harness.py"
        self.script_path.write_text(
            "import json, os, pathlib, sys\n"
            "prompt = sys.stdin.buffer.read()\n"
            "record = pathlib.Path(os.environ['AUTHORING_EXECUTION_RECORD'])\n"
            "record.write_text(json.dumps({'stdin': prompt.decode(), 'cwd': os.getcwd(), 'argv': sys.argv[1:], 'env_keys': sorted(os.environ)}), encoding='utf-8')\n"
            "workspace = pathlib.Path.cwd()\n"
            "(workspace / 'assets').mkdir(exist_ok=True)\n"
            "(workspace / 'index.html').write_text('<!doctype html><script src=\"assets/game.js\"></script>', encoding='utf-8')\n"
            "(workspace / 'assets' / 'game.js').write_bytes(b'fixture-game-bytes')\n",
            encoding="utf-8",
        )
        self.adapter = AuthoringAdapterSpec(
            id="fixture-execution",
            display_name="Fixture Execution",
            kind="built_in",
            binary=sys.executable,
            argv=(str(self.script_path),),
            prompt_transport="stdin",
            cwd_binding="workspace",
            environment_policy_id="fixture-policy",
            environment_allowlist=("AUTHORING_EXECUTION_RECORD",),
            version_probe_argv=("--version",),
            generation_parameters={},
            capabilities={"network": False},
        )
        self.environment_patch = patch.dict(os.environ, {"AUTHORING_EXECUTION_RECORD": str(self.record_path)})
        self.environment_patch.start()

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.pop(get_db, None)
        self.environment_patch.stop()
        self.sandbox_patch.stop()
        asyncio.run(self.engine.dispose())
        self.temporary_directory.cleanup()

    def ready_lane(self) -> tuple[dict, dict]:
        draft = self.client.post("/api/drafts").json()
        rounds = []
        for position, sentinel in enumerate((
            "ROUND-ONE-EXACT-PROMPT",
            "ROUND-TWO-MUST-NOT-LEAK",
            "ROUND-THREE-MUST-NOT-LEAK",
            "ROUND-FOUR-MUST-NOT-LEAK",
            "ROUND-FIVE-MUST-NOT-LEAK",
        ), start=1):
            prompt = f"Perform task {position} and observe result {position}. {sentinel}"
            rounds.append({
                "turn_type": "build",
                "prompt": prompt,
                "scoring_points": [{
                    "point_id": f"P-{position}",
                    "category": "new",
                    "operation": f"Perform task {position}",
                    "expected_result": f"observe result {position}",
                }],
            })
        saved = self.client.put(
            f"/api/drafts/{draft['id']}/snapshot",
            json={"base_revision": draft["revision"], "title": "Execution fixture", "rounds": rounds},
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["validation_status"], "ready", saved.text)
        with patch("app.services.authoring_adapters.AUTHORING_ADAPTER_SPECS", (self.adapter,)), patch(
            "app.services.authoring_adapters.probe_authoring_adapter",
            return_value=AuthoringAdapterProbe(available=True, version="fixture-cli 1.0"),
        ):
            lane_set = self.client.post(
                f"/api/drafts/{saved.json()['id']}/lane-sets",
                json={"base_revision": saved.json()["revision"], "selections": [{"adapter_id": self.adapter.id, "generation_parameters": {}}]},
            )
        self.assertEqual(lane_set.status_code, 201, lane_set.text)
        return saved.json(), lane_set.json()


class AuthoringExecutionTracerTests(_AuthoringExecutionFixture):
    def test_round_one_api_tracer_persists_attempt_and_checkpoint(self):
        draft, lane_set = self.ready_lane()
        lane = lane_set["lanes"][0]
        response = self.client.post(
            f"/api/drafts/{draft['id']}/lane-sets/{lane_set['id']}/lanes/{lane['id']}/rounds/1/attempts",
            json={"expected_draft_revision": draft["revision"], "expected_state_generation": 0},
        )
        self.assertEqual(response.status_code, 202, response.text)
        projection = self.client.get(f"/api/drafts/{draft['id']}/lane-sets/{lane_set['id']}/execution")
        self.assertEqual(projection.status_code, 200, projection.text)
        body = projection.json()
        self.assertEqual(body["lanes"][0]["status"], "succeeded")
        self.assertEqual(body["lanes"][0]["checkpoints"][0]["entry_path"], "index.html")
        self.assertEqual(body["lanes"][0]["checkpoints"][0]["file_count"], 2)
        stale = self.client.post(
            f"/api/drafts/{draft['id']}/lane-sets/{lane_set['id']}/lanes/{lane['id']}/rounds/1/attempts",
            json={"expected_draft_revision": draft["revision"], "expected_state_generation": 0},
        )
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertEqual(len(projection.json()["lanes"][0]["attempts"]), 1)


class AuthoringPromptIsolationTests(_AuthoringExecutionFixture):
    def test_round_one_process_receives_exact_current_prompt_only(self):
        draft, lane_set = self.ready_lane()
        lane = lane_set["lanes"][0]
        response = self.client.post(
            f"/api/drafts/{draft['id']}/lane-sets/{lane_set['id']}/lanes/{lane['id']}/rounds/1/attempts",
            json={"expected_draft_revision": draft["revision"], "expected_state_generation": 0},
        )
        self.assertEqual(response.status_code, 202, response.text)
        record = json.loads(self.record_path.read_text(encoding="utf-8"))
        self.assertEqual(record["stdin"], "Perform task 1 and observe result 1. ROUND-ONE-EXACT-PROMPT")
        self.assertNotIn("ROUND-TWO-MUST-NOT-LEAK", record["stdin"])
        self.assertNotIn("ROUND-THREE-MUST-NOT-LEAK", record["stdin"])
        self.assertNotIn("User request:", record["stdin"])

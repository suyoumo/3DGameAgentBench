import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import AuthoringAdapterSpec, Settings
from app.database import Base, get_db
from app.main import app
from app.services.authoring_adapters import AuthoringAdapterProbe
from app.services.authoring_lanes import settings as lane_settings


class AuthoringExecutionQuotaSettingsTests(unittest.TestCase):
    def _settings(self, overrides: dict[str, str] | None = None) -> Settings:
        with patch.dict(os.environ, overrides or {}, clear=True):
            return Settings()

    def test_exact_defaults_and_arena_environment_names(self):
        settings = self._settings()
        self.assertEqual(settings.authoring_attempt_wall_timeout_seconds, 3600)
        self.assertEqual(settings.authoring_log_max_bytes, 24576)
        self.assertEqual(settings.authoring_checkpoint_max_bytes, 536870912)

    def test_inclusive_boundaries_and_invalid_overrides_fail_validation(self):
        fields = (
            ("authoring_attempt_wall_timeout_seconds", "ARENA_AUTHORING_ATTEMPT_WALL_TIMEOUT_SECONDS", 1, 86400),
            ("authoring_log_max_bytes", "ARENA_AUTHORING_LOG_MAX_BYTES", 1024, 24576),
            ("authoring_checkpoint_max_bytes", "ARENA_AUTHORING_CHECKPOINT_MAX_BYTES", 1048576, 4294967296),
        )
        for field, environment_name, minimum, maximum in fields:
            with self.subTest(field=field, boundary="minimum"):
                self.assertEqual(getattr(self._settings({environment_name: str(minimum)}), field), minimum)
            with self.subTest(field=field, boundary="maximum"):
                self.assertEqual(getattr(self._settings({environment_name: str(maximum)}), field), maximum)
            for invalid in ("not-an-integer", str(minimum - 1), str(maximum + 1)):
                with self.subTest(field=field, invalid=invalid):
                    with self.assertRaises(ValidationError):
                        self._settings({environment_name: invalid})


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
        self.adapter_registry_patch = patch("app.services.authoring_adapters.AUTHORING_ADAPTER_SPECS", (self.adapter,))
        self.adapter_probe_patch = patch(
            "app.services.authoring_adapters.probe_authoring_adapter",
            return_value=AuthoringAdapterProbe(available=True, version="fixture-cli 1.0"),
        )
        self.adapter_registry_patch.start()
        self.adapter_probe_patch.start()
        self.environment_patch = patch.dict(os.environ, {"AUTHORING_EXECUTION_RECORD": str(self.record_path)})
        self.environment_patch.start()

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.pop(get_db, None)
        self.environment_patch.stop()
        self.adapter_probe_patch.stop()
        self.adapter_registry_patch.stop()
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


class AuthoringExecutionAPITests(_AuthoringExecutionFixture):
    def _start_url(self, draft: dict, lane_set: dict) -> str:
        return f"/api/drafts/{draft['id']}/lane-sets/{lane_set['id']}/lanes/{lane_set['lanes'][0]['id']}/rounds/1/attempts"

    def test_start_and_reload_use_id_only_public_contract(self):
        draft, lane_set = self.ready_lane()
        response = self.client.post(
            self._start_url(draft, lane_set),
            json={"expected_draft_revision": draft["revision"], "expected_state_generation": 0},
        )
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(set(response.json()), {"attempt_id", "state_generation"})
        reloaded = self.client.get(f"/api/drafts/{draft['id']}/lane-sets/{lane_set['id']}/execution")
        self.assertEqual(reloaded.status_code, 200, reloaded.text)
        rendered = json.dumps({"start": response.json(), "projection": reloaded.json()})
        for private in ("binary", "argv", "cwd", "environment", "owner_token", "workspace", "checkpoint_path", str(self.root)):
            self.assertNotIn(private, rendered)

    def test_cross_namespace_and_unavailable_adapter_fail_before_launch(self):
        draft, lane_set = self.ready_lane()
        other = self.client.post("/api/drafts").json()
        cross_draft = self.client.post(
            self._start_url({"id": other["id"]}, lane_set),
            json={"expected_draft_revision": 1, "expected_state_generation": 0},
        )
        self.assertEqual(cross_draft.status_code, 404, cross_draft.text)
        with patch(
            "app.services.authoring_adapters.authoring_adapter_status",
            new=AsyncMock(return_value=type("Status", (), {"eligible": False, "version": None})()),
        ):
            unavailable = self.client.post(
                self._start_url(draft, lane_set),
                json={"expected_draft_revision": draft["revision"], "expected_state_generation": 0},
            )
        self.assertEqual(unavailable.status_code, 503, unavailable.text)
        self.assertFalse(self.record_path.exists())

    def test_start_rejects_every_private_launch_metadata_family_before_service(self):
        draft, lane_set = self.ready_lane()
        payload = {"expected_draft_revision": draft["revision"], "expected_state_generation": 0}
        private_families = {
            "binary": "attacker-cli", "argv": ["--unsafe"], "cwd": "C:/secret", "env": {"TOKEN": "secret"},
            "probe": ["--version"], "probe_argv": ["--version"], "version_probe": "secret",
            "adapter_config": {"x": 1}, "environment_allowlist": ["TOKEN"], "allowlist": ["TOKEN"],
            "workspace_path": "C:/secret", "state_path": "C:/secret", "log_path": "C:/secret", "checkpoint_path": "C:/secret",
            "shell": True, "command": "unsafe", "command_string": "unsafe",
        }
        with patch("app.services.authoring_execution.start_round_attempt", new=AsyncMock()) as start:
            for field, value in private_families.items():
                with self.subTest(field=field):
                    response = self.client.post(self._start_url(draft, lane_set), json={**payload, field: value})
                    self.assertEqual(response.status_code, 422, response.text)
        start.assert_not_awaited()
        self.assertFalse(self.record_path.exists())

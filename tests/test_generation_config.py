import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from fastapi import BackgroundTasks, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.main import app
from app.database import Base
from app.config import generation_parameter_specs, validate_generation_parameters
from app.models import ModelRun
from app.routers.eval_router import create_eval
from app.routers.leaderboard_router import _run_variant
from app.routers.suite_router import SuiteRunConfig
from app.schemas import CreateEvalRequest, HarnessPair
from app.services.executor import apply_generation_parameters
from app.services.orchestrator import _run_slot


class GenerationConfigTests(unittest.TestCase):
    def test_harness_endpoint_exposes_frontend_capabilities(self):
        rows = TestClient(app).get("/api/harnesses").json()
        by_id = {row["id"]: row for row in rows}
        self.assertIn("temperature", by_id["qwencli+qwen3.7-plus"]["generation_parameters"])
        self.assertIn("max_tokens", by_id["kimi+kimi-k3"]["generation_parameters"])
        self.assertEqual(by_id["codex+gpt-5.6-sol"]["generation_parameters"], {})

    def test_harness_pair_validates_generation_ranges(self):
        pair = HarnessPair(
            harness_id="qwencli+qwen3.7-plus",
            display_name="temp variant",
            max_tokens=8192,
            temperature=0.3,
            concurrency=4,
        )
        self.assertEqual(pair.max_tokens, 8192)
        self.assertEqual(pair.temperature, 0.3)
        self.assertEqual(pair.concurrency, 4)

        with self.assertRaises(ValidationError):
            HarnessPair(harness_id="x", display_name="x", temperature=2.1)
        with self.assertRaises(ValidationError):
            HarnessPair(harness_id="x", display_name="x", concurrency=0)

    def test_capabilities_reject_controls_that_cli_cannot_apply(self):
        self.assertEqual(
            set(generation_parameter_specs("qwencli+qwen3.7-plus")),
            {"max_tokens", "temperature"},
        )
        self.assertEqual(generation_parameter_specs("codex+gpt-5.6-sol"), {})
        self.assertEqual(
            validate_generation_parameters(
                "codex+gpt-5.6-sol", max_tokens=4096, temperature=None,
            ),
            "Harness 'codex+gpt-5.6-sol' does not support max_tokens",
        )

    def test_qwen_parameters_merge_into_project_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            sandbox = Path(directory)
            path = sandbox / ".qwen" / "settings.json"
            path.parent.mkdir()
            path.write_text(json.dumps({"ui": {"theme": "dark"}}), encoding="utf-8")

            env = {}
            apply_generation_parameters(
                "qwencli+qwen3.7-plus",
                {"max_tokens": 16384, "temperature": 0.2},
                env,
                sandbox,
            )

            config = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(config["ui"], {"theme": "dark"})
            self.assertEqual(
                config["model"]["generationConfig"]["samplingParams"],
                {"max_tokens": 16384, "temperature": 0.2},
            )

    def test_opencode_and_kimi_use_isolated_environment_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            sandbox = Path(directory)
            open_env = {"OPENCODE_CONFIG_CONTENT": json.dumps({"share": "disabled"})}
            apply_generation_parameters(
                "opencode+glm-5.2",
                {"max_tokens": 32768, "temperature": 0.4},
                open_env,
                sandbox,
            )
            open_config = json.loads(open_env["OPENCODE_CONFIG_CONTENT"])
            self.assertEqual(open_config["share"], "disabled")
            self.assertEqual(open_config["agent"]["build"]["temperature"], 0.4)
            self.assertEqual(open_env["OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX"], "32768")

            kimi_env = {}
            apply_generation_parameters(
                "kimi+kimi-k3",
                {"max_tokens": 4096, "temperature": 0.7},
                kimi_env,
                sandbox,
            )
            self.assertEqual(kimi_env["KIMI_MODEL_MAX_COMPLETION_TOKENS"], "4096")
            self.assertEqual(kimi_env["KIMI_MODEL_TEMPERATURE"], "0.7")

    def test_suite_config_uses_typed_model_rows(self):
        req = SuiteRunConfig(
            suite_id="demo",
            harness_pairs=[{
                "harness_id": "kimi+kimi-k3",
                "display_name": "Kimi temp 0.2",
                "temperature": 0.2,
                "max_tokens": 8192,
                "concurrency": 3,
            }],
        )
        self.assertEqual(req.harness_pairs[0].temperature, 0.2)
        self.assertEqual(req.harness_pairs[0].concurrency, 3)

    def test_create_eval_persists_generation_config(self):
        async def scenario():
            engine = create_async_engine("sqlite+aiosqlite:///:memory:")
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            try:
                async with sessions() as session:
                    request = CreateEvalRequest(
                        scoring_mode="legacy",
                        prompt="Build a test game",
                        harness_pairs=[{
                            "harness_id": "kimi+kimi-k3",
                            "display_name": "Kimi controlled",
                            "max_tokens": 8192,
                            "temperature": 0.2,
                            "concurrency": 3,
                        }],
                    )
                    response = await create_eval(request, BackgroundTasks(), session)
                    run = (await session.execute(select(ModelRun))).scalar_one()
                    return response.runs[0].generation_config, run.metrics_json
            finally:
                await engine.dispose()

        response_config, stored_metrics = asyncio.run(scenario())
        self.assertEqual(response_config["max_tokens"], 8192)
        self.assertEqual(response_config["temperature"], 0.2)
        self.assertEqual(response_config["concurrency"], 3)
        self.assertEqual(stored_metrics["generation_config"], response_config)
        self.assertEqual(stored_metrics["scoring_mode"], "legacy")

    def test_create_eval_rejects_unsupported_controls(self):
        async def scenario():
            request = CreateEvalRequest(
                scoring_mode="legacy",
                prompt="Build a test game",
                harness_pairs=[{
                    "harness_id": "codex+gpt-5.6-sol",
                    "display_name": "Codex controlled",
                    "temperature": 0.2,
                }],
            )
            with self.assertRaises(HTTPException) as raised:
                await create_eval(request, BackgroundTasks(), None)
            self.assertEqual(raised.exception.status_code, 400)

        asyncio.run(scenario())

    def test_leaderboard_separates_sampling_variants(self):
        baseline = ModelRun(
            task_id="task", model="kimi+kimi-k3", display_name="Kimi",
            metrics_json={"generation_config": {"concurrency": 2}},
        )
        variant = ModelRun(
            task_id="task", model="kimi+kimi-k3", display_name="Kimi",
            metrics_json={"generation_config": {
                "temperature": 0.2, "max_tokens": 8192, "concurrency": 2,
            }},
        )

        baseline_id, baseline_name, baseline_config = _run_variant(baseline)
        variant_id, variant_name, variant_config = _run_variant(variant)
        self.assertEqual(baseline_id, "kimi+kimi-k3")
        self.assertEqual(baseline_name, "Kimi")
        self.assertEqual(baseline_config, {})
        self.assertNotEqual(variant_id, baseline_id)
        self.assertIn("temperature=0.2", variant_name)
        self.assertEqual(variant_config["max_tokens"], 8192)

    def test_shared_suite_row_semaphore_enforces_limit(self):
        async def scenario():
            active = 0
            peak = 0
            lock = asyncio.Lock()
            local = asyncio.Semaphore(20)
            shared = {"row-0": asyncio.Semaphore(2)}

            async def worker():
                nonlocal active, peak
                async with _run_slot(local, "row-0", shared):
                    async with lock:
                        active += 1
                        peak = max(peak, active)
                    await asyncio.sleep(0.01)
                    async with lock:
                        active -= 1

            await asyncio.gather(*(worker() for _ in range(8)))
            return peak

        self.assertEqual(asyncio.run(scenario()), 2)


if __name__ == "__main__":
    unittest.main()

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from arena_authoring.config import settings
from arena_authoring.database import Base
from arena_authoring.models import AuthoringBatch, AuthoringBatchTarget
from arena_authoring.services import authoring_results


class AuthoringResultsTests(unittest.TestCase):
    def test_terminal_target_materializes_game_named_result(self):
        async def exercise(root: Path):
            engine = create_async_engine(f"sqlite+aiosqlite:///{root / 'test.db'}")
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            session_factory = async_sessionmaker(engine, expire_on_commit=False)
            async with session_factory() as db:
                db.add(AuthoringBatch(
                    id="run-1",
                    source_root="/input/breakfast_table_dash_3d_817",
                    collection_key="c" * 64,
                    parser_adapter_id="parser",
                    target_adapter_ids_json=["geminicli+gemini-3.8-flash"],
                    concurrency=1,
                    status="completed",
                ))
                db.add(AuthoringBatchTarget(
                    id="target-1",
                    batch_id="run-1",
                    source_id="source-1",
                    game_key="breakfast_table_dash_3d_817",
                    source_fingerprint="f" * 64,
                    adapter_id="geminicli+gemini-3.8-flash",
                    status="completed",
                    current_round=9,
                    total_rounds=9,
                ))
                await db.commit()
                with patch.object(settings, "authoring_results_dir", root / "OUTPUT_DATA"):
                    destination = await authoring_results.materialize_target_result(db, "target-1")
            await engine.dispose()
            return destination

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = asyncio.run(exercise(root))
            self.assertEqual(
                destination,
                (
                    root
                    / "OUTPUT_DATA"
                    / "breakfast_table_dash_3d_817"
                    / "geminicli+gemini-3.8-flash"
                    / "run-1"
                ).resolve(),
            )
            run = json.loads((destination / "run.json").read_text(encoding="utf-8"))
            usage = json.loads((destination / "token-usage.json").read_text(encoding="utf-8"))

        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["game_name"], "breakfast_table_dash_3d_817")
        self.assertEqual(usage["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()

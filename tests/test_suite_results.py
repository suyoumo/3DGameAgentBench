"""Smoke test for GET /api/suites/{suite_id}/results.

The endpoint previously ignored its suite_id path parameter and returned every
completed task in the database; these tests pin the per-suite filtering.
"""
import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base, get_db
from app.main import app
from app.models import EvalTask, ModelRun


@pytest.fixture()
def client(tmp_path):
    # Temp-file DB (not :memory: — each aiosqlite connection would get its own).
    # TestClient is used WITHOUT `with`, so the FastAPI lifespan (init_db on the
    # production data/arena.db) never runs.
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def _setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with session_factory() as db:
            db.add_all([
                EvalTask(id="t-a1", prompt="build a lane dodger game", judge_model="judge",
                         suite_id="suite_a", prompt_id="p1", status="completed"),
                EvalTask(id="t-b1", prompt="build a chess game", judge_model="judge",
                         suite_id="suite_b", prompt_id="p1", status="completed"),
                EvalTask(id="t-a2", prompt="another suite_a prompt", judge_model="judge",
                         suite_id="suite_a", prompt_id="p2", status="failed"),
                ModelRun(id="r-a1", task_id="t-a1", model="harness_x", display_name="Harness X",
                         status="completed", score=0.8, generation_time_ms=1500),
                ModelRun(id="r-b1", task_id="t-b1", model="harness_x", display_name="Harness X",
                         status="completed", score=0.6, generation_time_ms=2000),
            ])
            await db.commit()

    asyncio.run(_setup())

    async def _get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _get_db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db, None)
        asyncio.run(engine.dispose())


def test_results_filtered_by_suite_id(client):
    rows = client.get("/api/suites/suite_a/results").json()
    # only the completed suite_a task — not the suite_b task, not the failed suite_a task
    assert [r["task_id"] for r in rows] == ["t-a1"]
    row = rows[0]
    assert row["harness"] == "Harness X"
    assert row["score"] == 0.8
    assert row["time_s"] == 1.5
    assert row["prompt_preview"].startswith("build a lane dodger")

    rows_b = client.get("/api/suites/suite_b/results").json()
    assert [r["task_id"] for r in rows_b] == ["t-b1"]


def test_results_unknown_suite_is_empty(client):
    resp = client.get("/api/suites/no_such_suite/results")
    assert resp.status_code == 200
    assert resp.json() == []

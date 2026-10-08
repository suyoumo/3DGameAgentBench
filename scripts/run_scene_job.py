"""CLI entry point for an existing scene-enabled imported task (no game generation)."""
import argparse
import asyncio
import json

from sqlalchemy import select

from app.database import async_session
from app.models import ModelRun
from app.services.scene_evaluation import run_scene_judging


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("task_id")
    args = parser.parse_args()
    async with async_session() as db:
        runs = (await db.execute(select(ModelRun).where(ModelRun.task_id == args.task_id))).scalars().all()
        if not runs or not all((r.metrics_json or {}).get("scene_harness") for r in runs):
            parser.error("task must contain only scene-enabled imported games")
    async def emit(task_id, event):
        print(json.dumps({"task_id": task_id, **event}, ensure_ascii=True), flush=True)
    await run_scene_judging(args.task_id, async_session, emit)


if __name__ == "__main__":
    asyncio.run(main())

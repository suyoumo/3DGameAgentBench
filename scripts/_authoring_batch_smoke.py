from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database import Base
from app.models import AuthoringBatchTarget, AuthoringLane
from app.schemas import AuthoringBatchStartRequest
from app.services import authoring_batch, authoring_execution


def folder_digest(path: Path) -> str:
    digest = hashlib.sha256()
    for file in sorted(item for item in path.rglob("*") if item.is_file()):
        digest.update(file.relative_to(path).as_posix().encode("utf-8"))
        digest.update(file.read_bytes())
    return digest.hexdigest()


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("root")
    parser.add_argument("game")
    parser.add_argument("--adapter", default="codex+gpt-5.6-sol")
    args = parser.parse_args()

    source_game = Path(args.root) / args.game
    source_before = folder_digest(source_game)
    smoke_root = Path(tempfile.mkdtemp(prefix="arena-authoring-batch-smoke-"))
    settings.sandbox_dir = smoke_root / "sandbox"
    engine = create_async_engine(f"sqlite+aiosqlite:///{(smoke_root / 'smoke.db').as_posix()}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    authoring_batch.async_session = sessions
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    print(json.dumps({"stage": "start", "smoke_root": str(smoke_root)}, ensure_ascii=False), flush=True)
    async with sessions() as db:
        with patch.object(authoring_batch, "schedule_batch"):
            batch = await authoring_batch.start_batch(db, AuthoringBatchStartRequest(
                root_path=args.root,
                parser_adapter_id=args.adapter,
                target_adapter_ids=[args.adapter],
                game_keys=[args.game],
                concurrency=1,
            ))
    target = batch["targets"][0]
    print(json.dumps({"stage": "source_frozen", "batch_id": batch["id"]}), flush=True)

    source_id = await _target_source_id(sessions, target["id"])
    await authoring_batch._prepare_game_targets(batch["id"], source_id, [args.adapter])
    print(json.dumps({"stage": "draft_and_lane_ready"}), flush=True)

    async with sessions() as db:
        row = await db.get(AuthoringBatchTarget, target["id"])
        projection = await authoring_execution.get_execution_projection(db, row.draft_id, row.lane_set_id)
        lane_projection = next(item for item in projection["lanes"] if item["lane_id"] == row.lane_id)
        await authoring_execution.start_round_attempt(
            db,
            row.draft_id,
            row.lane_set_id,
            row.lane_id,
            1,
            projection["draft_revision"],
            lane_projection["state_generation"],
        )
        draft_id, lane_set_id, lane_id = row.draft_id, row.lane_set_id, row.lane_id
    print(json.dumps({"stage": "round_1_started"}), flush=True)

    deadline = time.monotonic() + 900
    checkpoint = None
    while time.monotonic() < deadline:
        async with sessions() as db:
            projection = await authoring_execution.get_execution_projection(db, draft_id, lane_set_id)
        lane_projection = next(item for item in projection["lanes"] if item["lane_id"] == lane_id)
        checkpoint = next((
            item for item in lane_projection["checkpoints"]
            if item["round_position"] == 1 and item["publish_state"] == "ready" and item.get("preview_url")
        ), None)
        if checkpoint is not None:
            break
        if lane_projection["status"] in authoring_batch.TERMINAL_ATTEMPT_STATES:
            latest = lane_projection["attempts"][0] if lane_projection["attempts"] else {}
            raise RuntimeError(json.dumps({
                "status": lane_projection["status"],
                "reason": latest.get("terminal_reason"),
                "log_tail": latest.get("log_tail", []),
            }, ensure_ascii=False))
        await asyncio.sleep(2)
    if checkpoint is None:
        raise TimeoutError("round 1 did not publish within 900 seconds")

    async with sessions() as db:
        lane = await db.get(AuthoringLane, lane_id)
    checkpoint_root = (
        Path(settings.sandbox_dir) / "authoring-lanes" / lane_set_id
        / f"lane-{lane.ordinal}" / "checkpoints" / f"cp-1-{checkpoint['attempt_id']}"
    )
    source_after = folder_digest(source_game)
    result = {
        "stage": "round_1_ready",
        "batch_id": batch["id"],
        "draft_id": draft_id,
        "lane_set_id": lane_set_id,
        "lane_id": lane_id,
        "checkpoint_id": checkpoint["id"],
        "checkpoint_root": str(checkpoint_root),
        "index_exists": (checkpoint_root / "index.html").is_file(),
        "preview_url": checkpoint["preview_url"],
        "source_unchanged": source_before == source_after,
        "smoke_root": str(smoke_root),
    }
    print(json.dumps(result, ensure_ascii=False), flush=True)
    await authoring_execution.shutdown_authoring_execution()
    await engine.dispose()


async def _target_source_id(sessions, target_id: str) -> str:
    async with sessions() as db:
        return await db.scalar(select(AuthoringBatchTarget.source_id).where(AuthoringBatchTarget.id == target_id))


if __name__ == "__main__":
    asyncio.run(main())

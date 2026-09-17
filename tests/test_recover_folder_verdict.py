import asyncio
import importlib.util
import json
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from app.config import settings
from app.database import Base
from app.models import EvalTask, ModelRun, JudgeResult

spec = importlib.util.spec_from_file_location("recover_verdict", Path(__file__).resolve().parents[1] / "scripts/recover_folder_verdict.py")
recovery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery)


def test_recovery_preserves_raw_file_and_refuses_existing_judgments(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "sandbox_dir", tmp_path)
    async def scenario():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        try:
            async with factory() as db:
                task = EvalTask(prompt="test", judge_model="test", judge_harness="codex+gpt-5.6-sol",
                                status="unmeasurable", criteria_json=[{"id": "c", "description": "护盾"}])
                db.add(task)
                await db.flush()
                run = ModelRun(task_id=task.id, model="imported", display_name="test", status="unmeasurable",
                               error="UnicodeDecodeError: locale", metrics_json={"imported": True})
                db.add(run)
                await db.commit()
                directory = tmp_path / task.id / f"judge_{run.id}"
                directory.mkdir(parents=True)
                verdict = directory / "verdict.json"
                verdict.write_text(json.dumps([{"criterion_id": "c", "passed": True, "reasoning": "护盾正确"}], ensure_ascii=False), encoding="utf-8")
                (directory / "scene_info.json").write_text("{}", encoding="utf-8")
                (directory / "bt.cmd").touch()
                raw = verdict.read_bytes()
                assert (await recovery.recover(db, run.id))["score"] == 1
                assert run.status == "unmeasurable"
                result = await recovery.recover(db, run.id, apply=True)
                assert result["applied"] and run.score == 1 and task.status == "completed"
                rows = (await db.execute(select(JudgeResult))).scalars().all()
                assert len(rows) == 1 and rows[0].judge_reasoning == "护盾正确"
                assert verdict.read_bytes() == raw
                assert run.metrics_json["verdict_recovery"]["previous_error"].startswith("UnicodeDecodeError")
                with pytest.raises(ValueError):
                    await recovery.recover(db, run.id, apply=True)
        finally:
            await engine.dispose()
    asyncio.run(scenario())

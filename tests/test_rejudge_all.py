import asyncio
import json
import sys
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import EvalTask, ModelRun
from scripts import rejudge_all


@pytest.mark.parametrize(("suite_id", "judge_error"), [
    ("scene", None),
    ("scene", "judge failed"),
    (None, None),
])
def test_rejudge_all_dispatches_once_and_reports_each_sibling(
    tmp_path, monkeypatch, capsys, suite_id, judge_error,
):
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps({"a": {"old_score": 0.2}}))
    out = tmp_path / "changes.json"
    monkeypatch.setattr(rejudge_all, "BASELINE", baseline)
    monkeypatch.setattr(rejudge_all, "OUT", out)
    monkeypatch.setattr(sys, "argv", ["rejudge_all.py", "--concurrency", "2"])

    def run(run_id, task_id, *, mode="scene_harness", status="completed", score=None,
            artifact="index.html"):
        return ModelRun(
            id=run_id, task_id=task_id, model=run_id, display_name=run_id,
            status=status, score=score, generated_html_path=artifact,
            metrics_json={"scoring_mode": mode},
        )

    async def exercise():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        factory = async_sessionmaker(engine)
        monkeypatch.setattr(rejudge_all, "async_session", factory)

        async def judge(task_id, db_factory):
            assert task_id == "scene"
            if judge_error:
                raise RuntimeError(judge_error)
            async with db_factory() as db:
                (await db.get(ModelRun, "a")).score = 0.55
                (await db.get(ModelRun, "b")).score = 0.8
                await db.commit()

        mock_judge = AsyncMock(side_effect=judge)
        monkeypatch.setattr(rejudge_all, "run_rejudge", mock_judge)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with factory() as db:
                db.add_all([
                    EvalTask(id=task_id, prompt="fixture", judge_model="fixture",
                             suite_id=suite_id if task_id == "scene" else task_id)
                    for task_id in ("scene", "legacy", "mixed")
                ])
                db.add_all([
                    run("a", "scene", score=0.4),
                    run("b", "scene", status="unmeasurable"),
                    run("no-artifact", "scene", artifact=None),
                    run("legacy", "legacy", mode="legacy"),
                    run("mixed-scene", "mixed"),
                    run("mixed-legacy", "mixed", mode="legacy", status="failed"),
                ])
                await db.commit()
            assert await rejudge_all.main() == 0
            mock_judge.assert_awaited_once_with("scene", factory)
        finally:
            await engine.dispose()

    asyncio.run(exercise())
    reports = sorted(json.loads(out.read_text()), key=lambda row: row["run_id"])
    if judge_error:
        assert reports == [
            {"run_id": "a", "suite": suite_id, "old": 0.2, "new": None, "error": judge_error},
            {"run_id": "b", "suite": suite_id, "old": None, "new": None, "error": judge_error},
        ]
    else:
        assert reports == [
            {"run_id": "a", "suite": suite_id, "old": 0.2, "new": 0.55, "delta": 0.35},
            {"run_id": "b", "suite": suite_id, "old": None, "new": 0.8, "delta": None},
        ]
        summary = capsys.readouterr().out.split("biggest changes:\n", 1)[1]
        assert summary.splitlines()[0].split()[0] == (suite_id or "a")


def test_rejudge_all_rejects_zero_concurrency_before_db_access(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["rejudge_all.py", "--concurrency=0"])
    monkeypatch.setattr(rejudge_all, "BASELINE", tmp_path / "baseline.json")
    db = Mock(side_effect=AssertionError("invalid concurrency must not open the database"))
    monkeypatch.setattr(rejudge_all, "async_session", db)

    with pytest.raises(SystemExit) as error:
        asyncio.run(rejudge_all.main())

    assert error.value.code == 2
    assert "--concurrency must be at least 1" in capsys.readouterr().err
    db.assert_not_called()

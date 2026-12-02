"""Fault-injection tests for PR #208 §3.6: legacy rejudge must preserve prior accepted results."""
from __future__ import annotations

import asyncio
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.models import EvalTask, JudgeResult, ModelRun
from app.services import orchestrator
from app.services.scoring import JudgeUnmeasurable, STATUS_COMPLETED, STATUS_UNMEASURABLE


async def _make_db(tmp_path: Path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'arena.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def _seed_accepted_legacy_run(db_factory, sandbox_dir: Path, task_id: str, run_id: str):
    game_dir = sandbox_dir / task_id / run_id
    game_dir.mkdir(parents=True, exist_ok=True)
    html = game_dir / "index.html"
    html.write_text("<html><body>game</body></html>", encoding="utf-8")

    criteria = [
        {"id": "c1", "description": "Starts", "weight": 1.0},
        {"id": "c2", "description": "Scores", "weight": 1.0},
    ]
    async with db_factory() as db:
        db.add(EvalTask(
            id=task_id,
            prompt="build game",
            judge_model="mock",
            judge_harness="mock+judge",
            status=STATUS_COMPLETED,
            criteria_json=criteria,
        ))
        db.add(ModelRun(
            id=run_id,
            task_id=task_id,
            model="m1",
            display_name="M1",
            status=STATUS_COMPLETED,
            generated_html_path=str(html),
            score=1.0,
            metrics_json={"scoring_mode": "legacy", "scoring": {"status": "completed", "score": 1.0}},
        ))
        db.add(JudgeResult(
            run_id=run_id, criterion_id="c1", passed=True,
            evidence_type="log", judge_reasoning="old c1 pass",
        ))
        db.add(JudgeResult(
            run_id=run_id, criterion_id="c2", passed=True,
            evidence_type="log", judge_reasoning="old c2 pass",
        ))
        await db.commit()
    return criteria


def test_legacy_rejudge_preserves_prior_results_on_judge_failure(tmp_path, monkeypatch):
    """Failure before/during judge API call (auth/quota) must NOT wipe prior JudgeResult rows or score."""
    import app.services.deprecated.judge as dep_judge

    monkeypatch.setattr(orchestrator.settings, "sandbox_dir", tmp_path / "sandbox")

    async def _run():
        engine, db_factory = await _make_db(tmp_path)
        try:
            await _seed_accepted_legacy_run(db_factory, tmp_path / "sandbox", "t1", "r1")

            async def failing_judge(**kwargs):
                # Prior rows must STILL be intact in DB even while judge_run is executing!
                async with db_factory() as check_db:
                    rows = (await check_db.execute(
                        select(JudgeResult).where(JudgeResult.run_id == "r1")
                    )).scalars().all()
                    run_row = await check_db.get(ModelRun, "r1")
                    assert len(rows) == 2
                    assert run_row.score == 1.0
                raise JudgeUnmeasurable("quota", "provider quota exhausted")

            monkeypatch.setattr(dep_judge, "judge_run", failing_judge)
            await orchestrator.run_rejudge("t1", db_factory, allow_legacy=True)

            async with db_factory() as db:
                task = await db.get(EvalTask, "t1")
                run = await db.get(ModelRun, "r1")
                rows = (await db.execute(
                    select(JudgeResult).where(JudgeResult.run_id == "r1")
                )).scalars().all()
                assert task.status == STATUS_COMPLETED
                assert run.status == STATUS_COMPLETED
                assert run.score == 1.0
                assert len(rows) == 2
                assert {r.judge_reasoning for r in rows} == {"old c1 pass", "old c2 pass"}
                assert run.metrics_json["last_rejudge_failure"]["reason"] == "quota"
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_legacy_rejudge_preserves_prior_results_on_post_api_validation_error(tmp_path, monkeypatch):
    """Failure after API returns (malformed/unscorable verdict) must preserve prior accepted rows."""
    import app.services.deprecated.judge as dep_judge

    monkeypatch.setattr(orchestrator.settings, "sandbox_dir", tmp_path / "sandbox")

    async def _run():
        engine, db_factory = await _make_db(tmp_path)
        try:
            await _seed_accepted_legacy_run(db_factory, tmp_path / "sandbox", "t2", "r2")

            async def empty_verdict_judge(**kwargs):
                # score_run() raises JudgeUnmeasurable("no_verdict") on empty list
                return []

            monkeypatch.setattr(dep_judge, "judge_run", empty_verdict_judge)
            await orchestrator.run_rejudge("t2", db_factory, allow_legacy=True)

            async with db_factory() as db:
                run = await db.get(ModelRun, "r2")
                rows = (await db.execute(
                    select(JudgeResult).where(JudgeResult.run_id == "r2")
                )).scalars().all()
                assert run.status == STATUS_COMPLETED
                assert run.score == 1.0
                assert len(rows) == 2
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_legacy_rejudge_atomically_replaces_results_on_success(tmp_path, monkeypatch):
    """When new judgment succeeds, old rows are replaced atomically and last_rejudge_failure is cleared."""
    import app.services.deprecated.judge as dep_judge

    monkeypatch.setattr(orchestrator.settings, "sandbox_dir", tmp_path / "sandbox")

    async def _run():
        engine, db_factory = await _make_db(tmp_path)
        try:
            await _seed_accepted_legacy_run(db_factory, tmp_path / "sandbox", "t3", "r3")

            async def good_judge(**kwargs):
                return [
                    {"criterion_id": "c1", "passed": True, "evidence_type": "log", "judge_reasoning": "new c1"},
                    {"criterion_id": "c2", "passed": False, "evidence_type": "log", "judge_reasoning": "new c2"},
                ]

            monkeypatch.setattr(dep_judge, "judge_run", good_judge)
            await orchestrator.run_rejudge("t3", db_factory, allow_legacy=True)

            async with db_factory() as db:
                run = await db.get(ModelRun, "r3")
                rows = (await db.execute(
                    select(JudgeResult).where(JudgeResult.run_id == "r3")
                )).scalars().all()
                assert run.status == STATUS_COMPLETED
                assert run.score == 0.5
                assert len(rows) == 2
                assert {r.judge_reasoning for r in rows} == {"new c1", "new c2"}
                assert "last_rejudge_failure" not in (run.metrics_json or {})
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_legacy_first_judge_without_prior_results_marks_unmeasurable_on_failure(tmp_path, monkeypatch):
    """If there are NO prior accepted results, a judge failure still marks the run unmeasurable."""
    import app.services.deprecated.judge as dep_judge

    monkeypatch.setattr(orchestrator.settings, "sandbox_dir", tmp_path / "sandbox")

    async def _run():
        engine, db_factory = await _make_db(tmp_path)
        try:
            game_dir = tmp_path / "sandbox" / "t4" / "r4"
            game_dir.mkdir(parents=True, exist_ok=True)
            html = game_dir / "index.html"
            html.write_text("<html></html>", encoding="utf-8")
            async with db_factory() as db:
                db.add(EvalTask(
                    id="t4", prompt="build", judge_model="mock", judge_harness="mock+judge",
                    status=STATUS_UNMEASURABLE,
                    criteria_json=[{"id": "c1", "description": "Starts", "weight": 1.0}],
                ))
                db.add(ModelRun(
                    id="r4", task_id="t4", model="m1", display_name="M1",
                    status=STATUS_UNMEASURABLE, generated_html_path=str(html), score=None,
                    metrics_json={"scoring_mode": "legacy"},
                ))
                await db.commit()

            async def failing_judge(**kwargs):
                raise JudgeUnmeasurable("auth", "missing key")

            monkeypatch.setattr(dep_judge, "judge_run", failing_judge)
            await orchestrator.run_rejudge("t4", db_factory, allow_legacy=True)

            async with db_factory() as db:
                task = await db.get(EvalTask, "t4")
                run = await db.get(ModelRun, "r4")
                assert task.status == STATUS_UNMEASURABLE
                assert run.status == STATUS_UNMEASURABLE
                assert run.score is None
                assert run.unmeasurable_reason == "auth"
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_legacy_rejudge_rolls_back_and_preserves_prior_results_on_commit_error(tmp_path, monkeypatch):
    """Failure right at DB commit during replacement must roll back delete+insert and keep old rows."""
    import app.services.deprecated.judge as dep_judge

    monkeypatch.setattr(orchestrator.settings, "sandbox_dir", tmp_path / "sandbox")

    async def _run():
        engine, db_factory = await _make_db(tmp_path)
        try:
            await _seed_accepted_legacy_run(db_factory, tmp_path / "sandbox", "t5", "r5")

            async def good_judge(**kwargs):
                return [
                    {"criterion_id": "c1", "passed": False, "evidence_type": "log", "judge_reasoning": "new c1"},
                    {"criterion_id": "c2", "passed": False, "evidence_type": "log", "judge_reasoning": "new c2"},
                ]

            monkeypatch.setattr(dep_judge, "judge_run", good_judge)

            real_commit = AsyncSession.commit
            fail_once = {"armed": False, "fired": False}

            async def flaky_commit(self):
                # Trigger fault on the replacement commit (after judge_run succeeded)
                if fail_once["armed"] and not fail_once["fired"]:
                    fail_once["fired"] = True
                    raise RuntimeError("simulated disk full during commit")
                return await real_commit(self)

            async def arming_judge(**kwargs):
                fail_once["armed"] = True
                return await good_judge(**kwargs)

            monkeypatch.setattr(dep_judge, "judge_run", arming_judge)
            monkeypatch.setattr(AsyncSession, "commit", flaky_commit)

            await orchestrator.run_rejudge("t5", db_factory, allow_legacy=True)

            async with db_factory() as db:
                run = await db.get(ModelRun, "r5")
                rows = (await db.execute(
                    select(JudgeResult).where(JudgeResult.run_id == "r5")
                )).scalars().all()
                assert fail_once["fired"] is True
                assert run.status == STATUS_COMPLETED
                assert run.score == 1.0
                assert len(rows) == 2
                assert {r.judge_reasoning for r in rows} == {"old c1 pass", "old c2 pass"}
                assert run.metrics_json["last_rejudge_failure"]["reason"] == "judge_exception"
        finally:
            await engine.dispose()

    asyncio.run(_run())


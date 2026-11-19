import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database import Base
from app.models import EvalTask, JudgeResult, ModelRun
from app.services.deprecated import checkpoint_evaluation
from app.services import orchestrator
from app.services.deprecated.checkpoint_judge import EvaluationInterrupted


CRITERIA = [{"id": "C1", "description": "Player can move", "weight": 1}]


@pytest.fixture
def database(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/checkpoint.db")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    asyncio.run(setup())
    monkeypatch.setattr(settings, "sandbox_dir", tmp_path / "sandbox")
    monkeypatch.setattr(checkpoint_evaluation, "_active", set())
    yield factory
    asyncio.run(engine.dispose())


def make_task(factory, modes=("checkpoint_judge",)):
    async def create():
        task = EvalTask(prompt="Play", criteria_json=CRITERIA, judge_model="judge",
                        judge_harness="codex+gpt-5.6-sol", status="completed")
        async with factory() as db:
            db.add(task)
            await db.flush()
            run_ids = []
            for index, mode in enumerate(modes):
                run = ModelRun(
                    task_id=task.id, model=f"imported:{index}", display_name=str(index), status="completed",
                    metrics_json={"imported": True, "scoring_mode": mode,
                                  "scene_harness": mode == "scene_harness", "checkpoint_binding": None},
                )
                db.add(run)
                await db.flush()
                run_ids.append(run.id)
                root = settings.sandbox_dir / task.id / run.id
                root.mkdir(parents=True)
                (root / "index.html").write_text("game", encoding="utf-8")
                run.generated_html_path = str(root / "index.html")
            await db.commit()
            return task.id, run_ids

    return asyncio.run(create())


def state(factory, task_id, run_id):
    async def load():
        async with factory() as db:
            task = await db.get(EvalTask, task_id)
            run = await db.get(ModelRun, run_id)
            rows = (await db.execute(select(JudgeResult).where(JudgeResult.run_id == run_id))).scalars().all()
            return {
                "task_status": task.status, "run_status": run.status, "score": run.score,
                "metrics": run.metrics_json, "error": run.error,
                "rows": [(row.criterion_id, row.passed, row.fusion_metadata_json) for row in rows],
            }

    return asyncio.run(load())


async def success(**kwargs):
    return ([{"criterion_id": "C1", "passed": True, "confidence": 0.8,
              "evidence_type": "checkpoint_judge", "judge_reasoning": "Observed",
              "scene_status": "PASS", "start": "boss",
              "diagnostics": [{"id": "C1", "status": "PASS", "detail": "kept"}]}],
            {"evaluator": "checkpoint_judge", "directory": "attempt-1-deadbeef", "attempt": 1,
             "judge_harness": kwargs["harness_id"]})


def events():
    records = []

    async def emit(task_id, event):
        records.append((task_id, event))

    return emit, records


def test_publication_is_transactional_and_preserves_accepted_results(database, monkeypatch):
    task_id, [run_id] = make_task(database)
    emit, _ = events()
    monkeypatch.setattr(checkpoint_evaluation, "evaluate_checkpoint_judge", success)
    asyncio.run(checkpoint_evaluation.run_checkpoint_judging(task_id, database, emit))

    accepted = state(database, task_id, run_id)
    assert accepted["task_status"] == accepted["run_status"] == "completed"
    assert accepted["score"] == 1
    assert accepted["rows"][0][2]["diagnostics"] == [{"id": "C1", "status": "PASS", "detail": "kept"}]
    assert accepted["metrics"]["checkpoint_evidence"]["evaluator"] == "checkpoint_judge"
    assert "scene_evidence" not in accepted["metrics"]

    monkeypatch.setattr(checkpoint_evaluation, "score_run",
                        lambda *_: (_ for _ in ()).throw(ValueError("invalid result coverage")))
    asyncio.run(checkpoint_evaluation.run_checkpoint_judging(task_id, database, emit))

    failed = state(database, task_id, run_id)
    assert failed["rows"] == accepted["rows"]
    assert failed["score"] == accepted["score"] == 1
    assert failed["run_status"] == "completed"
    assert failed["metrics"]["checkpoint_evidence"] == accepted["metrics"]["checkpoint_evidence"]
    assert failed["metrics"]["evaluation_attempt"]["status"] == "failed"


def test_interrupted_attempt_resumes_with_saved_identity_and_no_remapping(database, monkeypatch):
    task_id, [run_id] = make_task(database)

    async def set_binding():
        async with database() as db:
            run = await db.get(ModelRun, run_id)
            run.metrics_json = {**run.metrics_json,
                                "checkpoint_binding": {"job_id": "job-1", "attempt_id": "attempt-3"}}
            await db.commit()

    asyncio.run(set_binding())
    acquired = []

    async def acquire(**kwargs):
        acquired.append(kwargs)
        return {"binding": {"binding_id": "frozen"}, "package": None}, {"status": "applied"}

    async def interrupt(**kwargs):
        error = EvaluationInterrupted("quota", "limit", step="group g1")
        error.directory = "attempt-1-deadbeef"
        raise error

    monkeypatch.setattr(checkpoint_evaluation, "acquire_plugin_starts", acquire)
    monkeypatch.setattr(checkpoint_evaluation, "evaluate_checkpoint_judge", interrupt)
    emit, records = events()
    asyncio.run(checkpoint_evaluation.run_checkpoint_judging(task_id, database, emit))

    interrupted = state(database, task_id, run_id)
    assert interrupted["run_status"] == "unmeasurable" and interrupted["score"] is None
    assert interrupted["rows"] == []
    assert interrupted["metrics"]["evaluation_attempt"] == {
        "status": "interrupted", "start": {"status": "applied"}, "error": "quota: limit",
        "reason": "quota", "directory": "attempt-1-deadbeef", "step": "group g1", "attempt": 1,
    }
    assert records[-2][1]["phase"] == "checkpoint_interrupted"
    assert acquired[0]["job_id"] == "job-1" and acquired[0]["attempt_id"] == "attempt-3"

    continued = []

    async def evaluate(**kwargs):
        continued.append(kwargs)
        return await success(**kwargs)

    monkeypatch.setattr(checkpoint_evaluation, "evaluate_checkpoint_judge", evaluate)
    asyncio.run(checkpoint_evaluation.run_checkpoint_judging(
        task_id, database, emit, continue_run_id=run_id,
    ))

    resumed = state(database, task_id, run_id)
    assert resumed["run_status"] == "completed" and resumed["score"] == 1, (resumed["error"], resumed["metrics"])
    assert len(acquired) == 1
    assert continued[0]["continue_from"] == (
        settings.sandbox_dir / task_id / f"judge_{run_id}" / "checkpoint-attempts" / "attempt-1-deadbeef"
    )
    assert "start_binding" not in continued[0]


def test_same_attempt_concurrent_continuation_is_serialized(database, monkeypatch):
    task_id, [run_id] = make_task(database)

    async def interrupted():
        async with database() as db:
            run = await db.get(ModelRun, run_id)
            run.metrics_json = {**run.metrics_json, "evaluation_attempt": {
                "status": "interrupted", "directory": "attempt-4-deadbeef",
            }}
            await db.commit()

    asyncio.run(interrupted())
    started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def evaluate(**kwargs):
        calls.append(kwargs)
        started.set()
        await release.wait()
        return await success(**kwargs)

    monkeypatch.setattr(checkpoint_evaluation, "evaluate_checkpoint_judge", evaluate)

    async def exercise():
        emit, _ = events()
        first = asyncio.create_task(checkpoint_evaluation.run_checkpoint_judging(
            task_id, database, emit, continue_run_id=run_id,
        ))
        await started.wait()
        second = asyncio.create_task(checkpoint_evaluation.run_checkpoint_judging(
            task_id, database, emit, continue_run_id=run_id,
        ))
        await second
        release.set()
        await first

    asyncio.run(exercise())
    assert len(calls) == 1


def test_dispatcher_legacy_boolean_compatibility_and_fail_closed(database, monkeypatch):
    legacy = SimpleNamespace(metrics_json={"scene_harness": False})
    scene = SimpleNamespace(metrics_json={"scene_harness": True})
    assert orchestrator.rejudge_scoring_mode([scene]) == "scene_harness"
    assert orchestrator.rejudge_scoring_mode([legacy], allow_legacy=True) == "legacy"
    with pytest.raises(ValueError, match="scoring_mode=legacy"):
        orchestrator.rejudge_scoring_mode([legacy])
    with pytest.raises(ValueError, match="No runs"):
        orchestrator.rejudge_scoring_mode([], allow_legacy=True)
    with pytest.raises(ValueError, match="Missing persisted scoring mode"):
        orchestrator.rejudge_scoring_mode([SimpleNamespace(metrics_json={})], allow_legacy=True)
    with pytest.raises(ValueError, match="cannot be rejudged"):
        orchestrator.rejudge_scoring_mode([
            SimpleNamespace(metrics_json={"scoring_mode": "legacy", "checkpoint_evidence": {}}),
        ], allow_legacy=True)

    task_id, _ = make_task(database, ("scene_harness", "legacy"))
    emit, records = events()
    monkeypatch.setattr(orchestrator, "emit_event", emit)

    async def unexpected(*args, **kwargs):
        pytest.fail("mixed modes must not dispatch a judge")

    monkeypatch.setattr(orchestrator, "_run_legacy_judging", unexpected)
    asyncio.run(orchestrator.run_rejudge(task_id, database, allow_legacy=True))
    assert records[-1][1]["phase"] == "failed"
    assert "Mixed scoring modes" in records[-1][1]["error"]

    unknown_id, _ = make_task(database, ("future_mode",))
    records.clear()
    asyncio.run(orchestrator.run_rejudge(unknown_id, database))
    assert records[-1][1]["phase"] == "failed"
    assert "Unknown scoring mode" in records[-1][1]["error"]

"""Transactional publication for rubric-driven scene evaluations."""
import asyncio
import os

from sqlalchemy import delete, select

from app.config import settings
from app.models import EvalTask, JudgeResult, ModelRun
from app.services.folder_eval import entry_path
from app.services.scene_harness import evaluate_scenes
from app.services.scoring import score_run


_active: set[str] = set()


def _claim(task_id):
    """OS-held lock also prevents a CLI job racing the web server's publication."""
    path = settings.sandbox_dir / task_id / ".scene-evaluation.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    handle.seek(0, 2)
    if handle.tell() == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


async def run_scene_judging(task_id, db_factory, emit):
    if task_id in _active:
        return
    claim = _claim(task_id)
    if claim is None:
        await emit(task_id, {"phase": "scene_busy", "detail": "This task already has an active scene evaluation."})
        return
    _active.add(task_id)
    try:
        async with db_factory() as db:
            task = await db.get(EvalTask, task_id)
            runs = (await db.execute(select(ModelRun).where(ModelRun.task_id == task_id))).scalars().all()
            completed = True
            for run in runs:
                async def on_step(info):
                    await emit(task_id, {"phase": "judge_step", "run_id": run.id, **info})
                try:
                    root = settings.sandbox_dir / task_id / run.id
                    results, evidence = await evaluate_scenes(
                        source=root, entry=entry_path(run.generated_html_path, root),
                        criteria=task.criteria_json, prompt=task.prompt,
                        destination=settings.sandbox_dir / task_id / f"judge_{run.id}" / "scene-attempts",
                        harness_id=task.judge_harness, timeout=task.judge_timeout or 900,
                        progress_harness=task.progress_harness,
                        record_video=task.record_video, on_step=on_step)
                    outcome, rows = score_run(task.criteria_json, results)
                    # All validation has finished. Replace rows, score and evidence pointer
                    # in ONE transaction, never clear an earlier result at attempt start.
                    await db.execute(delete(JudgeResult).where(JudgeResult.run_id == run.id))
                    for row in rows:
                        db.add(JudgeResult(
                            run_id=run.id, criterion_id=row["criterion_id"], passed=row["passed"],
                            evidence_type=row["evidence_type"], judge_reasoning=row["judge_reasoning"],
                            failure_category=row.get("failure_category"), judge_model=task.judge_harness,
                            judge_prompt_hash=evidence.get("judge_prompt_hash"),
                            fusion_metadata_json={"scene_status": row["scene_status"],
                                                  "diagnostics": row["diagnostics"]}))
                    run.score = outcome.score
                    run.status = "completed"
                    run.unmeasurable_reason = None
                    run.metrics_json = {**(run.metrics_json or {}), "scene_evidence": evidence,
                                        "scoring": outcome.as_metrics()}
                    await db.commit()
                    await emit(task_id, {"phase": "judge_done", "run_id": run.id, "score": run.score})
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    # No status/score/evidence mutation on invalid or exhausted attempts.
                    await db.rollback()
                    await db.refresh(task)
                    for existing in runs:
                        await db.refresh(existing)
                    completed = False
                    await emit(task_id, {"phase": "scene_retry_required", "error": str(error),
                                         "detail": "No result updated. Retry after resolving the evaluation error."})
            if completed:
                task.status = "completed"
                await db.commit()
                await emit(task_id, {"phase": "completed"})
    finally:
        _active.discard(task_id)
        claim.close()

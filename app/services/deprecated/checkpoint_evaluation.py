"""Transactional publication and continuation for checkpoint judge evaluations."""
import asyncio
import os
from pathlib import Path

from sqlalchemy import delete, select

from app.config import settings
from app.models import EvalTask, JudgeResult, ModelRun
from app.services.deprecated.checkpoint_judge import EvaluationInterrupted, evaluate_checkpoint_judge
from app.services.folder_eval import entry_path
from app.services.plugin_starts import acquire_plugin_starts
from app.services.scene_start import evaluation_items
from app.services.scoring import score_run


_active: set[str] = set()


def _claim(task_id):
    path = settings.sandbox_dir / task_id / ".checkpoint-evaluation.lock"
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


def _attempt_number(directory):
    try:
        return int(Path(directory).name.split("-")[1])
    except (IndexError, TypeError, ValueError) as error:
        raise ValueError(f"Invalid checkpoint attempt directory: {directory!r}") from error


def _continuation_path(run, destination, continue_from):
    attempt = continue_from
    if attempt is None:
        attempt = (run.metrics_json or {}).get("evaluation_attempt", {}).get("directory")
    if not attempt:
        raise ValueError("No interrupted checkpoint attempt is available to continue")
    path = Path(attempt)
    return path if path.is_absolute() else destination / path


async def run_checkpoint_judging(task_id, db_factory, emit, continue_run_id=None, continue_from=None):
    if continue_from is not None and continue_run_id is None:
        raise ValueError("continue_from requires continue_run_id")
    if task_id in _active:
        return
    claim = _claim(task_id)
    if claim is None:
        await emit(task_id, {"phase": "checkpoint_busy",
                             "detail": "This task already has an active checkpoint evaluation."})
        return
    _active.add(task_id)
    try:
        async with db_factory() as db:
            task = await db.get(EvalTask, task_id)
            if task is None:
                return
            runs = (await db.execute(select(ModelRun).where(ModelRun.task_id == task_id))).scalars().all()
            if any((run.metrics_json or {}).get("scoring_mode") != "checkpoint_judge" for run in runs):
                raise ValueError("Checkpoint evaluation requires checkpoint_judge on every run")
            selected = runs
            if continue_run_id is not None:
                selected = [run for run in runs if run.id == continue_run_id]
                if not selected:
                    raise ValueError("Checkpoint continuation run does not belong to this task")
            task.status = "judging"
            await db.commit()
            await emit(task_id, {"phase": "judging"})
            items = evaluation_items(task.criteria_json, task.prompt, None)

            for run in selected:
                metrics = dict(run.metrics_json or {})
                previous_attempt = dict(metrics.get("evaluation_attempt") or {})
                metrics["evaluation_attempt"] = {**previous_attempt, "status": "running"}
                run.metrics_json = metrics
                await db.commit()
                root = settings.sandbox_dir / task_id / run.id
                destination = settings.sandbox_dir / task_id / f"judge_{run.id}" / "checkpoint-attempts"

                async def on_step(info):
                    await emit(task_id, {"phase": "judge_step", "run_id": run.id, **info})

                try:
                    start_binding = None
                    start_record = previous_attempt.get("start")
                    continuation = None
                    if continue_run_id is not None:
                        continuation = _continuation_path(run, destination, continue_from)
                    elif binding := metrics.get("checkpoint_binding"):
                        start_binding, start_record = await acquire_plugin_starts(
                            source=root, entry=entry_path(run.generated_html_path, root), items=items,
                            harness=task.progress_harness or task.judge_harness,
                            job_id=binding["job_id"], attempt_id=binding["attempt_id"], emit=on_step,
                        )
                        run.metrics_json = {**(run.metrics_json or {}),
                                            "evaluation_attempt": {"status": "running", "start": start_record}}
                        await db.commit()
                    options = {"continue_from": continuation} if continuation is not None else {
                        "start_binding": start_binding,
                    }
                    results, evidence = await evaluate_checkpoint_judge(
                        source=root, entry=entry_path(run.generated_html_path, root),
                        criteria=task.criteria_json, prompt=task.prompt, destination=destination,
                        harness_id=task.judge_harness, timeout=task.judge_timeout or 900,
                        record_video=task.record_video, on_step=on_step,
                        progress_harness=task.progress_harness, rubric_specification=None, **options,
                    )
                    outcome, rows = score_run(task.criteria_json, results)
                    published = []
                    for row in rows:
                        diagnostics = row["diagnostics"]
                        provenance = diagnostics[0] if diagnostics else {}
                        published.append(JudgeResult(
                            run_id=run.id, criterion_id=row["criterion_id"], passed=row["passed"],
                            confidence=row.get("confidence"), evidence_type=row["evidence_type"],
                            judge_reasoning=row["judge_reasoning"], failure_category=row.get("failure_category"),
                            judge_model=provenance.get("judge_model") or evidence.get("judge_harness"),
                            judge_prompt_hash=provenance.get("judge_prompt_hash") or evidence.get("judge_prompt_hash"),
                            fusion_metadata_json={"scene_status": row["scene_status"],
                                                  "diagnostics": diagnostics, "start": row.get("start")},
                        ))
                    await db.execute(delete(JudgeResult).where(JudgeResult.run_id == run.id))
                    for result in published:
                        db.add(result)
                    run.score = outcome.score
                    run.status = "completed"
                    run.unmeasurable_reason = None
                    run.error = None
                    run.metrics_json = {
                        **(run.metrics_json or {}), "checkpoint_evidence": evidence,
                        "scoring": outcome.as_metrics(),
                        "evaluation_attempt": {"status": "completed", "attempt": evidence.get("attempt"),
                                               "directory": evidence.get("directory"), "start": start_record},
                    }
                    await db.commit()
                    await emit(task_id, {"phase": "judge_done", "run_id": run.id, "score": run.score})
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    await db.rollback()
                    await db.refresh(task)
                    for existing in runs:
                        await db.refresh(existing)
                    metrics = dict(run.metrics_json or {})
                    attempt = dict(metrics.get("evaluation_attempt") or {})
                    attempt.update(status="interrupted" if isinstance(error, EvaluationInterrupted) else "failed",
                                   error=str(error))
                    if isinstance(error, EvaluationInterrupted):
                        attempt.update(reason=error.reason, directory=error.directory, step=error.step,
                                       attempt=_attempt_number(error.directory))
                    metrics["evaluation_attempt"] = attempt
                    run.metrics_json = metrics
                    if not metrics.get("checkpoint_evidence"):
                        run.status = "unmeasurable"
                        run.score = None
                        run.unmeasurable_reason = error.reason if isinstance(error, EvaluationInterrupted) else "evaluation_failed"
                        run.error = str(error)
                    await db.commit()
                    await emit(task_id, {
                        "phase": "checkpoint_interrupted" if isinstance(error, EvaluationInterrupted)
                        else "checkpoint_retry_required",
                        "run_id": run.id, "error": str(error),
                        "directory": attempt.get("directory"),
                        "detail": "No accepted result was replaced. Continue or rejudge after resolving the error.",
                    })

            await db.refresh(task)
            for run in runs:
                await db.refresh(run)
            task.status = ("completed" if runs and all((run.metrics_json or {}).get("checkpoint_evidence") for run in runs)
                           else "unmeasurable")
            await db.commit()
            await emit(task_id, {"phase": task.status})
    finally:
        _active.discard(task_id)
        claim.close()

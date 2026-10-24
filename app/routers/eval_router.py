import asyncio
import json
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from app.database import get_db, async_session
from app.services.rubric_specification import specification_hash
from app.models import EvalTask, EvalTaskPluginSource, ModelRun, JudgeResult
from app.schemas import (
    CreateEvalRequest,
    EvalTaskResponse,
    EvalTaskListItem,
    ModelRunResult,
    JudgeResultSchema,
    CriterionSchema,
    ApproveCriteriaRequest,
    RunMetrics,
)
from app.services.orchestrator import (
    emit_event,
    get_approval_event,
    get_event_queue,
    run_evaluation,
    run_rejudge,
)
from app.services.executor import (
    HarnessCancelled,
    cancel_run,
    continue_harness,
    has_resumable_native_session,
    is_run_active,
    native_session_metadata,
    qoder_session_exists,
)
from app.plugin_host import PluginError, contract_hash, plugin_registry
from app.config import HARNESS_PRESETS, settings, validate_generation_parameters
from app.services.folder_eval import entry_path

router = APIRouter(prefix="/api/eval", tags=["eval"])
_continuation_claims: set[str] = set()


def _generation_config(pair, scheduler_key: str) -> dict:
    config = pair.model_dump(
        include={"max_tokens", "temperature", "concurrency"}, exclude_none=True,
    )
    config["scheduler_key"] = scheduler_key
    return config


@router.post("", response_model=EvalTaskResponse)
async def create_eval(req: CreateEvalRequest, bg: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    # Validate harness IDs
    invalid = [p.harness_id for p in req.harness_pairs if p.harness_id not in HARNESS_PRESETS]
    if invalid:
        raise HTTPException(400, f"Unknown harness IDs: {invalid}. Available: {list(HARNESS_PRESETS.keys())}")
    if req.judge_harness not in HARNESS_PRESETS:
        raise HTTPException(400, f"Unknown judge harness: {req.judge_harness}")
    for pair in req.harness_pairs:
        error = validate_generation_parameters(
            pair.harness_id,
            max_tokens=pair.max_tokens,
            temperature=pair.temperature,
        )
        if error:
            raise HTTPException(400, error)

    source_contract = None
    if req.authoring_source:
        if req.prompt is not None:
            raise HTTPException(422, "Version-backed evaluations must omit prompt")
        try:
            source_contract = await plugin_registry.resolve_handoff(
                req.authoring_source.plugin_id, req.authoring_source,
            )
        except PluginError as error:
            status_code = 422 if error.code == "unknown_plugin" else 404 if error.code == "not_found" else 409
            raise HTTPException(status_code, error.code) from error
    elif not req.prompt:
        raise HTTPException(422, "prompt is required without an authoring export version")

    task = EvalTask(
        prompt=source_contract["prompt"] if source_contract else req.prompt,
        display_title=source_contract["display_title"] if source_contract else None,
        criteria_json=source_contract["criteria"] if source_contract else None,
        judge_model=req.judge_model, judge_harness=req.judge_harness,
        cli_timeout=req.cli_timeout, judge_timeout=req.judge_timeout,
        record_video=req.record_video,
    )
    db.add(task)
    await db.flush()

    if req.authoring_source and source_contract:
        db.add(EvalTaskPluginSource(
            eval_task_id=task.id,
            plugin_id=req.authoring_source.plugin_id,
            source_version_id=req.authoring_source.version_id,
            source_fingerprint_sha256=req.authoring_source.source_fingerprint_sha256,
            normalized_contract_sha256=contract_hash(source_contract),
            normalized_contract_json=source_contract,
        ))

    for index, pair in enumerate(req.harness_pairs):
        run = ModelRun(
            task_id=task.id,
            model=pair.harness_id,
            display_name=pair.display_name,
            metrics_json={"generation_config": _generation_config(pair, f"row-{index}")},
        )
        db.add(run)

    await db.commit()
    await db.refresh(task)

    task_id = task.id
    bg.add_task(_run_in_background, task_id)

    return await _task_to_response(task, db)


async def _run_in_background(task_id: str):
    await run_evaluation(task_id, async_session)


async def _rejudge_in_background(task_id: str):
    await run_rejudge(task_id, async_session)


@router.get("", response_model=list[EvalTaskListItem])
async def list_evals(db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(
        select(
            EvalTask,
            func.count(ModelRun.id).label("run_count"),
            func.sum(case((ModelRun.status == "completed", 1), else_=0)).label("completed_count"),
        )
        .outerjoin(ModelRun, ModelRun.task_id == EvalTask.id)
        .group_by(EvalTask.id)
        .order_by(EvalTask.created_at.desc())
        .limit(50)
    )).all()

    return [
        EvalTaskListItem(
            id=task.id,
            prompt=task.prompt,
            display_title=task.display_title,
            status=task.status,
            created_at=task.created_at,
            run_count=run_count,
            completed_count=completed_count or 0,
        )
        for task, run_count, completed_count in rows
    ]


@router.get("/{task_id}", response_model=EvalTaskResponse)
async def get_eval(task_id: str, db: AsyncSession = Depends(get_db)):
    task = await db.get(EvalTask, task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    return await _task_to_response(task, db)


@router.post("/{task_id}/approve-criteria")
async def approve_criteria(task_id: str, req: ApproveCriteriaRequest, db: AsyncSession = Depends(get_db)):
    task = await db.get(EvalTask, task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    if task.status != "awaiting_approval":
        raise HTTPException(400, f"Task not awaiting approval (status: {task.status})")

    task.criteria_json = [c.model_dump() for c in req.criteria]
    await db.commit()

    # Signal the orchestrator to continue
    event = get_approval_event(task_id)
    event.set()

    return {"status": "approved", "criteria_count": len(req.criteria)}


@router.get("/{task_id}/stream")
async def stream_eval(task_id: str):
    queue = get_event_queue(task_id)

    async def event_generator():
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=30.0)
                yield {"data": json.dumps(event)}
                if event.get("phase") in ("completed", "failed"):
                    break
            except asyncio.TimeoutError:
                yield {"data": json.dumps({"phase": "heartbeat"})}

    return EventSourceResponse(event_generator())


@router.post("/{task_id}/rejudge")
async def rejudge(task_id: str, bg: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    task = await db.get(EvalTask, task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    if not task.criteria_json:
        raise HTTPException(400, "No criteria to judge against")

    bg.add_task(_rejudge_in_background, task_id)
    return {"status": "rejudging"}


class ResumeCheckpointEvaluationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    continue_from: str | None = None


async def _resume_checkpoint_in_background(task_id: str, run_id: str, continue_from: str | None):
    from app.services.checkpoint_evaluation import run_checkpoint_judging
    await run_checkpoint_judging(
        task_id, async_session, emit_event, continue_run_id=run_id, continue_from=continue_from,
    )


@router.post("/{task_id}/resume-checkpoint-evaluation")
async def resume_checkpoint_evaluation(
    task_id: str, req: ResumeCheckpointEvaluationRequest,
    bg: BackgroundTasks, db: AsyncSession = Depends(get_db),
):
    task = await db.get(EvalTask, task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    runs = (await db.execute(select(ModelRun).where(ModelRun.task_id == task_id))).scalars().all()
    if not runs or any((run.metrics_json or {}).get("scoring_mode") != "checkpoint_judge" for run in runs):
        raise HTTPException(400, "Resume is available only for checkpoint_judge tasks")
    run = await db.get(ModelRun, req.run_id)
    if not run or run.task_id != task_id:
        raise HTTPException(404, "Run not found")
    bg.add_task(_resume_checkpoint_in_background, task.id, run.id, req.continue_from)
    return {"status": "resuming"}


@router.post("/{task_id}/runs/{run_id}/cancel")
async def cancel_single_run(task_id: str, run_id: str, db: AsyncSession = Depends(get_db)):
    run = await db.get(ModelRun, run_id)
    if not run or run.task_id != task_id:
        raise HTTPException(404, "Run not found")
    cancellation_pending = (
        run.status == "running"
        or run_id in _continuation_claims
        or is_run_active(run_id)
    )
    if not cancellation_pending:
        return {"cancelled": False}
    cancelled = await cancel_run(run_id, allow_pending=True)
    if cancelled:
        run.status = "cancelled"
        run.error = "Cancelled by user"
        await db.commit()
    return {"cancelled": cancelled}


@router.post("/{task_id}/runs/{run_id}/continue")
async def continue_run(task_id: str, run_id: str, bg: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    run = await db.get(ModelRun, run_id)
    if not run or run.task_id != task_id:
        raise HTTPException(404, "Run not found")
    if (run.metrics_json or {}).get("imported"):
        raise HTTPException(409, "Imported games cannot be regenerated; use Rejudge instead.")

    task = await db.get(EvalTask, task_id)
    if not task:
        raise HTTPException(404, "Task not found")

    if run_id in _continuation_claims or is_run_active(run_id):
        raise HTTPException(409, "Run is already active")
    _continuation_claims.add(run_id)
    try:
        run.status = "running"
        run.error = None
        await db.commit()

        generation_config = (run.metrics_json or {}).get("generation_config")
        resume_native_session = has_resumable_native_session(
            run.model,
            run_id,
            run.metrics_json,
        ) and await asyncio.to_thread(
            qoder_session_exists,
            run_id,
            settings.sandbox_dir / task_id / run_id,
        )
        bg.add_task(
            _continue_in_background,
            task_id,
            run_id,
            run.model,
            task.cli_timeout,
            generation_config,
            resume_native_session,
        )
    except BaseException:
        _continuation_claims.discard(run_id)
        raise
    return {"status": "continuing"}


async def _continue_in_background(
    task_id: str,
    run_id: str,
    model: str,
    timeout: int | None,
    generation_config: dict | None,
    resume_native_session: bool,
):
    sandbox_path = settings.sandbox_dir / task_id / run_id

    async def on_output(line: str):
        await emit_event(task_id, {"phase": "model_output", "run_id": run_id, "line": line})

    await emit_event(task_id, {"phase": "model_running", "run_id": run_id, "harness": model})

    # Determine feedback from current state
    has_index = (sandbox_path / "index.html").exists()
    if has_index:
        feedback = "The previous output exists but may have issues. Please review and improve the game/scene."
    else:
        feedback = "No index.html was generated. Please create a complete working Three.js game as index.html."

    try:
        session_kwargs = (
            {"session_id": run_id, "session_mode": "resume"}
            if resume_native_session
            else {}
        )
        result = await continue_harness(
            model, feedback, sandbox_path,
            timeout=timeout, run_id=run_id, on_output=on_output,
            generation_config=generation_config,
            **session_kwargs,
        )
        async with async_session() as session:
            run = await session.get(ModelRun, run_id)
            if run.status != "cancelled":
                run.generation_time_ms = (
                    run.generation_time_ms or 0
                ) + result["generation_time_ms"]
                run.metrics_json = {
                    **(run.metrics_json or {}),
                    **(result.get("metrics") or {}),
                    **(
                        native_session_metadata(run_id, "resume")
                        if session_kwargs
                        else {}
                    ),
                }
                if result["success"]:
                    run.generated_html_path = str(sandbox_path / "index.html")
                    run.status = "completed"
                    run.files_created = result.get("files_created")
                    run.error = None
                else:
                    run.status = "failed"
                    run.error = result.get("error")
                await session.commit()
        await emit_event(task_id, {"phase": "model_done", "run_id": run_id, "status": run.status})
    except HarnessCancelled:
        async with async_session() as session:
            run = await session.get(ModelRun, run_id)
            if run and run.status != "cancelled":
                run.status = "cancelled"
                run.error = "Cancelled by user"
                await session.commit()
        await emit_event(
            task_id,
            {"phase": "model_done", "run_id": run_id, "status": "cancelled"},
        )
    except asyncio.CancelledError:
        async def mark_cancelled():
            async with async_session() as session:
                run = await session.get(ModelRun, run_id)
                if run:
                    run.status = "cancelled"
                    run.error = "Cancelled by user"
                    await session.commit()
            await emit_event(
                task_id,
                {"phase": "model_done", "run_id": run_id, "status": "cancelled"},
            )

        await asyncio.shield(mark_cancelled())
        raise
    except Exception as e:
        async with async_session() as session:
            run = await session.get(ModelRun, run_id)
            if run.status != "cancelled":
                run.status = "failed"
                run.error = str(e)
                await session.commit()
        await emit_event(task_id, {"phase": "model_done", "run_id": run_id, "status": run.status})
    finally:
        _continuation_claims.discard(run_id)


@router.get("/{task_id}/folder")
async def get_task_folder(task_id: str, open: bool = False):
    folder = (settings.sandbox_dir / task_id).resolve()
    if open and folder.exists():
        import subprocess
        subprocess.Popen(["open", str(folder)])
    return {"path": str(folder), "exists": folder.exists()}


@router.get("/{task_id}/runs/{run_id}/folder")
async def get_run_folder(task_id: str, run_id: str, open: bool = False):
    folder = (settings.sandbox_dir / task_id / run_id).resolve()
    if open and folder.exists():
        import subprocess
        subprocess.Popen(["open", str(folder)])
    return {"path": str(folder), "exists": folder.exists()}


async def _task_to_response(task: EvalTask, db: AsyncSession) -> EvalTaskResponse:
    runs = (await db.execute(
        select(ModelRun).where(ModelRun.task_id == task.id)
    )).scalars().all()

    judge_results_by_run: dict[str, list[JudgeResult]] = {run.id: [] for run in runs}
    if runs:
        judge_rows = (await db.execute(
            select(JudgeResult).where(JudgeResult.run_id.in_([run.id for run in runs]))
        )).scalars().all()
        for judge_result in judge_rows:
            judge_results_by_run[judge_result.run_id].append(judge_result)

    criteria_map = {c["id"]: c for c in (task.criteria_json or [])}
    run_results = []
    for run in runs:
        jrs = judge_results_by_run[run.id]

        judge_results = []
        for jr in jrs:
            desc = criteria_map.get(jr.criterion_id, {}).get("description", jr.criterion_id)
            fm = jr.fusion_metadata_json or {}
            judge_results.append(JudgeResultSchema(
                criterion_id=jr.criterion_id, criterion_description=desc,
                passed=jr.passed, confidence=jr.confidence,
                evidence_type=jr.evidence_type,
                evidence_text=jr.evidence_text, judge_reasoning=jr.judge_reasoning,
                disputed=fm.get("disputed"),
                deterministic_verdict=fm.get("deterministic_verdict"),
                fusion=jr.fusion_metadata_json,
                status=("unknown" if fm.get("scene_status") in {"UNKNOWN", "UNDISCOVER"}
                        else fm["scene_status"].lower() if fm.get("scene_status") in {"PASS", "FAIL"} else None),
            ))

        metrics = RunMetrics(**run.metrics_json) if run.metrics_json else None
        generation_config = (run.metrics_json or {}).get("generation_config")

        run_results.append(ModelRunResult(
            entry_path=entry_path(run.generated_html_path, settings.sandbox_dir / task.id / run.id),
            imported=bool((run.metrics_json or {}).get("imported")),
            id=run.id, model=run.model, display_name=run.display_name,
            status=run.status, score=run.score,
            generation_time_ms=run.generation_time_ms, error=run.error,
            files_created=run.files_created, generation_config=generation_config, metrics=metrics,
            judge_results=judge_results,
        ))

    criteria = None
    if task.criteria_json:
        criteria = [CriterionSchema(**c) for c in task.criteria_json]

    return EvalTaskResponse(
        id=task.id, prompt=task.prompt, display_title=task.display_title,
        judge_model=task.judge_model,
        judge_harness=task.judge_harness or "qwencli+qwen3.7-plus",
        progress_harness=task.progress_harness,
        record_video=task.record_video,
        status=task.status, criteria=criteria, created_at=task.created_at,
        rubric_specification_sha256=(specification_hash(task.rubric_specification_json)
                                     if task.rubric_specification_json is not None else None),
        runs=run_results,
    )

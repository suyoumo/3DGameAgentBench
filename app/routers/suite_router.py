import asyncio
import json
import logging
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db, async_session
from app.config import HARNESS_PRESETS, settings, validate_generation_parameters
from app.models import EvalTask, ModelRun
from app.schemas import HarnessPair
from app.services.suite_runner import list_suites, get_suite, build_prompt_with_assets
from app.services.orchestrator import run_evaluation, _emit

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/suites", tags=["suites"])

# Canonical admission verdicts live where the probe tooling writes them
# (probe_longhorizon/suite_admission.py). The app only reads.
ADMISSION_DIR = Path(__file__).parent.parent.parent / "probe_longhorizon" / "artifacts" / "admission"


class SuiteRunConfig(BaseModel):
    """Configuration for running a benchmark suite."""
    suite_id: str
    harness_pairs: list[HarnessPair]
    judge_model: str = "qwen3.7-plus"
    judge_harness: str = "qwencli+qwen3.7-plus"
    cli_timeout: int | None = None
    judge_timeout: int | None = None
    prompt_ids: list[str] | None = None  # Run only specific prompts, None = all
    auto_approve: bool = True  # Skip criteria review for batch runs


class SuiteRunResponse(BaseModel):
    suite_id: str
    task_ids: list[str]
    total_prompts: int


@router.get("")
async def get_all_suites():
    """List all available benchmark suites, each annotated with its admission status.

    admission_status comes from the canonical verdict file when one exists
    ("not_evaluated" otherwise). Cheap: one small JSON read per suite with a verdict.
    """
    suites = list_suites()
    for s in suites:
        status = "not_evaluated"
        path = ADMISSION_DIR / s.get("id", "") / "verdict.json"
        if path.exists():
            try:
                status = json.loads(path.read_text()).get("status") or "not_evaluated"
            except Exception:
                status = "not_evaluated"
        s["admission_status"] = status
    return suites


@router.get("/{suite_id}")
async def get_suite_detail(suite_id: str):
    """Get full suite definition including prompts and assets."""
    suite = get_suite(suite_id)
    if not suite:
        raise HTTPException(404, f"Suite '{suite_id}' not found")
    return suite


@router.get("/{suite_id}/admission")
async def get_suite_admission(suite_id: str):
    """Canonical admission verdict for one suite (read-only surface).

    The verdict is produced offline by probe_longhorizon/suite_admission.py; this
    endpoint only relays it. A suite with no verdict yet returns 200 with
    status="not_evaluated" — the absence of a verdict is itself meaningful UI state,
    not an error. Running a suite through generic eval never requires this to pass.
    """
    if not get_suite(suite_id):
        raise HTTPException(404, f"Suite '{suite_id}' not found")
    path = ADMISSION_DIR / suite_id / "verdict.json"
    if not path.exists():
        return {"suite_id": suite_id, "status": "not_evaluated",
                "hint": f"run: .venv/bin/python probe_longhorizon/suite_admission.py --suite {suite_id}"}
    try:
        return json.loads(path.read_text())
    except Exception as e:
        raise HTTPException(500, f"verdict.json unreadable: {type(e).__name__}: {e}")


@router.post("/run", response_model=SuiteRunResponse)
async def run_suite(req: SuiteRunConfig, bg: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    """Run a benchmark suite: creates one EvalTask per prompt, runs them with configured concurrency."""
    suite = get_suite(req.suite_id)
    if not suite:
        raise HTTPException(404, f"Suite '{req.suite_id}' not found")

    # Validate harness IDs
    for pair in req.harness_pairs:
        if pair.harness_id not in HARNESS_PRESETS:
            raise HTTPException(400, f"Unknown harness: {pair.harness_id}")
        error = validate_generation_parameters(
            pair.harness_id,
            max_tokens=pair.max_tokens,
            temperature=pair.temperature,
        )
        if error:
            raise HTTPException(400, error)
    if req.judge_harness not in HARNESS_PRESETS:
        raise HTTPException(400, f"Unknown judge harness: {req.judge_harness}")

    # Filter prompts
    prompts = suite.get("prompts", [])
    if req.prompt_ids:
        prompts = [p for p in prompts if p["id"] in req.prompt_ids]
    if not prompts:
        raise HTTPException(400, "No prompts to run")

    # Create one EvalTask per prompt
    task_ids = []
    for prompt_entry in prompts:
        full_prompt = build_prompt_with_assets(suite, prompt_entry)

        task = EvalTask(
            prompt=full_prompt,
            judge_model=req.judge_model,
            judge_harness=req.judge_harness,
            cli_timeout=req.cli_timeout,
            judge_timeout=req.judge_timeout,
            suite_id=req.suite_id,
            prompt_id=prompt_entry["id"],
            display_title=f"[{suite['name']}] {prompt_entry['id']}",
        )

        db.add(task)
        await db.flush()

        for index, pair in enumerate(req.harness_pairs):
            generation_config = pair.model_dump(
                include={"max_tokens", "temperature", "concurrency"}, exclude_none=True,
            )
            generation_config["scheduler_key"] = f"row-{index}"
            run = ModelRun(
                task_id=task.id,
                model=pair.harness_id,
                display_name=pair.display_name,
                metrics_json={"generation_config": generation_config},
            )
            db.add(run)

        await db.commit()
        task_ids.append(task.id)

    concurrency_limits = {
        f"row-{index}": pair.concurrency
        for index, pair in enumerate(req.harness_pairs)
    }
    bg.add_task(_run_suite_batch, task_ids, req.auto_approve, concurrency_limits)

    return SuiteRunResponse(
        suite_id=req.suite_id,
        task_ids=task_ids,
        total_prompts=len(prompts),
    )


async def _run_suite_batch(
    task_ids: list[str],
    auto_approve: bool,
    concurrency_limits: dict[str, int],
):
    """Start all prompts together while enforcing each model row's run limit."""
    run_semaphores = {
        key: asyncio.Semaphore(limit) for key, limit in concurrency_limits.items()
    }
    runner = _run_suite_task_auto if auto_approve else _run_suite_task_manual
    results = await asyncio.gather(
        *(runner(task_id, run_semaphores) for task_id in task_ids),
        return_exceptions=True,
    )
    for task_id, result in zip(task_ids, results):
        if isinstance(result, Exception):
            log.error("Suite task %s escaped its runner: %s", task_id, result)


async def _run_suite_task_auto(
    task_id: str,
    run_semaphores: dict[str, asyncio.Semaphore] | None = None,
):
    """Run a suite task with auto-approval of criteria."""
    import json as _json
    from app.services.orchestrator import get_approval_event

    try:
        async with async_session() as db:
            task = await db.get(EvalTask, task_id)
            if not task:
                return

            # Try pre-stored criteria from suite.json first (no LLM needed)
            criteria = None
            if task.suite_id and task.prompt_id:
                suite_path = Path(__file__).parent.parent.parent / "benchmarks" / task.suite_id / "suite.json"
                if suite_path.exists():
                    suite_data = _json.loads(suite_path.read_text())
                    for p in suite_data.get("prompts", []):
                        if p.get("id") == task.prompt_id and p.get("criteria"):
                            criteria = p["criteria"]
                            break

            if criteria:
                task.criteria_json = criteria
                task.status = "awaiting_approval"
                await db.commit()
                event = get_approval_event(task_id)
                event.set()
            else:
                # Fall back to LLM criteria generation
                from app.services.criteria import generate_criteria
                task.status = "generating_criteria"
                await db.commit()
                await _emit(task_id, {"phase": "generating_criteria"})
                criteria = await generate_criteria(task.prompt, task.judge_model)
                task.criteria_json = criteria
                task.status = "awaiting_approval"
                await db.commit()
                event = get_approval_event(task_id)
                event.set()

        await run_evaluation(task_id, async_session, run_semaphores=run_semaphores)
    except Exception as e:
        log.exception(f"Suite task {task_id} failed: {e}")
        async with async_session() as db:
            task = await db.get(EvalTask, task_id)
            if task:
                task.status = "failed"
                await db.commit()
        await _emit(task_id, {"phase": "failed", "error": str(e)})


async def _run_suite_task_manual(
    task_id: str,
    run_semaphores: dict[str, asyncio.Semaphore] | None = None,
):
    """Run a suite task that waits for manual criteria approval."""
    await run_evaluation(task_id, async_session, run_semaphores=run_semaphores)


@router.get("/{suite_id}/results")
async def get_suite_results(suite_id: str, db: AsyncSession = Depends(get_db)):
    """Get aggregated results for all completed tasks in one suite.

    suite_id is recorded on every task created by POST /run, so filtering is a plain
    column match. An unknown suite_id returns an empty list, not a 404.
    """
    tasks = (await db.execute(
        select(EvalTask)
        .where(EvalTask.suite_id == suite_id, EvalTask.status == "completed")
        .order_by(EvalTask.created_at.desc())
        .limit(50)
    )).scalars().all()

    results = []
    for task in tasks:
        runs = (await db.execute(
            select(ModelRun).where(ModelRun.task_id == task.id, ModelRun.status == "completed")
        )).scalars().all()

        for run in runs:
            results.append({
                "task_id": task.id,
                "prompt_preview": task.prompt[:100],
                "harness": run.display_name,
                "score": run.score,
                "time_s": round((run.generation_time_ms or 0) / 1000, 1),
            })

    return results

import asyncio
import json
import logging
import os
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import quote
from app.services.folder_eval import entry_path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import harness_supports_sessions, settings
from app.models import EvalTask, ModelRun, JudgeResult
from app.services.executor import (
    HarnessCancelled,
    execute_harness,
    native_session_metadata,
    qoder_session_exists,
)
from app.services.criteria import generate_criteria
from app.services.scoring import (
    STATUS_COMPLETED,
    STATUS_UNMEASURABLE,
    JudgeUnmeasurable,
    score_run,
)

log = logging.getLogger(__name__)

LEGACY_OPT_IN = (
    "Legacy whole-run and checkpoint_judge evaluators have been removed "
    "(archived on branch archive/legacy-scorers-backup-20261202). "
    "Use scoring_mode=scene_harness for all evaluations."
)

_task_events: dict[str, asyncio.Queue] = {}
_approval_events: dict[str, asyncio.Event] = {}
_terminal_tasks: set[str] = set()


@asynccontextmanager
async def _run_slot(
    local_semaphore: asyncio.Semaphore,
    scheduler_key: str | None,
    run_semaphores: dict[str, asyncio.Semaphore] | None,
):
    """Acquire a shared suite-row limit before the task-local safety cap."""
    async with AsyncExitStack() as stack:
        run_sem = (run_semaphores or {}).get(scheduler_key or "")
        if run_sem:
            await stack.enter_async_context(run_sem)
        await stack.enter_async_context(local_semaphore)
        yield

MAX_EVENT_AGE = 50  # cleanup queues for tasks beyond this count
EVENT_QUEUE_MAX = 500
WATCHER_FILE_LIMIT = 1000
WATCHER_IGNORED_DIRS = {"node_modules", ".git", "__pycache__", ".venv"}


def get_event_queue(task_id: str) -> asyncio.Queue:
    if task_id not in _task_events:
        _task_events[task_id] = asyncio.Queue(maxsize=EVENT_QUEUE_MAX)
    return _task_events[task_id]


def get_approval_event(task_id: str) -> asyncio.Event:
    if task_id not in _approval_events:
        _approval_events[task_id] = asyncio.Event()
    return _approval_events[task_id]


def _cleanup_task(task_id: str):
    """Remove event queue and approval event for a completed task."""
    _terminal_tasks.add(task_id)
    # Lazy cleanup: only purge when dict grows too large
    if len(_task_events) > MAX_EVENT_AGE:
        for tid in list(_terminal_tasks):
            _task_events.pop(tid, None)
            _approval_events.pop(tid, None)
        _terminal_tasks.clear()


async def emit_event(task_id: str, event: dict):
    """Publish without letting an unconsumed SSE queue block a model process."""
    q = get_event_queue(task_id)
    if q.full():
        with suppress(asyncio.QueueEmpty):
            q.get_nowait()
    q.put_nowait(event)


def _visible_file_sizes(sandbox_path: Path) -> dict[str, int]:
    """Return a bounded snapshot without traversing generated dependency trees."""
    sizes: dict[str, int] = {}
    if not sandbox_path.exists():
        return sizes
    for root, dirs, filenames in os.walk(sandbox_path):
        dirs[:] = [
            name for name in dirs
            if name not in WATCHER_IGNORED_DIRS and not name.startswith(".")
        ]
        for filename in filenames:
            if filename.startswith("."):
                continue
            path = Path(root) / filename
            try:
                sizes[str(path.relative_to(sandbox_path))] = path.stat().st_size
            except OSError:
                continue
            if len(sizes) >= WATCHER_FILE_LIMIT:
                return sizes
    return sizes


async def _load_task_criteria(task: EvalTask) -> list[dict]:
    """Resolve criteria once for both interactive and suite executions."""
    if task.criteria_json:
        return task.criteria_json

    candidates = []  # N1 fix: initialize to avoid NameError when prompt_id is empty
    if task.suite_id and task.prompt_id:
        # P0 fix: use repo-relative BENCHMARKS_DIR (same as suite_runner.py) instead of
        # settings.sandbox_dir.parent which silently drifts when ARENA_SANDBOX_DIR or CWD changes.
        from app.services.suite_runner import BENCHMARKS_DIR
        candidates = [
            BENCHMARKS_DIR / task.suite_id / "suite.json",
            settings.sandbox_dir.parent / "benchmarks" / task.suite_id / "suite.json",
        ]
        for suite_path in candidates:
            if suite_path.exists():
                suite_data = json.loads(suite_path.read_text(encoding="utf-8"))
                for prompt in suite_data.get("prompts", []):
                    if prompt.get("id") == task.prompt_id and prompt.get("criteria"):
                        criteria = prompt["criteria"]
                        log.info(
                            "Using pre-stored criteria from suite %s/%s (%d criteria, source=%s)",
                            task.suite_id, task.prompt_id, len(criteria), suite_path,
                        )
                        return criteria

    log.warning(
        "Falling back to LLM-generated criteria for task %s (suite=%s, prompt=%s). "
        "Frozen suite criteria not found in %s. Set ARENA_SANDBOX_DIR or run from the repo root.",
        task.id, task.suite_id, task.prompt_id,
        [str(p) for p in candidates] if candidates else "N/A",
    )
    return await generate_criteria(task.prompt, task.judge_model)


def _read_visual_floor(task_id: str, run_id: str, suffix: str = "") -> dict | None:
    """Pull the visual-floor axis out of the evidence the judge collected.

    Advisory display data only: merged into metrics_json for the UI, NEVER touches
    run.score. Reads the successful attempt's judge dir, falling back to the first
    attempt's (evidence collection may have succeeded there before the agent died).
    """
    candidates = [settings.sandbox_dir / task_id / f"judge_{run_id}{suffix}" / "scene_info.json"]
    if suffix:
        candidates.append(settings.sandbox_dir / task_id / f"judge_{run_id}" / "scene_info.json")
    for path in candidates:
        try:
            if path.exists():
                vf = json.loads(path.read_text()).get("visual_floor")
                if isinstance(vf, dict) and vf.get("tier"):
                    return vf
        except Exception:
            log.warning(f"Could not read visual_floor from {path}", exc_info=True)
    return None



async def run_evaluation(
    task_id: str,
    db_factory,
    *,
    allow_legacy: bool = False,
    auto_approve: bool = False,
    run_semaphores: dict[str, asyncio.Semaphore] | None = None,
):
    raise ValueError(LEGACY_OPT_IN)


def run_scoring_mode(run: ModelRun) -> str:
    metrics = run.metrics_json or {}
    mode = metrics.get("scoring_mode")
    if mode == "checkpoint_judge" or metrics.get("checkpoint_evidence") is not None:
        raise ValueError("checkpoint_judge has been removed and cannot be rejudged; historical evidence is read-only")
    if mode is None:
        if metrics.get("scene_harness") is True:
            return "scene_harness"
        if metrics.get("scene_harness") is False and metrics.get("scene_evidence") is None:
            return "legacy"
        raise ValueError("Missing persisted scoring mode; this run can only be inspected")
    if mode not in {"legacy", "scene_harness"}:
        raise ValueError(f"Unknown scoring mode {mode!r}")
    if "scene_harness" in metrics and metrics["scene_harness"] is not (mode == "scene_harness"):
        raise ValueError("Persisted scoring_mode conflicts with scene_harness")
    if mode == "legacy" and metrics.get("scene_evidence") is not None:
        raise ValueError("Persisted legacy scoring mode conflicts with scene evidence")
    return mode


def rejudge_scoring_mode(runs: list[ModelRun], *, allow_legacy: bool = False) -> str:
    modes = {run_scoring_mode(run) for run in runs}
    if not modes:
        raise ValueError("No runs to rejudge")
    if len(modes) > 1:
        raise ValueError(f"Mixed scoring modes are not supported: {sorted(modes)}")
    mode = modes.pop()
    if mode == "legacy":
        raise ValueError(LEGACY_OPT_IN)
    if mode == "scene_harness" and allow_legacy is True:
        raise ValueError("Cannot rejudge a scene_harness run in legacy mode")
    return mode


async def run_rejudge(task_id: str, db_factory, *, allow_legacy: bool = False):
    """Re-run only the judging phase without re-executing models (scene_harness only)."""
    try:
        async with db_factory() as db:
            task = await db.get(EvalTask, task_id)
            if not task or not task.criteria_json:
                return
            runs = (await db.execute(select(ModelRun).where(ModelRun.task_id == task_id))).scalars().all()
            mode = rejudge_scoring_mode(runs, allow_legacy=allow_legacy)
            if mode != "scene_harness":
                raise ValueError(LEGACY_OPT_IN)
            from app.services.scene_evaluation import run_scene_judging
            await run_scene_judging(task_id, db_factory, emit_event)
            _cleanup_task(task_id)
    except Exception as e:
        log.exception(f"Rejudge {task_id} failed")
        await emit_event(task_id, {"phase": "failed", "error": str(e)})
        _cleanup_task(task_id)

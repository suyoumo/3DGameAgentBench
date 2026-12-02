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
    "The whole-run judge is deprecated. Use scene_harness for new evaluations, "
    "or explicitly request scoring_mode=legacy for a historical comparison."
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
    # This combined generation and evaluation path has no scene implementation.
    if allow_legacy is not True:
        raise ValueError(LEGACY_OPT_IN)
    try:
        async with db_factory() as db:
            task = await db.get(EvalTask, task_id)
            if not task:
                return
            runs = (await db.execute(
                select(ModelRun).where(ModelRun.task_id == task_id)
            )).scalars().all()
            rejudge_scoring_mode(runs, allow_legacy=allow_legacy)

            # Phase 1: Get criteria (pre-stored from suite.json, or generate via LLM)
            task.status = "generating_criteria"
            await db.commit()
            await emit_event(task_id, {"phase": "generating_criteria"})

            criteria = await _load_task_criteria(task)

            task.criteria_json = criteria
            task.status = "awaiting_approval"
            await db.commit()
            await emit_event(task_id, {"phase": "awaiting_approval", "criteria": criteria})

            # Phase 2: Wait for user approval (race-safe: check if already set)
            approval = get_approval_event(task_id)
            if auto_approve:
                approval.set()
            # Don't clear - if user already approved, the event is already set
            if not approval.is_set():
                await approval.wait()

            await db.refresh(task)
            criteria = task.criteria_json
            if not criteria:
                task.status = "failed"
                await db.commit()
                await emit_event(task_id, {"phase": "failed", "error": "No criteria after approval"})
                _cleanup_task(task_id)
                return

            # Phase 3: Execute harnesses in parallel (each with own DB session)
            task.status = "running"
            await db.commit()
            await emit_event(task_id, {"phase": "running"})

            runs = (await db.execute(
                select(ModelRun).where(ModelRun.task_id == task_id)
            )).scalars().all()
            run_ids = [(
                r.id,
                r.model,
                ((r.metrics_json or {}).get("generation_config") or {}).get("scheduler_key"),
            ) for r in runs]

            # Write manifest for easy filesystem browsing
            import json as _json
            task_dir = settings.sandbox_dir / task_id
            task_dir.mkdir(parents=True, exist_ok=True)
            manifest = {
                "task_id": task_id,
                "prompt": task.prompt,
                "runs": {
                    r.id: {
                        "display_name": r.display_name,
                        "harness": r.model,
                        "generation_config": (r.metrics_json or {}).get("generation_config"),
                    }
                    for r in runs
                },
            }
            (task_dir / "manifest.json").write_text(_json.dumps(manifest, indent=2, ensure_ascii=False))

            sem = asyncio.Semaphore(settings.max_concurrent_runs)

            async def _run_one(run_id: str, model: str, scheduler_key: str | None):
                async with _run_slot(sem, scheduler_key, run_semaphores):
                    async with db_factory() as session:
                        run = await session.get(ModelRun, run_id)
                        generation_config = (run.metrics_json or {}).get("generation_config")
                        run.status = "running"
                        await session.commit()
                        await emit_event(task_id, {"phase": "model_running", "run_id": run_id, "harness": model})

                        sandbox_path = settings.sandbox_dir / task_id / run_id

                        async def on_output(line: str):
                            await emit_event(task_id, {"phase": "model_output", "run_id": run_id, "line": line})

                        # Background file watcher: detect file creation/modification in sandbox
                        async def file_watcher():
                            known_files: dict[str, int] = {}
                            while True:
                                await asyncio.sleep(3)
                                try:
                                    current_files = await asyncio.to_thread(
                                        _visible_file_sizes, sandbox_path,
                                    )
                                    for rel, size in current_files.items():
                                        if rel not in known_files:
                                            known_files[rel] = size
                                            await emit_event(task_id, {"phase": "model_output", "run_id": run_id,
                                                "line": f"[file] created {rel} ({size} bytes)"})
                                        elif size != known_files[rel]:
                                            old_size = known_files[rel]
                                            known_files[rel] = size
                                            await emit_event(task_id, {"phase": "model_output", "run_id": run_id,
                                                "line": f"[file] {rel} growing: {old_size} → {size} bytes"})
                                except Exception:
                                    log.debug("File watcher snapshot failed", exc_info=True)
                        watcher_task = asyncio.create_task(file_watcher())
                        cancelled = False

                        try:
                            session_kwargs = (
                                {"session_id": run_id, "session_mode": "start"}
                                if harness_supports_sessions(model)
                                else {}
                            )
                            result = await execute_harness(
                                model, task.prompt, sandbox_path,
                                timeout=task.cli_timeout, run_id=run_id, on_output=on_output,
                                generation_config=generation_config,
                                **session_kwargs,
                            )
                            # Refresh to check if cancelled externally
                            await session.refresh(run)
                            if run.status == "cancelled":
                                cancelled = True

                            if not cancelled:
                                session_metadata = {}
                                session_exists = bool(session_kwargs) and await asyncio.to_thread(
                                    qoder_session_exists,
                                    run_id,
                                    sandbox_path,
                                )
                                if session_exists:
                                    session_metadata = native_session_metadata(run_id, "start")
                                run.generation_time_ms = result["generation_time_ms"]
                                run.metrics_json = {
                                    **(run.metrics_json or {}),
                                    **(result.get("metrics") or {}),
                                    **session_metadata,
                                }

                                if result["success"]:
                                    run.generated_html_path = str(sandbox_path / "index.html")
                                    run.status = "completed"
                                    run.files_created = result.get("files_created")
                                else:
                                    run.status = "failed"
                                    run.error = result.get("error")
                        except HarnessCancelled:
                            await session.refresh(run)
                            if session_kwargs and await asyncio.to_thread(
                                qoder_session_exists,
                                run_id,
                                sandbox_path,
                            ):
                                run.metrics_json = {
                                    **(run.metrics_json or {}),
                                    **native_session_metadata(run_id, "start"),
                                }
                            run.status = "cancelled"
                            run.error = "Cancelled by user"
                            await session.commit()
                            cancelled = True
                        except asyncio.CancelledError:
                            await session.refresh(run)
                            if session_kwargs and await asyncio.to_thread(
                                qoder_session_exists,
                                run_id,
                                sandbox_path,
                            ):
                                run.metrics_json = {
                                    **(run.metrics_json or {}),
                                    **native_session_metadata(run_id, "start"),
                                }
                            run.status = "cancelled"
                            run.error = "Cancelled by user"
                            await session.commit()
                            raise
                        except Exception as e:
                            await session.refresh(run)
                            if run.status != "cancelled":
                                run.status = "failed"
                                run.error = str(e)
                            log.exception(f"Harness {model} failed")
                        finally:
                            watcher_task.cancel()
                            with suppress(asyncio.CancelledError):
                                await watcher_task

                        if cancelled:
                            await emit_event(task_id, {
                                "phase": "model_done", "run_id": run_id, "status": "cancelled",
                            })
                            return
                        await session.commit()
                        await emit_event(task_id, {"phase": "model_done", "run_id": run_id, "status": run.status})

            await asyncio.gather(*[_run_one(rid, m, key) for rid, m, key in run_ids])

            # Phase 4: Judge (each with own DB session + concurrency limit)
            await _run_legacy_judging(task_id, db_factory, criteria)

    except asyncio.CancelledError:
        _cleanup_task(task_id)
        raise
    except Exception as e:
        log.exception(f"Evaluation {task_id} failed")
        try:
            async with db_factory() as db:
                task = await db.get(EvalTask, task_id)
                if task:
                    task.status = "failed"
                    await db.commit()
        except Exception:
            pass
        await emit_event(task_id, {"phase": "failed", "error": str(e)})
        _cleanup_task(task_id)


def run_scoring_mode(run: ModelRun) -> str:
    metrics = run.metrics_json or {}
    mode = metrics.get("scoring_mode")
    if mode == "checkpoint_judge" or metrics.get("checkpoint_evidence") is not None:
        raise ValueError("checkpoint_judge is archived under app/services/deprecated and cannot be rejudged")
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
    if mode == "legacy" and allow_legacy is not True:
        raise ValueError(LEGACY_OPT_IN)
    if mode == "scene_harness" and allow_legacy is True:
        raise ValueError("Cannot rejudge a scene_harness run in legacy mode")
    return mode


async def run_rejudge(task_id: str, db_factory, *, allow_legacy: bool = False):
    """Re-run only the judging phase without re-executing models."""
    try:
        async with db_factory() as db:
            task = await db.get(EvalTask, task_id)
            if not task or not task.criteria_json:
                return
            runs = (await db.execute(select(ModelRun).where(ModelRun.task_id == task_id))).scalars().all()
            mode = rejudge_scoring_mode(runs, allow_legacy=allow_legacy)
            if mode == "scene_harness":
                from app.services.scene_evaluation import run_scene_judging
                await run_scene_judging(task_id, db_factory, emit_event)
                _cleanup_task(task_id)
                return
            await _run_legacy_judging(task_id, db_factory, task.criteria_json)
    except Exception as e:
        log.exception(f"Rejudge {task_id} failed")
        await emit_event(task_id, {"phase": "failed", "error": str(e)})
        _cleanup_task(task_id)


async def _run_legacy_judging(task_id: str, db_factory, criteria: list[dict]):
    from app.services.deprecated.judge import judge_run

    async with db_factory() as db:
        task = await db.get(EvalTask, task_id)
        task.status = "judging"
        await db.commit()
    await emit_event(task_id, {"phase": "judging"})

    screenshot_dir = settings.sandbox_dir / task_id / "screenshots"
    screenshot_dir.mkdir(parents=True, exist_ok=True)

    async with db_factory() as db:
        runs = (await db.execute(
            select(ModelRun).where(ModelRun.task_id == task_id)
        )).scalars().all()
        run_data = [(r.id, r.status, r.generated_html_path, r.display_name) for r in runs]

    judge_sem = asyncio.Semaphore(2)  # Limit concurrent judge agents

    async def _judge_one(run_id: str, run_status: str, html_path: str | None, display_name: str):
        # `unmeasurable` runs generated an artifact fine — only the judge failed, so a
        # re-judge must be able to pick them up again.
        if run_status not in (STATUS_COMPLETED, STATUS_UNMEASURABLE) or not html_path:
            return

        async with judge_sem:
            async with db_factory() as session:
                run = await session.get(ModelRun, run_id)

                # Never clear old JudgeResult rows or score before the new judgment succeeds and
                # passes validation: preserve prior accepted results on auth/quota/crash failures.
                existing_count = len((await session.execute(
                    select(JudgeResult.id).where(JudgeResult.run_id == run_id)
                )).scalars().all())
                has_prior_accepted = (
                    existing_count > 0
                    and run.status == STATUS_COMPLETED
                    and run.score is not None
                )

                preview_origin = (
                    settings.preview_origin or f"http://127.0.0.1:{settings.preview_port}"
                ).rstrip("/")
                relative_entry = entry_path(html_path, settings.sandbox_dir / task_id / run_id)
                html_url = f"{preview_origin}/sandbox/{task_id}/{run_id}/{quote(relative_entry, safe='/')}"
                await emit_event(task_id, {"phase": "judging_run", "run_id": run_id, "display_name": display_name})

                async def on_judge_step(step_info: dict):
                    await emit_event(task_id, {
                        "phase": "judge_step",
                        "run_id": run_id,
                        **step_info,
                    })

                # Filled by judge_run with the judge model id + prompt hash of the
                # attempt that produced the verdict; written onto every JudgeResult row.
                judge_prov: dict = {}

                async def _invoke_judge(judge_model_id: str):
                    return await judge_run(
                        html_url=html_url,
                        criteria=criteria,
                        prompt=task.prompt,
                        model_id=judge_model_id,
                        screenshot_dir=screenshot_dir,
                        sandbox_html_path=Path(html_path),
                        judge_harness_id=task.judge_harness or "qwencli+qwen3.7-plus",
                        on_step=on_judge_step,
                        timeout=task.judge_timeout,
                        record_video=task.record_video,
                        provenance=judge_prov,
                    )

                async def _mark_unmeasurable(exc: JudgeUnmeasurable, attempts: int):
                    """Harness failure ≠ model failure. Preserve prior accepted results on rejudge."""
                    await session.rollback()
                    refreshed = await session.get(ModelRun, run_id)
                    if has_prior_accepted and refreshed is not None:
                        log.warning(
                            f"Rejudge for {run_id} failed ({exc.kind}); preserving previous accepted result "
                            f"(score={refreshed.score}): {exc.detail[:200]}"
                        )
                        metrics = dict(refreshed.metrics_json or {})
                        metrics["last_rejudge_failure"] = {
                            "status": STATUS_UNMEASURABLE,
                            "reason": exc.kind,
                            "detail": exc.detail[:500],
                            "judge_attempts": attempts,
                        }
                        refreshed.metrics_json = metrics
                        await session.commit()
                        await emit_event(task_id, {
                            "phase": "judge_unmeasurable",
                            "run_id": run_id,
                            "reason": exc.kind,
                            "detail": exc.detail[:300],
                            "preserved_previous_result": True,
                        })
                        return

                    log.warning(f"Run {run_id} unmeasurable ({exc.kind}): {exc.detail[:200]}")
                    refreshed.status = STATUS_UNMEASURABLE
                    refreshed.score = None
                    refreshed.unmeasurable_reason = exc.kind
                    refreshed.error = ((refreshed.error or "") +
                                       f"\n[unmeasurable:{exc.kind}] {exc.detail[:500]}").strip()
                    metrics = dict(refreshed.metrics_json or {})
                    metrics["scoring"] = {"status": STATUS_UNMEASURABLE, "reason": exc.kind,
                                          "detail": exc.detail[:500], "judge_attempts": attempts}
                    # The judge agent died, but evidence collection may have succeeded —
                    # the visual floor is still valid display data.
                    vf = _read_visual_floor(task_id, run_id, "_retry" if attempts > 1 else "")
                    if vf:
                        metrics["visual_floor"] = vf
                    refreshed.metrics_json = metrics
                    await session.commit()
                    await emit_event(task_id, {"phase": "judge_unmeasurable", "run_id": run_id,
                                          "reason": exc.kind, "detail": exc.detail[:300]})

                try:
                    attempts = 0
                    results = None
                    last_exc: JudgeUnmeasurable | None = None
                    suffix = ""
                    # Retry only causes a retry can actually fix. Auth / quota / missing binary /
                    # cancellation will fail identically the second time, so they go straight through.
                    for attempt in range(2):
                        attempts += 1
                        suffix = "" if attempt == 0 else "_retry"
                        try:
                            results = await _invoke_judge(run_id + suffix)
                            outcome, rows = score_run(criteria, results)
                            break
                        except JudgeUnmeasurable as exc:
                            last_exc = exc
                            results = None
                            if attempt == 0 and exc.retryable:
                                log.warning(f"Judge unusable for {run_id} ({exc.kind}), retrying once")
                                await emit_event(task_id, {"phase": "judge_retry", "run_id": run_id,
                                                      "reason": exc.kind})
                                continue
                            break

                    if results is None:
                        await _mark_unmeasurable(last_exc, attempts)
                        return

                    # Single scoring path: deduped rows, denominator = criteria actually judged.
                    def _fusion_meta(r: dict) -> dict | None:
                        """Trimmed fusion evidence for the row. Keys only exist on rows the
                        deterministic channel touched, so plain LLM rows store NULL."""
                        meta = {k: r[k] for k in ("deterministic_verdict", "disputed",
                                                  "judge_opinion", "telemetry_mismatches")
                                if k in r}
                        ars = r.get("assertion_results")
                        if ars:
                            meta["assertion_results"] = [
                                {k: a.get(k) for k in ("assertion_id", "verdict", "reason",
                                                       "sampled_value") if a.get(k) is not None}
                                for a in ars]
                        return meta or None

                    # All validation finished: replace old rows and score in ONE atomic transaction.
                    await session.execute(delete(JudgeResult).where(JudgeResult.run_id == run_id))
                    for r in rows:
                        session.add(JudgeResult(
                            run_id=run_id,
                            criterion_id=r["criterion_id"],
                            passed=r["passed"],
                            confidence=r.get("confidence"),
                            failure_category=r.get("failure_category"),
                            evidence_type=r.get("evidence_type", "log"),
                            evidence_path=r.get("evidence_path"),
                            evidence_text=r.get("evidence_text"),
                            judge_reasoning=r.get("judge_reasoning"),
                            judge_model=judge_prov.get("judge_model"),
                            judge_prompt_hash=judge_prov.get("judge_prompt_hash"),
                            fusion_metadata_json=_fusion_meta(r),
                        ))

                    run.status = STATUS_COMPLETED
                    run.score = outcome.score
                    run.unmeasurable_reason = None
                    metrics = dict(run.metrics_json or {})
                    metrics.pop("last_rejudge_failure", None)
                    metrics["scoring"] = {**outcome.as_metrics(), "judge_attempts": attempts}
                    vf = _read_visual_floor(task_id, run_id, suffix)
                    if vf:
                        metrics["visual_floor"] = vf
                    run.metrics_json = metrics
                    if outcome.duplicates_dropped or outcome.unknown_ids_dropped:
                        log.warning(f"Run {run_id}: dropped {outcome.duplicates_dropped} duplicate and "
                                    f"{outcome.unknown_ids_dropped} unknown criterion rows")
                    await session.commit()
                except asyncio.CancelledError:
                    await session.rollback()
                    raise
                except JudgeUnmeasurable as exc:
                    await _mark_unmeasurable(exc, max(1, attempts))
                    return
                except Exception as e:
                    # An unexpected crash here is OUR bug, not a 0.0 the model earned.
                    log.exception(f"Judge failed for run {run_id}")
                    await _mark_unmeasurable(JudgeUnmeasurable("judge_exception", f"{type(e).__name__}: {e}"),
                                             max(1, attempts))
                    return

                await emit_event(task_id, {"phase": "judge_done", "run_id": run_id, "score": run.score})

    try:
        await asyncio.gather(*[_judge_one(*rd) for rd in run_data])
    except asyncio.CancelledError:
        # Restore task status from persisted runs (preserving last-known-good accepted results)
        # and clean up task registries so cancellation never leaves a task stuck in `judging`.
        try:
            async with db_factory() as db:
                task = await db.get(EvalTask, task_id)
                if task is not None:
                    runs = (await db.execute(
                        select(ModelRun).where(ModelRun.task_id == task_id)
                    )).scalars().all()
                    if any(r.status == STATUS_COMPLETED for r in runs):
                        task.status = "completed"
                    elif any(r.status == STATUS_UNMEASURABLE for r in runs):
                        task.status = STATUS_UNMEASURABLE
                    else:
                        task.status = "cancelled"
                    await db.commit()
        except Exception:
            log.exception(f"Failed to restore status on cancelled legacy rejudge {task_id}")
        _cleanup_task(task_id)
        raise

    # Determine final status. A task whose only runs were unmeasurable is neither a success
    # nor a model failure — it needs re-judging, so say so instead of calling it "completed".
    async with db_factory() as db:
        task = await db.get(EvalTask, task_id)
        runs = (await db.execute(
            select(ModelRun).where(ModelRun.task_id == task_id)
        )).scalars().all()
        if any(r.status == STATUS_COMPLETED for r in runs):
            task.status = "completed"
        elif any(r.status == STATUS_UNMEASURABLE for r in runs):
            task.status = STATUS_UNMEASURABLE
        else:
            task.status = "failed"
        await db.commit()
        final_status = task.status

    await emit_event(task_id, {"phase": final_status})
    _cleanup_task(task_id)

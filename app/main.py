import asyncio
import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.database import async_session, init_db
from app.models import EvalTask, ModelRun
from sqlalchemy import select
from app.plugin_host import plugin_registry
from app.routers import eval_router, model_router, leaderboard_router, plugin_router, suite_router, experiment_router
from app.routers import folder_eval_router
from app.routers import replay_router
from app.routers import scene_progress_router
from app.routers import progress_plugin_router
from app.routers import trajectory_router
from app.services.replay import stop_all as stop_replays

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

preview_app = FastAPI(
    title="Three.js Arena Preview",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
preview_app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "HEAD", "OPTIONS"],
    allow_headers=["*"],
)


def _safe_path(base: Path, *parts: str) -> Path | None:
    """Resolve a path and verify it's within base. Returns None if traversal detected."""
    target = (base / Path(*parts)).resolve()
    if not target.is_relative_to(base):
        return None
    return target


async def recover_orphaned_judging_tasks() -> int:
    """Reconcile EvalTasks left in `judging` after a server crash or restart.

    Active judging tasks live in-process in `scene_evaluation._active` and hold
    an OS file lock that is released on exit. At server startup no task can
    genuinely still be judging, so any `judging` row is an orphan that would
    otherwise make `--resume` pollers hang until `task_timeout` (default 6h).
    """
    recovered = 0
    async with async_session() as db:
        tasks = (await db.execute(select(EvalTask).where(EvalTask.status == "judging"))).scalars().all()
        for task in tasks:
            runs = (await db.execute(select(ModelRun).where(ModelRun.task_id == task.id))).scalars().all()
            all_have_evidence = bool(runs) and all(
                bool((run.metrics_json or {}).get("scene_evidence")) for run in runs
            )
            for run in runs:
                metrics = dict(run.metrics_json or {})
                if not metrics.get("scene_evidence"):
                    run.status = "unmeasurable"
                    run.unmeasurable_reason = "interrupted"
                    run.error = "server restarted during judging"
                    attempt = metrics.get("evaluation_attempt")
                    if isinstance(attempt, dict) and attempt.get("status") == "running":
                        metrics["evaluation_attempt"] = {
                            **attempt,
                            "status": "interrupted",
                            "error": "server restarted during judging",
                        }
                        run.metrics_json = metrics
            task.status = "completed" if all_have_evidence else "unmeasurable"
            recovered += 1
        if recovered:
            await db.commit()
            logging.getLogger(__name__).warning(
                "Recovered %d orphaned judging task(s) from previous server session", recovered
            )
    return recovered


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.sandbox_dir.mkdir(parents=True, exist_ok=True)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    await init_db()
    await recover_orphaned_judging_tasks()
    await plugin_registry.start_all()
    preview_server = None
    preview_thread = None
    if settings.preview_server_enabled:
        if settings.preview_port == settings.server_port:
            raise RuntimeError("ARENA_PREVIEW_PORT must differ from ARENA_SERVER_PORT")
        import uvicorn

        preview_server = uvicorn.Server(uvicorn.Config(
            preview_app,
            host=settings.preview_host,
            port=settings.preview_port,
            log_level="warning",
            lifespan="off",
        ))
        preview_thread = threading.Thread(
            target=preview_server.run,
            name="arena-preview-server",
            daemon=True,
        )
        preview_thread.start()
        for _ in range(50):
            if preview_server.started or not preview_thread.is_alive():
                break
            await asyncio.sleep(0.1)
        if not preview_server.started:
            raise RuntimeError(
                f"Preview server failed to start on {settings.preview_host}:{settings.preview_port}"
            )
    try:
        yield
    finally:
        await stop_replays()
        await progress_plugin_router.stop_all()
        await plugin_registry.stop_all()
        if preview_server and preview_thread:
            preview_server.should_exit = True
            await asyncio.to_thread(preview_thread.join, 5)


app = FastAPI(title="Three.js Arena", version="0.3.0", lifespan=lifespan)

app.include_router(eval_router.router)
app.include_router(folder_eval_router.router)
app.include_router(replay_router.router)
app.include_router(scene_progress_router.router)
app.include_router(progress_plugin_router.router)
app.include_router(trajectory_router.router)
app.include_router(model_router.router)
app.include_router(leaderboard_router.router)
app.include_router(suite_router.router)
app.include_router(experiment_router.router)
app.include_router(plugin_router.router)


@app.get("/api/runtime-config")
async def runtime_config():
    return {
        "preview_origin": settings.preview_origin,
        "preview_port": settings.preview_port,
    }


async def serve_sandbox(task_id: str, run_id: str, file_path: str):
    base = (settings.sandbox_dir / task_id / run_id).resolve()
    target = _safe_path(base, file_path)
    if target is None:
        return HTMLResponse("Forbidden", status_code=403)
    if not target.exists() or not target.is_file():
        return HTMLResponse("Not found", status_code=404)

    suffix = target.suffix.lower()
    media_types = {
        ".html": "text/html", ".js": "application/javascript", ".css": "text/css",
        ".json": "application/json", ".png": "image/png", ".jpg": "image/jpeg",
        ".svg": "image/svg+xml", ".glb": "model/gltf-binary", ".gltf": "model/gltf+json",
    }
    return FileResponse(str(target), media_type=media_types.get(suffix, "application/octet-stream"))


@app.get("/screenshots/{task_id}/{filename}")
async def serve_screenshot(task_id: str, filename: str):
    base = (settings.sandbox_dir / task_id / "screenshots").resolve()
    target = _safe_path(base, filename)
    if target is None:
        return HTMLResponse("Forbidden", status_code=403)
    if not target.exists():
        return HTMLResponse("Not found", status_code=404)
    return FileResponse(str(target), media_type="image/png")


@app.get("/judge-evidence/{task_id}/{run_id}/{file_path:path}")
async def serve_judge_evidence(task_id: str, run_id: str, file_path: str):
    base = (settings.sandbox_dir / task_id / f"judge_{run_id}").resolve()
    target = _safe_path(base, file_path)
    if target is None:
        return HTMLResponse("Forbidden", status_code=403)
    if not target.exists() or not target.is_file():
        return HTMLResponse("Not found", status_code=404)
    suffix = target.suffix.lower()
    if suffix in {".html", ".htm", ".js", ".mjs"}:
        return HTMLResponse("Executable evidence is available only through the preview origin", status_code=403)
    media_types = {".json": "application/json", ".png": "image/png", ".webm": "video/webm"}
    return FileResponse(str(target), media_type=media_types.get(suffix, "application/octet-stream"))


async def serve_assets(file_path: str):
    """Serve benchmark asset files (GLB models, textures, etc.)"""
    base = (Path(__file__).parent.parent / "benchmarks").resolve()
    target = _safe_path(base, file_path)
    if target is None:
        return HTMLResponse("Forbidden", status_code=403)
    if not target.exists() or not target.is_file():
        return HTMLResponse("Not found", status_code=404)
    suffix = target.suffix.lower()
    media_types = {
        ".glb": "model/gltf-binary", ".gltf": "model/gltf+json",
        ".png": "image/png", ".jpg": "image/jpeg", ".hdr": "application/octet-stream",
        ".json": "application/json", ".js": "application/javascript",
        # vendored three.js lives under /assets/_shared/three/ — .mjs for ES modules,
        # .wasm for the Draco decoder, .html so self-test fixtures render instead of download
        ".mjs": "application/javascript", ".wasm": "application/wasm",
        ".html": "text/html", ".css": "text/css", ".txt": "text/plain",
    }
    return FileResponse(
        str(target),
        media_type=media_types.get(suffix, "application/octet-stream"),
        headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "public, max-age=3600"},
    )


GAMES_MEDIA_TYPES = {
    ".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript",
    ".css": "text/css", ".json": "application/json", ".md": "text/markdown",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml", ".webp": "image/webp", ".ico": "image/x-icon",
    ".glb": "model/gltf-binary", ".gltf": "model/gltf+json",
    ".hdr": "image/vnd.radiance", ".exr": "image/x-exr", ".ktx2": "image/ktx2",
    ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".wav": "audio/wav",
}


async def serve_games(file_path: str = ""):
    """Serve the playable games in games/.

    They load three.js and the GLB pool through /assets/, which the route above already maps to
    benchmarks/ — so the same files also run under games/serve.py with no changes.
    """
    base = (Path(__file__).parent.parent / "games").resolve()
    target = _safe_path(base, file_path) if file_path else base
    if target is None:
        return HTMLResponse("Forbidden", status_code=403)
    if target.is_dir():
        target = target / "index.html"
    if not target.exists() or not target.is_file():
        return HTMLResponse("Not found", status_code=404)
    return FileResponse(
        str(target),
        media_type=GAMES_MEDIA_TYPES.get(target.suffix.lower(), "application/octet-stream"),
        headers={"Cache-Control": "public, max-age=300"},
    )


# Generated and playable content is reachable only on the preview origin. The
# control/API app deliberately does not register these routes.
preview_app.add_api_route(
    "/sandbox/{task_id}/{run_id}/{file_path:path}", serve_sandbox, methods=["GET", "HEAD"],
)


preview_app.include_router(experiment_router.files_router)
preview_app.include_router(scene_progress_router.preview_router)
preview_app.add_api_route("/assets/{file_path:path}", serve_assets, methods=["GET", "HEAD"])
preview_app.add_api_route("/games", serve_games, methods=["GET", "HEAD"])
preview_app.add_api_route("/games/{file_path:path}", serve_games, methods=["GET", "HEAD"])


@preview_app.get("/health")
async def preview_health():
    return {"status": "ok"}


static_dir = Path(__file__).parent / "static"
app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")


def cli():
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=settings.server_port, reload=False)


if __name__ == "__main__":
    cli()

import asyncio
import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.config import resolve_control_origin, settings
from app.database import async_session, get_db, init_db
from app.routers import authoring_router, eval_router, model_router, leaderboard_router, suite_router, experiment_router
from app.services.authoring_lanes import recover_authoring_lane_provisioning
from app.services.authoring_execution import recover_authoring_execution
from app.services.authoring_exports import recover_export_publications
from app.services import authoring_batch, authoring_checkpoints, authoring_execution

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


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.sandbox_dir.mkdir(parents=True, exist_ok=True)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    await init_db()
    async with async_session() as db:
        await recover_authoring_lane_provisioning(db, startup=True)
        await recover_authoring_execution(db)
    await authoring_batch.recover_batches()
    await recover_export_publications(async_session)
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
        await authoring_batch.shutdown_batches()
        await authoring_execution.shutdown_authoring_execution()
        if preview_server and preview_thread:
            preview_server.should_exit = True
            await asyncio.to_thread(preview_thread.join, 5)


app = FastAPI(title="Three.js Arena", version="0.3.0", lifespan=lifespan)

app.include_router(eval_router.router)
app.include_router(model_router.router)
app.include_router(leaderboard_router.router)
app.include_router(suite_router.router)
app.include_router(experiment_router.router)
app.include_router(authoring_router.router)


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
    media_types = {".json": "application/json", ".png": "image/png"}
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


async def serve_authoring_checkpoint(
    lane_set_id: str,
    lane_id: str,
    checkpoint_id: str,
    file_path: str,
    db=Depends(get_db),
):
    target = await authoring_checkpoints.resolve_checkpoint_file(
        db,
        lane_set_id,
        lane_id,
        checkpoint_id,
        file_path,
        lambda set_id, ordinal: authoring_execution._lane_paths(set_id, ordinal)[1],
    )
    if target is None:
        return HTMLResponse("Not found", status_code=404)
    media_types = {
        ".html": "text/html", ".js": "application/javascript", ".mjs": "application/javascript",
        ".css": "text/css", ".json": "application/json", ".png": "image/png", ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg", ".svg": "image/svg+xml", ".glb": "model/gltf-binary",
        ".gltf": "model/gltf+json", ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".wav": "audio/wav",
    }
    # `frame-ancestors 'none'` made every published checkpoint unplayable: the control UI's
    # sandboxed iframe got ERR_BLOCKED_BY_RESPONSE. Naming the control origin grants that one
    # iframe framing permission and nothing else. Read per response so an operator can move the
    # control port without an import-time constant.
    #
    # Inline script and style are permitted because a round's deliverable is a single
    # `index.html`, and `default-src 'self'` refuses inline blocks outright, so an author's task
    # could never execute. This concedes nothing that isolates the artifact: it is arbitrary
    # untrusted code either way, and the same code in a sibling `.js` file would already run.
    # Isolation rests on the separate origin, the parent's sandbox without `allow-same-origin`,
    # and the network directives below, which stay at `'self'` so a checkpoint cannot reach any
    # other host -- no exfiltration, no remote code.
    policy = (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "base-uri 'none'; object-src 'none'; "
        f"frame-ancestors {resolve_control_origin()}"
    )
    return FileResponse(
        str(target),
        media_type=media_types.get(target.suffix.lower(), "application/octet-stream"),
        headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": policy},
    )


preview_app.add_api_route(
    "/authoring-checkpoints/{lane_set_id}/{lane_id}/{checkpoint_id}/{file_path:path}",
    serve_authoring_checkpoint,
    methods=["GET", "HEAD"],
)
preview_app.include_router(experiment_router.files_router)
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
    # Uvicorn's Windows reload supervisor selects an event loop that cannot launch asyncio
    # subprocesses. Authoring probes and builds require subprocess support, so the control
    # service must run in the normal single-process event loop.
    uvicorn.run("app.main:app", host="0.0.0.0", port=settings.server_port, reload=False)


if __name__ == "__main__":
    cli()

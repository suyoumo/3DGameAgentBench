import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.database import init_db
from app.routers import eval_router, model_router, leaderboard_router, suite_router, experiment_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")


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
    yield


app = FastAPI(title="Three.js Arena", version="0.3.0", lifespan=lifespan)

app.include_router(eval_router.router)
app.include_router(model_router.router)
app.include_router(leaderboard_router.router)
app.include_router(suite_router.router)
app.include_router(experiment_router.router)


@app.get("/sandbox/{task_id}/{run_id}/{file_path:path}")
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
    media_types = {".json": "application/json", ".png": "image/png", ".html": "text/html", ".js": "application/javascript"}
    return FileResponse(str(target), media_type=media_types.get(suffix, "application/octet-stream"))


# Per-round snapshots of long-horizon change experiments (cpK_index.html reference
# /assets/... absolutely, so every round is playable straight from this origin).
LH_ARTIFACTS_DIR = Path(__file__).parent.parent / "probe_longhorizon" / "artifacts"
_LH_SUITE_RE = re.compile(r"^[A-Za-z0-9_\-]+$")
_LH_FILE_RE = re.compile(r"^(cp\d+_(index\.html|prompt\.md)|report\.json)$")


@app.get("/lh-artifacts/{suite_id}/{filename}")
async def serve_lh_artifact(suite_id: str, filename: str):
    if not _LH_SUITE_RE.match(suite_id) or not _LH_FILE_RE.match(filename):
        return HTMLResponse("Forbidden", status_code=403)
    target = LH_ARTIFACTS_DIR / f"change_exp_{suite_id}" / filename
    if not target.exists() or not target.is_file():
        return HTMLResponse("Not found", status_code=404)
    media_types = {".html": "text/html", ".md": "text/markdown; charset=utf-8", ".json": "application/json"}
    return FileResponse(str(target), media_type=media_types.get(target.suffix.lower(), "application/octet-stream"))


@app.get("/assets/{file_path:path}")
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
    from fastapi.responses import Response
    content = target.read_bytes()
    return Response(
        content=content,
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


@app.get("/games")
@app.get("/games/{file_path:path}")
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


static_dir = Path(__file__).parent / "static"
app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")


def cli():
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=settings.server_port, reload=True)


if __name__ == "__main__":
    cli()

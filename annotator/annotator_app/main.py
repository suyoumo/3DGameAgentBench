from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from .config import settings
from .database import async_session, init_db
from .routers import annotation


STATIC_DIR = Path(__file__).parent / "static"

preview_app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
preview_app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "HEAD", "OPTIONS"],
    allow_headers=["*"],
)
preview_app.include_router(annotation.files_router)


@preview_app.get("/health")
async def preview_health():
    return {"status": "ok"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if settings.preview_port == settings.server_port:
        raise RuntimeError("ANNOTATOR_PREVIEW_PORT must differ from ANNOTATOR_SERVER_PORT")
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.data_dir / "annotation_packs").mkdir(parents=True, exist_ok=True)
    (settings.data_dir / "annotation_evidence").mkdir(parents=True, exist_ok=True)
    await init_db()
    async with async_session() as session:
        await annotation.scan_packs(session)

    import uvicorn

    server = uvicorn.Server(
        uvicorn.Config(
            preview_app,
            host=settings.preview_host,
            port=settings.preview_port,
            log_level="warning",
            lifespan="off",
        )
    )
    thread = threading.Thread(target=server.run, name="annotation-preview", daemon=True)
    thread.start()
    for _ in range(50):
        if server.started or not thread.is_alive():
            break
        await asyncio.sleep(0.1)
    if not server.started:
        raise RuntimeError(f"Preview server failed to start on {settings.preview_port}")
    try:
        yield
    finally:
        server.should_exit = True
        await asyncio.to_thread(thread.join, 5)


app = FastAPI(title="3DGameAgentBench Annotator", version="2", lifespan=lifespan)
app.include_router(annotation.router)


@app.get("/api/runtime-config")
async def runtime_config():
    return {
        "preview_origin": settings.preview_origin,
        "preview_port": settings.preview_port,
    }


@app.get("/", response_class=HTMLResponse)
async def home():
    return HTMLResponse((STATIC_DIR / "index.html").read_text(encoding="utf-8"))


app.mount("/", StaticFiles(directory=str(STATIC_DIR)), name="static")


def cli() -> None:
    import uvicorn

    uvicorn.run(
        "annotator_app.main:app",
        host=settings.server_host,
        port=settings.server_port,
        reload=False,
    )


if __name__ == "__main__":
    cli()

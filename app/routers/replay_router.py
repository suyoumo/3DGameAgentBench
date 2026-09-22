import asyncio
import json
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models import EvalTask, ModelRun
from app.routers.eval_router import _task_to_response
from app.services.folder_eval import entry_path
from app.services.evidence_groups import annotate_screenshots
from app.services.replay import load_recording, sessions, start_replay

router = APIRouter(prefix="/api", tags=["replay"])


def video_evidence(judge_dir: Path, prefix: str, running: bool):
    """Only advertise the finalized video from this attempt, never a stale glob match."""
    metadata = judge_dir / "video.json"
    if not metadata.is_file():
        return {"status": "missing", "reason": "此历史评测未录制视频；开启录像后重新评测可生成。"}
    try:
        data = json.loads(metadata.read_text(encoding="utf-8"))
        status = data.get("status")
        if status == "disabled":
            return {"status": status, "reason": "本次评测已关闭视频录制，仍可查看截图和动作记录。"}
        # judge_attempts may still name the previous retry while a rejudge is running.
        # Do not present that old finalized file as evidence of the new execution.
        if status in {"recording", "available"} and running:
            return {"status": "recording", "reason": "正在准备或录制 Judge 视频，评测结束后可播放。"}
        if status == "available":
            path = judge_dir / data["path"]
            if (path.suffix.lower() == ".webm" and path.resolve().is_relative_to((judge_dir / "videos").resolve())
                    and path.resolve().is_relative_to(judge_dir.resolve()) and path.is_file() and path.stat().st_size):
                relative = path.relative_to(judge_dir).as_posix()
                return {"status": "available", "url": prefix + quote(relative, safe="/"),
                        "audio": False, "size_bytes": path.stat().st_size}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return {"status": "failed", "reason": "本次录像未完成或文件不可用；截图与 Judge 评价不受影响。"}


async def evidence(task_id, run_id, db):
    run = await db.get(ModelRun, run_id)
    task = await db.get(EvalTask, task_id)
    if not run or not task or run.task_id != task_id:
        raise HTTPException(404, "Run not found")
    if (run.metrics_json or {}).get("scene_harness"):
        from app.services.scene_evidence import scene_evidence
        result = await _task_to_response(task, db)
        judged = next(r for r in result.runs if r.id == run_id)
        try:
            payload = scene_evidence(task_id, run, task.criteria_json or [],
                                     [v.model_dump() for v in judged.judge_results])
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return run, payload["recording"], payload
    base = (settings.sandbox_dir / task_id).resolve()
    if not base.is_relative_to(settings.sandbox_dir.resolve()):
        raise HTTPException(400, "Invalid task path")
    # The scoring metadata tells us which attempt supplied the verdict.
    attempts = ((run.metrics_json or {}).get("scoring") or {}).get("judge_attempts", 1)
    suffix = "_retry" if attempts > 1 else ""
    judge_dir = base / f"judge_{run_id}{suffix}"
    if not judge_dir.resolve().is_relative_to(base):
        raise HTTPException(400, "Invalid run path")
    if not judge_dir.exists():
        raise HTTPException(404, "尚无 Judge 证据。")
    html = Path(run.generated_html_path or "")
    if not run.generated_html_path or not html.resolve().is_relative_to(base / run_id):
        raise HTTPException(400, "Game snapshot is missing or outside the run directory")
    recording = await asyncio.to_thread(load_recording, judge_dir / "replay.jsonl", html)
    running = task.status not in {"completed", "failed", "unmeasurable"}
    if running:
        recording.update(available=False, reason="评测仍在运行，结束后再回放。")
    prefix = f"/judge-evidence/{task_id}/{run_id}{suffix}/"
    screenshots = [{"name": p.name, "url": prefix + "screenshots/" + quote(p.name, safe="")}
                   for p in sorted((judge_dir / "screenshots").glob("*.png"))
                   if p.is_file() and p.resolve().is_relative_to(judge_dir.resolve())]
    screenshots = annotate_screenshots(screenshots, recording["commands"], task.criteria_json or [])
    result = await _task_to_response(task, db)
    judged = next(r for r in result.runs if r.id == run_id)
    return run, recording, {"recording": {k: v for k, v in recording.items() if k not in {"inputs", "meta"}},
                            "screenshots": screenshots, "criteria": task.criteria_json or [],
                            "video": video_evidence(judge_dir, prefix, running),
                            "verdicts": [v.model_dump() for v in judged.judge_results], "attempt": attempts}


@router.get("/eval/{task_id}/runs/{run_id}/replay-evidence")
async def get_evidence(task_id: str, run_id: str, db: AsyncSession = Depends(get_db)):
    _, _, result = await evidence(task_id, run_id, db)
    return result


@router.post("/eval/{task_id}/runs/{run_id}/replay")
async def create_replay(task_id: str, run_id: str, db: AsyncSession = Depends(get_db)):
    run, recording, _ = await evidence(task_id, run_id, db)
    if not recording["available"]:
        raise HTTPException(409, recording["reason"])
    if (run.metrics_json or {}).get("scene_harness"):
        from app.services.scene_evidence import accepted_work, start_scene_replay
        try:
            return start_scene_replay(accepted_work(task_id, run), recording).response()
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
    origin = (settings.preview_origin or f"http://127.0.0.1:{settings.preview_port}").rstrip("/")
    entry = entry_path(run.generated_html_path, settings.sandbox_dir / task_id / run_id)
    try:
        return start_replay(f"{origin}/sandbox/{task_id}/{run_id}/{quote(entry, safe='/')}", recording).response()
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


def get_session(session_id):
    if session_id not in sessions:
        raise HTTPException(404, "回放会话已结束或服务已重启。")
    session = sessions[session_id]
    session.last_seen = time.monotonic()
    return session


@router.get("/replays/{session_id}")
async def replay_status(session_id: str):
    return get_session(session_id).response()


@router.get("/replays/{session_id}/frame")
async def replay_frame(session_id: str):
    frame = get_session(session_id).frame
    return Response(content=frame or b"", status_code=200 if frame else 204,
                    media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.delete("/replays/{session_id}")
async def stop_replay(session_id: str):
    session = get_session(session_id)
    if session.task and not session.task.done():
        session.task.cancel()
        await asyncio.gather(session.task, return_exceptions=True)
    session.status = "stopped"
    return session.response()

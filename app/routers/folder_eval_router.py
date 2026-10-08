import asyncio
import shutil

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import HARNESS_PRESETS, settings
from app.database import get_db
from app.models import EvalTask, ModelRun
from app.routers.eval_router import _rejudge_in_background, _task_to_response
from app.schemas import CriterionSchema, EvalTaskResponse
from app.services.folder_eval import MAX_BYTES, folder_root, scan_folder, snapshot, web_files

router = APIRouter(prefix="/api/folder-eval", tags=["folder-eval"])


class ScanRequest(BaseModel):
    root: str


class ImportedCriterion(CriterionSchema):
    model_config = ConfigDict(extra="allow")
    weight: float = Field(default=1, gt=0, allow_inf_nan=False)

    @field_validator("id", "description")
    @classmethod
    def nonempty(cls, value):
        if not value.strip():
            raise ValueError("Criterion ID and description must not be empty")
        return value.strip()


class FolderEvalRequest(ScanRequest):
    entries: list[str] = Field(min_length=1, max_length=32)
    criteria: list[ImportedCriterion] = Field(min_length=1, max_length=200)
    prompt: str = "Evaluate the selected existing game artifacts against the supplied criteria."
    judge_model: str = "qwen3.7-plus"
    judge_harness: str = "qwencli+qwen3.7-plus"
    progress_harness: str | None = None
    judge_timeout: int = Field(default=3600, ge=60, le=7200)
    record_video: bool = True
    scene_harness: bool = False
    display_title: str | None = Field(default=None, max_length=300)


@router.post("/scan")
async def scan(req: ScanRequest):
    try:
        return await asyncio.to_thread(scan_folder, req.root)
    except (ValueError, OSError) as error:
        raise HTTPException(400, str(error)) from error


@router.post("", response_model=EvalTaskResponse)
async def create(req: FolderEvalRequest, bg: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    if req.judge_harness not in HARNESS_PRESETS:
        raise HTTPException(400, "Unknown judge harness")
    if req.scene_harness and HARNESS_PRESETS[req.judge_harness]["binary"] != "codex":
        raise HTTPException(400, "自动场景准备目前需要选择 Codex judge。")
    if req.progress_harness is not None:
        if not req.scene_harness:
            raise HTTPException(400, "进度控制模型仅用于自动场景准备模式。")
        if req.progress_harness not in HARNESS_PRESETS:
            raise HTTPException(400, "Unknown progress harness")
        if HARNESS_PRESETS[req.progress_harness]["binary"] != "codex":
            raise HTTPException(400, "进度控制目前需要选择 Codex harness。")
    if len({c.id for c in req.criteria}) != len(req.criteria):
        raise HTTPException(400, "评分标准 ID 不能重复。")
    try:
        root = folder_root(req.root)
        sandbox = settings.sandbox_dir.resolve()
        if sandbox.is_relative_to(root) or root.is_relative_to(sandbox):
            raise ValueError("请选择 sandbox 之外的原始游戏目录。")
        scan_result = await asyncio.to_thread(scan_folder, str(root))
        entries = list(dict.fromkeys(req.entries))
        if not set(entries).issubset(scan_result["entries"]):
            raise ValueError("所选入口无效或已变更，请重新扫描。")
        files = await asyncio.to_thread(web_files, root)
        if sum(p.stat().st_size for p in files) * len(entries) > MAX_BYTES:
            raise ValueError("本次快照总量超过 2 GiB，请缩小目录或减少所选产物。")
    except (ValueError, OSError) as error:
        raise HTTPException(400, str(error)) from error

    task = EvalTask(prompt=req.prompt, display_title=req.display_title or f"Folder Eval: {root.name}",
                    judge_model=req.judge_model, judge_harness=req.judge_harness,
                    progress_harness=req.progress_harness,
                    judge_timeout=req.judge_timeout,
                    record_video=req.record_video,
                    criteria_json=[c.model_dump() for c in req.criteria])
    db.add(task)
    await db.flush()
    task_dir = sandbox / task.id
    try:
        for entry in entries:
            run = ModelRun(task_id=task.id, model=f"imported:{entry}", display_name=entry,
                           status="completed", metrics_json={"imported": True, "source_root": str(root),
                                                             "scene_harness": req.scene_harness})
            db.add(run)
            await db.flush()
            destination = task_dir / run.id
            await asyncio.to_thread(snapshot, root, files, destination)
            run.generated_html_path = str(destination / entry)
            run.files_created = [p.relative_to(root).as_posix() for p in files]
        await db.commit()
    except Exception:
        await db.rollback()
        # Only our newly allocated UUID directory; the source is never touched.
        if task_dir.is_relative_to(sandbox) and task_dir.exists():
            await asyncio.to_thread(shutil.rmtree, task_dir)
        raise
    await db.refresh(task)
    bg.add_task(_rejudge_in_background, task.id)
    return await _task_to_response(task, db)

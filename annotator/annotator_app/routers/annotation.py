"""Manual annotation packs, verdicts, evidence, and playable previews."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import stat
import tarfile
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..bundle import create_annotation_bundle
from ..config import settings
from ..database import get_db
from ..scoring import objective_score
from ..models import (
    AnnotationClip,
    AnnotationEvidence,
    AnnotationPack,
    AnnotationSubjective,
    AnnotationTask,
    AnnotationVerdict,
)

router = APIRouter(prefix="/api/annotation", tags=["annotation"])
files_router = APIRouter(tags=["annotation"])

PACKS_DIR = settings.data_dir / "annotation_packs"
EVIDENCE_DIR = settings.data_dir / "annotation_evidence"
RECORDER_PATH = Path(__file__).parent.parent / "static" / "annot-recorder.js"
PACK_MARKER = ".annotation-pack.json"
MAX_ARCHIVE_FILES = 50_000
MAX_ARCHIVE_BYTES = 4 * 1024 * 1024 * 1024
VALID_VERDICTS = {"pass", "partial", "fail", "unknown"}
UNKNOWN_CATEGORIES = {
    "评估点设计不合理",
    "评估点无法人评",
    "资源/资产加载问题导致无法判定",
    "其他",
}
SUBJECTIVE_DIMENSIONS = ("visual", "audio", "gameplay", "controls", "appeal")
EVIDENCE_SUFFIXES = {
    "video": ".webm",
    "screenshot": ".png",
    "inputlog": ".json",
    "session_video": ".webm",
    "session_inputlog": ".json",
}
SESSION_POINT_ID = "__session__"
MAX_EVIDENCE_BYTES = 2 * 1024 * 1024 * 1024
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,300}$")
LOW_INFORMATION_NOTES = {
    "差", "不行", "不好", "无", "na", "n/a", "ok", "呵呵", "垃圾", "low",
    "bad", "poor", "weak", "no", "nope", "none", "-", "。", "、",
}
NOTE_QUALITY_MESSAGE = "备注请具体描述：看到了什么现象、期望应该怎样、在哪一步/哪个功能点出问题"
VALID_INPUT_EVENTS = {"keydown", "keyup", "mousedown", "mouseup", "click", "wheel", "pointerdown", "touchstart"}
ANNOTATION_MEDIA_TYPES = {
    ".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript",
    ".css": "text/css", ".json": "application/json", ".md": "text/markdown",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
    ".svg": "image/svg+xml", ".glb": "model/gltf-binary", ".gltf": "model/gltf+json",
    ".bin": "application/octet-stream", ".wasm": "application/wasm",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg",
}


def _safe_path(base: Path, *parts: str) -> Path | None:
    base = base.resolve()
    target = (base / Path(*parts)).resolve()
    return target if target.is_relative_to(base) else None


def _unsupported_standard_pack_message(root: Path) -> str:
    top_level = sorted(path.name for path in root.iterdir())[:30] if root.is_dir() else []
    package_count = sum(1 for _ in root.rglob("package.json")) if root.is_dir() else 0
    rounds_count = sum(1 for _ in root.rglob("rounds-and-scoring.json")) if root.is_dir() else 0
    looks_like_code = any(name in top_level for name in ("annotator_app", "pyproject.toml", "start.sh", "tests"))
    if looks_like_code:
        return (
            "这看起来是标注器代码包，不是题目包。题目包应包含 package.json、task.json、"
            "rounds-and-scoring.json 和可玩的 checkpoints；请改选“题目包.tar.gz”或转换后的题目包。"
        )
    if package_count == 0 or rounds_count == 0:
        return (
            "这个文件不是可直接导入的标准题目包。标准题目包应包含 package.json 和 "
            "rounds-and-scoring.json；带 GLB 等资产的原始交付包请先用 annotation-pack-convert skill 转换。"
        )
    return "题目包结构不完整或不可玩，请检查 package.json、rounds-and-scoring.json 和 checkpoints。"


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read {path.name}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return value


def _zip_name(info: zipfile.ZipInfo) -> str:
    """Recover common GBK filenames that zipfile decoded as CP437."""
    name = info.filename
    if info.flag_bits & 0x800:
        return name
    for encoding in ("utf-8", "gbk"):
        try:
            return name.encode("cp437").decode(encoding)
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
    return name


def _ignored_archive_path(path: PurePosixPath) -> bool:
    return any(part == "__MACOSX" or part == ".DS_Store" or part.startswith("._") for part in path.parts)


def _validated_archive_member(raw_name: str) -> PurePosixPath:
    member = PurePosixPath(raw_name.replace("\\", "/"))
    if member.is_absolute() or not member.parts or any(part in {"", ".", ".."} for part in member.parts):
        raise ValueError(f"Unsafe archive member: {raw_name!r}")
    return member


def _extract_zip(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=False)
    try:
        with zipfile.ZipFile(source) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ARCHIVE_FILES:
                raise ValueError(f"Archive has too many entries ({len(infos)})")
            total = sum(info.file_size for info in infos)
            if total > MAX_ARCHIVE_BYTES:
                raise ValueError(f"Archive expands beyond {MAX_ARCHIVE_BYTES} bytes")
            for info in infos:
                member = _validated_archive_member(_zip_name(info))
                if _ignored_archive_path(member):
                    continue
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise ValueError(f"Archive symlinks are not allowed: {member}")
                target = _safe_path(destination, *member.parts)
                if target is None:
                    raise ValueError(f"Unsafe archive member: {member}")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source_file, target.open("wb") as output:
                    shutil.copyfileobj(source_file, output, length=1024 * 1024)
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise


def _extract_tar(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=False)
    try:
        with tarfile.open(source, mode="r:*") as archive:
            members = archive.getmembers()
            if len(members) > MAX_ARCHIVE_FILES:
                raise ValueError(f"Archive has too many entries ({len(members)})")
            total = sum(member.size for member in members if member.isfile())
            if total > MAX_ARCHIVE_BYTES:
                raise ValueError(f"Archive expands beyond {MAX_ARCHIVE_BYTES} bytes")
            hardlinks: list[tuple[Path, PurePosixPath]] = []
            extracted_regular: set[PurePosixPath] = set()
            for info in members:
                member = _validated_archive_member(info.name)
                if _ignored_archive_path(member):
                    continue
                target = _safe_path(destination, *member.parts)
                if target is None:
                    raise ValueError(f"Unsafe archive member: {member}")
                if info.issym():
                    raise ValueError(f"Archive symlinks are not allowed: {member}")
                if info.ischr() or info.isblk() or info.isfifo() or info.isdev():
                    raise ValueError(f"Archive special files are not allowed: {member}")
                if info.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif info.islnk():
                    hardlinks.append((target, _validated_archive_member(info.linkname)))
                elif info.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    source_file = archive.extractfile(info)
                    if source_file is None:
                        raise ValueError(f"Cannot read archive member: {member}")
                    with source_file, target.open("wb") as output:
                        shutil.copyfileobj(source_file, output, length=1024 * 1024)
                    extracted_regular.add(member)
                else:
                    raise ValueError(f"Unsupported archive member type: {member}")
            for target, link_member in hardlinks:
                source_target = _safe_path(destination, *link_member.parts)
                if link_member not in extracted_regular or source_target is None or not source_target.is_file():
                    raise ValueError(f"Unsafe or missing hardlink target: {link_member}")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.unlink(missing_ok=True)
                try:
                    target.hardlink_to(source_target)
                except OSError:
                    shutil.copy2(source_target, target)
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise


def _extract_archive(source: Path, destination: Path, filename: str) -> None:
    lowered = filename.lower()
    if lowered.endswith(".zip"):
        _extract_zip(source, destination)
    elif lowered.endswith((".tar.gz", ".tgz", ".tar")):
        _extract_tar(source, destination)
    else:
        raise ValueError("仅支持 .zip、.tar.gz、.tgz 或 .tar 题目包")


def _metadata_sha(pack_dir: Path) -> str:
    digest = hashlib.sha256()
    metadata_names = {"package.json", "task.json", "rounds-and-scoring.json", "checkpoint.json"}
    paths = sorted(path for path in pack_dir.rglob("*.json") if path.name in metadata_names)
    if not paths:
        raise ValueError("No annotation package metadata found")
    for path in paths:
        digest.update(path.relative_to(pack_dir).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _package_files(pack_dir: Path) -> list[Path]:
    result: list[Path] = []
    for path in pack_dir.rglob("package.json"):
        try:
            package = _read_json(path)
        except ValueError:
            continue
        if package.get("format") == "arena-authoring-task-package":
            result.append(path)
    return sorted(result)


def _parse_pack(pack_dir: Path, pack_id: str) -> list[dict]:
    pack_dir = pack_dir.resolve()
    package_files = _package_files(pack_dir)
    if not package_files:
        raise ValueError("No arena-authoring-task-package package.json found")

    tasks: list[dict] = []
    seen_task_ids: set[str] = set()
    for package_file in package_files:
        task_dir = package_file.parent
        package = _read_json(package_file)
        rounds_doc = _read_json(task_dir / "rounds-and-scoring.json")
        task_doc = _read_json(task_dir / "task.json")
        rounds = rounds_doc.get("rounds")
        if not isinstance(rounds, list) or not rounds:
            raise ValueError(f"{task_dir.name}: rounds-and-scoring.json has no rounds")
        task_id = str(task_doc.get("id") or task_doc.get("task_id") or task_dir.name)
        if task_id in seen_task_ids:
            base_task_id = task_id
            suffix = 2
            while task_id in seen_task_ids:
                task_id = f"{base_task_id}#{suffix}"
                suffix += 1
        seen_task_ids.add(task_id)

        normalized_rounds: list[dict] = []
        for index, raw_round in enumerate(rounds):
            if not isinstance(raw_round, dict):
                raise ValueError(f"{task_id}: round {index + 1} is not an object")
            points = raw_round.get("scoring_points") or []
            if not isinstance(points, list):
                raise ValueError(f"{task_id}: scoring_points must be a list")
            normalized_points = []
            point_id_counts: dict[str, int] = {}
            used_point_ids: set[str] = set()
            coordinate_warnings: list[str] = []
            for point_index, point in enumerate(points):
                if not isinstance(point, dict):
                    raise ValueError(f"{task_id}: scoring point {point_index + 1} is not an object")
                point_id = str(point.get("point_id") or point.get("id") or "")
                if not point_id:
                    raise ValueError(f"{task_id}: scoring point without an id")
                original_point_id = point_id
                point_id_counts[original_point_id] = point_id_counts.get(original_point_id, 0) + 1
                if point_id_counts[original_point_id] > 1 or point_id in used_point_ids:
                    suffix = point_id_counts[original_point_id]
                    point_id = f"{original_point_id}#{suffix}"
                    while point_id in used_point_ids:
                        suffix += 1
                        point_id = f"{original_point_id}#{suffix}"
                    point_id_counts[original_point_id] = suffix
                    coordinate_warnings.append(
                        f"{task_id} round {index + 1}: duplicate point_id {original_point_id!r} "
                        f"was imported as {point_id!r}"
                    )
                used_point_ids.add(point_id)
                normalized_point = {
                    "id": point_id if point_id != original_point_id else str(point.get("id") or point_id),
                    "point_id": point_id,
                    "position": int(point.get("position", point_index)),
                    "category": str(point.get("category") or "new"),
                    "operation": str(point.get("operation") or ""),
                    "expected_result": str(point.get("expected_result") or ""),
                }
                for translated_field in ("operation_en", "expected_result_en"):
                    if point.get(translated_field):
                        normalized_point[translated_field] = str(point[translated_field])
                normalized_points.append(normalized_point)
            normalized_rounds.append({
                "id": str(raw_round.get("id") or f"round-{index + 1}"),
                "position": int(raw_round.get("position", index)),
                "number": index + 1,
                "turn_type": str(raw_round.get("turn_type") or ""),
                "prompt": str(raw_round.get("prompt") or ""),
                "scoring_points": normalized_points,
                "coordinate_warnings": coordinate_warnings,
            })

        builds: list[dict] = []
        for build_index, raw_build in enumerate(package.get("builds") or []):
            if not isinstance(raw_build, dict):
                continue
            build_path_text = str(raw_build.get("path") or "")
            build_path = _safe_path(task_dir, build_path_text)
            if not build_path_text or build_path is None or not build_path.is_dir():
                raise ValueError(f"{task_id}: invalid build path {build_path_text!r}")
            model_build = build_path.name
            available_rounds = []
            for round_data in normalized_rounds:
                cp_number = round_data["number"]
                checkpoint_dir = build_path / "checkpoints" / f"cp{cp_number}"
                checkpoint_file = checkpoint_dir / "checkpoint.json"
                if not checkpoint_file.is_file():
                    continue
                checkpoint = _read_json(checkpoint_file)
                entry_path = str(checkpoint.get("entry_path") or f"rounds/cp{cp_number}/index.html")
                entry = _safe_path(checkpoint_dir / "game", entry_path)
                if entry is None or not entry.is_file():
                    raise ValueError(f"{task_id}/{model_build}/cp{cp_number}: missing entry {entry_path!r}")
                artifact_url = (
                    f"/annot/{pack_id}/{task_id}/{model_build}/checkpoints/"
                    f"cp{cp_number}/game/{entry_path}"
                )
                available_rounds.append({
                    **round_data,
                    "checkpoint": cp_number,
                    "entry_path": entry_path,
                    "artifact_url": artifact_url,
                })
            if not available_rounds:
                raise ValueError(f"{task_id}/{model_build}: no playable checkpoints")
            builds.append({
                "adapter_id": str(raw_build.get("adapter_id") or model_build),
                "number": int(raw_build.get("number", build_index + 1)),
                "model_build": model_build,
                "path": build_path.relative_to(task_dir).as_posix(),
                "rounds": available_rounds,
            })
        if not builds:
            raise ValueError(f"{task_id}: package has no builds")
        tasks.append({
            "task_id": task_id,
            "title": str(task_doc.get("title") or task_id),
            "round_count": len(normalized_rounds),
            "package_path": task_dir.relative_to(pack_dir).as_posix(),
            "rounds": normalized_rounds,
            "builds": builds,
        })
    return tasks


def _add_annotation_tasks(db: AsyncSession, pack_id: str, tasks: list[dict]) -> None:
    for task in tasks:
        db.add(AnnotationTask(
            pack_id=pack_id,
            task_id=task["task_id"],
            title=task["title"],
            round_count=task["round_count"],
            package_path=task["package_path"],
            rounds_json=task["rounds"],
            builds_json=task["builds"],
        ))


def _coordinate_warnings(tasks: list[dict]) -> list[str]:
    return list(dict.fromkeys(
        warning
        for task in tasks
        for round_data in task["rounds"]
        for warning in round_data.get("coordinate_warnings", [])
    ))


def _parsed_coordinates(tasks: list[dict]) -> set[tuple[str, str, int, str]]:
    return {
        (task["task_id"], build["model_build"], round_data["position"], point["point_id"])
        for task in tasks
        for build in task["builds"]
        for round_data in build["rounds"]
        for point in round_data["scoring_points"]
    }


async def _register_pack(
    db: AsyncSession,
    pack_dir: Path,
    pack_id: str,
    filename: str,
    sha256: str,
) -> AnnotationPack:
    if not SAFE_ID_RE.fullmatch(pack_id):
        raise ValueError(f"Invalid pack id {pack_id!r}")
    existing = await db.get(AnnotationPack, pack_id)
    if existing:
        return existing
    duplicate = (await db.execute(select(AnnotationPack).where(AnnotationPack.sha256 == sha256))).scalar_one_or_none()
    if duplicate:
        return duplicate
    tasks = _parse_pack(pack_dir, pack_id)
    pack = AnnotationPack(
        id=pack_id,
        original_filename=filename,
        sha256=sha256,
        content_sha256=_metadata_sha(pack_dir),
    )
    db.add(pack)
    _add_annotation_tasks(db, pack_id, tasks)
    await db.commit()
    await db.refresh(pack)
    return pack


def _task_payload(task: AnnotationTask) -> dict:
    return {
        "task_id": task.task_id,
        "title": task.title,
        "round_count": task.round_count,
        "rounds": task.rounds_json,
        "models": task.builds_json,
    }


async def _pack_payload(db: AsyncSession, pack: AnnotationPack, *, detail: bool) -> dict:
    tasks = (await db.execute(
        select(AnnotationTask).where(AnnotationTask.pack_id == pack.id).order_by(AnnotationTask.task_id)
    )).scalars().all()
    payload = {
        "id": pack.id,
        "original_filename": pack.original_filename,
        "sha256": pack.sha256,
        "created_at": pack.created_at.isoformat(),
        "task_count": len(tasks),
        "model_count": sum(len(task.builds_json) for task in tasks),
    }
    if detail:
        payload["tasks"] = [_task_payload(task) for task in tasks]
    return payload


async def _annotation_task(db: AsyncSession, pack_id: str, task_id: str) -> AnnotationTask:
    task = (await db.execute(select(AnnotationTask).where(
        AnnotationTask.pack_id == pack_id, AnnotationTask.task_id == task_id,
    ))).scalar_one_or_none()
    if not task:
        raise HTTPException(404, "Annotation task not found")
    return task


def _validate_round(task: AnnotationTask, model_build: str, round_position: int) -> dict:
    build = next((item for item in task.builds_json if item["model_build"] == model_build), None)
    if not build:
        raise HTTPException(422, "Unknown model build")
    round_data = next((item for item in build["rounds"] if item["position"] == round_position), None)
    if not round_data:
        raise HTTPException(422, "Unknown round position")
    return round_data


def _validate_coordinate(task: AnnotationTask, model_build: str, round_position: int, scoring_point_id: str) -> None:
    round_data = _validate_round(task, model_build, round_position)
    if not any(point["point_id"] == scoring_point_id for point in round_data["scoring_points"]):
        raise HTTPException(422, "Unknown scoring point")


class VerdictRequest(BaseModel):
    pack_id: str
    task_id: str
    model_build: str
    round_position: int
    scoring_point_id: str
    annotator_name: str = Field(min_length=1, max_length=200)
    verdict: str
    note: str | None = None
    note_category: str | None = None


class SubjectiveRequest(BaseModel):
    pack_id: str
    task_id: str
    annotator_name: str = Field(min_length=1, max_length=200)
    game_category: str = ""
    dimensions: dict = Field(default_factory=dict)
    screenshots: dict = Field(default_factory=dict)
    conclusion: dict = Field(default_factory=dict)


def _normalized_verdict(value: str) -> str:
    value = value.strip().lower()
    return "unknown" if value in {"na", "n/a"} else value


def _note_is_substantive(note: str) -> bool:
    text = note.strip()
    if len(text) < 10:
        return False
    folded = re.sub(r"[\s\W_]+", "", text.lower())
    for word in sorted(LOW_INFORMATION_NOTES, key=len, reverse=True):
        folded = folded.replace(re.sub(r"[\s\W_]+", "", word.lower()), "")
    return bool(folded)


def _valid_input_count(document: object) -> int:
    if not isinstance(document, dict) or not isinstance(document.get("events"), list):
        return 0
    strong = sum(
        isinstance(event, dict) and str(event.get("type", "")).lower() in VALID_INPUT_EVENTS
        for event in document["events"]
    )
    moves = sum(
        isinstance(event, dict) and str(event.get("type", "")).lower() in {"mousemove", "pointermove", "touchmove"}
        for event in document["events"]
    )
    return strong + (1 if moves >= 3 else 0)


def _split_note(row: AnnotationVerdict) -> tuple[str | None, str | None]:
    note = row.note or None
    if _normalized_verdict(row.verdict) != "unknown" or not note or not note.startswith("【"):
        return None, note
    close = note.find("】")
    if close < 1:
        return None, note
    category = note[1:close]
    return (category if category in UNKNOWN_CATEGORIES else None), note[close + 1:].lstrip() or None


def _strict_verdict_complete(row: AnnotationVerdict, evidence: list[AnnotationEvidence], clips: list[AnnotationClip]) -> bool:
    verdict = _normalized_verdict(row.verdict)
    category, note = _split_note(row)
    if verdict == "pass":
        return True
    if not _note_is_substantive(note or ""):
        return False
    if verdict == "unknown":
        return category in UNKNOWN_CATEGORIES
    return verdict in {"partial", "fail"} and (bool(evidence) or bool(clips))


def _subjective_summary(data: dict, task: AnnotationTask) -> list[dict]:
    rows = []
    for build in task.builds_json:
        model_build = build["model_build"]
        scores = [
            data.get("dimensions", {}).get(dimension, {}).get("scores", {}).get(model_build)
            for dimension in SUBJECTIVE_DIMENSIONS
        ]
        valid = [score for score in scores if isinstance(score, int)]
        rows.append({
            "model_build": model_build,
            "adapter_id": build["adapter_id"],
            "scores": dict(zip(SUBJECTIVE_DIMENSIONS, scores)),
            "average": round(sum(valid) / len(valid), 2) if valid else None,
        })
    averages = sorted({row["average"] for row in rows if row["average"] is not None}, reverse=True)
    for row in rows:
        row["rank"] = averages.index(row["average"]) + 1 if row["average"] is not None else None
    return rows


def _subjective_payload(row: AnnotationSubjective | None, task: AnnotationTask, annotator: str) -> dict:
    data = dict(row.data_json or {}) if row else {}
    return {
        "pack_id": task.pack_id,
        "task_id": task.task_id,
        "title": task.title,
        "annotator_name": annotator,
        "models": [
            {"model_build": build["model_build"], "adapter_id": build["adapter_id"]}
            for build in task.builds_json
        ],
        "game_category": data.get("game_category", ""),
        "dimensions": data.get("dimensions", {}),
        "screenshots": data.get("screenshots", {}),
        "conclusion": data.get("conclusion", {}),
        "summary": _subjective_summary(data, task),
        "updated_at": row.updated_at.isoformat() if row else None,
    }


def _validate_subjective(request: SubjectiveRequest, task: AnnotationTask) -> dict:
    model_builds = {build["model_build"] for build in task.builds_json}
    dimensions: dict[str, dict] = {}
    for dimension in SUBJECTIVE_DIMENSIONS:
        value = request.dimensions.get(dimension, {})
        if not isinstance(value, dict):
            raise HTTPException(422, f"dimensions.{dimension} must be an object")
        raw_scores = value.get("scores", {})
        if not isinstance(raw_scores, dict) or set(raw_scores) - model_builds:
            raise HTTPException(422, f"dimensions.{dimension}.scores contains an unknown model")
        scores: dict[str, int | None] = {}
        for model_build in model_builds:
            score = raw_scores.get(model_build)
            if score in (None, "", "na", "NA", "N/A"):
                scores[model_build] = None
            elif isinstance(score, int) and 1 <= score <= 5:
                scores[model_build] = score
            else:
                raise HTTPException(422, f"Score for {model_build}/{dimension} must be 1-5 or N/A")
        dimensions[dimension] = {"scores": scores, "reason": str(value.get("reason") or "").strip()}
    screenshots = request.screenshots if isinstance(request.screenshots, dict) else {}
    if set(screenshots) - model_builds:
        raise HTTPException(422, "screenshots contains an unknown model")
    return {
        "game_category": request.game_category.strip(),
        "dimensions": dimensions,
        "screenshots": screenshots,
        "conclusion": request.conclusion if isinstance(request.conclusion, dict) else {},
    }


@router.post("/import-zip")
async def import_zip(file: UploadFile = File(...), db: AsyncSession = Depends(get_db)):
    filename = file.filename or ""
    if not filename.lower().endswith((".zip", ".tar.gz", ".tgz", ".tar")):
        raise HTTPException(400, "请上传 .zip、.tar.gz、.tgz 或 .tar 题目包")
    PACKS_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    suffix = ".tar.gz" if filename.lower().endswith(".tar.gz") else Path(filename).suffix
    with tempfile.NamedTemporaryFile(prefix="annotation-", suffix=suffix, dir=settings.data_dir, delete=False) as temp:
        temp_path = Path(temp.name)
        while chunk := await file.read(1024 * 1024):
            digest.update(chunk)
            temp.write(chunk)
    sha256 = digest.hexdigest()
    duplicate = (await db.execute(select(AnnotationPack).where(AnnotationPack.sha256 == sha256))).scalar_one_or_none()
    if duplicate:
        temp_path.unlink(missing_ok=True)
        raise HTTPException(409, f"这个题目包已经导入过，对应数据包 {duplicate.id}")
    pack_id = sha256[:16]
    destination = PACKS_DIR / pack_id
    try:
        if destination.exists():
            raise HTTPException(409, f"Pack directory already exists: {pack_id}")
        _extract_archive(temp_path, destination, filename)
        if not _package_files(destination):
            raise HTTPException(400, _unsupported_standard_pack_message(destination))
        marker = {"id": pack_id, "original_filename": file.filename, "sha256": sha256}
        (destination / PACK_MARKER).write_text(json.dumps(marker, ensure_ascii=False, indent=2), encoding="utf-8")
        parsed_tasks = _parse_pack(destination, pack_id)
        pack = await _register_pack(db, destination, pack_id, file.filename, sha256)
        payload = await _pack_payload(db, pack, detail=True)
        payload["warnings"] = _coordinate_warnings(parsed_tasks)
        return payload
    except HTTPException:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    except (ValueError, zipfile.BadZipFile, tarfile.TarError, OSError) as exc:
        shutil.rmtree(destination, ignore_errors=True)
        raise HTTPException(400, f"题目包导入失败：{exc}") from exc
    finally:
        temp_path.unlink(missing_ok=True)
        await file.close()


@router.post("/scan")
async def scan_packs(db: AsyncSession = Depends(get_db)):
    PACKS_DIR.mkdir(parents=True, exist_ok=True)
    registered: list[str] = []
    updated: list[dict] = []
    skipped: list[dict] = []
    errors: list[dict] = []
    warnings: list[dict] = []
    for directory in sorted(path for path in PACKS_DIR.iterdir() if path.is_dir()):
        try:
            marker_path = directory / PACK_MARKER
            marker = _read_json(marker_path) if marker_path.is_file() else {}
            pack_id = str(marker.get("id") or directory.name)
            fingerprint = _metadata_sha(directory)
            sha256 = str(marker.get("sha256") or fingerprint)
            filename = str(marker.get("original_filename") or directory.name)
            parsed_tasks = _parse_pack(directory, pack_id)
            for warning in _coordinate_warnings(parsed_tasks):
                warnings.append({"directory": directory.name, "pack_id": pack_id, "warning": warning})
            existing = await db.get(AnnotationPack, pack_id)
            if existing is None:
                pack = await _register_pack(db, directory, pack_id, filename, sha256)
                registered.append(pack.id)
                continue
            old_fingerprint = existing.content_sha256
            if old_fingerprint == fingerprint:
                skipped.append({
                    "directory": directory.name, "pack_id": pack_id, "reason": "unchanged",
                    "message": "内容未变化，已在题目列表中，无需重新导入",
                })
                continue

            tasks = parsed_tasks
            valid_coordinates = _parsed_coordinates(tasks)
            verdicts = (await db.execute(select(AnnotationVerdict).where(
                AnnotationVerdict.pack_id == pack_id,
            ))).scalars().all()
            orphaned = sum(
                (row.task_id, row.model_build, row.round_position, row.scoring_point_id) not in valid_coordinates
                for row in verdicts
            )
            old_tasks = (await db.execute(select(AnnotationTask).where(
                AnnotationTask.pack_id == pack_id,
            ))).scalars().all()
            for task in old_tasks:
                await db.delete(task)
            await db.flush()
            _add_annotation_tasks(db, pack_id, tasks)
            existing.original_filename = filename
            existing.content_sha256 = fingerprint
            await db.commit()
            updated.append({
                "id": pack_id,
                "directory": directory.name,
                "old_fingerprint": old_fingerprint,
                "new_fingerprint": fingerprint,
                "task_count": len(tasks),
                "orphaned_verdicts": orphaned,
            })
        except (ValueError, OSError) as exc:
            await db.rollback()
            errors.append({"directory": directory.name, "reason": str(exc)})
    return {"registered": registered, "updated": updated, "skipped": skipped, "errors": errors, "warnings": warnings}


@router.get("/annotators")
async def list_annotators(db: AsyncSession = Depends(get_db)):
    values = set()
    for model in (AnnotationVerdict, AnnotationEvidence, AnnotationSubjective):
        values.update((await db.execute(select(model.annotator_name).distinct())).scalars().all())
    return {"annotators": sorted(value for value in values if value)}


async def _pack_delete_impact(db: AsyncSession, pack_id: str) -> dict:
    pack = await db.get(AnnotationPack, pack_id)
    if not pack:
        raise HTTPException(404, "Annotation pack not found")
    return {
        "pack_id": pack_id,
        "original_filename": pack.original_filename,
        "verdicts": len((await db.execute(select(AnnotationVerdict.id).where(AnnotationVerdict.pack_id == pack_id))).scalars().all()),
        "evidence": len((await db.execute(select(AnnotationEvidence.id).where(AnnotationEvidence.pack_id == pack_id))).scalars().all()),
        "subjective": len((await db.execute(select(AnnotationSubjective.id).where(AnnotationSubjective.pack_id == pack_id))).scalars().all()),
        "clips": len((await db.execute(select(AnnotationClip.id).where(AnnotationClip.pack_id == pack_id))).scalars().all()),
    }


@router.delete("/packs/{pack_id}")
async def delete_pack(pack_id: str, confirm: bool = Query(False), db: AsyncSession = Depends(get_db)):
    pack = await db.get(AnnotationPack, pack_id)
    if not pack:
        raise HTTPException(404, "Annotation pack not found")
    impact = await _pack_delete_impact(db, pack_id)
    evidence = (await db.execute(select(AnnotationEvidence).where(AnnotationEvidence.pack_id == pack_id))).scalars().all()
    if not confirm:
        raise HTTPException(409, {"message": "Pack deletion requires confirmation", **impact})
    clips = (await db.execute(select(AnnotationClip).where(AnnotationClip.pack_id == pack_id))).scalars().all()
    for clip in clips:
        for path in (clip.inputlog_path, clip.frame_path):
            target = _safe_path(EVIDENCE_DIR, path) if path else None
            if target:
                target.unlink(missing_ok=True)
        await db.delete(clip)
    for item in evidence:
        target = _safe_path(EVIDENCE_DIR, item.file_path)
        if target:
            target.unlink(missing_ok=True)
        await db.delete(item)
    for item in (await db.execute(select(AnnotationVerdict).where(AnnotationVerdict.pack_id == pack_id))).scalars().all():
        await db.delete(item)
    for item in (await db.execute(select(AnnotationSubjective).where(AnnotationSubjective.pack_id == pack_id))).scalars().all():
        await db.delete(item)
    pack_directory = _safe_path(PACKS_DIR, pack_id)
    if pack_directory is None:
        raise HTTPException(400, "Unsafe pack path")
    shutil.rmtree(pack_directory, ignore_errors=True)
    evidence_directory = _safe_path(EVIDENCE_DIR, pack_id)
    if evidence_directory and evidence_directory.is_dir():
        try:
            evidence_directory.rmdir()
        except OSError:
            pass
    await db.delete(pack)
    await db.commit()
    return {"deleted_pack_id": pack_id, **impact}


@router.get("/packs/{pack_id}/impact")
async def get_pack_delete_impact(pack_id: str, db: AsyncSession = Depends(get_db)):
    return await _pack_delete_impact(db, pack_id)


@router.get("/packs")
async def list_packs(db: AsyncSession = Depends(get_db)):
    packs = (await db.execute(select(AnnotationPack).order_by(AnnotationPack.created_at.desc()))).scalars().all()
    return [await _pack_payload(db, pack, detail=False) for pack in packs]


@router.get("/packs/{pack_id}")
async def get_pack(pack_id: str, db: AsyncSession = Depends(get_db)):
    pack = await db.get(AnnotationPack, pack_id)
    if not pack:
        raise HTTPException(404, "Annotation pack not found")
    return await _pack_payload(db, pack, detail=True)


@router.put("/verdict")
async def put_verdict(request: VerdictRequest, db: AsyncSession = Depends(get_db)):
    verdict_value = _normalized_verdict(request.verdict)
    if verdict_value not in VALID_VERDICTS:
        raise HTTPException(422, "verdict must be pass, partial, fail, or unknown")
    annotator = request.annotator_name.strip()
    if not annotator:
        raise HTTPException(422, "annotator_name is required")
    note = (request.note or "").strip()
    category = (request.note_category or "").strip()
    if verdict_value in {"partial", "fail", "unknown"} and not _note_is_substantive(note):
        raise HTTPException(422, NOTE_QUALITY_MESSAGE)
    if verdict_value == "unknown":
        if category not in UNKNOWN_CATEGORIES:
            raise HTTPException(422, "unknown verdicts require a valid note_category")
        stored_note = f"【{category}】 {note}"
    else:
        stored_note = note or None
    task = await _annotation_task(db, request.pack_id, request.task_id)
    _validate_coordinate(task, request.model_build, request.round_position, request.scoring_point_id)
    if verdict_value in {"partial", "fail"}:
        evidence = (await db.execute(select(AnnotationEvidence).where(
            AnnotationEvidence.pack_id == request.pack_id,
            AnnotationEvidence.task_id == request.task_id,
            AnnotationEvidence.model_build == request.model_build,
            AnnotationEvidence.round_position == request.round_position,
            AnnotationEvidence.scoring_point_id == request.scoring_point_id,
            AnnotationEvidence.annotator_name == annotator,
            AnnotationEvidence.kind.in_(("screenshot", "video", "inputlog")),
        ))).scalars().first()
        clip = (await db.execute(select(AnnotationClip).where(
            AnnotationClip.pack_id == request.pack_id,
            AnnotationClip.task_id == request.task_id,
            AnnotationClip.model_build == request.model_build,
            AnnotationClip.round_position == request.round_position,
            AnnotationClip.scoring_point_id == request.scoring_point_id,
            AnnotationClip.annotator_name == annotator,
        ))).scalars().first()
        if not evidence and not clip:
            label = "部分通过" if verdict_value == "partial" else "不通过"
            raise HTTPException(422, f"{label}需要附一张截图或一段录屏，也可使用合格的整场录像片段说明问题")
    row = (await db.execute(select(AnnotationVerdict).where(
        AnnotationVerdict.pack_id == request.pack_id,
        AnnotationVerdict.task_id == request.task_id,
        AnnotationVerdict.model_build == request.model_build,
        AnnotationVerdict.round_position == request.round_position,
        AnnotationVerdict.scoring_point_id == request.scoring_point_id,
        AnnotationVerdict.annotator_name == annotator,
    ))).scalar_one_or_none()
    now = datetime.now(timezone.utc)
    if row:
        row.verdict = verdict_value
        row.note = stored_note
        row.updated_at = now
    else:
        row = AnnotationVerdict(
            pack_id=request.pack_id, task_id=request.task_id, model_build=request.model_build,
            round_position=request.round_position, scoring_point_id=request.scoring_point_id,
            annotator_name=annotator, verdict=verdict_value, note=stored_note,
        )
        db.add(row)
    await db.commit()
    await db.refresh(row)
    return _verdict_payload(row, [])


class AddScoringPointRequest(BaseModel):
    pack_id: str
    task_id: str
    round_position: int
    operation: str = Field(min_length=1)
    expected_result: str = Field(min_length=1)
    operation_en: str | None = None
    expected_result_en: str | None = None
    category: str = "new"


@router.post("/scoring-point")
async def add_scoring_point(request: AddScoringPointRequest, db: AsyncSession = Depends(get_db)):
    task = await _annotation_task(db, request.pack_id, request.task_id)
    round_data = next((r for r in task.rounds_json if r["position"] == request.round_position), None)
    if not round_data:
        raise HTTPException(422, "Unknown round position")
    existing_ids = {p["point_id"] for p in round_data["scoring_points"]}
    round_num = request.round_position + 1
    base_id = f"r{round_num}-extra"
    point_id = base_id
    counter = 1
    while point_id in existing_ids:
        counter += 1
        point_id = f"{base_id}-{counter}"
    new_point = {
        "id": point_id,
        "point_id": point_id,
        "position": len(round_data["scoring_points"]),
        "category": request.category,
        "operation": request.operation,
        "expected_result": request.expected_result,
    }
    if request.operation_en:
        new_point["operation_en"] = request.operation_en
    if request.expected_result_en:
        new_point["expected_result_en"] = request.expected_result_en
    round_data["scoring_points"].append(new_point)
    for build in task.builds_json:
        build_round = next((r for r in build["rounds"] if r["position"] == request.round_position), None)
        if build_round is not None:
            build_round["scoring_points"].append(dict(new_point))
    pack = await db.get(AnnotationPack, request.pack_id)
    if pack:
        json_path = PACKS_DIR / pack.id / task.package_path / "rounds-and-scoring.json"
        if json_path.is_file():
            disk_data = _read_json(json_path)
            disk_rounds = disk_data.get("rounds") or []
            for dr in disk_rounds:
                if int(dr.get("position", -1)) == request.round_position:
                    dr.setdefault("scoring_points", []).append(dict(new_point))
                    break
            json_path.write_text(json.dumps(disk_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    await db.commit()
    return {"point_id": point_id, "position": new_point["position"], "round_position": request.round_position}


def _evidence_payload(row: AnnotationEvidence) -> dict:
    absolute_path = (EVIDENCE_DIR / row.file_path).resolve()
    return {
        "id": row.id,
        "verdict_id": row.verdict_id,
        "pack_id": row.pack_id,
        "task_id": row.task_id,
        "model_build": row.model_build,
        "round_position": row.round_position,
        "scoring_point_id": row.scoring_point_id,
        "annotator_name": row.annotator_name,
        "kind": row.kind,
        "duration_ms": row.duration_ms,
        "note": row.note,
        "created_at": row.created_at.isoformat(),
        "file_path": row.file_path,
        "abs_path": str(absolute_path),
        "size_bytes": absolute_path.stat().st_size if absolute_path.is_file() else None,
        "url": f"/api/annotation/evidence/{row.id}/file",
        "preview_url": f"/annot-evidence/{row.id}",
    }


def _verdict_payload(row: AnnotationVerdict, evidence: list[AnnotationEvidence]) -> dict:
    note_category, note = _split_note(row)
    return {
        "id": row.id,
        "pack_id": row.pack_id,
        "task_id": row.task_id,
        "model_build": row.model_build,
        "round_position": row.round_position,
        "scoring_point_id": row.scoring_point_id,
        "annotator_name": row.annotator_name,
        "verdict": _normalized_verdict(row.verdict),
        "note": note,
        "note_category": note_category,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
        "evidence": [_evidence_payload(item) for item in evidence],
    }


@router.get("/verdicts")
async def get_verdicts(
    pack: str = Query(...), task: str = Query(...), model: str = Query(...),
    annotator: str = Query(...), db: AsyncSession = Depends(get_db),
):
    verdicts = (await db.execute(select(AnnotationVerdict).where(
        AnnotationVerdict.pack_id == pack, AnnotationVerdict.task_id == task,
        AnnotationVerdict.model_build == model, AnnotationVerdict.annotator_name == annotator,
    ).order_by(AnnotationVerdict.round_position, AnnotationVerdict.scoring_point_id))).scalars().all()
    evidence = (await db.execute(select(AnnotationEvidence).where(
        AnnotationEvidence.pack_id == pack, AnnotationEvidence.task_id == task,
        AnnotationEvidence.model_build == model, AnnotationEvidence.annotator_name == annotator,
    ).order_by(AnnotationEvidence.created_at))).scalars().all()
    clips = (await db.execute(select(AnnotationClip).where(
        AnnotationClip.pack_id == pack, AnnotationClip.task_id == task,
        AnnotationClip.model_build == model, AnnotationClip.annotator_name == annotator,
    ).order_by(AnnotationClip.round_position, AnnotationClip.created_at))).scalars().all()
    source_ids = {row.source_evidence_id for row in clips}
    clip_sources = {
        item.id: item for item in evidence if item.id in source_ids
    }
    by_verdict: dict[str, list[AnnotationEvidence]] = {}
    unbound: dict[tuple[int, str], list[AnnotationEvidence]] = {}
    for item in evidence:
        if item.verdict_id:
            by_verdict.setdefault(item.verdict_id, []).append(item)
        else:
            unbound.setdefault((item.round_position, item.scoring_point_id), []).append(item)
    return {
        "verdicts": [
            _verdict_payload(row, by_verdict.get(row.id, []) + unbound.get((row.round_position, row.scoring_point_id), []))
            for row in verdicts
        ],
        "evidence": [_evidence_payload(item) for item in evidence],
        "clips": [_clip_payload(row, clip_sources.get(row.source_evidence_id)) for row in clips],
    }


@router.get("/subjective/evidence-options")
async def get_subjective_evidence_options(
    pack: str = Query(...), task: str = Query(...), annotator: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    rows = (await db.execute(select(AnnotationEvidence).where(
        AnnotationEvidence.pack_id == pack,
        AnnotationEvidence.task_id == task,
        AnnotationEvidence.annotator_name == annotator,
        AnnotationEvidence.kind == "screenshot",
        AnnotationEvidence.scoring_point_id != "__subjective__",
    ).order_by(AnnotationEvidence.model_build, AnnotationEvidence.created_at.desc()))).scalars().all()
    return {"screenshots": [_evidence_payload(item) for item in rows]}


@router.get("/subjective")
async def get_subjective(
    pack: str = Query(...), task: str = Query(...), annotator: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    annotation_task = await _annotation_task(db, pack, task)
    name = annotator.strip()
    if not name:
        raise HTTPException(422, "annotator is required")
    row = (await db.execute(select(AnnotationSubjective).where(
        AnnotationSubjective.pack_id == pack,
        AnnotationSubjective.task_id == task,
        AnnotationSubjective.annotator_name == name,
    ))).scalar_one_or_none()
    return _subjective_payload(row, annotation_task, name)


@router.put("/subjective")
async def put_subjective(request: SubjectiveRequest, db: AsyncSession = Depends(get_db)):
    task = await _annotation_task(db, request.pack_id, request.task_id)
    annotator = request.annotator_name.strip()
    if not annotator:
        raise HTTPException(422, "annotator_name is required")
    data = _validate_subjective(request, task)
    row = (await db.execute(select(AnnotationSubjective).where(
        AnnotationSubjective.pack_id == request.pack_id,
        AnnotationSubjective.task_id == request.task_id,
        AnnotationSubjective.annotator_name == annotator,
    ))).scalar_one_or_none()
    now = datetime.now(timezone.utc)
    if row:
        row.data_json = data
        row.updated_at = now
    else:
        row = AnnotationSubjective(
            pack_id=request.pack_id, task_id=request.task_id,
            annotator_name=annotator, data_json=data,
        )
        db.add(row)
    await db.commit()
    await db.refresh(row)
    return _subjective_payload(row, task, annotator)


@router.post("/subjective/evidence")
async def upload_subjective_evidence(
    pack_id: str = Form(...), task_id: str = Form(...), model_build: str = Form(...),
    annotator_name: str = Form(...), note: str | None = Form(None),
    file: UploadFile = File(...), db: AsyncSession = Depends(get_db),
):
    task = await _annotation_task(db, pack_id, task_id)
    if not any(build["model_build"] == model_build for build in task.builds_json):
        raise HTTPException(422, "Unknown model build")
    annotator = annotator_name.strip()
    if not annotator:
        raise HTTPException(422, "annotator_name is required")
    content_type = (file.content_type or "").lower()
    if not content_type.startswith("image/"):
        raise HTTPException(422, "Representative evidence must be an image")
    suffix_map = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}
    suffix = suffix_map.get(content_type, Path(file.filename or "").suffix.lower())
    if suffix not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        raise HTTPException(422, "Unsupported representative image format")
    evidence_id = str(uuid.uuid4())
    relative = Path(pack_id) / f"{evidence_id}{suffix}"
    target = _safe_path(EVIDENCE_DIR, relative.as_posix())
    if target is None:
        raise HTTPException(400, "Unsafe evidence path")
    target.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    try:
        with target.open("wb") as output:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > 25 * 1024 * 1024:
                    raise HTTPException(413, "Screenshot is larger than 25 MB")
                output.write(chunk)
        if size == 0:
            raise HTTPException(400, "Screenshot is empty")
        row = AnnotationEvidence(
            id=evidence_id, pack_id=pack_id, task_id=task_id, model_build=model_build,
            round_position=-1, scoring_point_id="__subjective__", annotator_name=annotator,
            kind="screenshot", file_path=relative.as_posix(), note=note or None,
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return _evidence_payload(row)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    finally:
        await file.close()


@router.post("/evidence")
async def upload_evidence(
    pack_id: str = Form(...), task_id: str = Form(...), model_build: str = Form(...),
    round_position: int = Form(...), scoring_point_id: str = Form(...),
    annotator_name: str = Form(...), kind: str = Form(...),
    duration_ms: int | None = Form(None), note: str | None = Form(None),
    file: UploadFile = File(...), db: AsyncSession = Depends(get_db),
):
    annotator = annotator_name.strip()
    if not annotator:
        raise HTTPException(422, "annotator_name is required")
    if kind not in EVIDENCE_SUFFIXES:
        raise HTTPException(422, "unsupported evidence kind")
    task = await _annotation_task(db, pack_id, task_id)
    if kind.startswith("session_"):
        _validate_round(task, model_build, round_position)
        if scoring_point_id != SESSION_POINT_ID:
            raise HTTPException(422, f"session evidence must use scoring_point_id={SESSION_POINT_ID}")
    else:
        _validate_coordinate(task, model_build, round_position, scoring_point_id)
    if kind in {"video", "session_video"}:
        seconds = max(0, duration_ms or 0) / 1000
        if duration_ms is None or duration_ms < 3000:
            raise HTTPException(
                422,
                f"录制时间太短（{seconds:.1f} 秒），请重新录制；如果是静态画面就能看出的问题，请改用『截图』",
            )
    if kind == "video":
        inputlog = (await db.execute(select(AnnotationEvidence).where(
            AnnotationEvidence.pack_id == pack_id,
            AnnotationEvidence.task_id == task_id,
            AnnotationEvidence.model_build == model_build,
            AnnotationEvidence.round_position == round_position,
            AnnotationEvidence.scoring_point_id == scoring_point_id,
            AnnotationEvidence.annotator_name == annotator,
            AnnotationEvidence.kind == "inputlog",
            AnnotationEvidence.duration_ms == duration_ms,
        ))).scalars().first()
        if not inputlog:
            raise HTTPException(
                422,
                "没有记录到键盘/鼠标操作，无法看出你是怎么复现的；请重录并实际操作，或改用截图",
            )
    verdict = (await db.execute(select(AnnotationVerdict).where(
        AnnotationVerdict.pack_id == pack_id, AnnotationVerdict.task_id == task_id,
        AnnotationVerdict.model_build == model_build, AnnotationVerdict.round_position == round_position,
        AnnotationVerdict.scoring_point_id == scoring_point_id,
        AnnotationVerdict.annotator_name == annotator,
    ))).scalar_one_or_none()
    evidence_id = str(uuid.uuid4())
    suffix = EVIDENCE_SUFFIXES[kind]
    if kind == "screenshot":
        content_type = (file.content_type or "").lower()
        suffix = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}.get(content_type, "")
        if not suffix:
            raise HTTPException(422, "截图仅支持 PNG、JPEG、WebP 或 GIF")
    relative = Path(pack_id) / f"{evidence_id}{suffix}"
    target = _safe_path(EVIDENCE_DIR, relative.as_posix())
    if target is None:
        raise HTTPException(400, "Unsafe evidence path")
    target.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    try:
        with target.open("wb") as output:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_EVIDENCE_BYTES:
                    raise HTTPException(413, "Evidence file is larger than 2 GB")
                output.write(chunk)
        if size == 0:
            raise HTTPException(400, "Evidence file is empty")
        if kind in {"inputlog", "session_inputlog"}:
            try:
                document = json.loads(target.read_text(encoding="utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise HTTPException(422, "输入日志不是有效 JSON") from exc
            if kind == "inputlog" and _valid_input_count(document) == 0:
                raise HTTPException(
                    422,
                    "没有记录到键盘/鼠标操作，无法看出你是怎么复现的；请重录并实际操作，或改用截图",
                )
        row = AnnotationEvidence(
            id=evidence_id, verdict_id=verdict.id if verdict else None,
            pack_id=pack_id, task_id=task_id, model_build=model_build,
            round_position=round_position, scoring_point_id=scoring_point_id,
            annotator_name=annotator, kind=kind, file_path=relative.as_posix(),
            duration_ms=duration_ms, note=note or None,
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return _evidence_payload(row)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    finally:
        await file.close()


def _clip_payload(row: AnnotationClip, source: AnnotationEvidence | None = None) -> dict:
    return {
        "id": row.id,
        "kind": "session_clip",
        "pack_id": row.pack_id,
        "task_id": row.task_id,
        "model_build": row.model_build,
        "round_position": row.round_position,
        "scoring_point_id": row.scoring_point_id,
        "annotator_name": row.annotator_name,
        "source_evidence_id": row.source_evidence_id,
        "source_inputlog_id": row.source_inputlog_id,
        "source_url": f"/api/annotation/evidence/{row.source_evidence_id}/file",
        "source_duration_ms": source.duration_ms if source else None,
        "start_ms": row.start_ms,
        "end_ms": row.end_ms,
        "duration_ms": row.end_ms - row.start_ms,
        "note": row.note,
        "inputlog_url": f"/api/annotation/clips/{row.id}/inputlog",
        "inputlog_path": row.inputlog_path,
        "inputlog_abs_path": str((EVIDENCE_DIR / row.inputlog_path).resolve()),
        "frame_url": f"/api/annotation/clips/{row.id}/frame" if row.frame_path else None,
        "frame_path": row.frame_path,
        "frame_abs_path": str((EVIDENCE_DIR / row.frame_path).resolve()) if row.frame_path else None,
        "frame_error": row.frame_error,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def _slice_inputlog(document: object, start_ms: int, end_ms: int) -> dict:
    if not isinstance(document, dict) or not isinstance(document.get("events"), list):
        raise HTTPException(422, "整场输入日志格式无效")
    events = []
    for event in document["events"]:
        if not isinstance(event, dict):
            continue
        try:
            source_t = int(event.get("t_ms"))
        except (TypeError, ValueError):
            continue
        if start_ms <= source_t <= end_ms:
            events.append({**event, "source_t_ms": source_t, "t_ms": source_t - start_ms})
    sliced = {
        "format": "threejs-arena-inputlog-clip-v1",
        "source_format": document.get("format"),
        "source_start_ms": start_ms,
        "source_end_ms": end_ms,
        "duration_ms": end_ms - start_ms,
        "events": events,
    }
    if _valid_input_count(sliced) == 0:
        raise HTTPException(422, "所选片段内没有有效键盘/鼠标操作，请重新选择区间或改用截图")
    return sliced


async def _save_clip(
    *,
    db: AsyncSession,
    row: AnnotationClip | None,
    pack_id: str,
    task_id: str,
    model_build: str,
    round_position: int,
    scoring_point_id: str,
    annotator_name: str,
    source_evidence_id: str,
    source_inputlog_id: str,
    start_ms: int,
    end_ms: int,
    note: str | None,
    frame_error: str | None,
    frame: UploadFile | None,
) -> dict:
    annotator = annotator_name.strip()
    if not annotator:
        raise HTTPException(422, "annotator_name is required")
    task = await _annotation_task(db, pack_id, task_id)
    _validate_coordinate(task, model_build, round_position, scoring_point_id)
    if start_ms < 0 or end_ms <= start_ms:
        raise HTTPException(422, "片段区间必须满足 0 <= start_ms < end_ms")
    if end_ms - start_ms < 3000:
        raise HTTPException(422, "录像片段必须至少 3 秒")
    source = await db.get(AnnotationEvidence, source_evidence_id)
    source_log = await db.get(AnnotationEvidence, source_inputlog_id)
    coordinate = (pack_id, task_id, model_build, round_position, annotator)
    for candidate, expected_kind in ((source, "session_video"), (source_log, "session_inputlog")):
        if not candidate or candidate.kind != expected_kind:
            raise HTTPException(422, f"{expected_kind} source evidence is invalid")
        if (candidate.pack_id, candidate.task_id, candidate.model_build, candidate.round_position, candidate.annotator_name) != coordinate:
            raise HTTPException(422, "片段来源与当前题目/模型/轮次/标注员不一致")
    if source.duration_ms is None or end_ms > source.duration_ms:
        raise HTTPException(422, "片段终点超出整场录像时长")
    if source_log.duration_ms != source.duration_ms:
        raise HTTPException(422, "整场录像与输入日志时长不一致")
    log_path = _safe_path(EVIDENCE_DIR, source_log.file_path)
    if log_path is None or not log_path.is_file():
        raise HTTPException(422, "整场输入日志文件缺失")
    try:
        log_document = json.loads(log_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(422, "整场输入日志不是有效 JSON") from exc
    try:
        logged_duration = int(log_document.get("duration_ms"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise HTTPException(422, "整场输入日志缺少有效 duration_ms") from exc
    if logged_duration != source.duration_ms:
        raise HTTPException(422, "整场输入日志内容与录像时长不一致")
    sliced = _slice_inputlog(log_document, start_ms, end_ms)

    clip_id = row.id if row else str(uuid.uuid4())
    relative_log = Path(pack_id) / f"{clip_id}-clip-input.json"
    target_log = _safe_path(EVIDENCE_DIR, relative_log.as_posix())
    if target_log is None:
        raise HTTPException(400, "Unsafe clip path")
    target_log.parent.mkdir(parents=True, exist_ok=True)
    target_log.write_text(json.dumps(sliced, ensure_ascii=False, indent=2), encoding="utf-8")

    created = row is None
    relative_frame = Path(row.frame_path) if row and row.frame_path else None
    old_frame = _safe_path(EVIDENCE_DIR, row.frame_path) if row and row.frame_path else None
    try:
        if frame is not None:
            relative_frame = Path(pack_id) / f"{clip_id}-clip-frame.png"
            target_frame = _safe_path(EVIDENCE_DIR, relative_frame.as_posix())
            if target_frame is None:
                raise HTTPException(400, "Unsafe clip frame path")
            size = 0
            with target_frame.open("wb") as output:
                while chunk := await frame.read(1024 * 1024):
                    size += len(chunk)
                    if size > 25 * 1024 * 1024:
                        raise HTTPException(413, "Clip frame is larger than 25 MB")
                    output.write(chunk)
            if size == 0:
                target_frame.unlink(missing_ok=True)
                relative_frame = None
                frame_error = frame_error or "浏览器返回了空截图"
        if row is None:
            row = AnnotationClip(
                id=clip_id, pack_id=pack_id, task_id=task_id, model_build=model_build,
                round_position=round_position, scoring_point_id=scoring_point_id,
                annotator_name=annotator, source_evidence_id=source_evidence_id,
                source_inputlog_id=source_inputlog_id, start_ms=start_ms, end_ms=end_ms,
                inputlog_path=relative_log.as_posix(),
            )
            db.add(row)
        row.source_evidence_id = source_evidence_id
        row.source_inputlog_id = source_inputlog_id
        row.start_ms = start_ms
        row.end_ms = end_ms
        row.note = note or None
        row.inputlog_path = relative_log.as_posix()
        row.frame_path = relative_frame.as_posix() if relative_frame else None
        row.frame_error = frame_error or None
        row.updated_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(row)
        return _clip_payload(row, source)
    except Exception:
        if created:
            target_log.unlink(missing_ok=True)
        raise
    finally:
        if frame is not None:
            await frame.close()
        if old_frame and relative_frame is None:
            old_frame.unlink(missing_ok=True)


@router.post("/clips")
async def create_clip(
    pack_id: str = Form(...), task_id: str = Form(...), model_build: str = Form(...),
    round_position: int = Form(...), scoring_point_id: str = Form(...),
    annotator_name: str = Form(...), source_evidence_id: str = Form(...),
    source_inputlog_id: str = Form(...), start_ms: int = Form(...), end_ms: int = Form(...),
    note: str | None = Form(None), frame_error: str | None = Form(None),
    frame: UploadFile | None = File(None), db: AsyncSession = Depends(get_db),
):
    return await _save_clip(
        db=db, row=None, pack_id=pack_id, task_id=task_id, model_build=model_build,
        round_position=round_position, scoring_point_id=scoring_point_id,
        annotator_name=annotator_name, source_evidence_id=source_evidence_id,
        source_inputlog_id=source_inputlog_id, start_ms=start_ms, end_ms=end_ms,
        note=note, frame_error=frame_error, frame=frame,
    )


@router.put("/clips/{clip_id}")
async def update_clip(
    clip_id: str, pack_id: str = Form(...), task_id: str = Form(...),
    model_build: str = Form(...), round_position: int = Form(...),
    scoring_point_id: str = Form(...), annotator_name: str = Form(...),
    source_evidence_id: str = Form(...), source_inputlog_id: str = Form(...),
    start_ms: int = Form(...), end_ms: int = Form(...), note: str | None = Form(None),
    frame_error: str | None = Form(None), frame: UploadFile | None = File(None),
    db: AsyncSession = Depends(get_db),
):
    row = await db.get(AnnotationClip, clip_id)
    if not row:
        raise HTTPException(404, "Clip not found")
    if (row.pack_id, row.task_id, row.model_build, row.round_position, row.scoring_point_id, row.annotator_name) != (
        pack_id, task_id, model_build, round_position, scoring_point_id, annotator_name.strip()
    ):
        raise HTTPException(409, "Clip coordinate cannot be changed")
    return await _save_clip(
        db=db, row=row, pack_id=pack_id, task_id=task_id, model_build=model_build,
        round_position=round_position, scoring_point_id=scoring_point_id,
        annotator_name=annotator_name, source_evidence_id=source_evidence_id,
        source_inputlog_id=source_inputlog_id, start_ms=start_ms, end_ms=end_ms,
        note=note, frame_error=frame_error, frame=frame,
    )


@router.delete("/clips/{clip_id}")
async def delete_clip(clip_id: str, db: AsyncSession = Depends(get_db)):
    row = await db.get(AnnotationClip, clip_id)
    if not row:
        raise HTTPException(404, "Clip not found")
    for path in (row.inputlog_path, row.frame_path):
        target = _safe_path(EVIDENCE_DIR, path) if path else None
        if target:
            target.unlink(missing_ok=True)
    await db.delete(row)
    await db.commit()
    return {"deleted": clip_id}


@router.get("/clips/{clip_id}/inputlog")
async def get_clip_inputlog(clip_id: str, db: AsyncSession = Depends(get_db)):
    row = await db.get(AnnotationClip, clip_id)
    target = _safe_path(EVIDENCE_DIR, row.inputlog_path) if row else None
    if target is None or not target.is_file():
        raise HTTPException(404, "Clip input log not found")
    return FileResponse(target, media_type="application/json", filename=target.name)


@router.get("/clips/{clip_id}/frame")
async def get_clip_frame(clip_id: str, db: AsyncSession = Depends(get_db)):
    row = await db.get(AnnotationClip, clip_id)
    target = _safe_path(EVIDENCE_DIR, row.frame_path) if row and row.frame_path else None
    if target is None or not target.is_file():
        raise HTTPException(404, "Clip frame not found")
    return FileResponse(target, media_type="image/png")


async def _session_pair_for_video(
    db: AsyncSession,
    video: AnnotationEvidence,
) -> AnnotationEvidence | None:
    candidates = (await db.execute(select(AnnotationEvidence).where(
        AnnotationEvidence.pack_id == video.pack_id,
        AnnotationEvidence.task_id == video.task_id,
        AnnotationEvidence.model_build == video.model_build,
        AnnotationEvidence.round_position == video.round_position,
        AnnotationEvidence.annotator_name == video.annotator_name,
        AnnotationEvidence.scoring_point_id == SESSION_POINT_ID,
        AnnotationEvidence.kind == "session_inputlog",
    ))).scalars().all()
    if video.note and video.note.startswith("session_group:"):
        exact = next((item for item in candidates if item.note == video.note), None)
        if exact:
            return exact
    compatible = [item for item in candidates if item.duration_ms == video.duration_ms]
    return min(
        compatible,
        key=lambda item: abs((item.created_at - video.created_at).total_seconds()),
        default=None,
    )


async def _session_impact(db: AsyncSession, evidence_id: str) -> tuple[AnnotationEvidence, AnnotationEvidence | None, list[AnnotationClip]]:
    video = await db.get(AnnotationEvidence, evidence_id)
    if not video or video.kind != "session_video":
        raise HTTPException(404, "Session video not found")
    inputlog = await _session_pair_for_video(db, video)
    conditions = [AnnotationClip.source_evidence_id == video.id]
    if inputlog:
        conditions.append(AnnotationClip.source_inputlog_id == inputlog.id)
    clips = (await db.execute(select(AnnotationClip).where(*conditions[:1]))).scalars().all()
    if inputlog:
        by_log = (await db.execute(select(AnnotationClip).where(
            AnnotationClip.source_inputlog_id == inputlog.id,
        ))).scalars().all()
        clips = list({item.id: item for item in [*clips, *by_log]}.values())
    return video, inputlog, clips


@router.get("/sessions/{evidence_id}/impact")
async def get_session_impact(evidence_id: str, db: AsyncSession = Depends(get_db)):
    video, inputlog, clips = await _session_impact(db, evidence_id)
    points = sorted({item.scoring_point_id for item in clips})
    return {
        "session_video_id": video.id,
        "session_inputlog_id": inputlog.id if inputlog else None,
        "clip_count": len(clips),
        "scoring_point_ids": points,
        "size_bytes": sum(
            (EVIDENCE_DIR / item.file_path).stat().st_size
            for item in (video, inputlog)
            if item and (EVIDENCE_DIR / item.file_path).is_file()
        ),
    }


@router.delete("/sessions/{evidence_id}")
async def delete_session(
    evidence_id: str,
    cascade: bool = Query(False),
    db: AsyncSession = Depends(get_db),
):
    video, inputlog, clips = await _session_impact(db, evidence_id)
    points = sorted({item.scoring_point_id for item in clips})
    if clips and not cascade:
        raise HTTPException(409, {
            "message": "Session video is referenced by clips",
            "clip_count": len(clips),
            "scoring_point_ids": points,
        })
    for clip in clips:
        for path in (clip.inputlog_path, clip.frame_path):
            target = _safe_path(EVIDENCE_DIR, path) if path else None
            if target:
                target.unlink(missing_ok=True)
        await db.delete(clip)
    for item in (video, inputlog):
        if not item:
            continue
        target = _safe_path(EVIDENCE_DIR, item.file_path)
        if target:
            target.unlink(missing_ok=True)
        await db.delete(item)
    await db.commit()
    return {
        "deleted_session_video_id": video.id,
        "deleted_session_inputlog_id": inputlog.id if inputlog else None,
        "deleted_clip_count": len(clips),
        "affected_scoring_point_ids": points,
    }


@router.delete("/evidence/{evidence_id}")
async def delete_evidence(evidence_id: str, db: AsyncSession = Depends(get_db)):
    row = await db.get(AnnotationEvidence, evidence_id)
    if not row or row.kind not in {"screenshot", "video", "inputlog"}:
        raise HTTPException(404, "Ordinary evidence not found")
    rows = [row]
    if row.kind in {"video", "inputlog"} and row.duration_ms is not None:
        paired_kind = "inputlog" if row.kind == "video" else "video"
        candidates = (await db.execute(select(AnnotationEvidence).where(
            AnnotationEvidence.pack_id == row.pack_id,
            AnnotationEvidence.task_id == row.task_id,
            AnnotationEvidence.model_build == row.model_build,
            AnnotationEvidence.round_position == row.round_position,
            AnnotationEvidence.scoring_point_id == row.scoring_point_id,
            AnnotationEvidence.annotator_name == row.annotator_name,
            AnnotationEvidence.kind == paired_kind,
            AnnotationEvidence.duration_ms == row.duration_ms,
        ))).scalars().all()
        pair = min(candidates, key=lambda item: abs((item.created_at - row.created_at).total_seconds()), default=None)
        if pair and abs((pair.created_at - row.created_at).total_seconds()) <= 10:
            rows.append(pair)
    deleted = []
    for item in rows:
        target = _safe_path(EVIDENCE_DIR, item.file_path)
        if target:
            target.unlink(missing_ok=True)
        deleted.append(item.id)
        await db.delete(item)
    await db.commit()
    return {"deleted_evidence_ids": deleted}


@router.get("/evidence/{evidence_id}/file")
async def get_evidence_file(
    evidence_id: str, download: bool = Query(False), db: AsyncSession = Depends(get_db),
):
    row = await db.get(AnnotationEvidence, evidence_id)
    if not row:
        raise HTTPException(404, "Evidence not found")
    target = _safe_path(EVIDENCE_DIR, row.file_path)
    if target is None or not target.is_file():
        raise HTTPException(404, "Evidence file is missing")
    media_types = {
        "video": "video/webm",
        "session_video": "video/webm",
        "screenshot": {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}.get(target.suffix.lower(), "image/png"),
        "inputlog": "application/json",
        "session_inputlog": "application/json",
    }
    return FileResponse(
        target, media_type=media_types[row.kind],
        filename=target.name if download or row.kind in {"inputlog", "session_inputlog"} else None,
    )


@files_router.get("/annot-evidence/{evidence_id}")
async def get_preview_evidence(evidence_id: str, db: AsyncSession = Depends(get_db)):
    row = await db.get(AnnotationEvidence, evidence_id)
    if not row or row.kind not in {"session_video", "session_inputlog"}:
        raise HTTPException(404, "Session evidence not found")
    target = _safe_path(EVIDENCE_DIR, row.file_path)
    if target is None or not target.is_file():
        raise HTTPException(404, "Session evidence file is missing")
    media_type = "video/webm" if row.kind == "session_video" else "application/json"
    return FileResponse(target, media_type=media_type)


def _score_for_coordinates(
    coordinates: set[tuple[str, str, int, str]],
    verdict_map: dict[tuple[str, str, int, str], str],
) -> dict:
    return objective_score([verdict_map.get(key) for key in coordinates], total=len(coordinates))


def _point_coordinates(tasks: list[AnnotationTask], task_filter: str | None, model_filter: str | None) -> set[tuple[str, str, int, str]]:
    coordinates: set[tuple[str, str, int, str]] = set()
    for task in tasks:
        if task_filter and task.task_id != task_filter:
            continue
        for build in task.builds_json:
            if model_filter and build["model_build"] != model_filter:
                continue
            for round_data in build["rounds"]:
                for point in round_data["scoring_points"]:
                    coordinates.add((task.task_id, build["model_build"], round_data["position"], point["point_id"]))
    return coordinates


async def _strict_completed_coordinates(
    db: AsyncSession,
    pack_id: str,
    annotator: str,
) -> set[tuple[str, str, int, str]]:
    verdicts = (await db.execute(select(AnnotationVerdict).where(
        AnnotationVerdict.pack_id == pack_id,
        AnnotationVerdict.annotator_name == annotator,
    ))).scalars().all()
    evidence = (await db.execute(select(AnnotationEvidence).where(
        AnnotationEvidence.pack_id == pack_id,
        AnnotationEvidence.annotator_name == annotator,
        AnnotationEvidence.scoring_point_id.notin_((SESSION_POINT_ID, "__subjective__")),
    ))).scalars().all()
    clips = (await db.execute(select(AnnotationClip).where(
        AnnotationClip.pack_id == pack_id,
        AnnotationClip.annotator_name == annotator,
    ))).scalars().all()
    evidence_map: dict[tuple[str, str, int, str], list[AnnotationEvidence]] = {}
    clip_map: dict[tuple[str, str, int, str], list[AnnotationClip]] = {}
    for item in evidence:
        evidence_map.setdefault((item.task_id, item.model_build, item.round_position, item.scoring_point_id), []).append(item)
    for item in clips:
        clip_map.setdefault((item.task_id, item.model_build, item.round_position, item.scoring_point_id), []).append(item)
    return {
        key for row in verdicts
        if _strict_verdict_complete(
            row,
            evidence_map.get(key := (row.task_id, row.model_build, row.round_position, row.scoring_point_id), []),
            clip_map.get(key, []),
        )
    }


@router.get("/progress")
async def get_progress(
    pack: str | None = Query(None), pack_id: str | None = Query(None), annotator: str = Query(...),
    task: str | None = Query(None), model: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    resolved_pack = pack or pack_id
    if not resolved_pack:
        raise HTTPException(422, "pack or pack_id is required")
    tasks = (await db.execute(select(AnnotationTask).where(AnnotationTask.pack_id == resolved_pack))).scalars().all()
    if not tasks:
        raise HTTPException(404, "Annotation pack not found")
    coordinates = _point_coordinates(tasks, task, model)
    completed = await _strict_completed_coordinates(db, resolved_pack, annotator)
    evaluated = len(coordinates & completed)
    total = len(coordinates)
    verdict_rows = (await db.execute(select(AnnotationVerdict).where(
        AnnotationVerdict.pack_id == resolved_pack,
        AnnotationVerdict.annotator_name == annotator,
    ))).scalars().all()
    verdict_map = {
        (row.task_id, row.model_build, row.round_position, row.scoring_point_id): _normalized_verdict(row.verdict)
        for row in verdict_rows
    }
    return {
        "evaluated": evaluated, "total": total,
        "percent": round(evaluated / total * 100, 1) if total else 0.0,
        "score": _score_for_coordinates(coordinates, verdict_map),
    }


def _subjective_missing(data: dict, task: AnnotationTask) -> list[str]:
    missing: list[str] = []
    dimensions = data.get("dimensions", {}) if isinstance(data, dict) else {}
    missing_reasons = [
        dimension for dimension in SUBJECTIVE_DIMENSIONS
        if not str(dimensions.get(dimension, {}).get("reason") or "").strip()
    ]
    if missing_reasons:
        missing.append(f"缺 {len(missing_reasons)} 个维度的横向理由")
    screenshots = data.get("screenshots", {}) if isinstance(data, dict) else {}
    missing_shots = [build["model_build"] for build in task.builds_json if build["model_build"] not in screenshots]
    if missing_shots:
        missing.append(f"缺 {len(missing_shots)} 个模型的代表截图")
    conclusion = data.get("conclusion", {}) if isinstance(data, dict) else {}
    if not conclusion.get("best_model"):
        missing.append("缺最佳结果")
    if not str(conclusion.get("best_reason") or "").strip():
        missing.append("缺最佳结果原因")
    return missing


@router.get("/export-preflight")
async def export_preflight(
    pack_id: str | None = Query(None), pack: str | None = Query(None), annotator: str = Query(...),
    tasks: list[str] | None = Query(None), db: AsyncSession = Depends(get_db),
):
    resolved_pack = pack_id or pack
    if not resolved_pack:
        raise HTTPException(422, "pack_id or pack is required")
    pack_row = await db.get(AnnotationPack, resolved_pack)
    if not pack_row:
        raise HTTPException(404, "Annotation pack not found")
    all_tasks = (await db.execute(select(AnnotationTask).where(
        AnnotationTask.pack_id == resolved_pack,
    ).order_by(AnnotationTask.task_id))).scalars().all()
    selected_ids = list(dict.fromkeys(task_id for task_id in (tasks or [item.task_id for item in all_tasks]) if task_id))
    by_id = {item.task_id: item for item in all_tasks}
    invalid = [task_id for task_id in selected_ids if task_id not in by_id]
    if invalid or not selected_ids:
        raise HTTPException(422, f"Invalid export tasks: {', '.join(invalid) or 'empty'}")
    completed = await _strict_completed_coordinates(db, resolved_pack, annotator)
    subjective_rows = (await db.execute(select(AnnotationSubjective).where(
        AnnotationSubjective.pack_id == resolved_pack,
        AnnotationSubjective.annotator_name == annotator,
        AnnotationSubjective.task_id.in_(selected_ids),
    ))).scalars().all()
    subjective_map = {item.task_id: item for item in subjective_rows}
    rows = []
    for task_id in selected_ids:
        task = by_id[task_id]
        coordinates = _point_coordinates([task], task_id, None)
        evaluated = len(coordinates & completed)
        subjective = subjective_map.get(task_id)
        missing = _subjective_missing(subjective.data_json if subjective else {}, task)
        rows.append({
            "task_id": task_id,
            "title": task.title,
            "objective_evaluated": evaluated,
            "objective_total": len(coordinates),
            "objective_missing": len(coordinates) - evaluated,
            "subjective_status": "complete" if not missing else "missing" if not subjective else "partial",
            "subjective_missing": missing,
        })
    return {
        "pack_id": resolved_pack,
        "annotator": annotator,
        "tasks": rows,
        "objective_missing": sum(item["objective_missing"] for item in rows),
        "subjective_incomplete_tasks": sum(item["subjective_status"] != "complete" for item in rows),
    }


@router.get("/scores")
async def get_objective_scores(
    pack: str | None = Query(None), pack_id: str | None = Query(None), annotator: str = Query(...), db: AsyncSession = Depends(get_db),
):
    resolved_pack = pack or pack_id
    if not resolved_pack:
        raise HTTPException(422, "pack or pack_id is required")
    tasks = (await db.execute(select(AnnotationTask).where(
        AnnotationTask.pack_id == resolved_pack,
    ).order_by(AnnotationTask.task_id))).scalars().all()
    if not tasks:
        raise HTTPException(404, "Annotation pack not found")
    verdict_rows = (await db.execute(select(AnnotationVerdict).where(
        AnnotationVerdict.pack_id == resolved_pack,
        AnnotationVerdict.annotator_name == annotator,
    ))).scalars().all()
    verdict_map = {
        (row.task_id, row.model_build, row.round_position, row.scoring_point_id): _normalized_verdict(row.verdict)
        for row in verdict_rows
    }
    task_rows = []
    all_coordinates: set[tuple[str, str, int, str]] = set()
    for task in tasks:
        model_rows = []
        task_coordinates: set[tuple[str, str, int, str]] = set()
        for build in task.builds_json:
            round_rows = []
            model_coordinates: set[tuple[str, str, int, str]] = set()
            for round_data in build["rounds"]:
                coordinates = {
                    (task.task_id, build["model_build"], round_data["position"], point["point_id"])
                    for point in round_data["scoring_points"]
                }
                model_coordinates.update(coordinates)
                round_rows.append({"position": round_data["position"], "number": round_data["number"], "score": _score_for_coordinates(coordinates, verdict_map)})
            task_coordinates.update(model_coordinates)
            model_rows.append({"model_build": build["model_build"], "adapter_id": build["adapter_id"], "score": _score_for_coordinates(model_coordinates, verdict_map), "rounds": round_rows})
        all_coordinates.update(task_coordinates)
        task_rows.append({"task_id": task.task_id, "title": task.title, "score": _score_for_coordinates(task_coordinates, verdict_map), "models": model_rows})
    return {"pack_id": resolved_pack, "annotator": annotator, "score": _score_for_coordinates(all_coordinates, verdict_map), "tasks": task_rows}


@router.get("/progress/tasks")
async def get_task_progress(
    pack: str | None = Query(None), pack_id: str | None = Query(None), annotator: str = Query(...), db: AsyncSession = Depends(get_db),
):
    resolved_pack = pack or pack_id
    if not resolved_pack:
        raise HTTPException(422, "pack or pack_id is required")
    tasks = (await db.execute(select(AnnotationTask).where(
        AnnotationTask.pack_id == resolved_pack,
    ).order_by(AnnotationTask.task_id))).scalars().all()
    if not tasks:
        raise HTTPException(404, "Annotation pack not found")
    completed = await _strict_completed_coordinates(db, resolved_pack, annotator)
    rows = []
    for annotation_task in tasks:
        coordinates = _point_coordinates([annotation_task], annotation_task.task_id, None)
        evaluated = len(coordinates & completed)
        rows.append({
            "task_id": annotation_task.task_id,
            "title": annotation_task.title,
            "evaluated": evaluated,
            "total": len(coordinates),
            "percent": round(evaluated / len(coordinates) * 100, 1) if coordinates else 0.0,
        })
    return {"pack_id": resolved_pack, "annotator": annotator, "tasks": rows}


def _pair_session_rows(items: list[AnnotationEvidence]) -> list[tuple[AnnotationEvidence, AnnotationEvidence | None]]:
    videos = sorted((item for item in items if item.kind == "session_video"), key=lambda item: (item.created_at, item.id))
    logs = [item for item in items if item.kind == "session_inputlog"]
    used: set[str] = set()
    pairs = []
    for video in videos:
        match = None
        if video.note and video.note.startswith("session_group:"):
            match = next((item for item in logs if item.id not in used and item.note == video.note), None)
        if match is None:
            candidates = [item for item in logs if item.id not in used and item.duration_ms == video.duration_ms]
            match = min(candidates, key=lambda item: abs((item.created_at - video.created_at).total_seconds()), default=None)
        if match:
            used.add(match.id)
        pairs.append((video, match))
    return pairs


async def _build_export_payload(
    db: AsyncSession,
    pack_id: str,
    annotator: str,
    *,
    selected_task_ids: list[str] | None = None,
    for_bundle: bool = False,
) -> dict:
    pack = await db.get(AnnotationPack, pack_id)
    if not pack:
        raise HTTPException(404, "Annotation pack not found")
    all_tasks = (await db.execute(select(AnnotationTask).where(
        AnnotationTask.pack_id == pack_id,
    ).order_by(AnnotationTask.task_id))).scalars().all()
    all_task_ids = [task.task_id for task in all_tasks]
    if selected_task_ids is None:
        selected_ids = all_task_ids
    else:
        selected_ids = list(dict.fromkeys(task_id.strip() for task_id in selected_task_ids if task_id.strip()))
        if not selected_ids:
            raise HTTPException(422, "tasks must contain at least one task_id")
        invalid = [task_id for task_id in selected_ids if task_id not in set(all_task_ids)]
        if invalid:
            raise HTTPException(422, f"Unknown task_id(s): {', '.join(invalid)}")
    selected_set = set(selected_ids)
    tasks_by_id = {task.task_id: task for task in all_tasks}
    tasks = [tasks_by_id[task_id] for task_id in selected_ids]
    verdicts = (await db.execute(select(AnnotationVerdict).where(
        AnnotationVerdict.pack_id == pack_id,
        AnnotationVerdict.annotator_name == annotator,
        AnnotationVerdict.task_id.in_(selected_set),
    ))).scalars().all()
    evidence = (await db.execute(select(AnnotationEvidence).where(
        AnnotationEvidence.pack_id == pack_id,
        AnnotationEvidence.annotator_name == annotator,
        AnnotationEvidence.task_id.in_(selected_set),
    ))).scalars().all()
    clips = (await db.execute(select(AnnotationClip).where(
        AnnotationClip.pack_id == pack_id,
        AnnotationClip.annotator_name == annotator,
        AnnotationClip.task_id.in_(selected_set),
    ))).scalars().all()
    subjective_rows = (await db.execute(select(AnnotationSubjective).where(
        AnnotationSubjective.pack_id == pack_id,
        AnnotationSubjective.annotator_name == annotator,
        AnnotationSubjective.task_id.in_(selected_set),
    ))).scalars().all()
    subjective_map = {row.task_id: row for row in subjective_rows}
    strict_completed = await _strict_completed_coordinates(db, pack_id, annotator)
    verdict_map = {
        (row.task_id, row.model_build, row.round_position, row.scoring_point_id): row for row in verdicts
    }
    evidence_map: dict[tuple[str, str, int, str], list[AnnotationEvidence]] = {}
    evidence_by_id = {item.id: item for item in evidence}
    for item in evidence:
        evidence_map.setdefault((item.task_id, item.model_build, item.round_position, item.scoring_point_id), []).append(item)
    clip_map: dict[tuple[str, str, int, str], list[AnnotationClip]] = {}
    for item in clips:
        clip_map.setdefault((item.task_id, item.model_build, item.round_position, item.scoring_point_id), []).append(item)

    exported_tasks = []
    bound_evidence_ids: set[str] = set()
    for task in tasks:
        models = []
        for build in task.builds_json:
            rounds = []
            for round_data in build["rounds"]:
                points = []
                for point in round_data["scoring_points"]:
                    key = (task.task_id, build["model_build"], round_data["position"], point["point_id"])
                    verdict = verdict_map.get(key)
                    point_evidence = evidence_map.get(key, [])
                    point_clips = clip_map.get(key, [])
                    bound_evidence_ids.update(item.id for item in point_evidence)
                    bound_evidence_ids.update(item.source_evidence_id for item in point_clips)
                    bound_evidence_ids.update(item.source_inputlog_id for item in point_clips)
                    note_category, note = _split_note(verdict) if verdict else (None, None)
                    points.append({
                        **point,
                        "pack_id": pack_id,
                        "task_id": task.task_id,
                        "model_build": build["model_build"],
                        "round_position": round_data["position"],
                        "scoring_point_id": point["point_id"],
                        "annotator_name": annotator,
                        "verdict": _normalized_verdict(verdict.verdict) if verdict else None,
                        "score": objective_score([_normalized_verdict(verdict.verdict) if verdict else None], total=1),
                        "note": note,
                        "note_category": note_category,
                        "updated_at": verdict.updated_at.isoformat() if verdict else None,
                        "evidence": [_evidence_payload(item) for item in point_evidence],
                        "clips": [
                            _clip_payload(item, evidence_by_id.get(item.source_evidence_id))
                            for item in point_clips
                        ],
                    })
                all_session_evidence = evidence_map.get(
                    (task.task_id, build["model_build"], round_data["position"], SESSION_POINT_ID), []
                )
                referenced_video_ids = {
                    item.source_evidence_id
                    for point in round_data["scoring_points"]
                    for item in clip_map.get((task.task_id, build["model_build"], round_data["position"], point["point_id"]), [])
                }
                session_pairs = _pair_session_rows(all_session_evidence)
                session_evidence = [
                    item
                    for video, inputlog in session_pairs
                    if video.id in referenced_video_ids
                    for item in (video, inputlog)
                    if item is not None
                ]
                excluded_pairs = [(video, inputlog) for video, inputlog in session_pairs if video.id not in referenced_video_ids]
                excluded_bytes = sum(
                    (EVIDENCE_DIR / item.file_path).stat().st_size
                    for pair in excluded_pairs
                    for item in pair
                    if item and (EVIDENCE_DIR / item.file_path).is_file()
                )
                bound_evidence_ids.update(item.id for item in all_session_evidence)
                exported_round = {
                    "position": round_data["position"], "number": round_data["number"],
                    "turn_type": round_data["turn_type"], "scoring_points": points,
                    "score": objective_score([point["verdict"] for point in points], total=len(points)),
                    "session_evidence": [_evidence_payload(item) for item in session_evidence],
                    "excluded_unreferenced_sessions": len(excluded_pairs),
                    "excluded_unreferenced_session_bytes": excluded_bytes,
                }
                if for_bundle:
                    exported_round["prompt"] = round_data.get("prompt", "")
                rounds.append(exported_round)
            models.append({
                "adapter_id": build["adapter_id"], "model_build": build["model_build"], "rounds": rounds,
                "score": objective_score([point["verdict"] for item in rounds for point in item["scoring_points"]]),
            })
        exported_tasks.append({
            "task_id": task.task_id,
            "title": task.title,
            "models": models,
            "score": objective_score([point["verdict"] for model in models for item in model["rounds"] for point in item["scoring_points"]]),
            "subjective": _subjective_payload(subjective_map.get(task.task_id), task, annotator),
        })
    coordinates = _point_coordinates(tasks, None, None)
    evaluated = len(coordinates & strict_completed)
    progress = {
        "evaluated": evaluated, "total": len(coordinates),
        "percent": round(evaluated / len(coordinates) * 100, 1) if coordinates else 0.0,
    }
    payload = {
        "format": "threejs-arena-annotation-v1",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "pack": {"id": pack.id, "filename": pack.original_filename, "sha256": pack.sha256},
        "pack_root": str((PACKS_DIR / pack_id).resolve()),
        "evidence_root": str(EVIDENCE_DIR.resolve()),
        "annotator": annotator,
        "scope": {
            "selected_tasks": selected_ids,
            "omitted_tasks": [task_id for task_id in all_task_ids if task_id not in selected_set],
            "total_tasks_in_pack": len(all_task_ids),
            "partial": selected_set != set(all_task_ids),
        },
        "progress": progress,
        "score": objective_score([point["verdict"] for task in exported_tasks for model in task["models"] for item in model["rounds"] for point in item["scoring_points"]]),
        "tasks": exported_tasks,
    }
    if for_bundle:
        payload["unbound_evidence"] = [
            _evidence_payload(item) for item in evidence
            if item.id not in bound_evidence_ids and item.scoring_point_id != "__subjective__"
        ]
    return payload


@router.get("/export")
async def export_annotations(
    pack_id: str = Query(...), annotator: str = Query(...),
    tasks: list[str] | None = Query(None), db: AsyncSession = Depends(get_db),
):
    payload = await _build_export_payload(db, pack_id, annotator, selected_task_ids=tasks)
    scope = payload["scope"]
    scope_name = f"-{len(scope['selected_tasks'])}of{scope['total_tasks_in_pack']}tasks" if scope["partial"] else ""
    filename = f"annotation-{pack_id}-{re.sub(r'[^A-Za-z0-9_.-]+', '_', annotator) or 'annotator'}{scope_name}.json"
    return Response(
        json.dumps(payload, ensure_ascii=False, indent=2), media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/export-bundle")
async def export_annotation_bundle(
    pack_id: str = Query(...), annotator: str = Query(...),
    tasks: list[str] | None = Query(None), db: AsyncSession = Depends(get_db),
):
    payload = await _build_export_payload(
        db, pack_id, annotator, selected_task_ids=tasks, for_bundle=True,
    )
    archive_path, filename, document = await asyncio.to_thread(
        create_annotation_bundle,
        payload,
        output_dir=settings.data_dir,
    )
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Annotation-Evidence-Bytes": str(document["bundle_stats"]["evidence_bytes"]),
        "X-Annotation-Large-Bundle": "true" if document["bundle_stats"]["warning_over_500mb"] else "false",
    }
    return FileResponse(
        archive_path,
        media_type="application/zip",
        filename=filename,
        headers=headers,
        background=BackgroundTask(archive_path.unlink, missing_ok=True),
    )


@files_router.get("/annot-recorder.js")
async def serve_recorder():
    return FileResponse(RECORDER_PATH, media_type="text/javascript", headers={"Cache-Control": "no-store"})


@files_router.get("/annot/{pack_id}/{task_id}/{model_build}/checkpoints/cp{checkpoint}/game/{path:path}")
async def serve_annotation_game(
    pack_id: str, task_id: str, model_build: str, checkpoint: int, path: str, request: Request,
):
    if not all(SAFE_ID_RE.fullmatch(value) for value in (pack_id, task_id, model_build)) or checkpoint < 1:
        return Response("Forbidden", status_code=403)
    pack_dir = (PACKS_DIR / pack_id).resolve()
    task_matches = []
    for package_file in _package_files(pack_dir) if pack_dir.is_dir() else []:
        if package_file.parent.name == task_id:
            task_matches.append(package_file.parent)
    if len(task_matches) != 1:
        return Response("Not found", status_code=404)
    game_root = task_matches[0] / "builds" / model_build / "checkpoints" / f"cp{checkpoint}" / "game"
    target = _safe_path(game_root, path)
    if target is None:
        return Response("Forbidden", status_code=403)
    if not target.is_file():
        return Response("Not found", status_code=404)
    suffix = target.suffix.lower()
    media_type = ANNOTATION_MEDIA_TYPES.get(suffix, "application/octet-stream")
    if suffix == ".html" and request.query_params.get("record") == "1":
        body = target.read_bytes()
        injection = b'<script src="/annot-recorder.js"></script>'
        lowered = body.lower()
        position = lowered.rfind(b"</body>")
        body = body[:position] + injection + body[position:] if position >= 0 else body + injection
        return Response(body, media_type=media_type, headers={"Cache-Control": "no-store"})
    return FileResponse(target, media_type=media_type, headers={"Cache-Control": "public, max-age=300"})

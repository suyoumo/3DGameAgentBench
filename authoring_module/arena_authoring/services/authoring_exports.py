"""Immutable authoring-only export source preflight and freeze operations."""

import asyncio
import hashlib
import json
import logging
import os
import shutil
import stat
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from arena_authoring.models import (
    AuthoringCheckpoint,
    AuthoringExportEvent,
    AuthoringExportVersion,
    AuthoringLaneSet,
    AuthoringManualReviewCell,
)
from arena_authoring.config import settings
from arena_authoring.services import authoring_checkpoints, authoring_execution

logger = logging.getLogger(__name__)


class AuthoringExportError(ValueError):
    def __init__(self, code: str, issues: list[dict] | None = None):
        self.code = code
        self.issues = issues or []
        super().__init__(code)


ARCHIVE_MANIFEST_NAME = "manifest.json"
ARCHIVE_STAGE_MARKER = ".authoring-export-stage.json"
ARCHIVE_FORMAT_VERSION = 1
# Runtime state, logs and sandbox scratch live in namespaces outside the lane workspace, so a
# checkpoint only holds the game project the harness edited. Ordinary game directories such as
# data/ or cache/ are therefore playable content and must ship; only tooling residue an agent
# leaves inside its own workspace is dropped. This is hygiene, not secret scanning.
EXCLUDED_NAMES = {
    ".ds_store", ".env", ".git", ".hg", ".svn", "__pycache__", "node_modules", "thumbs.db",
}


def _canonical_json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _hash(value: object) -> str:
    return hashlib.sha256(_canonical_json(value)).hexdigest()


def _rounds(snapshot: dict) -> list[dict]:
    return [item for item in snapshot.get("rounds", []) if isinstance(item, dict)]


def _public_task(snapshot: dict) -> dict:
    rounds = []
    for position, item in enumerate(_rounds(snapshot), start=1):
        points = []
        for point in item.get("scoring_points", []):
            if isinstance(point, dict):
                points.append({key: point.get(key, "") for key in ("id", "point_id", "category", "operation", "expected_result")})
        rounds.append({
            "id": item.get("id", ""),
            "position": position,
            "prompt": item.get("prompt", ""),
            "scoring_points": points,
        })
    return {"id": snapshot.get("id", ""), "revision": snapshot.get("revision"), "rounds": rounds}


def _issue(code: str, location: dict, recovery: str = "refresh_state") -> dict:
    return {"code": code, "location": location, "recovery_actions": [recovery]}


def _serialize(version: AuthoringExportVersion, manifest_entry_count: int | None = None) -> dict:
    # The entry count belongs to the archive we just verified, so it travels with that read instead of the row.
    return {
        "id": version.id,
        "draft_id": version.draft_id,
        "lane_set_id": version.lane_set_id,
        "draft_revision": version.draft_revision,
        "source_fingerprint_sha256": version.source_fingerprint_sha256,
        "selected_lane_ids": version.selected_lane_ids_json,
        "frozen_source": version.frozen_source_json,
        "state": version.state,
        "state_generation": version.state_generation,
        "frozen_at": version.created_at.isoformat(),
        "ready_at": version.ready_at.isoformat() if version.ready_at else None,
        "archive_sha256": version.archive_sha256,
        "archive_size_bytes": version.archive_size_bytes,
        "manifest_sha256": version.manifest_sha256,
        "manifest_entry_count": manifest_entry_count,
        "download_name": version.download_name,
        "failure_code": version.failure_code,
    }


async def _source(db: AsyncSession, draft_id: str, lane_set_id: str, selected_lane_ids: list[str]) -> tuple[dict, list[dict], list[dict]]:
    result = await db.execute(
        select(AuthoringLaneSet)
        .where(AuthoringLaneSet.id == lane_set_id, AuthoringLaneSet.draft_id == draft_id)
        .options(selectinload(AuthoringLaneSet.lanes))
    )
    lane_set = result.unique().scalar_one_or_none()
    if lane_set is None:
        raise AuthoringExportError("not_found")

    lanes = sorted(lane_set.lanes, key=lambda lane: lane.ordinal)
    selected = [next((lane for lane in lanes if lane.id == lane_id), None) for lane_id in selected_lane_ids]
    blockers: list[dict] = []
    warnings: list[dict] = []
    if len(selected_lane_ids) not in {1, 2}:
        blockers.append(_issue("lane_count_invalid", {"lane_ids": selected_lane_ids}, "select_ready_lanes"))
        selected = []
    elif len(set(selected_lane_ids)) != len(selected_lane_ids):
        blockers.append(_issue("lane_selection_duplicate", {"lane_ids": selected_lane_ids}, "select_ready_lanes"))
        selected = []
    elif any(lane is None for lane in selected):
        blockers.append(_issue("lane_not_found", {"lane_ids": selected_lane_ids}, "select_ready_lanes"))
        selected = []
    else:
        selected.sort(key=lambda lane: lane.ordinal)

    task = _public_task(lane_set.frozen_snapshot_json)
    if not task["rounds"]:
        blockers.append(_issue("missing_rounds", {"draft_id": draft_id}, "return_to_authoring"))

    checkpoint_result = await db.execute(select(AuthoringCheckpoint).where(AuthoringCheckpoint.lane_id.in_([lane.id for lane in selected]))) if selected else None
    checkpoints = list(checkpoint_result.scalars()) if checkpoint_result is not None else []
    checkpoint_index = {(checkpoint.lane_id, checkpoint.round_position): checkpoint for checkpoint in checkpoints}
    review_result = await db.execute(
        select(AuthoringManualReviewCell)
        .where(AuthoringManualReviewCell.lane_set_id == lane_set_id)
        .options(selectinload(AuthoringManualReviewCell.revisions))
    )
    review_index = {
        (cell.lane_id, cell.checkpoint_id, cell.scoring_point_id, cell.review_scope): cell
        for cell in review_result.unique().scalars()
    }
    review_heads = []
    lane_sources = []
    final_position = len(task["rounds"])
    for lane in selected:
        lane_checkpoints = []
        for position, round_item in enumerate(task["rounds"], start=1):
            checkpoint = checkpoint_index.get((lane.id, position))
            if checkpoint is None or checkpoint.publish_state != "ready":
                blockers.append(_issue("checkpoint_not_ready", {"lane_id": lane.id, "round_position": position}, "return_to_execution"))
                continue
            lane_checkpoints.append({
                "id": checkpoint.id,
                "round_position": checkpoint.round_position,
                "manifest_sha256": checkpoint.manifest_sha256,
                "artifact_sha256": checkpoint.artifact_sha256,
            })
            for point in round_item["scoring_points"]:
                cell = review_index.get((lane.id, checkpoint.id, point["id"], "original_round"))
                if cell is None or not cell.revisions:
                    blockers.append(_issue("review_unsaved", {"lane_id": lane.id, "round_position": position, "scoring_point_id": point["id"], "scope": "original_round"}, "return_to_review"))
                    continue
                revision = max(cell.revisions, key=lambda item: item.generation)
                if revision.verdict == "untested":
                    warnings.append(_issue("review_untested", {"lane_id": lane.id, "scoring_point_id": point["id"]}, "return_to_review"))
                review_heads.append({
                    "cell_id": cell.id, "generation": cell.generation, "lane_id": lane.id,
                    "checkpoint_id": checkpoint.id, "round_position": position,
                    "scoring_point_id": point["id"], "scope": "original_round",
                    "verdict": revision.verdict, "note": revision.note,
                    "reviewer": revision.reviewer_display_name,
                })
        if final_position > 1:
            final_checkpoint = checkpoint_index.get((lane.id, final_position))
            if final_checkpoint is not None and final_checkpoint.publish_state == "ready":
                for prior_round in task["rounds"][:-1]:
                    for point in prior_round["scoring_points"]:
                        cell = review_index.get((lane.id, final_checkpoint.id, point["id"], "final_regression"))
                        if cell is None or not cell.revisions:
                            blockers.append(_issue("final_regression_unsaved", {"lane_id": lane.id, "scoring_point_id": point["id"], "scope": "final_regression"}, "return_to_review"))
                            continue
                        revision = max(cell.revisions, key=lambda item: item.generation)
                        review_heads.append({
                            "cell_id": cell.id, "generation": cell.generation, "lane_id": lane.id,
                            "checkpoint_id": final_checkpoint.id, "round_position": final_position,
                            "scoring_point_id": point["id"], "scope": "final_regression",
                            "verdict": revision.verdict, "note": revision.note,
                            "reviewer": revision.reviewer_display_name,
                        })
        lane_sources.append({
            "id": lane.id,
            "ordinal": lane.ordinal,
            "adapter_id": lane.adapter_id,
            "adapter_version": lane.adapter_version,
            "generation_parameters": lane.generation_parameters_json,
            "checkpoints": lane_checkpoints,
        })
    source = {
        "format_version": 1,
        "draft_id": draft_id,
        "draft_revision": lane_set.draft_revision,
        "lane_set_id": lane_set_id,
        "task": task,
        "lanes": lane_sources,
        "review_heads": sorted(review_heads, key=lambda item: item["cell_id"]),
    }
    return source, blockers, warnings


_CANDIDATE_RETURN_ACTIONS = {
    "checkpoint_not_ready": "return_to_execution",
    "review_unsaved": "return_to_review",
    "final_regression_unsaved": "return_to_review",
}

# A missing checkpoint is reported ahead of review gaps: there is nothing to review yet.
_CANDIDATE_REASON_PRIORITY = ("checkpoint_not_ready", "review_unsaved", "final_regression_unsaved")


async def export_candidates(db: AsyncSession, draft_id: str, lane_set_id: str) -> dict:
    """Server-authoritative lane inventory: which lanes may be exported, and why not."""
    result = await db.execute(
        select(AuthoringLaneSet)
        .where(AuthoringLaneSet.id == lane_set_id, AuthoringLaneSet.draft_id == draft_id)
        .options(selectinload(AuthoringLaneSet.lanes))
    )
    lane_set = result.unique().scalar_one_or_none()
    if lane_set is None:
        raise AuthoringExportError("not_found")
    candidates = []
    for lane in sorted(lane_set.lanes, key=lambda item: item.ordinal):
        # Reusing the preflight source keeps candidate eligibility from drifting away from freeze.
        source, blockers, _warnings = await _source(db, draft_id, lane_set_id, [lane.id])
        lane_source = next((item for item in source["lanes"] if item["id"] == lane.id), {})
        codes = {issue["code"] for issue in blockers}
        reason = next((code for code in _CANDIDATE_REASON_PRIORITY if code in codes), blockers[0]["code"] if blockers else None)
        candidates.append({
            "lane_id": lane.id,
            "ordinal": lane.ordinal,
            "adapter_id": lane.adapter_id,
            "adapter_version": lane.adapter_version,
            "ready_round_positions": [checkpoint["round_position"] for checkpoint in lane_source.get("checkpoints", [])],
            "total_rounds": len(source["task"]["rounds"]),
            "selectable": not blockers,
            "reason": reason,
            "return_action": _CANDIDATE_RETURN_ACTIONS.get(reason) if reason else None,
        })
    return {"candidates": candidates}


async def preflight_export(db: AsyncSession, draft_id: str, lane_set_id: str, selected_lane_ids: list[str]) -> dict:
    source, blockers, warnings = await _source(db, draft_id, lane_set_id, selected_lane_ids)
    return {
        "state": "blocked" if blockers else "ready_to_freeze",
        "source_fingerprint_sha256": _hash(source),
        "blockers": blockers,
        "warnings": warnings,
    }


async def freeze_export(db: AsyncSession, draft_id: str, lane_set_id: str, selected_lane_ids: list[str], expected_source_fingerprint: str) -> dict:
    source, blockers, _warnings = await _source(db, draft_id, lane_set_id, selected_lane_ids)
    fingerprint = _hash(source)
    if blockers:
        raise AuthoringExportError("preflight_blocked", blockers)
    if fingerprint != expected_source_fingerprint:
        raise AuthoringExportError("stale_fingerprint")
    existing = await db.scalar(select(AuthoringExportVersion).where(
        AuthoringExportVersion.lane_set_id == lane_set_id,
        AuthoringExportVersion.source_fingerprint_sha256 == fingerprint,
    ))
    if existing is not None:
        return _serialize(existing)
    try:
        version = AuthoringExportVersion(
            draft_id=draft_id,
            lane_set_id=lane_set_id,
            draft_revision=source["draft_revision"],
            source_fingerprint_sha256=fingerprint,
            selected_lane_ids_json=[lane["id"] for lane in source["lanes"]],
            frozen_source_json=source,
        )
        db.add(version)
        await db.flush()
        db.add(AuthoringExportEvent(
            export_version_id=version.id,
            sequence=1,
            event_type="frozen",
            to_state="frozen",
            state_generation=version.state_generation,
            metadata_json={"source_fingerprint_sha256": fingerprint},
        ))
        await db.commit()
    except IntegrityError:
        await db.rollback()
        winner = await db.scalar(select(AuthoringExportVersion).where(
            AuthoringExportVersion.lane_set_id == lane_set_id,
            AuthoringExportVersion.source_fingerprint_sha256 == fingerprint,
        ))
        if winner is not None:
            return _serialize(winner)
        raise AuthoringExportError("freeze_conflict") from None
    except Exception:
        await db.rollback()
        raise
    return _serialize(version)


async def get_export_version(db: AsyncSession, draft_id: str, lane_set_id: str, version_id: str) -> dict:
    version = await db.scalar(select(AuthoringExportVersion).where(
        AuthoringExportVersion.id == version_id,
        AuthoringExportVersion.draft_id == draft_id,
        AuthoringExportVersion.lane_set_id == lane_set_id,
    ))
    if version is None:
        raise AuthoringExportError("not_found")
    return _serialize(version)


def _archive_directory() -> Path:
    return settings.sandbox_dir / "authoring-exports"


def _archive_path(version_id: str) -> Path:
    return _archive_directory() / f"{version_id}.zip"


def _stage_path(version: AuthoringExportVersion) -> Path:
    return _archive_directory() / f".stage-{version.id}-{version.state_generation}"


def _stage_identity(version: AuthoringExportVersion) -> dict:
    return {"export_version_id": version.id, "source_fingerprint_sha256": version.source_fingerprint_sha256,
            "state_generation": version.state_generation, "format_version": ARCHIVE_FORMAT_VERSION}


def _owned_stage(stage: Path, version: AuthoringExportVersion) -> bool:
    marker = stage / ARCHIVE_STAGE_MARKER
    if stage.is_symlink() or not stage.is_dir() or marker.is_symlink() or not marker.is_file():
        return False
    try:
        return json.loads(marker.read_text(encoding="utf-8")) == _stage_identity(version)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return False


def _remove_owned_stage(stage: Path, version: AuthoringExportVersion) -> None:
    if _owned_stage(stage, version):
        shutil.rmtree(stage, ignore_errors=True)


def _discard_unverified_archive(final: Path) -> None:
    """Remove a published archive that no longer verifies against its version.

    The archive is derived from the frozen source and rebuilds byte-identically, while a file
    left behind fails the collision guard on every retry and strands the version for good.
    A symlink is left alone, because replacing one is not this function's decision to make.
    """
    try:
        if final.is_file() and not final.is_symlink():
            final.unlink()
    except OSError:
        logger.warning("could not discard unverified archive %s", final, exc_info=True)


def _safe_component(value: str) -> bool:
    return bool(value) and value not in {".", ".."} and not any(char in value for char in "\\/:\x00\r\n\t")


def _safe_relative_path(value: str) -> bool:
    return bool(value) and not value.startswith("/") and all(_safe_component(part) for part in value.split("/"))


def _excluded_reason(relative: str) -> str | None:
    """Name the excluded component that keeps an artifact out of the kit, if any.

    Checkpoints copy the harness workspace verbatim, so caches, credentials and runtime state
    reach the checkpoint. They are dropped from the kit rather than rejecting the whole export,
    and every drop is recorded so the checkpoint manifest still accounts for the missing files.
    """
    for part in relative.split("/"):
        if part.casefold() in EXCLUDED_NAMES:
            return part.casefold()
    return None


def _read_verified_file(root: Path, relative: str, expected_size: int, expected_sha256: str) -> bytes:
    if not _safe_relative_path(relative):
        raise AuthoringExportError("artifact_unsafe")
    source = root / relative
    try:
        details = source.lstat()
        if source.is_symlink() or not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
            raise AuthoringExportError("artifact_unsafe")
        payload = source.read_bytes()
        after = source.lstat()
    except OSError as error:
        raise AuthoringExportError("artifact_unsafe") from error
    if (
        (details.st_dev, details.st_ino, details.st_mode, details.st_nlink, details.st_size)
        != (after.st_dev, after.st_ino, after.st_mode, after.st_nlink, after.st_size)
        or len(payload) != expected_size
        or hashlib.sha256(payload).hexdigest() != expected_sha256
    ):
        raise AuthoringExportError("artifact_unsafe")
    return payload


def _markdown_cell(value: object) -> str:
    return str(value or "").replace("|", "\\|").replace("\r", "").replace("\n", "<br>")


def _documents(source: dict) -> dict[str, bytes]:
    task, rounds, lanes = source["task"], source["task"]["rounds"], source["lanes"]
    prompts = ["# Prompts", ""]
    for round_item in rounds:
        prompts.extend([f"## Round {round_item['position']}", str(round_item["prompt"]), ""])
    scoring = [{"round_id": item["id"], "round_position": item["position"], "scoring_points": item["scoring_points"]} for item in rounds]
    reviews = {(item["lane_id"], item["checkpoint_id"], item["scoring_point_id"], item["scope"]): item for item in source["review_heads"]}
    comparison = ["# Merged comparison", ""]
    for round_item in rounds:
        comparison.extend([f"## Round {round_item['position']}", str(round_item["prompt"]), ""])
        header = ["Scoring point"] + [f"Lane {lane['ordinal']}" for lane in lanes]
        comparison.extend(["| " + " | ".join(header) + " |", "| " + " | ".join(["---"] * len(header)) + " |"])
        for point in round_item["scoring_points"]:
            row = [_markdown_cell(point.get("expected_result") or point.get("operation") or point.get("id"))]
            for lane in lanes:
                checkpoint = next(item for item in lane["checkpoints"] if item["round_position"] == round_item["position"])
                review = reviews.get((lane["id"], checkpoint["id"], point["id"], "original_round"), {})
                row.append(_markdown_cell(f"{review.get('verdict', 'untested')}; {review.get('note', '')}; {review.get('reviewer', '')}; checkpoint {checkpoint['id'][:12]}"))
            comparison.append("| " + " | ".join(row) + " |")
        comparison.append("")
    regression = [item for item in source["review_heads"] if item.get("scope") == "final_regression"]
    if regression:
        # Preflight refuses to freeze without these cells, so the package has to carry them in their own
        # labeled section instead of dropping the verdicts the author was required to record.
        comparison.extend(["## Final regression", "Original scoring point identity against each lane's final checkpoint.", ""])
        header = ["Scoring point"] + [f"Lane {lane['ordinal']}" for lane in lanes]
        comparison.extend(["| " + " | ".join(header) + " |", "| " + " | ".join(["---"] * len(header)) + " |"])
        for round_item in rounds:
            for point in round_item["scoring_points"]:
                if not any(item["scoring_point_id"] == point["id"] for item in regression):
                    continue
                row = [_markdown_cell(point.get("expected_result") or point.get("operation") or point.get("id"))]
                for lane in lanes:
                    review = next(
                        (item for item in regression if item["lane_id"] == lane["id"] and item["scoring_point_id"] == point["id"]),
                        {},
                    )
                    final_checkpoint = max(lane["checkpoints"], key=lambda item: item["round_position"])
                    checkpoint_id = str(review.get("checkpoint_id") or final_checkpoint["id"])[:12]
                    row.append(_markdown_cell(f"{review.get('verdict', 'untested')}; {review.get('note', '')}; {review.get('reviewer', '')}; checkpoint {checkpoint_id}"))
                comparison.append("| " + " | ".join(row) + " |")
        comparison.append("")
    return {
        "task/task.json": _canonical_json(task),
        "task/prompts.md": ("\n".join(prompts).rstrip() + "\n").encode("utf-8"),
        "task/scoring-points.json": _canonical_json(scoring),
        "comparison/merged-comparison.md": ("\n".join(comparison).rstrip() + "\n").encode("utf-8"),
        "comparison/automated-evidence.json": _canonical_json({"source": "automated_evidence", "items": []}),
    }


def _zip_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.create_system, info.external_attr, info.compress_type = 3, 0o100644 << 16, zipfile.ZIP_DEFLATED
    return info


def _verify_archive(path: Path, version: AuthoringExportVersion) -> tuple[str, int, str, int]:
    try:
        archive_bytes = path.read_bytes()
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if names != sorted(names) or len(names) != len(set(names)) or ARCHIVE_MANIFEST_NAME not in names:
                raise ValueError("names")
            raw_manifest = archive.read(ARCHIVE_MANIFEST_NAME)
            manifest = json.loads(raw_manifest)
            if not isinstance(manifest, dict) or _canonical_json(manifest) != raw_manifest:
                raise ValueError("manifest")
            if manifest.get("version") != ARCHIVE_FORMAT_VERSION or manifest.get("export_version_id") != version.id:
                raise ValueError("identity")
            if manifest.get("source_fingerprint_sha256") != version.source_fingerprint_sha256:
                raise ValueError("fingerprint")
            files = manifest.get("files")
            if not isinstance(files, list) or [item.get("path") for item in files] != sorted(item.get("path") for item in files):
                raise ValueError("files")
            if {item["path"] for item in files} | {ARCHIVE_MANIFEST_NAME} != set(names):
                raise ValueError("membership")
            for item in files:
                name = item.get("path")
                if not isinstance(name, str) or not _safe_relative_path(name):
                    raise ValueError("path")
                payload = archive.read(name)
                if item.get("size") != len(payload) or item.get("sha256") != hashlib.sha256(payload).hexdigest():
                    raise ValueError("hash")
        return hashlib.sha256(archive_bytes).hexdigest(), len(archive_bytes), hashlib.sha256(raw_manifest).hexdigest(), len(files)
    except (OSError, KeyError, TypeError, ValueError, zipfile.BadZipFile, json.JSONDecodeError) as error:
        raise AuthoringExportError("archive_verification_failed") from error


def _verify_published_archive(final: Path, version: AuthoringExportVersion) -> tuple[str, int, str, int]:
    """Verify an already published archive against the identity the database recorded for it.

    A self-consistent archive carrying the right version id is not enough here: the file on disk
    must be the one this version published. The check is deliberately absent while building, where
    the recorded hash may still describe an archive an earlier build wrote.
    """
    verified = _verify_archive(final, version)
    if version.archive_sha256 and verified[0] != version.archive_sha256:
        raise AuthoringExportError("archive_verification_failed")
    return verified


def _build_archive_sync(version: AuthoringExportVersion, checkpoints: list[tuple[dict, AuthoringCheckpoint]]) -> tuple[str, int, str, int]:
    directory = _archive_directory()
    directory.mkdir(parents=True, exist_ok=True)
    stage, final = _stage_path(version), _archive_path(version.id)
    if stage.exists():
        _remove_owned_stage(stage, version)
    if stage.exists() or final.exists():
        raise AuthoringExportError("archive_collision")
    stage.mkdir(mode=0o700)
    try:
        (stage / ARCHIVE_STAGE_MARKER).write_bytes(_canonical_json(_stage_identity(version)))
        entries = _documents(version.frozen_source_json)
        for lane_source, checkpoint in checkpoints:
            _, checkpoints_root = authoring_execution._lane_paths(version.lane_set_id, lane_source["ordinal"])
            verified = authoring_checkpoints.verify_checkpoint(checkpoints_root, checkpoint)
            if not verified.valid or verified.root is None:
                raise AuthoringExportError("artifact_unsafe")
            raw = (verified.root / authoring_checkpoints.MANIFEST_NAME).read_bytes()
            manifest = json.loads(raw)
            if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
                raise AuthoringExportError("artifact_unsafe")
            prefix = f"lanes/lane-{lane_source['ordinal']}/cp{checkpoint.round_position}"
            entries[f"{prefix}/manifest.json"] = raw
            excluded = []
            for item in manifest["files"]:
                relative = item.get("path")
                if not isinstance(relative, str):
                    raise AuthoringExportError("artifact_unsafe")
                reason = _excluded_reason(relative)
                if reason is not None:
                    excluded.append({
                        "path": relative, "size": item.get("size"),
                        "sha256": item.get("sha256"), "reason": reason,
                    })
                    continue
                entries[f"{prefix}/game/{relative}"] = _read_verified_file(
                    verified.root, relative, item.get("size"), item.get("sha256"),
                )
            entries[f"{prefix}/excluded.json"] = _canonical_json({
                "checkpoint_id": checkpoint.id,
                "excluded": sorted(excluded, key=lambda entry: entry["path"]),
            })
            entries[f"lanes/lane-{lane_source['ordinal']}/provenance.json"] = _canonical_json({
                "lane_ordinal": lane_source["ordinal"], "adapter_id": lane_source["adapter_id"],
                "adapter_version": lane_source["adapter_version"], "generation_parameters": lane_source["generation_parameters"],
            })
        if len(entries) > settings.authoring_export_max_files or sum(len(value) for value in entries.values()) > settings.authoring_export_max_bytes:
            raise AuthoringExportError("archive_quota")
        files = [{"path": name, "size": len(entries[name]), "sha256": hashlib.sha256(entries[name]).hexdigest()} for name in sorted(entries)]
        entries[ARCHIVE_MANIFEST_NAME] = _canonical_json({
            "version": ARCHIVE_FORMAT_VERSION, "export_version_id": version.id,
            "source_fingerprint_sha256": version.source_fingerprint_sha256, "files": files,
        })
        archive_path = stage / "archive.zip"
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9, strict_timestamps=True) as archive:
            for name in sorted(entries):
                if not _safe_relative_path(name):
                    raise AuthoringExportError("artifact_unsafe")
                archive.writestr(_zip_info(name), entries[name], compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        with archive_path.open("r+b") as handle:
            handle.flush()
            os.fsync(handle.fileno())
        result = _verify_archive(archive_path, version)
        os.replace(archive_path, final)
        if _verify_archive(final, version) != result:
            _discard_unverified_archive(final)
            raise AuthoringExportError("archive_verification_failed")
        return result
    finally:
        _remove_owned_stage(stage, version)


async def _build_export_locked(db: AsyncSession, draft_id: str, lane_set_id: str, version_id: str) -> dict:
    version = await db.scalar(select(AuthoringExportVersion).where(
        AuthoringExportVersion.id == version_id, AuthoringExportVersion.draft_id == draft_id,
        AuthoringExportVersion.lane_set_id == lane_set_id,
    ))
    if version is None:
        raise AuthoringExportError("not_found")
    final = _archive_path(version.id)
    if version.state == "ready":
        try:
            verified = _verify_published_archive(final, version)
        except AuthoringExportError:
            _discard_unverified_archive(final)
            version.state, version.failure_code = "failed", "archive_verification_failed"
            version.state_generation += 1
            await db.commit()
            raise
        return _serialize(version, manifest_entry_count=verified[3])
    if version.state not in {"frozen", "failed"}:
        raise AuthoringExportError("stale_state")
    checkpoint_ids = [item["id"] for lane in version.frozen_source_json["lanes"] for item in lane["checkpoints"]]
    rows = list((await db.execute(select(AuthoringCheckpoint).where(AuthoringCheckpoint.id.in_(checkpoint_ids)))).scalars())
    by_id = {item.id: item for item in rows}
    checkpoints = []
    for lane in version.frozen_source_json["lanes"]:
        for source_checkpoint in lane["checkpoints"]:
            checkpoint = by_id.get(source_checkpoint["id"])
            if checkpoint is None or checkpoint.publish_state != "ready":
                raise AuthoringExportError("artifact_unsafe")
            checkpoints.append((lane, checkpoint))
    version.state, version.failure_code = "building", None
    version.state_generation += 1
    await db.commit()
    try:
        archive_sha256, archive_size, manifest_sha256, manifest_entry_count = await asyncio.wait_for(
            asyncio.to_thread(_build_archive_sync, version, checkpoints),
            timeout=settings.authoring_export_build_timeout_seconds,
        )
    except TimeoutError as error:
        _remove_owned_stage(_stage_path(version), version)
        version.state, version.failure_code = "failed", "archive_timeout"
        version.state_generation += 1
        await db.commit()
        raise AuthoringExportError("archive_timeout") from error
    except AuthoringExportError as error:
        version.state, version.failure_code = "failed", error.code
        version.state_generation += 1
        await db.commit()
        raise
    except Exception as error:
        # An unexpected failure must still leave a retryable version; a version stranded in
        # building answers every later attempt with stale_state until the process restarts.
        _remove_owned_stage(_stage_path(version), version)
        version.state, version.failure_code = "failed", "archive_build_failed"
        version.state_generation += 1
        await db.commit()
        logger.exception("export build failed for version %s", version.id)
        raise AuthoringExportError("archive_build_failed") from error
    version.state = "ready"
    version.archive_sha256, version.archive_size_bytes, version.manifest_sha256 = archive_sha256, archive_size, manifest_sha256
    version.download_name = f"author-kit-{version.id[:12]}.zip"
    version.ready_at = datetime.now(UTC)
    version.state_generation += 1
    await db.commit()
    return _serialize(version, manifest_entry_count=manifest_entry_count)


_BUILD_LOCKS: dict[str, asyncio.Lock] = {}


async def build_export(db: AsyncSession, draft_id: str, lane_set_id: str, version_id: str) -> dict:
    """Serialize same-version publication so concurrent callers adopt one final archive."""
    lock = _BUILD_LOCKS.setdefault(version_id, asyncio.Lock())
    async with lock:
        return await _build_export_locked(db, draft_id, lane_set_id, version_id)


async def resolve_export_download(db: AsyncSession, draft_id: str, lane_set_id: str, version_id: str) -> tuple[Path, str]:
    version = await db.scalar(select(AuthoringExportVersion).where(
        AuthoringExportVersion.id == version_id, AuthoringExportVersion.draft_id == draft_id,
        AuthoringExportVersion.lane_set_id == lane_set_id,
    ))
    if version is None:
        raise AuthoringExportError("not_found")
    if version.state != "ready" or not version.download_name:
        raise AuthoringExportError("handoff_not_ready")
    _verify_published_archive(_archive_path(version.id), version)
    return _archive_path(version.id), version.download_name


def _safe_handoff(version: AuthoringExportVersion) -> dict:
    source = version.frozen_source_json
    if (
        not isinstance(source, dict)
        or source.get("draft_id") != version.draft_id
        or source.get("lane_set_id") != version.lane_set_id
        or _hash(source) != version.source_fingerprint_sha256
    ):
        raise AuthoringExportError("stale_fingerprint")

    task = source.get("task")
    lanes = source.get("lanes")
    if not isinstance(task, dict) or not isinstance(lanes, list):
        raise AuthoringExportError("stale_fingerprint")

    rounds = []
    for round_item in task.get("rounds", []):
        if not isinstance(round_item, dict):
            raise AuthoringExportError("stale_fingerprint")
        scoring_points = round_item.get("scoring_points", [])
        if not isinstance(scoring_points, list):
            raise AuthoringExportError("stale_fingerprint")
        rounds.append({
            "position": round_item.get("position"),
            "prompt": round_item.get("prompt", ""),
            "scoring_point_count": len(scoring_points),
        })

    public_lanes = []
    for lane in lanes:
        if not isinstance(lane, dict):
            raise AuthoringExportError("stale_fingerprint")
        generation_parameters = lane.get("generation_parameters", {})
        if not isinstance(generation_parameters, dict):
            raise AuthoringExportError("stale_fingerprint")
        public_lanes.append({
            "ordinal": lane.get("ordinal"),
            "adapter_id": lane.get("adapter_id", ""),
            "adapter_version": lane.get("adapter_version", ""),
            "generation_parameters": generation_parameters,
        })

    return {
        "version_id": version.id,
        "source_fingerprint_sha256": version.source_fingerprint_sha256,
        "task": {
            "title": task.get("title", ""),
            "rounds": rounds,
        },
        "lanes": public_lanes,
    }


async def get_export_handoff(
    db: AsyncSession,
    draft_id: str,
    lane_set_id: str,
    version_id: str,
) -> dict:
    """Return an allowlisted, archive-reverified immutable version for New Eval."""
    version = await db.scalar(select(AuthoringExportVersion).where(
        AuthoringExportVersion.id == version_id,
        AuthoringExportVersion.draft_id == draft_id,
        AuthoringExportVersion.lane_set_id == lane_set_id,
    ))
    if version is None:
        raise AuthoringExportError("not_found")
    await resolve_export_download(db, draft_id, lane_set_id, version_id)
    return _safe_handoff(version)


async def get_plugin_handoff(
    db: AsyncSession,
    draft_id: str,
    lane_set_id: str,
    version_id: str,
) -> dict:
    handoff = await get_export_handoff(db, draft_id, lane_set_id, version_id)
    version = await db.get(AuthoringExportVersion, version_id)
    return {
        **handoff,
        "evaluation_contract": _normalized_evaluation_contract(version),
    }


def _normalized_evaluation_contract(version: AuthoringExportVersion) -> dict:
    source = version.frozen_source_json
    task = source["task"]
    rounds = task["rounds"]
    prompt_sections = []
    criteria = []
    for round_item in rounds:
        prompt_sections.append(
            f"Round {round_item['position']}:\n{round_item['prompt']}"
        )
        for point in round_item["scoring_points"]:
            description = " — ".join(
                value for value in (
                    point.get("operation", ""),
                    point.get("expected_result", ""),
                ) if value
            )
            criteria.append({
                "id": point.get("id") or point.get("point_id", ""),
                "description": description,
                "check_type": point.get("category", ""),
                "verification_hint": point.get("operation", ""),
            })
    return {
        "display_title": task.get("title") or f"Authoring export {version.id}",
        "prompt": "\n\n".join(prompt_sections),
        "criteria": criteria,
    }


async def resolve_export_evaluation_contract(
    db: AsyncSession,
    version_id: str,
) -> tuple[AuthoringExportVersion, dict]:
    """Reverify a ready version and derive the evaluation contract from frozen source only."""
    version = await db.get(AuthoringExportVersion, version_id)
    if version is None:
        raise AuthoringExportError("not_found")
    await resolve_export_download(db, version.draft_id, version.lane_set_id, version.id)
    _safe_handoff(version)
    return version, _normalized_evaluation_contract(version)


async def recover_export_publications(session_factory) -> None:
    """Adopt only a reverified final archive and discard only marker-owned stages."""
    async with session_factory() as db:
        versions = list((await db.execute(select(AuthoringExportVersion))).scalars())
        for version in versions:
            final, stage = _archive_path(version.id), _stage_path(version)
            if version.state == "ready":
                try:
                    _verify_published_archive(final, version)
                except AuthoringExportError:
                    _discard_unverified_archive(final)
                    version.state, version.failure_code = "failed", "archive_verification_failed"
                    version.state_generation += 1
                continue
            if version.state != "building":
                continue
            if final.is_file():
                try:
                    archive_sha256, archive_size, manifest_sha256, _ = _verify_archive(final, version)
                except AuthoringExportError:
                    _discard_unverified_archive(final)
                    version.state, version.failure_code = "failed", "archive_verification_failed"
                    version.state_generation += 1
                else:
                    version.state, version.failure_code = "ready", None
                    version.archive_sha256, version.archive_size_bytes = archive_sha256, archive_size
                    version.manifest_sha256 = manifest_sha256
                    version.download_name = f"author-kit-{version.id[:12]}.zip"
                    version.ready_at = datetime.now(UTC)
                    version.state_generation += 1
            elif _owned_stage(stage, version):
                _remove_owned_stage(stage, version)
                version.state, version.failure_code = "frozen", "archive_interrupted"
                version.state_generation += 1
        await db.commit()

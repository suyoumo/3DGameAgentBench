"""Immutable authoring-only export source preflight and freeze operations."""

import hashlib
import json

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import (
    AuthoringCheckpoint,
    AuthoringExportEvent,
    AuthoringExportVersion,
    AuthoringLaneSet,
    AuthoringManualReviewCell,
)


class AuthoringExportError(ValueError):
    def __init__(self, code: str, issues: list[dict] | None = None):
        self.code = code
        self.issues = issues or []
        super().__init__(code)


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


def _serialize(version: AuthoringExportVersion) -> dict:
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
                review_heads.append({"cell_id": cell.id, "generation": cell.generation, "verdict": revision.verdict, "note": revision.note, "reviewer": revision.reviewer_display_name})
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
                        review_heads.append({"cell_id": cell.id, "generation": cell.generation, "verdict": revision.verdict, "note": revision.note, "reviewer": revision.reviewer_display_name})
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

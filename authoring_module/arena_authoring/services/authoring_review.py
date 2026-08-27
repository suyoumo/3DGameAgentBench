"""Manual authoring-review cells kept separate from evaluator scoring records."""

import hashlib
import json
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from arena_authoring.models import (
    AuthoringLane,
    AuthoringLaneSet,
    AuthoringManualReviewCell,
    AuthoringManualReviewRevision,
)
from arena_authoring.schemas import AuthoringManualVerdictWriteRequest, AuthoringReviewReadQuery
from arena_authoring.services import authoring_execution


class AuthoringReviewError(ValueError):
    def __init__(self, code: str, current: dict | None = None, recovery_actions: list[str] | None = None):
        self.code = code
        self.current = current
        self.recovery_actions = recovery_actions
        super().__init__(code)


def _scoring_point_content_sha256(point: dict) -> str:
    payload = {
        "point_id": point["point_id"],
        "category": point["category"],
        "operation": point["operation"],
        "expected_result": point["expected_result"],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _review_round(snapshot: dict, round_position: int) -> dict:
    for index, round_item in enumerate(snapshot.get("rounds", []), start=1):
        if round_item.get("position", index - 1) + 1 == round_position:
            return round_item
    raise AuthoringReviewError("round_not_found")


def _round_position(round_item: dict, fallback: int) -> int:
    return round_item.get("position", fallback - 1) + 1


def _final_round_position(snapshot: dict) -> int:
    rounds = snapshot.get("rounds", [])
    if not rounds:
        raise AuthoringReviewError("round_not_found")
    return max(_round_position(item, index) for index, item in enumerate(rounds, start=1))


def _serialize_review_revision(revision: AuthoringManualReviewRevision) -> dict:
    return {
        "id": revision.id,
        "generation": revision.generation,
        "reviewer_display_name": revision.reviewer_display_name,
        "verdict": revision.verdict,
        "note": revision.note,
        "server_recorded_at": revision.server_recorded_at if revision.server_recorded_at.tzinfo else revision.server_recorded_at.replace(tzinfo=timezone.utc),
    }


def _serialize_review_cell(cell: AuthoringManualReviewCell, lane: AuthoringLane) -> dict:
    history = [_serialize_review_revision(item) for item in sorted(cell.revisions, key=lambda item: item.generation, reverse=True)]
    return {
        "id": cell.id,
        "generation": cell.generation,
        "draft_id": cell.draft_id,
        "lane_set_id": cell.lane_set_id,
        "frozen_revision": cell.frozen_revision,
        "lane_id": cell.lane_id,
        "lane_ordinal": lane.ordinal,
        "original_round_id": cell.original_round_id,
        "original_round_position": cell.original_round_position,
        "checkpoint_id": cell.checkpoint_id,
        "manifest_sha256": cell.manifest_sha256,
        "artifact_sha256": cell.artifact_sha256,
        "scoring_point_id": cell.scoring_point_id,
        "scoring_point_content_sha256": cell.scoring_point_content_sha256,
        "review_scope": cell.review_scope,
        "adapter_id": lane.adapter_id,
        "adapter_version": lane.adapter_version,
        "evidence": _empty_evidence_projection(),
        "latest_revision": history[0],
        "history": history,
    }


def _empty_cell_projection(
    lane_set: AuthoringLaneSet,
    lane: AuthoringLane,
    checkpoint: dict,
    round_item: dict,
    point: dict,
    review_scope: str = "original_round",
) -> dict:
    return {
        "id": None, "generation": 0, "draft_id": lane_set.draft_id, "lane_set_id": lane_set.id,
        "frozen_revision": lane_set.draft_revision, "lane_id": lane.id, "lane_ordinal": lane.ordinal,
        "original_round_id": round_item["id"], "original_round_position": _round_position(round_item, checkpoint["round_position"]),
        "checkpoint_id": checkpoint["id"], "manifest_sha256": checkpoint["manifest_sha256"],
        "artifact_sha256": checkpoint["artifact_sha256"], "scoring_point_id": point["id"],
        "scoring_point_content_sha256": _scoring_point_content_sha256(point), "review_scope": review_scope,
        "adapter_id": lane.adapter_id, "adapter_version": lane.adapter_version,
        "evidence": _empty_evidence_projection(), "latest_revision": None, "history": [],
    }


def _empty_evidence_projection() -> dict:
    """Expose no automated evidence until an exact authoring artifact hash join exists."""

    return {
        "source": "automated_evidence",
        "status": "暂无已关联证据",
        "items": [],
    }


async def _after_manual_review_claim() -> None:
    """Test seam for proving that a claimed generation rolls back with its revision."""


def _review_cell_identity(
    draft_id: str,
    lane_set_id: str,
    frozen_revision: int,
    lane_id: str,
    original_round_id: str,
    checkpoint_id: str,
    artifact_sha256: str,
    scoring_point_id: str,
    scoring_point_content_sha256: str,
    review_scope: str,
) -> tuple:
    return (
        AuthoringManualReviewCell.draft_id == draft_id,
        AuthoringManualReviewCell.lane_set_id == lane_set_id,
        AuthoringManualReviewCell.frozen_revision == frozen_revision,
        AuthoringManualReviewCell.lane_id == lane_id,
        AuthoringManualReviewCell.original_round_id == original_round_id,
        AuthoringManualReviewCell.checkpoint_id == checkpoint_id,
        AuthoringManualReviewCell.artifact_sha256 == artifact_sha256,
        AuthoringManualReviewCell.scoring_point_id == scoring_point_id,
        AuthoringManualReviewCell.scoring_point_content_sha256 == scoring_point_content_sha256,
        AuthoringManualReviewCell.review_scope == review_scope,
    )


async def _read_review_cell(db: AsyncSession, identity: tuple) -> AuthoringManualReviewCell | None:
    result = await db.execute(
        select(AuthoringManualReviewCell)
        .where(*identity)
        .options(selectinload(AuthoringManualReviewCell.revisions))
    )
    return result.unique().scalar_one_or_none()


async def _resolve_review_target(
    db: AsyncSession,
    draft_id: str,
    lane_set_id: str,
    lane_id: str,
    round_position: int,
    checkpoint_id: str,
    scoring_point_id: str,
    review_scope: str,
) -> tuple[AuthoringLaneSet, AuthoringLane, dict, dict]:
    if review_scope not in {"original_round", "final_regression"}:
        raise AuthoringReviewError("invalid_review_scope")
    execution = await authoring_execution.get_execution_projection(db, draft_id, lane_set_id)
    lane_projection = next((item for item in execution["lanes"] if item["lane_id"] == lane_id), None)
    checkpoint_projection = next(
        (item for item in (lane_projection or {}).get("checkpoints", []) if item["id"] == checkpoint_id and item["round_position"] == round_position and item.get("preview_url")),
        None,
    )
    if checkpoint_projection is None:
        raise AuthoringReviewError("checkpoint_not_ready")
    result = await db.execute(
        select(AuthoringLaneSet)
        .where(AuthoringLaneSet.id == lane_set_id, AuthoringLaneSet.draft_id == draft_id)
        .options(selectinload(AuthoringLaneSet.lanes))
    )
    lane_set = result.unique().scalar_one_or_none()
    lane = next((item for item in (lane_set.lanes if lane_set else []) if item.id == lane_id), None)
    if lane_set is None or lane is None:
        raise AuthoringReviewError("not_found")
    selected_round = _review_round(lane_set.frozen_snapshot_json, round_position)
    if review_scope == "final_regression":
        if round_position != _final_round_position(lane_set.frozen_snapshot_json):
            raise AuthoringReviewError("invalid_review_scope")
        prior_rounds = [
            item for index, item in enumerate(lane_set.frozen_snapshot_json.get("rounds", []), start=1)
            if _round_position(item, index) < round_position
        ]
        round_item = next(
            (item for item in prior_rounds if any(point.get("id") == scoring_point_id for point in item.get("scoring_points", []))),
            None,
        )
        if round_item is None:
            raise AuthoringReviewError("scoring_point_not_found")
    else:
        round_item = selected_round
    point = next((item for item in round_item.get("scoring_points", []) if item.get("id") == scoring_point_id), None)
    if point is None:
        raise AuthoringReviewError("scoring_point_not_found")
    return lane_set, lane, round_item, {**checkpoint_projection, "point": point}


async def save_manual_verdict(
    db: AsyncSession,
    draft_id: str,
    lane_set_id: str,
    lane_id: str,
    round_position: int,
    checkpoint_id: str,
    scoring_point_id: str,
    review_scope: str,
    payload: AuthoringManualVerdictWriteRequest,
) -> dict:
    reviewer = payload.reviewer_display_name.strip()
    if not 1 <= len(reviewer) <= 120 or len(payload.note) > 2000:
        raise AuthoringReviewError("invalid_manual_verdict")
    lane_set, lane, round_item, target = await _resolve_review_target(
        db, draft_id, lane_set_id, lane_id, round_position, checkpoint_id, scoring_point_id, review_scope,
    )
    point = target["point"]
    content_sha256 = _scoring_point_content_sha256(point)
    frozen_revision = lane_set.draft_revision
    identity = _review_cell_identity(
        draft_id, lane_set_id, frozen_revision, lane_id, round_item["id"], checkpoint_id,
        target["artifact_sha256"], scoring_point_id, content_sha256, review_scope,
    )
    cell_id = str(uuid4())
    await db.rollback()
    async with db.begin():
        insert_result = await db.execute(
            sqlite_insert(AuthoringManualReviewCell)
            .values(
                id=cell_id,
                draft_id=draft_id,
                lane_set_id=lane_set_id,
                frozen_revision=frozen_revision,
                lane_id=lane_id,
                original_round_id=round_item["id"],
                original_round_position=_round_position(round_item, round_position),
                checkpoint_id=checkpoint_id,
                manifest_sha256=target["manifest_sha256"],
                artifact_sha256=target["artifact_sha256"],
                scoring_point_id=scoring_point_id,
                scoring_point_content_sha256=content_sha256,
                review_scope=review_scope,
                generation=0,
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            )
            .on_conflict_do_nothing(index_elements=[
                "draft_id", "lane_set_id", "frozen_revision", "lane_id", "original_round_id",
                "checkpoint_id", "artifact_sha256", "scoring_point_id", "scoring_point_content_sha256", "review_scope",
            ])
        )
        if insert_result.rowcount == 0:
            cell_id = await db.scalar(select(AuthoringManualReviewCell.id).where(*identity))
        claim = await db.execute(
            update(AuthoringManualReviewCell)
            .where(AuthoringManualReviewCell.id == cell_id, AuthoringManualReviewCell.generation == payload.expected_generation)
            .values(generation=AuthoringManualReviewCell.generation + 1, updated_at=datetime.now(timezone.utc))
        )
        if claim.rowcount == 0:
            current = await _read_review_cell(db, identity)
            current_lane = await db.get(AuthoringLane, lane_id)
            raise AuthoringReviewError(
                "stale_generation",
                _serialize_review_cell(current, current_lane) if current and current_lane else None,
            )
        await _after_manual_review_claim()
        db.add(AuthoringManualReviewRevision(
            cell_id=cell_id,
            generation=payload.expected_generation + 1,
            reviewer_display_name=reviewer,
            verdict=payload.verdict,
            note=payload.note,
        ))
        await db.flush()
    cell = await _read_review_cell(db, identity)
    saved_lane = await db.get(AuthoringLane, lane_id)
    if cell is None or saved_lane is None:
        raise AuthoringReviewError("not_found")
    return _serialize_review_cell(cell, saved_lane)


async def get_review_projection(
    db: AsyncSession,
    draft_id: str,
    lane_set_id: str,
    query: AuthoringReviewReadQuery | None = None,
) -> dict:
    query = query or AuthoringReviewReadQuery()
    return await _get_review_projection(
        db,
        draft_id,
        lane_set_id,
        query.lane_id,
        query.round_position,
        query.checkpoint_id,
    )


def _ready_checkpoint_index(execution: dict) -> dict[str, dict[int, dict]]:
    """Index only execution-verified, server-issued checkpoint projections."""

    return {
        lane["lane_id"]: {
            checkpoint["round_position"]: checkpoint
            for checkpoint in lane["checkpoints"]
            if checkpoint.get("preview_url")
        }
        for lane in execution["lanes"]
    }


def _blocking_cell(lane: AuthoringLane, review_scope: str) -> dict:
    return {
        "lane_id": lane.id,
        "lane_ordinal": lane.ordinal,
        "review_scope": review_scope,
        "writable": False,
        "blocking": {
            "code": "checkpoint_not_ready",
            "recovery_actions": ["refresh", "return_to_execution"],
        },
        "cell": None,
    }


def _point_projection(round_item: dict, round_position: int, point: dict) -> dict:
    return {
        "id": point["id"],
        "point_id": point["point_id"],
        "category": point["category"],
        "operation": point["operation"],
        "expected_result": point["expected_result"],
        "content_sha256": _scoring_point_content_sha256(point),
        "original_round_id": round_item["id"],
        "original_round_position": round_position,
    }


async def _project_original_round_rows(
    db: AsyncSession,
    lane_set: AuthoringLaneSet,
    lanes: list[AuthoringLane],
    ready_checkpoints: dict[str, dict[int, dict]],
    cells_by_identity: dict[tuple[str, str, str, str], AuthoringManualReviewCell],
    round_position: int,
) -> list[dict]:
    round_item = _review_round(lane_set.frozen_snapshot_json, round_position)
    rows = []
    for point in round_item.get("scoring_points", []):
        cells = []
        for lane in lanes:
            checkpoint = ready_checkpoints.get(lane.id, {}).get(round_position)
            if checkpoint is None:
                cells.append(_blocking_cell(lane, "original_round"))
                continue
            persisted = cells_by_identity.get((lane.id, checkpoint["id"], point["id"], "original_round"))
            review_cell = _serialize_review_cell(persisted, lane) if persisted else _empty_cell_projection(
                lane_set, lane, checkpoint, round_item, point,
            )
            cells.append({
                "lane_id": lane.id,
                "lane_ordinal": lane.ordinal,
                "checkpoint_id": checkpoint["id"],
                "manifest_sha256": checkpoint["manifest_sha256"],
                "artifact_sha256": checkpoint["artifact_sha256"],
                "review_scope": "original_round",
                "writable": True,
                "blocking": None,
                "cell": review_cell,
            })
        rows.append({"point": _point_projection(round_item, round_position, point), "cells": cells})
    return rows


async def _project_final_regression_rows(
    lane_set: AuthoringLaneSet,
    lanes: list[AuthoringLane],
    ready_checkpoints: dict[str, dict[int, dict]],
    cells_by_identity: dict[tuple[str, str, str, str], AuthoringManualReviewCell],
    final_round_position: int,
) -> list[dict]:
    rows = []
    for index, round_item in enumerate(lane_set.frozen_snapshot_json.get("rounds", []), start=1):
        original_position = _round_position(round_item, index)
        if original_position >= final_round_position:
            continue
        for point in round_item.get("scoring_points", []):
            cells = []
            for lane in lanes:
                checkpoint = ready_checkpoints.get(lane.id, {}).get(final_round_position)
                if checkpoint is None:
                    cells.append(_blocking_cell(lane, "final_regression"))
                    continue
                persisted = cells_by_identity.get((lane.id, checkpoint["id"], point["id"], "final_regression"))
                review_cell = _serialize_review_cell(persisted, lane) if persisted else _empty_cell_projection(
                    lane_set, lane, checkpoint, round_item, point, "final_regression",
                )
                cells.append({
                    "lane_id": lane.id,
                    "lane_ordinal": lane.ordinal,
                    "checkpoint_id": checkpoint["id"],
                    "manifest_sha256": checkpoint["manifest_sha256"],
                    "artifact_sha256": checkpoint["artifact_sha256"],
                    "review_scope": "final_regression",
                    "writable": True,
                    "blocking": None,
                    "cell": review_cell,
                })
            rows.append({"point": _point_projection(round_item, original_position, point), "cells": cells})
    return rows


async def _get_review_projection(
    db: AsyncSession,
    draft_id: str,
    lane_set_id: str,
    lane_id: str | None = None,
    round_position: int | None = None,
    checkpoint_id: str | None = None,
) -> dict:
    execution = await authoring_execution.get_execution_projection(db, draft_id, lane_set_id)
    result = await db.execute(
        select(AuthoringLaneSet)
        .where(AuthoringLaneSet.id == lane_set_id, AuthoringLaneSet.draft_id == draft_id)
        .options(selectinload(AuthoringLaneSet.lanes))
    )
    lane_set = result.unique().scalar_one_or_none()
    if lane_set is None:
        raise AuthoringReviewError("not_found")
    cells_result = await db.execute(
        select(AuthoringManualReviewCell)
        .where(AuthoringManualReviewCell.lane_set_id == lane_set_id)
        .options(selectinload(AuthoringManualReviewCell.revisions))
    )
    cells_by_identity: dict[tuple[str, str, str, str], AuthoringManualReviewCell] = {}
    for cell in cells_result.unique().scalars():
        cells_by_identity[(cell.lane_id, cell.checkpoint_id, cell.scoring_point_id, cell.review_scope)] = cell
    lanes = sorted(lane_set.lanes, key=lambda item: item.ordinal)
    if lane_id is not None and round_position is not None and checkpoint_id is not None:
        selected_lane = next((lane for lane in lanes if lane.id == lane_id), None)
        ready_checkpoints = _ready_checkpoint_index(execution)
        selected_checkpoint = ready_checkpoints.get(lane_id, {}).get(round_position)
        if selected_lane is None or selected_checkpoint is None or selected_checkpoint["id"] != checkpoint_id:
            raise AuthoringReviewError(
                "checkpoint_not_ready",
                recovery_actions=["refresh", "return_to_execution"],
            )
        _review_round(lane_set.frozen_snapshot_json, round_position)
        selected_execution = next(item for item in execution["lanes"] if item["lane_id"] == lane_id)
        selected_lanes = [selected_lane]
        return {
            "draft_id": draft_id,
            "lane_set_id": lane_set_id,
            "draft_revision": lane_set.draft_revision,
            "lanes": [
                {"id": lane.id, "ordinal": lane.ordinal, "adapter_id": lane.adapter_id, "adapter_version": lane.adapter_version, "cells": []}
                for lane in selected_lanes
            ],
            "active_key": {
                "draft_id": draft_id,
                "lane_set_id": lane_set_id,
                "frozen_revision": lane_set.draft_revision,
                "lane_id": lane_id,
                "round_position": round_position,
                "checkpoint_id": checkpoint_id,
                "artifact_sha256": selected_checkpoint["artifact_sha256"],
                "entry_path": selected_checkpoint["entry_path"],
                "generation": selected_execution["state_generation"] or 0,
            },
            "selected_preview_url": selected_checkpoint["preview_url"],
            "ordinary_rows": await _project_original_round_rows(
                db, lane_set, selected_lanes, ready_checkpoints, cells_by_identity, round_position,
            ),
            "final_regression_rows": await _project_final_regression_rows(
                lane_set,
                selected_lanes,
                ready_checkpoints,
                cells_by_identity,
                round_position,
            ) if round_position == _final_round_position(lane_set.frozen_snapshot_json) else [],
        }
    legacy_lanes = []
    for lane in lanes:
        lane_execution = next((item for item in execution["lanes"] if item["lane_id"] == lane.id), {"checkpoints": []})
        cells = []
        for checkpoint in lane_execution["checkpoints"]:
            if not checkpoint.get("preview_url"):
                continue
            round_item = _review_round(lane_set.frozen_snapshot_json, checkpoint["round_position"])
            for point in round_item.get("scoring_points", []):
                cell = cells_by_identity.get((lane.id, checkpoint["id"], point["id"], "original_round"))
                cells.append(_serialize_review_cell(cell, lane) if cell else _empty_cell_projection(lane_set, lane, checkpoint, round_item, point))
        legacy_lanes.append({
            "id": lane.id,
            "ordinal": lane.ordinal,
            "adapter_id": lane.adapter_id,
            "adapter_version": lane.adapter_version,
            "cells": cells,
        })
    return {"draft_id": draft_id, "lane_set_id": lane_set_id, "draft_revision": lane_set.draft_revision, "lanes": legacy_lanes}

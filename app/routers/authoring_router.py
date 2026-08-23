import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from sse_starlette.sse import EventSourceResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.schemas import (
    DraftDocumentPayload,
    DraftRevisionPayload,
    DraftHistoryEventResponse,
    DraftHistoryPageResponse,
    DraftIssueResponse,
    DraftSnapshotPayload,
    DraftSnapshotResponse,
    DraftSummaryResponse,
    DuplicateDraftRequest,
    AuthoringImportRequest,
    AuthoringImportResponse,
    AuthoringAdapterDiscoveryResponse,
    AuthoringLaneSetResponse,
    AuthoringLaneSetupRequest,
    AuthoringExecutionResponse,
    AuthoringWorkspaceOpenResponse,
    AuthoringStartAttemptRequest,
    AuthoringAttemptCommandRequest,
    AuthoringResumeLaneRequest,
    AuthoringRebuildRoundRequest,
    AuthoringExecutionEventsQuery,
    AuthoringExecutionReadQuery,
    AuthoringManualReviewCellResponse,
    AuthoringManualVerdictWriteRequest,
    AuthoringReviewProjectionResponse,
    AuthoringReviewReadQuery,
    AuthoringExportCandidatesResponse,
    AuthoringExportFreezeRequest,
    AuthoringExportPreflightRequest,
    AuthoringExportPreflightResponse,
    AuthoringExportVersionResponse,
)
from app.services import authoring_execution, authoring_exports, authoring_imports, authoring_lanes, authoring_review, task_authoring


router = APIRouter(prefix="/api/drafts", tags=["drafts"])


def _lane_error(error: authoring_lanes.LaneSetupError) -> HTTPException:
    statuses = {"draft_not_found": 404, "stale_revision": 409}
    return HTTPException(status_code=statuses.get(error.code, 400), detail={"code": error.code})


def _execution_error(error: authoring_execution.AuthoringExecutionError) -> HTTPException:
    statuses = {"not_found": 404, "stale_revision": 409, "stale_state": 409, "workspace_unavailable": 409, "workspace_open_failed": 500, "adapter_unavailable": 503}
    return HTTPException(status_code=statuses.get(error.code, 422), detail={"code": error.code})


def _review_error(error: authoring_review.AuthoringReviewError) -> HTTPException:
    statuses = {"not_found": 404, "checkpoint_not_ready": 409, "stale_generation": 409}
    detail = {"code": error.code}
    if error.current is not None:
        detail["current"] = error.current
    if error.recovery_actions is not None:
        detail["recovery_actions"] = error.recovery_actions
    return HTTPException(status_code=statuses.get(error.code, 422), detail=detail)


def _export_error(error: authoring_exports.AuthoringExportError) -> HTTPException:
    statuses = {"not_found": 404, "stale_fingerprint": 409, "stale_state": 409, "handoff_not_ready": 409}
    detail = {"code": error.code}
    if error.issues:
        detail["issues"] = error.issues
    return HTTPException(status_code=statuses.get(error.code, 422), detail=detail)


def _import_error(error: authoring_imports.AuthoringImportError) -> HTTPException:
    statuses = {
        "draft_not_found": 404,
        "stale_revision": 409,
        "adapter_unavailable": 503,
        "workspace_unavailable": 503,
        "process_failed": 502,
        "timed_out": 504,
    }
    return HTTPException(status_code=statuses.get(error.code, 422), detail={"code": error.code})


@router.get("/{draft_id}/adapters", response_model=AuthoringAdapterDiscoveryResponse)
async def list_authoring_adapters(
    draft_id: str,
    revision: int = Query(ge=1),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await authoring_lanes.list_authoring_adapter_statuses(db, draft_id, revision)
    except authoring_lanes.LaneSetupError as error:
        raise _lane_error(error) from error


@router.post("/{draft_id}/lane-sets", response_model=AuthoringLaneSetResponse, status_code=status.HTTP_201_CREATED)
async def initialize_authoring_lane_set(
    draft_id: str,
    payload: AuthoringLaneSetupRequest,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await authoring_lanes.initialize_lane_set(db, draft_id, payload)
    except authoring_lanes.LaneSetupError as error:
        raise _lane_error(error) from error


@router.get("/{draft_id}/lane-sets", response_model=AuthoringLaneSetResponse)
async def get_current_authoring_lane_set(
    draft_id: str,
    revision: int,
    db: AsyncSession = Depends(get_db),
):
    lane_set = await authoring_lanes.get_current_lane_set(db, draft_id, revision)
    if lane_set is None:
        raise HTTPException(status_code=404, detail="Lane set not found")
    return lane_set


@router.get("/{draft_id}/lane-sets/{lane_set_id}", response_model=AuthoringLaneSetResponse)
async def get_authoring_lane_set(
    draft_id: str,
    lane_set_id: str,
    db: AsyncSession = Depends(get_db),
):
    lane_set = await authoring_lanes.get_lane_set(db, draft_id, lane_set_id)
    if lane_set is None:
        raise HTTPException(status_code=404, detail="Lane set not found")
    return lane_set


@router.get("/{draft_id}/lane-sets/{lane_set_id}/execution", response_model=AuthoringExecutionResponse)
async def get_authoring_execution(draft_id: str, lane_set_id: str, request: Request, db: AsyncSession = Depends(get_db)):
    try:
        AuthoringExecutionReadQuery.model_validate(dict(request.query_params))
    except ValidationError as error:
        raise HTTPException(status_code=422, detail=error.errors()) from error
    try:
        return await authoring_execution.get_execution_projection(db, draft_id, lane_set_id)
    except authoring_execution.AuthoringExecutionError as error:
        raise _execution_error(error) from error


@router.post("/{draft_id}/lane-sets/{lane_set_id}/lanes/{lane_id}/workspace/open", response_model=AuthoringWorkspaceOpenResponse)
async def open_authoring_lane_workspace(
    draft_id: str,
    lane_set_id: str,
    lane_id: str,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await authoring_execution.open_lane_workspace(db, draft_id, lane_set_id, lane_id)
    except authoring_execution.AuthoringExecutionError as error:
        raise _execution_error(error) from error


@router.get("/{draft_id}/lane-sets/{lane_set_id}/export/candidates", response_model=AuthoringExportCandidatesResponse)
async def list_authoring_export_candidates(
    draft_id: str,
    lane_set_id: str,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await authoring_exports.export_candidates(db, draft_id, lane_set_id)
    except authoring_exports.AuthoringExportError as error:
        raise _export_error(error) from error


@router.post("/{draft_id}/lane-sets/{lane_set_id}/export/preflight", response_model=AuthoringExportPreflightResponse)
async def preflight_authoring_export(
    draft_id: str,
    lane_set_id: str,
    payload: AuthoringExportPreflightRequest,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await authoring_exports.preflight_export(db, draft_id, lane_set_id, payload.selected_lane_ids)
    except authoring_exports.AuthoringExportError as error:
        raise _export_error(error) from error


@router.post("/{draft_id}/lane-sets/{lane_set_id}/export/freeze", response_model=AuthoringExportVersionResponse, status_code=status.HTTP_201_CREATED)
async def freeze_authoring_export(
    draft_id: str,
    lane_set_id: str,
    payload: AuthoringExportFreezeRequest,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await authoring_exports.freeze_export(
            db, draft_id, lane_set_id, payload.selected_lane_ids, payload.expected_source_fingerprint,
        )
    except authoring_exports.AuthoringExportError as error:
        raise _export_error(error) from error


@router.get("/{draft_id}/lane-sets/{lane_set_id}/export/{version_id}", response_model=AuthoringExportVersionResponse)
async def get_authoring_export(
    draft_id: str,
    lane_set_id: str,
    version_id: str,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await authoring_exports.get_export_version(db, draft_id, lane_set_id, version_id)
    except authoring_exports.AuthoringExportError as error:
        raise _export_error(error) from error


@router.post("/{draft_id}/lane-sets/{lane_set_id}/export/{version_id}/build")
async def build_authoring_export(draft_id: str, lane_set_id: str, version_id: str, db: AsyncSession = Depends(get_db)):
    try:
        return await authoring_exports.build_export(db, draft_id, lane_set_id, version_id)
    except authoring_exports.AuthoringExportError as error:
        raise _export_error(error) from error


@router.get("/{draft_id}/lane-sets/{lane_set_id}/export/{version_id}/download")
async def download_authoring_export(draft_id: str, lane_set_id: str, version_id: str, db: AsyncSession = Depends(get_db)):
    try:
        path, download_name = await authoring_exports.resolve_export_download(db, draft_id, lane_set_id, version_id)
        return FileResponse(path, media_type="application/zip", filename=download_name)
    except authoring_exports.AuthoringExportError as error:
        raise _export_error(error) from error


@router.get("/{draft_id}/lane-sets/{lane_set_id}/review", response_model=AuthoringReviewProjectionResponse)
async def get_authoring_review(draft_id: str, lane_set_id: str, request: Request, db: AsyncSession = Depends(get_db)):
    try:
        query = AuthoringReviewReadQuery.model_validate(dict(request.query_params))
        return await authoring_review.get_review_projection(db, draft_id, lane_set_id, query)
    except ValidationError as error:
        raise HTTPException(status_code=422, detail=error.errors()) from error
    except authoring_review.AuthoringReviewError as error:
        raise _review_error(error) from error


@router.post(
    "/{draft_id}/lane-sets/{lane_set_id}/review/cells/{lane_id}/{round_position}/{checkpoint_id}/{scoring_point_id}/{review_scope}",
    response_model=AuthoringManualReviewCellResponse,
    status_code=status.HTTP_201_CREATED,
)
async def save_authoring_manual_verdict(
    draft_id: str,
    lane_set_id: str,
    lane_id: str,
    round_position: int,
    checkpoint_id: str,
    scoring_point_id: str,
    review_scope: Literal["original_round", "final_regression"],
    payload: AuthoringManualVerdictWriteRequest,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await authoring_review.save_manual_verdict(
            db, draft_id, lane_set_id, lane_id, round_position, checkpoint_id, scoring_point_id, review_scope, payload,
        )
    except authoring_review.AuthoringReviewError as error:
        raise _review_error(error) from error


@router.get("/{draft_id}/lane-sets/{lane_set_id}/execution/events")
async def authoring_execution_events(draft_id: str, lane_set_id: str, request: Request, db: AsyncSession = Depends(get_db)):
    try:
        query = AuthoringExecutionEventsQuery.model_validate(dict(request.query_params))
    except ValidationError as error:
        raise HTTPException(status_code=422, detail=error.errors()) from error
    projection = await authoring_execution.get_execution_projection(db, draft_id, lane_set_id)
    payload = {"event": "refresh", "data": json.dumps({"draft_id": projection["draft_id"], "draft_revision": projection["draft_revision"], "lane_set_id": projection["lane_set_id"], "after_event_sequence": query.after_event_sequence, "state_generation": max((lane["state_generation"] for lane in projection["lanes"]), default=0)})}
    async def stream():
        yield payload
    return EventSourceResponse(stream())


@router.post("/{draft_id}/lane-sets/{lane_set_id}/lanes/{lane_id}/rounds/{round_position}/attempts", status_code=status.HTTP_202_ACCEPTED)
async def start_authoring_attempt(draft_id: str, lane_set_id: str, lane_id: str, round_position: int, payload: AuthoringStartAttemptRequest, db: AsyncSession = Depends(get_db)):
    try:
        return await authoring_execution.start_round_attempt(db, draft_id, lane_set_id, lane_id, round_position, payload.expected_draft_revision, payload.expected_state_generation)
    except authoring_execution.AuthoringExecutionError as error:
        raise _execution_error(error) from error


@router.post("/{draft_id}/lane-sets/{lane_set_id}/attempts/{attempt_id}/cancel", status_code=status.HTTP_202_ACCEPTED)
async def cancel_authoring_attempt(draft_id: str, lane_set_id: str, attempt_id: str, payload: AuthoringAttemptCommandRequest, db: AsyncSession = Depends(get_db)):
    try:
        return await authoring_execution.cancel_attempt(db, draft_id, lane_set_id, attempt_id, payload.expected_draft_revision, payload.expected_state_generation)
    except authoring_execution.AuthoringExecutionError as error:
        raise _execution_error(error) from error


@router.post("/{draft_id}/lane-sets/{lane_set_id}/attempts/{attempt_id}/retry", status_code=status.HTTP_202_ACCEPTED)
async def retry_authoring_attempt(draft_id: str, lane_set_id: str, attempt_id: str, payload: AuthoringAttemptCommandRequest, db: AsyncSession = Depends(get_db)):
    try:
        return await authoring_execution.retry_attempt(db, draft_id, lane_set_id, attempt_id, payload.expected_draft_revision, payload.expected_state_generation)
    except authoring_execution.AuthoringExecutionError as error:
        raise _execution_error(error) from error


@router.post("/{draft_id}/lane-sets/{lane_set_id}/lanes/{lane_id}/resume", status_code=status.HTTP_202_ACCEPTED)
async def resume_authoring_lane(draft_id: str, lane_set_id: str, lane_id: str, payload: AuthoringResumeLaneRequest, db: AsyncSession = Depends(get_db)):
    try:
        return await authoring_execution.resume_lane(db, draft_id, lane_set_id, lane_id, payload.expected_draft_revision, payload.expected_state_generation)
    except authoring_execution.AuthoringExecutionError as error:
        raise _execution_error(error) from error


@router.post("/{draft_id}/lane-sets/{lane_set_id}/lanes/{lane_id}/rounds/{round_position}/rebuild", status_code=status.HTTP_202_ACCEPTED)
async def rebuild_authoring_round(draft_id: str, lane_set_id: str, lane_id: str, round_position: int, payload: AuthoringRebuildRoundRequest, db: AsyncSession = Depends(get_db)):
    try:
        return await authoring_execution.rebuild_round(
            db, draft_id, lane_set_id, lane_id, round_position,
            payload.predecessor_checkpoint_id,
            payload.expected_draft_revision, payload.expected_state_generation,
        )
    except authoring_execution.AuthoringExecutionError as error:
        raise _execution_error(error) from error


@router.post("/{draft_id}/import-preview", response_model=AuthoringImportResponse)
async def import_authoring_document(
    draft_id: str,
    payload: AuthoringImportRequest,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await authoring_imports.import_preview(db, draft_id, payload)
    except authoring_imports.AuthoringImportError as error:
        raise _import_error(error) from error


@router.post("/validate", response_model=list[DraftIssueResponse])
async def validate_draft(payload: DraftDocumentPayload):
    return task_authoring.validate_draft_snapshot(payload)


@router.post("", response_model=DraftSnapshotResponse, status_code=status.HTTP_201_CREATED)
async def create_draft(db: AsyncSession = Depends(get_db)):
    return await task_authoring.create_draft(db)


@router.get("", response_model=list[DraftSummaryResponse])
async def list_drafts(db: AsyncSession = Depends(get_db)):
    return await task_authoring.list_drafts(db)


@router.get("/{draft_id}", response_model=DraftSnapshotResponse)
async def get_draft(draft_id: str, db: AsyncSession = Depends(get_db)):
    snapshot = await task_authoring.get_draft_snapshot(db, draft_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    return snapshot


@router.put("/{draft_id}/snapshot", response_model=DraftSnapshotResponse)
async def save_draft(
    draft_id: str,
    payload: DraftSnapshotPayload,
    db: AsyncSession = Depends(get_db),
):
    try:
        snapshot = await task_authoring.save_draft_snapshot(db, draft_id, payload)
    except task_authoring.DraftConflict as error:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "stale_revision",
                "submitted_revision": error.submitted_revision,
                "current_revision": error.current_revision,
            },
        ) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    return snapshot


@router.post("/{draft_id}/duplicate", response_model=DraftSnapshotResponse, status_code=status.HTTP_201_CREATED)
async def duplicate_draft(
    draft_id: str,
    payload: DuplicateDraftRequest,
    db: AsyncSession = Depends(get_db),
):
    try:
        snapshot = await task_authoring.duplicate_draft(db, draft_id, payload.base_revision)
    except task_authoring.DraftConflict as error:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "stale_revision",
                "submitted_revision": error.submitted_revision,
                "current_revision": error.current_revision,
            },
        ) from error
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    return snapshot


@router.delete("/{draft_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_draft(
    draft_id: str,
    payload: DraftRevisionPayload,
    db: AsyncSession = Depends(get_db),
):
    try:
        deleted = await task_authoring.delete_draft(db, draft_id, payload.base_revision)
    except task_authoring.DraftDeletionBlocked as error:
        raise HTTPException(
            status_code=409,
            detail={"code": error.code},
        ) from error
    except task_authoring.DraftConflict as error:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "stale_revision",
                "submitted_revision": error.submitted_revision,
                "current_revision": error.current_revision,
            },
        ) from error
    if deleted is None:
        raise HTTPException(status_code=404, detail="Draft not found")
@router.get("/{draft_id}/history", response_model=DraftHistoryPageResponse)
async def get_draft_history(
    draft_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    history = await task_authoring.get_draft_history(db, draft_id, limit=limit, offset=offset)
    if history is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    return history

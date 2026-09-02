import asyncio
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from arena_authoring.database import get_db
from arena_authoring.schemas import (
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
    AuthoringAdapterStatusResponse,
    AuthoringLaneSetResponse,
    AuthoringLaneSetupRequest,
    AuthoringHarnessBuildRequest,
    AuthoringExecutionResponse,
    AuthoringWorkspaceOpenResponse,
    AuthoringStartAttemptRequest,
    AuthoringAttemptCommandRequest,
    AuthoringResumeLaneRequest,
    AuthoringRebuildRoundRequest,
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
    AuthoringTaskPackageExportResponse,
    AuthoringTaskPackageFolderImportRequest,
    AuthoringTaskPackageImportResponse,
    AuthoringFolderPickerRequest,
    AuthoringFolderPickerResponse,
    AuthoringBatchScanRequest,
    AuthoringBatchScanResponse,
    AuthoringBatchStartRequest,
    AuthoringDraftBatchStartRequest,
    AuthoringBatchResponse,
)
from arena_authoring.services import authoring_batch, authoring_execution, authoring_exports, authoring_imports, authoring_lanes, authoring_packages, authoring_review, task_authoring


router = APIRouter(prefix="/api/drafts", tags=["drafts"])


def _lane_error(error: authoring_lanes.LaneSetupError) -> HTTPException:
    statuses = {
        "draft_not_found": 404,
        "lane_set_not_found": 404,
        "harness_build_not_found": 404,
        "stale_revision": 409,
        "harness_build_duplicate_adapter": 409,
        "harness_build_active": 409,
        "harness_build_exported": 409,
        "build_capacity": 409,
    }
    return HTTPException(status_code=statuses.get(error.code, 400), detail={"code": error.code})


def _execution_error(error: authoring_execution.AuthoringExecutionError) -> HTTPException:
    statuses = {"not_found": 404, "stale_revision": 409, "stale_state": 409, "workspace_unavailable": 409, "workspace_open_failed": 500, "adapter_unavailable": 503, "cancellation_incomplete": 503, "workspace_recovery_failed": 503}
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


def _package_error(error: authoring_packages.AuthoringPackageError) -> HTTPException:
    statuses = {
        "draft_not_found": 404,
        "package_not_found": 404,
        "execution_active": 409,
        "package_execution_active": 409,
        "package_collision": 409,
        "package_quota": 413,
        "package_version_unsupported": 422,
    }
    return HTTPException(status_code=statuses.get(error.code, 422), detail={"code": error.code})


def _batch_error(error: authoring_batch.AuthoringBatchError) -> HTTPException:
    statuses = {
        "batch_not_found": 404,
        "source_game_not_found": 404,
        "source_round_not_found": 404,
        "source_root_unavailable": 404,
        "target_already_active": 409,
        "source_changed": 409,
        "parser_adapter_unavailable": 503,
        "target_adapter_unavailable": 503,
        "draft_not_found": 404,
        "stale_revision": 409,
        "target_already_active": 409,
        "build_capacity": 409,
    }
    return HTTPException(status_code=statuses.get(error.code, 422), detail={"code": error.code})


def _pick_local_directory(initial_path: str | None) -> str | None:
    import tkinter
    from tkinter import filedialog

    root = tkinter.Tk()
    try:
        root.withdraw()
        root.attributes("-topmost", True)
        options = {"parent": root, "title": "选择 Prompt 根目录", "mustexist": True}
        if initial_path and Path(initial_path).expanduser().is_dir():
            options["initialdir"] = initial_path
        selected = filedialog.askdirectory(**options)
        return str(Path(selected).resolve()) if selected else None
    finally:
        root.destroy()


@router.get("/batch/adapters", response_model=AuthoringAdapterDiscoveryResponse)
async def list_batch_authoring_adapters(refresh: bool = Query(default=False)):
    return await authoring_lanes.list_global_authoring_adapter_statuses(force_refresh=refresh)


@router.post("/folder-picker", response_model=AuthoringFolderPickerResponse)
async def pick_authoring_folder(payload: AuthoringFolderPickerRequest):
    try:
        return {"path": await asyncio.to_thread(_pick_local_directory, payload.initial_path)}
    except Exception as error:
        raise HTTPException(status_code=503, detail={"code": "folder_picker_unavailable"}) from error


@router.post("/batch/scan", response_model=AuthoringBatchScanResponse)
async def scan_authoring_batch(payload: AuthoringBatchScanRequest, db: AsyncSession = Depends(get_db)):
    try:
        return await authoring_batch.scan_batch_sources(db, payload.root_path)
    except authoring_batch.AuthoringBatchError as error:
        raise _batch_error(error) from error


@router.post("/batches", response_model=AuthoringBatchResponse, status_code=status.HTTP_201_CREATED)
async def start_authoring_batch(payload: AuthoringBatchStartRequest, db: AsyncSession = Depends(get_db)):
    try:
        return await authoring_batch.start_batch(db, payload)
    except authoring_batch.AuthoringBatchError as error:
        raise _batch_error(error) from error


@router.post("/{draft_id}/batch-builds", response_model=AuthoringBatchResponse, status_code=status.HTTP_201_CREATED)
async def start_draft_authoring_batch(
    draft_id: str,
    payload: AuthoringDraftBatchStartRequest,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await authoring_batch.start_draft_batch(db, draft_id, payload)
    except authoring_batch.AuthoringBatchError as error:
        raise _batch_error(error) from error


@router.get("/batches/{batch_id}", response_model=AuthoringBatchResponse)
async def get_authoring_batch(batch_id: str, db: AsyncSession = Depends(get_db)):
    try:
        return await authoring_batch.get_batch(db, batch_id)
    except authoring_batch.AuthoringBatchError as error:
        raise _batch_error(error) from error


@router.post("/batches/{batch_id}/cancel", response_model=AuthoringBatchResponse)
async def cancel_authoring_batch(batch_id: str, db: AsyncSession = Depends(get_db)):
    try:
        return await authoring_batch.cancel_batch(db, batch_id)
    except authoring_batch.AuthoringBatchError as error:
        raise _batch_error(error) from error


@router.post("/task-packages/import/folder", response_model=AuthoringTaskPackageImportResponse, status_code=status.HTTP_201_CREATED)
async def import_authoring_task_package_folder(
    payload: AuthoringTaskPackageFolderImportRequest,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await authoring_packages.import_task_package_from_folder(db, payload.folder_path)
    except authoring_packages.AuthoringPackageError as error:
        raise _package_error(error) from error


@router.post("/task-packages/import/zip", response_model=AuthoringTaskPackageImportResponse, status_code=status.HTTP_201_CREATED)
async def import_authoring_task_package_zip(request: Request, db: AsyncSession = Depends(get_db)):
    stage = None
    try:
        payload = bytearray()
        async for chunk in request.stream():
            payload.extend(chunk)
            if len(payload) > authoring_packages.settings.authoring_export_max_bytes:
                raise authoring_packages.AuthoringPackageError("package_quota")
        stage = authoring_packages.stage_uploaded_zip(bytes(payload))
        return await authoring_packages.import_task_package(db, stage)
    except authoring_packages.AuthoringPackageError as error:
        raise _package_error(error) from error
    finally:
        if stage is not None:
            authoring_packages.remove_import_stage(stage)


@router.get("/{draft_id}/adapters", response_model=AuthoringAdapterDiscoveryResponse)
async def list_authoring_adapters(
    draft_id: str,
    revision: int = Query(ge=1),
    probe: bool = Query(default=True),
    refresh: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
):
    try:
        if not probe:
            return await authoring_lanes.list_registered_authoring_adapters(db, draft_id, revision)
        return await authoring_lanes.list_authoring_adapter_statuses(
            db,
            draft_id,
            revision,
            force_refresh=refresh,
        )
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


@router.post(
    "/{draft_id}/lane-sets/{lane_set_id}/builds",
    response_model=AuthoringLaneSetResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_authoring_harness_build(
    draft_id: str,
    lane_set_id: str,
    payload: AuthoringHarnessBuildRequest,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await authoring_lanes.append_harness_build(db, draft_id, lane_set_id, payload)
    except authoring_lanes.LaneSetupError as error:
        raise _lane_error(error) from error


@router.get("/{draft_id}/adapters/{adapter_id}", response_model=AuthoringAdapterStatusResponse)
async def get_authoring_adapter_status(
    draft_id: str,
    adapter_id: str,
    revision: int = Query(ge=1),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await authoring_lanes.get_authoring_adapter_status(db, draft_id, revision, adapter_id)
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


@router.get("/{draft_id}/lane-set-history", response_model=list[AuthoringLaneSetResponse])
async def list_authoring_lane_sets(
    draft_id: str,
    db: AsyncSession = Depends(get_db),
):
    return await authoring_lanes.list_lane_sets(db, draft_id)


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


@router.delete("/{draft_id}/lane-sets/{lane_set_id}/lanes/{lane_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_authoring_harness_build(
    draft_id: str,
    lane_set_id: str,
    lane_id: str,
    db: AsyncSession = Depends(get_db),
):
    try:
        await authoring_lanes.delete_harness_build(db, draft_id, lane_set_id, lane_id)
    except authoring_lanes.LaneSetupError as error:
        raise _lane_error(error) from error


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


@router.post("/{draft_id}/task-package/export", response_model=AuthoringTaskPackageExportResponse, status_code=status.HTTP_201_CREATED)
async def export_authoring_task_package(draft_id: str, db: AsyncSession = Depends(get_db)):
    try:
        return await authoring_packages.export_task_package(db, draft_id)
    except authoring_packages.AuthoringPackageError as error:
        raise _package_error(error) from error


@router.get("/{draft_id}/task-package/{package_id}/download")
async def download_authoring_task_package(draft_id: str, package_id: str, db: AsyncSession = Depends(get_db)):
    try:
        draft = await task_authoring.get_draft_snapshot(db, draft_id)
        if draft is None:
            raise authoring_packages.AuthoringPackageError("draft_not_found")
        path, download_name = authoring_packages.resolve_package_download(package_id)
        package_task = authoring_packages.package_task_identity(package_id)
        if package_task.get("source_draft_id") != draft_id:
            raise authoring_packages.AuthoringPackageError("package_not_found")
        return FileResponse(path, media_type="application/zip", filename=download_name)
    except authoring_packages.AuthoringPackageError as error:
        raise _package_error(error) from error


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

from fastapi import APIRouter, Depends, HTTPException, Query, status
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
)
from app.services import task_authoring


router = APIRouter(prefix="/api/drafts", tags=["drafts"])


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

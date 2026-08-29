from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from arena_authoring.database import get_db
from arena_authoring.plugin import descriptor
from arena_authoring.schemas import AuthoringPluginHandoffResponse, PluginManifestResponse
from arena_authoring.services import authoring_exports


router = APIRouter(prefix="/api/plugin/v1", tags=["plugin"])


@router.get("/manifest", response_model=PluginManifestResponse)
async def plugin_manifest():
    return descriptor()


@router.get("/health")
async def plugin_health():
    return {"status": "ok"}


@router.get(
    "/handoffs/{draft_id}/{lane_set_id}/{version_id}",
    response_model=AuthoringPluginHandoffResponse,
)
async def get_plugin_handoff(
    draft_id: str,
    lane_set_id: str,
    version_id: str,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await authoring_exports.get_plugin_handoff(
            db, draft_id, lane_set_id, version_id,
        )
    except authoring_exports.AuthoringExportError as error:
        status_code = 404 if error.code == "not_found" else 409
        raise HTTPException(status_code, detail={"code": error.code}) from error

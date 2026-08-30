from fastapi import APIRouter, HTTPException

from app.plugin_host import plugin_registry


router = APIRouter(prefix="/api/plugins", tags=["plugins"])


@router.get("/{plugin_id}")
async def get_plugin(plugin_id: str):
    status = await plugin_registry.status(plugin_id)
    if status is None:
        raise HTTPException(404, "Unknown plugin")
    return status

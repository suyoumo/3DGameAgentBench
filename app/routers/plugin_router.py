from fastapi import APIRouter

from app.plugin_host import authoring_plugin


router = APIRouter(prefix="/api/plugins", tags=["plugins"])


@router.get("/arena-authoring")
async def get_authoring_plugin():
    return await authoring_plugin.status()

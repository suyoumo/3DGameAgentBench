import asyncio

from fastapi import APIRouter

from app.config import HARNESS_PRESETS, generation_parameter_specs
from app.schemas import HarnessInfo
from app.services.executor import check_binary_available

router = APIRouter(prefix="/api", tags=["harness"])


@router.get("/harnesses", response_model=list[HarnessInfo])
async def list_harnesses():
    results = []
    for k, v in HARNESS_PRESETS.items():
        available = await check_binary_available(v["binary"])
        results.append(HarnessInfo(
            id=k,
            display_name=v["display_name"],
            binary=v["binary"],
            available=available,
            generation_parameters=generation_parameter_specs(k),
        ))
    return results

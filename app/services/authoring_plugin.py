import hashlib
import json

import httpx

from app.config import settings


class AuthoringPluginError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def contract_hash(contract: dict) -> str:
    payload = json.dumps(contract, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


async def resolve_handoff(source) -> dict:
    path = "/".join((
        source.draft_id,
        source.lane_set_id,
        source.version_id,
    ))
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(
                f"{settings.authoring_plugin_url}/api/plugin/v1/handoffs/{path}"
            )
    except httpx.HTTPError as error:
        raise AuthoringPluginError("plugin_unavailable") from error
    if response.status_code == 404:
        raise AuthoringPluginError("not_found")
    if response.status_code != 200:
        raise AuthoringPluginError("handoff_rejected")

    handoff = response.json()
    if (
        handoff.get("version_id") != source.version_id
        or handoff.get("source_fingerprint_sha256") != source.source_fingerprint_sha256
    ):
        raise AuthoringPluginError("identity_mismatch")
    contract = handoff.get("evaluation_contract")
    if not isinstance(contract, dict):
        raise AuthoringPluginError("invalid_contract")
    return contract

"""Setup-only authoring lane persistence and owned namespace provisioning."""

import json
import shutil
import uuid
from datetime import timezone
from pathlib import Path

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import AuthoringAdapterSpec, settings
from app.models import AuthoringLane, AuthoringLaneSet
from app.schemas import AuthoringLaneSetupRequest
from app.services import authoring_adapters, task_authoring


class LaneSetupError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


async def _status(spec: AuthoringAdapterSpec) -> dict:
    status = await authoring_adapters.authoring_adapter_status(spec)
    return {
        "id": spec.id,
        "display_name": spec.display_name,
        "kind": spec.kind,
        "available": status.available,
        "eligible": status.eligible,
        "reason": status.reason,
        "version": status.version,
        "generation_parameters": spec.generation_parameters,
        "capabilities": spec.capabilities,
        "environment_policy_id": spec.environment_policy_id,
        "environment_allowlist": list(spec.environment_allowlist),
        "argv": list(spec.argv),
        "prompt_transport": spec.prompt_transport,
        "cwd_binding": spec.cwd_binding,
        "version_probe_argv": list(spec.version_probe_argv),
        "isolation_controls": {
            control: getattr(status.isolation_report, control)
            for control in authoring_adapters.ISOLATION_CONTROLS
        } if status.isolation_report else {},
    }


async def list_authoring_adapter_statuses(db: AsyncSession, draft_id: str, revision: int) -> dict:
    draft = await task_authoring._load_draft(db, draft_id)
    if draft is None:
        raise LaneSetupError("draft_not_found")
    if draft.revision != revision:
        raise LaneSetupError("stale_revision")
    statuses = [await _status(spec) for spec in authoring_adapters.registered_authoring_adapters()]
    registry_status = "empty" if not statuses else "available" if any(item["eligible"] for item in statuses) else "unavailable"
    return {"registry_status": registry_status, "adapters": statuses}


def _owned_root(lane_set_id: str) -> Path:
    base = Path(settings.sandbox_dir).resolve()
    root = (base / "authoring-lanes" / lane_set_id).resolve()
    if not root.is_relative_to(base):
        raise LaneSetupError("namespace_root_invalid")
    return root


def _provision_namespaces(lane_set_id: str, namespaces: dict[str, str]) -> Path:
    root = _owned_root(lane_set_id)
    root.mkdir(parents=True, exist_ok=False)
    (root / ".authoring-lane-marker.json").write_text(json.dumps({"lane_set_id": lane_set_id}), encoding="utf-8")
    for namespace in namespaces.values():
        (root / namespace).mkdir()
    if len(list(root.iterdir())) != 5:
        raise LaneSetupError("namespace_inventory_incomplete")
    return root


def _remove_owned_root(root: Path, lane_set_id: str) -> None:
    marker = root / ".authoring-lane-marker.json"
    if marker.is_file() and json.loads(marker.read_text(encoding="utf-8")).get("lane_set_id") == lane_set_id:
        shutil.rmtree(root)


def _generation_provenance(spec: AuthoringAdapterSpec, values: dict[str, float | int]) -> dict:
    if set(values) - set(spec.generation_parameters):
        raise LaneSetupError("unsupported_generation_parameter")
    output = {}
    for name, bounds in spec.generation_parameters.items():
        value = values.get(name)
        if value is None:
            output[name] = {"source": "adapter_default"}
            continue
        if value < bounds["min"] or value > bounds["max"]:
            raise LaneSetupError("generation_parameter_out_of_bounds")
        output[name] = {"source": "explicit", "value": value}
    return output


def _serialize_lane(lane: AuthoringLane) -> dict:
    return {
        "id": lane.id,
        "ordinal": lane.ordinal,
        "label": lane.label,
        "adapter": {
            "id": lane.adapter_id,
            "binary": lane.adapter_snapshot_json["binary"],
            "version": lane.adapter_version,
            "generation_parameters": lane.generation_parameters_json,
            "environment_policy_id": lane.environment_policy_id,
        },
        "namespaces": {
            "workspace": lane.workspace_namespace,
            "state": lane.state_namespace,
            "log": lane.log_namespace,
            "checkpoint": lane.checkpoint_namespace,
        },
        "created_at": _timezone_aware(lane.created_at),
    }


def _serialize_lane_set(lane_set: AuthoringLaneSet) -> dict:
    return {
        "id": lane_set.id,
        "draft_id": lane_set.draft_id,
        "draft_revision": lane_set.draft_revision,
        "frozen_snapshot": lane_set.frozen_snapshot_json,
        "initialization_state": lane_set.initialization_state,
        "lanes": [_serialize_lane(lane) for lane in sorted(lane_set.lanes, key=lambda item: item.ordinal)],
        "created_at": _timezone_aware(lane_set.created_at),
    }


def _timezone_aware(value):
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


async def initialize_lane_set(db: AsyncSession, draft_id: str, payload: AuthoringLaneSetupRequest) -> dict:
    if len({selection.adapter_id for selection in payload.selections}) != len(payload.selections):
        raise LaneSetupError("duplicate_adapter")
    candidates: list[tuple[AuthoringAdapterSpec, str, dict]] = []
    for selection in payload.selections:
        spec = authoring_adapters.get_authoring_adapter_spec(selection.adapter_id)
        if spec is None:
            raise LaneSetupError("unknown_adapter")
        status = await authoring_adapters.authoring_adapter_status(spec)
        if not status.eligible or not status.version:
            raise LaneSetupError("adapter_unavailable")
        candidates.append((spec, status.version, _generation_provenance(spec, selection.generation_parameters)))

    lane_set_id = str(uuid.uuid4())
    root: Path | None = None
    try:
        async with db.begin():
            draft = await task_authoring._load_draft(db, draft_id)
            if draft is None:
                raise LaneSetupError("draft_not_found")
            if draft.revision != payload.base_revision:
                raise LaneSetupError("stale_revision")
            if draft.validation_status != "ready" or task_authoring._issues_from_draft(draft):
                raise LaneSetupError("draft_not_ready")
            namespaces = {
                "workspace": str(uuid.uuid4()),
                "state": str(uuid.uuid4()),
                "log": str(uuid.uuid4()),
                "checkpoint": str(uuid.uuid4()),
            }
            root = _provision_namespaces(lane_set_id, namespaces)
            lane_set = AuthoringLaneSet(
                id=lane_set_id,
                draft_id=draft.id,
                draft_revision=draft.revision,
                frozen_snapshot_json=jsonable_encoder(task_authoring._snapshot(draft)),
            )
            spec, version, parameters = candidates[0]
            lane_set.lanes = [AuthoringLane(
                ordinal=1,
                label="Lane 1",
                adapter_id=spec.id,
                adapter_version=version,
                adapter_snapshot_json={"binary": spec.binary, "kind": spec.kind},
                generation_parameters_json=parameters,
                environment_policy_id=spec.environment_policy_id,
                workspace_namespace=namespaces["workspace"],
                state_namespace=namespaces["state"],
                log_namespace=namespaces["log"],
                checkpoint_namespace=namespaces["checkpoint"],
            )]
            db.add(lane_set)
            await db.flush()
            if not root.is_dir():
                raise LaneSetupError("namespace_inventory_incomplete")
        return _serialize_lane_set(lane_set)
    except Exception:
        if root is not None:
            _remove_owned_root(root, lane_set_id)
        raise


async def get_lane_set(db: AsyncSession, draft_id: str, lane_set_id: str) -> dict | None:
    result = await db.execute(
        select(AuthoringLaneSet)
        .where(AuthoringLaneSet.id == lane_set_id, AuthoringLaneSet.draft_id == draft_id)
        .options(selectinload(AuthoringLaneSet.lanes))
    )
    lane_set = result.unique().scalar_one_or_none()
    return _serialize_lane_set(lane_set) if lane_set and lane_set.initialization_state == "ready" else None

"""Setup-only authoring lane persistence and owned namespace provisioning."""

import json
import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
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
    base = _owned_base()
    root = (base / lane_set_id).resolve()
    if not root.is_relative_to(base) or root == base:
        raise LaneSetupError("namespace_root_invalid")
    return root


def _owned_base() -> Path:
    sandbox = Path(settings.sandbox_dir).resolve()
    base = (sandbox / "authoring-lanes").resolve()
    if not base.is_relative_to(sandbox):
        raise LaneSetupError("namespace_root_invalid")
    return base


def _staging_root(request_marker: str) -> Path:
    base = _owned_base()
    root = (base / ".staging" / request_marker).resolve()
    if not root.is_relative_to(base):
        raise LaneSetupError("namespace_root_invalid")
    return root


def _marker_path(root: Path) -> Path:
    return root / ".authoring-lane-marker.json"


def _create_lane_namespace_directories(root: Path, ordinal: int) -> None:
    lane_root = root / f"lane-{ordinal}"
    lane_root.mkdir()
    for name in ("workspace", "state", "logs", "checkpoints"):
        (lane_root / name).mkdir()


def _provision_namespaces(
    lane_set_id: str,
    request_marker: str,
    lanes: list[dict[str, object]],
) -> Path:
    root = _staging_root(request_marker)
    root.mkdir(parents=True, exist_ok=False)
    marker = {"lane_set_id": lane_set_id, "request_marker": request_marker, "lanes": lanes}
    _marker_path(root).write_text(json.dumps(marker), encoding="utf-8")
    for lane in lanes:
        _create_lane_namespace_directories(root, int(lane["ordinal"]))
    _verify_inventory(root, request_marker, lanes)
    return root


def _verify_inventory(root: Path, request_marker: str, lanes: list[dict[str, object]]) -> None:
    if root.is_symlink() or not root.is_dir():
        raise LaneSetupError("namespace_inventory_incomplete")
    marker = _marker_path(root)
    if not marker.is_file() or marker.is_symlink():
        raise LaneSetupError("namespace_inventory_incomplete")
    try:
        inventory = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise LaneSetupError("namespace_inventory_incomplete") from error
    if inventory.get("request_marker") != request_marker or inventory.get("lanes") != lanes:
        raise LaneSetupError("namespace_inventory_incomplete")
    expected_names = {".authoring-lane-marker.json"} | {f"lane-{lane['ordinal']}" for lane in lanes}
    if {entry.name for entry in root.iterdir()} != expected_names:
        raise LaneSetupError("namespace_inventory_incomplete")
    for lane in lanes:
        lane_root = root / f"lane-{lane['ordinal']}"
        if lane_root.is_symlink() or {entry.name for entry in lane_root.iterdir()} != {"workspace", "state", "logs", "checkpoints"}:
            raise LaneSetupError("namespace_inventory_incomplete")
        if any((lane_root / name).is_symlink() or not (lane_root / name).is_dir() for name in ("workspace", "state", "logs", "checkpoints")):
            raise LaneSetupError("namespace_inventory_incomplete")


def _remove_owned_root(root: Path, request_marker: str) -> None:
    marker = _marker_path(root)
    try:
        owned = (
            root.is_dir()
            and not root.is_symlink()
            and marker.is_file()
            and not marker.is_symlink()
            and json.loads(marker.read_text(encoding="utf-8")).get("request_marker") == request_marker
        )
    except (OSError, json.JSONDecodeError):
        owned = False
    if owned:
        shutil.rmtree(root)
        if root.parent.name == ".staging":
            try:
                root.parent.rmdir()
                root.parent.parent.rmdir()
            except OSError:
                pass


async def _existing_lane_set(db: AsyncSession, draft_id: str, revision: int) -> AuthoringLaneSet | None:
    result = await db.execute(
        select(AuthoringLaneSet)
        .where(
            AuthoringLaneSet.draft_id == draft_id,
            AuthoringLaneSet.draft_revision == revision,
            AuthoringLaneSet.initialization_state == "ready",
        )
        .options(selectinload(AuthoringLaneSet.lanes))
    )
    return result.unique().scalar_one_or_none()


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


def _adapter_snapshot(spec: AuthoringAdapterSpec, version: str) -> dict:
    return {
        "id": spec.id,
        "display_name": spec.display_name,
        "kind": spec.kind,
        "binary": spec.binary,
        "argv": list(spec.argv),
        "prompt_transport": spec.prompt_transport,
        "cwd_binding": spec.cwd_binding,
        "environment_allowlist": list(spec.environment_allowlist),
        "version_probe_argv": list(spec.version_probe_argv),
        "capabilities": spec.capabilities,
        "probe": {
            "identity": "authoring_adapter_status",
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "version": version,
        },
    }


def _serialize_lane(lane: AuthoringLane) -> dict:
    snapshot = lane.adapter_snapshot_json
    return {
        "id": lane.id,
        "ordinal": lane.ordinal,
        "label": lane.label,
        "adapter": {
            "id": lane.adapter_id,
            "display_name": snapshot.get("display_name", lane.adapter_id),
            "kind": snapshot.get("kind", "legacy"),
            "binary": snapshot["binary"],
            "version": lane.adapter_version,
            "probe": snapshot.get("probe", {
                "identity": "legacy",
                "observed_at": _timezone_aware(lane.created_at).isoformat(),
                "version": lane.adapter_version,
            }),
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
    if not 1 <= len(payload.selections) <= 2:
        raise LaneSetupError("selection_cardinality")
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

    existing = await _existing_lane_set(db, draft_id, payload.base_revision)
    if existing is not None:
        return _serialize_lane_set(existing)
    await db.rollback()

    lane_set_id = str(uuid.uuid4())
    request_marker = uuid.uuid4().hex
    staging_root: Path | None = None
    final_root: Path | None = None
    published = False
    lane_inventory = [
        {
            "ordinal": ordinal,
            "namespaces": {
                "workspace": str(uuid.uuid4()),
                "state": str(uuid.uuid4()),
                "log": str(uuid.uuid4()),
                "checkpoint": str(uuid.uuid4()),
            },
        }
        for ordinal in range(1, len(candidates) + 1)
    ]
    try:
        staging_root = _staging_root(request_marker)
        _provision_namespaces(lane_set_id, request_marker, lane_inventory)
        async with db.begin():
            draft = await task_authoring._load_draft(db, draft_id)
            if draft is None:
                raise LaneSetupError("draft_not_found")
            if draft.revision != payload.base_revision:
                raise LaneSetupError("stale_revision")
            if draft.validation_status != "ready" or task_authoring._issues_from_draft(draft):
                raise LaneSetupError("draft_not_ready")
            lane_set = AuthoringLaneSet(
                id=lane_set_id,
                draft_id=draft.id,
                draft_revision=draft.revision,
                frozen_snapshot_json=jsonable_encoder(task_authoring._snapshot(draft)),
            )
            lane_set.lanes = []
            for inventory, (spec, version, parameters) in zip(lane_inventory, candidates, strict=True):
                namespaces = inventory["namespaces"]
                lane_set.lanes.append(AuthoringLane(
                    ordinal=inventory["ordinal"],
                    label=f"Lane {inventory['ordinal']}",
                    adapter_id=spec.id,
                    adapter_version=version,
                    adapter_snapshot_json=_adapter_snapshot(spec, version),
                    generation_parameters_json=parameters,
                    environment_policy_id=spec.environment_policy_id,
                    workspace_namespace=namespaces["workspace"],
                    state_namespace=namespaces["state"],
                    log_namespace=namespaces["log"],
                    checkpoint_namespace=namespaces["checkpoint"],
                ))
            db.add(lane_set)
            await db.flush()
            final_root = _owned_root(lane_set_id)
            if final_root.exists():
                raise LaneSetupError("namespace_root_collision")
            os.replace(staging_root, final_root)
            _verify_inventory(final_root, request_marker, lane_inventory)
        published = True
        return _serialize_lane_set(lane_set)
    except IntegrityError:
        existing = await _existing_lane_set(db, draft_id, payload.base_revision)
        if existing is not None:
            return _serialize_lane_set(existing)
        raise LaneSetupError("lane_set_conflict") from None
    except OSError as error:
        raise LaneSetupError("namespace_provisioning_failed") from error
    except Exception:
        raise
    finally:
        if staging_root is not None:
            _remove_owned_root(staging_root, request_marker)
        if final_root is not None and not published:
            _remove_owned_root(final_root, request_marker)


async def get_lane_set(db: AsyncSession, draft_id: str, lane_set_id: str) -> dict | None:
    result = await db.execute(
        select(AuthoringLaneSet)
        .where(AuthoringLaneSet.id == lane_set_id, AuthoringLaneSet.draft_id == draft_id)
        .options(selectinload(AuthoringLaneSet.lanes))
    )
    lane_set = result.unique().scalar_one_or_none()
    return _serialize_lane_set(lane_set) if lane_set and lane_set.initialization_state == "ready" else None

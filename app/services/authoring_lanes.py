"""Setup-only authoring lane persistence and owned namespace provisioning."""

import asyncio
import json
import logging
import math
import os
import shutil
import time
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

logger = logging.getLogger(__name__)


def _fault_hook(_boundary: str) -> None:
    """Test seam for simulating an interruption after a durable boundary."""


# Every lane workspace is seeded with the repository's already-vendored three.js so a published
# checkpoint is playable under the preview origin's `default-src 'self'`, which blocks a CDN.
# Only the core build is seeded: `build/three.module.min.js` opens with
# `import{...}from"./three.core.min.js"`, a relative specifier, so the two files must stay in the
# same directory. The ~400-file `jsm/` addons tree is deliberately not seeded.
WORKSPACE_VENDOR_DIR = "vendor/three"
_THREE_SOURCE_ROOT = Path(__file__).parent.parent.parent / "benchmarks" / "_shared" / "three"
WORKSPACE_VENDOR_SOURCES = {
    "three.module.min.js": _THREE_SOURCE_ROOT / "build" / "three.module.min.js",
    "three.core.min.js": _THREE_SOURCE_ROOT / "build" / "three.core.min.js",
    "LICENSE": _THREE_SOURCE_ROOT / "LICENSE",
}
WORKSPACE_NOTE_NAME = "AGENTS.md"
# States properties of the serving environment only. The round prompt is the sole owner of what
# gets built, so nothing here may describe the deliverable or how to structure it.
WORKSPACE_NOTE = (
    "# Workspace environment\n"
    "\n"
    "This file records how the files in this workspace are served and run. It says nothing\n"
    "about what to build; the round prompt is the only source for that.\n"
    "\n"
    "## There is no network at play time\n"
    "\n"
    "The result is served from a preview origin whose responses carry\n"
    "`Content-Security-Policy: default-src 'self'`. Every script, stylesheet, image, font,\n"
    "fetch and module import that is *loaded from a URL* must therefore resolve to a file inside\n"
    "this workspace through a relative path. A reference to a CDN or any other remote host will\n"
    "not load. Inline `<script>` and `<style>` blocks do run, so a single-file page is fine.\n"
    "\n"
    "## three.js is already vendored here\n"
    "\n"
    "three.js r185 (npm `three@0.185.1`) is present in this workspace:\n"
    "\n"
    "- `./vendor/three/three.module.min.js` - the ES module build; import it with that exact\n"
    "  relative specifier.\n"
    "- `./vendor/three/three.core.min.js` - imported by the build above and must stay beside it.\n"
    "- `./vendor/three/LICENSE` - the upstream license.\n"
    "\n"
    "The `examples/jsm` addons (OrbitControls, GLTFLoader, the post-processing passes and the\n"
    "rest) are not available here.\n"
    "\n"
    "Do not edit, move or delete anything under `vendor/`.\n"
)


def _seeded_file_matches(target: Path, expected_size: int) -> bool:
    """Whether a seeded file is already in place, cheaply enough to check on every attempt."""
    try:
        return not target.is_symlink() and target.stat().st_size == expected_size
    except OSError:
        return False


def seed_lane_workspace(workspace: Path) -> None:
    """Place the offline three.js build and the environment note into one lane workspace.

    A missing workspace is left alone on purpose. Recreating one here would erase the
    `workspace_invalid` diagnosis that a cancelled round already depends on, and this change has
    no business creating a workspace it did not provision. The note is written as bytes because
    `write_text` would translate `\\n` to CRLF on Windows and make its hash host-dependent, which
    would defeat recording it in the checkpoint manifest as a deterministic input.

    Writing is skipped for a file already present at the expected size. This runs on every attempt
    start, and rewriting a megabyte of three.js each time left the freshly written bytes being
    scanned while the next step wanted the directory, which is the race `_publish_namespace_root`
    already has to retry around.
    """
    if workspace.is_symlink() or not workspace.is_dir():
        return
    vendor = workspace / WORKSPACE_VENDOR_DIR
    vendor.mkdir(parents=True, exist_ok=True)
    for name, source in WORKSPACE_VENDOR_SOURCES.items():
        target = vendor / name
        if not _seeded_file_matches(target, source.stat().st_size):
            shutil.copyfile(source, target)
    note = WORKSPACE_NOTE.encode("utf-8")
    if not _seeded_file_matches(workspace / WORKSPACE_NOTE_NAME, len(note)):
        (workspace / WORKSPACE_NOTE_NAME).write_bytes(note)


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
        "execution_eligible": status.eligible,
        "unavailable_reason_code": None if status.eligible else (status.reason or "adapter_unavailable"),
        "reason": status.reason,
        "version": status.version,
        "capabilities": spec.capabilities,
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
    try:
        uuid.UUID(lane_set_id)
    except (ValueError, AttributeError):
        raise LaneSetupError("namespace_root_invalid")
    return base / lane_set_id


def _owned_base() -> Path:
    sandbox = Path(settings.sandbox_dir).resolve()
    return sandbox / "authoring-lanes"


def _staging_root(request_marker: str) -> Path:
    base = _owned_base()
    root = (base / ".staging" / request_marker).resolve()
    if not root.is_relative_to(base):
        raise LaneSetupError("namespace_root_invalid")
    return root


def _marker_path(root: Path) -> Path:
    return root / ".authoring-lane-marker.json"


_PUBLISH_RETRY_DELAYS = (0.05, 0.1, 0.2, 0.4)


def _publish_namespace_root(staging_root: Path, final_root: Path) -> None:
    """Rename a verified staging tree into its final name, absorbing a transient Windows handle.

    Windows refuses a directory rename with ERROR_ACCESS_DENIED while any file inside the tree is
    still open, and provisioning now writes the seeded three.js build there immediately before
    this call, so a scanner reading those fresh megabytes can hold one for a few milliseconds
    after the copy returns. The last attempt is deliberately unguarded: a durable denial, such as
    a destination that already exists, must still surface as the OSError callers map to
    `namespace_provisioning_failed`.
    """
    for delay in _PUBLISH_RETRY_DELAYS:
        try:
            os.replace(staging_root, final_root)
            return
        except PermissionError:
            time.sleep(delay)
    os.replace(staging_root, final_root)


def _create_lane_namespace_directories(root: Path, ordinal: int) -> None:
    lane_root = root / f"lane-{ordinal}"
    lane_root.mkdir()
    for name in ("workspace", "state", "logs", "checkpoints"):
        (lane_root / name).mkdir()
    # A missing vendor source raises FileNotFoundError, which `initialize_lane_set` already maps
    # to `namespace_provisioning_failed`: provisioning fails closed rather than handing back a
    # lane that can never serve a playable checkpoint.
    seed_lane_workspace(lane_root / "workspace")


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
    _verify_inventory(root, lane_set_id, request_marker, lanes)
    return root


def _read_inventory(root: Path) -> dict[str, object] | None:
    marker = _marker_path(root)
    if root.is_symlink() or not root.is_dir() or not marker.is_file() or marker.is_symlink():
        return None
    try:
        inventory = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return inventory if isinstance(inventory, dict) else None


def _verify_inventory(
    root: Path,
    lane_set_id: str,
    request_marker: str,
    lanes: list[dict[str, object]],
) -> None:
    if root.is_symlink() or not root.is_dir():
        raise LaneSetupError("namespace_inventory_incomplete")
    inventory = _read_inventory(root)
    if inventory is None:
        raise LaneSetupError("namespace_inventory_incomplete")
    if (
        inventory.get("lane_set_id") != lane_set_id
        or inventory.get("request_marker") != request_marker
        or inventory.get("lanes") != lanes
    ):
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


def _remove_owned_root(
    root: Path,
    lane_set_id: str,
    request_marker: str,
    lanes: list[dict[str, object]],
) -> None:
    inventory = _read_inventory(root)
    owned = bool(
        inventory
        and inventory.get("lane_set_id") == lane_set_id
        and inventory.get("request_marker") == request_marker
        and inventory.get("lanes") == lanes
    )
    if owned:
        shutil.rmtree(root)
        if root.parent.name == ".staging":
            try:
                root.parent.rmdir()
                root.parent.parent.rmdir()
            except OSError:
                pass


def delete_owned_lane_root(lane_set: AuthoringLaneSet) -> bool:
    """Remove only the verified namespace tree owned by a deleted lane set."""
    root = _owned_root(lane_set.id)
    if not root.exists():
        return True
    inventory = _verified_inventory(lane_set, root)
    marker = _read_inventory(root)
    request_marker = marker.get("request_marker") if marker else None
    if inventory is None or not isinstance(request_marker, str) or not request_marker:
        return False
    _remove_owned_root(root, lane_set.id, request_marker, inventory)
    return not root.exists()


def _persisted_inventory(lane_set: AuthoringLaneSet) -> list[dict[str, object]] | None:
    lanes = sorted(lane_set.lanes, key=lambda item: item.ordinal)
    if not isinstance(lane_set.frozen_snapshot_json, dict) or not lane_set.frozen_snapshot_json:
        return None
    if len(lanes) not in {1, 2} or [lane.ordinal for lane in lanes] != list(range(1, len(lanes) + 1)):
        return None
    namespaces: set[str] = set()
    inventory = []
    for lane in lanes:
        snapshot = lane.adapter_snapshot_json
        values = {
            "workspace": lane.workspace_namespace,
            "state": lane.state_namespace,
            "log": lane.log_namespace,
            "checkpoint": lane.checkpoint_namespace,
        }
        if (
            not lane.adapter_id
            or not lane.adapter_version
            or not lane.environment_policy_id
            or not isinstance(snapshot, dict)
            or not snapshot.get("binary")
            or not isinstance(lane.generation_parameters_json, dict)
            or any(not isinstance(value, str) or not value for value in values.values())
            or namespaces.intersection(values.values())
        ):
            return None
        namespaces.update(values.values())
        inventory.append({"ordinal": lane.ordinal, "namespaces": values})
    return inventory


def _verified_inventory(lane_set: AuthoringLaneSet, root: Path | None = None) -> list[dict[str, object]] | None:
    persisted = _persisted_inventory(lane_set)
    if persisted is None:
        return None
    final_root = root or _owned_root(lane_set.id)
    marker = _read_inventory(final_root)
    if (
        marker is None
        or marker.get("lane_set_id") != lane_set.id
        or not isinstance(marker.get("request_marker"), str)
        or not marker["request_marker"]
        or marker.get("lanes") != persisted
    ):
        return None
    try:
        _verify_inventory(final_root, lane_set.id, marker["request_marker"], persisted)
    except LaneSetupError:
        return None
    return persisted


def _ready_response(lane_set: AuthoringLaneSet) -> dict | None:
    inventory = _verified_inventory(lane_set) if lane_set.initialization_state == "ready" else None
    return _serialize_lane_set(lane_set, len(inventory)) if inventory is not None else None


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
    lane_set = result.unique().scalar_one_or_none()
    return lane_set if lane_set and _ready_response(lane_set) is not None else None


async def _await_existing_lane_set(
    db: AsyncSession,
    draft_id: str,
    revision: int,
    *,
    attempts: int = 40,
) -> dict | None:
    for _ in range(attempts):
        existing = await _existing_lane_set(db, draft_id, revision)
        if existing is not None:
            return _ready_response(existing)
        await db.rollback()
        await asyncio.sleep(0.05)
    return None


def _generation_provenance(spec: AuthoringAdapterSpec, values: dict[str, float | int]) -> dict:
    if set(values) - set(spec.generation_parameters):
        raise LaneSetupError("unsupported_generation_parameter")
    output = {}
    for name, bounds in spec.generation_parameters.items():
        value = values.get(name)
        if value is None:
            output[name] = {"source": "adapter_default"}
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise LaneSetupError("generation_parameter_invalid")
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
        "prompt_flag": spec.prompt_flag,
        "cwd_binding": spec.cwd_binding,
        "cwd_flag": spec.cwd_flag,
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
            "version": lane.adapter_version,
            "capabilities": snapshot.get("capabilities", {}),
            "execution_eligible": True,
            "unavailable_reason_code": None,
            "unavailable_reason": None,
        },
        "namespaces": {
            "workspace": lane.workspace_namespace,
            "state": lane.state_namespace,
            "log": lane.log_namespace,
            "checkpoint": lane.checkpoint_namespace,
        },
        "created_at": _timezone_aware(lane.created_at),
    }


def _serialize_lane_set(lane_set: AuthoringLaneSet, expected_lane_count: int) -> dict:
    return {
        "id": lane_set.id,
        "draft_id": lane_set.draft_id,
        "draft_revision": lane_set.draft_revision,
        "frozen_snapshot": lane_set.frozen_snapshot_json,
        "initialization_state": lane_set.initialization_state,
        "expected_lane_count": expected_lane_count,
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
    await recover_authoring_lane_provisioning(db)
    await db.rollback()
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
        return _ready_response(existing)  # type: ignore[return-value]
    await db.rollback()

    lane_set_id = str(uuid.uuid4())
    request_marker = uuid.uuid4().hex
    lane_inventory = [
        {"ordinal": ordinal, "namespaces": {
            "workspace": str(uuid.uuid4()), "state": str(uuid.uuid4()),
            "log": str(uuid.uuid4()), "checkpoint": str(uuid.uuid4()),
        }}
        for ordinal in range(1, len(candidates) + 1)
    ]
    lane_set: AuthoringLaneSet | None = None
    staging_root: Path | None = None
    final_root: Path | None = None
    interrupted = False
    provisioning = False
    try:
        async with db.begin():
            draft = await task_authoring._load_draft(db, draft_id)
            if draft is None:
                raise LaneSetupError("draft_not_found")
            if draft.revision != payload.base_revision:
                raise LaneSetupError("stale_revision")
            if draft.validation_status != "ready" or task_authoring.blocking_issues(task_authoring._issues_from_draft(draft)):
                raise LaneSetupError("draft_not_ready")
            lane_set = AuthoringLaneSet(
                id=lane_set_id,
                draft_id=draft.id,
                draft_revision=draft.revision,
                frozen_snapshot_json=jsonable_encoder(task_authoring._snapshot(draft)),
                initialization_state="provisioning",
            )
            for inventory, (spec, version, parameters) in zip(lane_inventory, candidates, strict=True):
                namespaces = inventory["namespaces"]
                lane_set.lanes.append(AuthoringLane(
                    ordinal=inventory["ordinal"], label=f"Lane {inventory['ordinal']}",
                    adapter_id=spec.id, adapter_version=version,
                    adapter_snapshot_json=_adapter_snapshot(spec, version),
                    generation_parameters_json=parameters, environment_policy_id=spec.environment_policy_id,
                    workspace_namespace=namespaces["workspace"], state_namespace=namespaces["state"],
                    log_namespace=namespaces["log"], checkpoint_namespace=namespaces["checkpoint"],
                ))
            db.add(lane_set)
            provisioning = True
        interrupted = True
        _fault_hook("provisioning_committed")
        interrupted = False

        staging_root = _staging_root(request_marker)
        _provision_namespaces(lane_set_id, request_marker, lane_inventory)
        _verify_inventory(staging_root, lane_set_id, request_marker, lane_inventory)
        interrupted = True
        _fault_hook("staging_verified")
        interrupted = False

        final_root = _owned_root(lane_set_id)
        if final_root.exists():
            raise LaneSetupError("namespace_root_collision")
        _publish_namespace_root(staging_root, final_root)
        staging_root = None
        _verify_inventory(final_root, lane_set_id, request_marker, lane_inventory)
        interrupted = True
        _fault_hook("final_published")
        interrupted = False

        async with db.begin():
            lane_set.initialization_state = "ready"
        provisioning = False
        response = _ready_response(lane_set)
        if response is None:
            raise LaneSetupError("namespace_inventory_incomplete")
        interrupted = True
        _fault_hook("ready_committed")
        interrupted = False
        return response
    except IntegrityError:
        await db.rollback()
        response = await _await_existing_lane_set(db, draft_id, payload.base_revision)
        if response is not None:
            return response
        raise LaneSetupError("lane_set_provisioning") from None
    except OSError as error:
        await db.rollback()
        response = await _await_existing_lane_set(db, draft_id, payload.base_revision)
        if response is not None:
            return response
        # The author only sees an opaque code, so the operator needs the failing syscall on record.
        logger.warning("lane namespace provisioning failed for set %s", lane_set_id, exc_info=True)
        raise LaneSetupError("namespace_provisioning_failed") from error
    except LaneSetupError as error:
        if error.code == "namespace_root_collision":
            await db.rollback()
            response = await _await_existing_lane_set(db, draft_id, payload.base_revision)
            if response is not None:
                return response
        raise
    finally:
        if lane_set is not None and not interrupted and provisioning:
            await db.rollback()
            async with db.begin():
                current = await db.get(AuthoringLaneSet, lane_set_id)
                if current is not None and current.initialization_state == "provisioning":
                    await db.delete(current)
        if not interrupted:
            if staging_root is not None:
                _remove_owned_root(staging_root, lane_set_id, request_marker, lane_inventory)
            if final_root is not None and final_root.exists() and lane_set is not None and lane_set.initialization_state != "ready":
                _remove_owned_root(final_root, lane_set_id, request_marker, lane_inventory)


async def recover_authoring_lane_provisioning(
    db: AsyncSession,
    *,
    startup: bool = False,
    now: datetime | None = None,
) -> None:
    """Finish or compensate durable provisioning rows without claiming a cross-resource transaction."""
    result = await db.execute(
        select(AuthoringLaneSet)
        .where(AuthoringLaneSet.initialization_state == "provisioning")
        .options(selectinload(AuthoringLaneSet.lanes))
    )
    lane_sets = list(result.unique().scalars())
    for lane_set in lane_sets:
        inventory = _persisted_inventory(lane_set)
        final_root = _owned_root(lane_set.id)
        staging_root = None
        staging_base = _owned_base() / ".staging"
        if inventory is not None and staging_base.is_dir() and not staging_base.is_symlink():
            for candidate in staging_base.iterdir():
                marker = _read_inventory(candidate)
                if (
                    candidate.is_dir() and not candidate.is_symlink() and marker
                    and marker.get("lane_set_id") == lane_set.id
                    and marker.get("lanes") == inventory
                ):
                    request_marker = marker.get("request_marker")
                    if isinstance(request_marker, str):
                        try:
                            _verify_inventory(candidate, lane_set.id, request_marker, inventory)
                        except LaneSetupError:
                            continue
                        staging_root = candidate
                        break
        if inventory is not None and _verified_inventory(lane_set, final_root) is not None:
            lane_set.initialization_state = "ready"
            await db.commit()
            continue
        if staging_root is not None and not final_root.exists():
            marker = _read_inventory(staging_root)
            request_marker = marker.get("request_marker") if marker else None
            if isinstance(request_marker, str) and request_marker:
                try:
                    _publish_namespace_root(staging_root, final_root)
                except OSError:
                    # Windows reports a destination directory that already exists and a destination
                    # held open by another process with the same error, and the first case means a
                    # competing pass published this very inventory while we were deciding to.
                    if _verified_inventory(lane_set, final_root) is None:
                        logger.warning(
                            "could not publish recovered namespaces for lane set %s", lane_set.id, exc_info=True,
                        )
                        raise
                if _verified_inventory(lane_set, final_root) is not None:
                    lane_set.initialization_state = "ready"
                    await db.commit()
                    continue
        reference = now or datetime.now(timezone.utc)
        updated = _timezone_aware(lane_set.updated_at)
        if not startup and (reference - updated).total_seconds() < 30:
            continue
        marker = _read_inventory(staging_root) if staging_root is not None else None
        if marker and isinstance(marker.get("request_marker"), str):
            _remove_owned_root(staging_root, lane_set.id, marker["request_marker"], inventory or [])
        marker = _read_inventory(final_root)
        if marker and isinstance(marker.get("request_marker"), str):
            _remove_owned_root(final_root, lane_set.id, marker["request_marker"], inventory or [])
        await db.delete(lane_set)
        await db.commit()


async def get_lane_set(db: AsyncSession, draft_id: str, lane_set_id: str) -> dict | None:
    result = await db.execute(
        select(AuthoringLaneSet)
        .where(AuthoringLaneSet.id == lane_set_id, AuthoringLaneSet.draft_id == draft_id)
        .options(selectinload(AuthoringLaneSet.lanes))
    )
    lane_set = result.unique().scalar_one_or_none()
    return _ready_response(lane_set) if lane_set else None


async def get_current_lane_set(db: AsyncSession, draft_id: str, revision: int) -> dict | None:
    lane_set = await _existing_lane_set(db, draft_id, revision)
    return _ready_response(lane_set) if lane_set else None

"""Durable, ID-only round execution for frozen authoring lanes."""

import asyncio
import hashlib
import json
import os
import secrets
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import AuthoringAttemptEvent, AuthoringCheckpoint, AuthoringLane, AuthoringLaneExecution, AuthoringLaneSet, AuthoringRoundAttempt
from app.config import settings
from app.services import authoring_adapters, authoring_lanes
from app.services.owned_process import OwnedProcessSpec, run_owned_process


class AuthoringExecutionError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _lane_paths(lane_set_id: str, ordinal: int) -> tuple[Path, Path]:
    root = authoring_lanes._owned_root(lane_set_id) / f"lane-{ordinal}"
    workspace = (root / "workspace").resolve()
    checkpoints = (root / "checkpoints").resolve()
    if not workspace.is_relative_to(root.resolve()) or not checkpoints.is_relative_to(root.resolve()):
        raise AuthoringExecutionError("workspace_invalid")
    return workspace, checkpoints


def _round_prompt(lane_set: AuthoringLaneSet, position: int) -> str:
    rounds = lane_set.frozen_snapshot_json.get("rounds", []) if isinstance(lane_set.frozen_snapshot_json, dict) else []
    for ordinal, round_data in enumerate(rounds, start=1):
        if isinstance(round_data, dict) and round_data.get("position", ordinal) == position and isinstance(round_data.get("prompt"), str):
            return round_data["prompt"]
    raise AuthoringExecutionError("round_not_found")


def _snapshot_invocation(lane: AuthoringLane, workspace: Path, prompt: str) -> tuple[str, list[str], dict[str, str], bytes]:
    snapshot = lane.adapter_snapshot_json
    if not isinstance(snapshot, dict):
        raise AuthoringExecutionError("adapter_unavailable")
    binary, argv, allowlist = snapshot.get("binary"), snapshot.get("argv"), snapshot.get("environment_allowlist")
    if not isinstance(binary, str) or not binary or not isinstance(argv, list) or not all(isinstance(value, str) for value in argv):
        raise AuthoringExecutionError("adapter_unavailable")
    if snapshot.get("prompt_transport") != "stdin" or snapshot.get("cwd_binding") != "workspace":
        raise AuthoringExecutionError("adapter_unavailable")
    if not isinstance(allowlist, list) or not all(isinstance(value, str) for value in allowlist):
        raise AuthoringExecutionError("adapter_unavailable")
    if workspace.is_symlink() or not workspace.is_dir():
        raise AuthoringExecutionError("workspace_invalid")
    return binary, argv, {key: os.environ[key] for key in allowlist if key in os.environ}, prompt.encode("utf-8")


async def _run_owned_process(binary: str, argv: list[str], workspace: Path, env: dict[str, str], stdin: bytes) -> tuple[int | None, list[str], int, int, bool]:
    result = await run_owned_process(OwnedProcessSpec(
        binary=binary,
        argv=tuple(argv),
        cwd=workspace,
        env=env,
        stdin=stdin,
        wall_timeout_seconds=settings.authoring_attempt_wall_timeout_seconds,
        log_max_bytes=settings.authoring_log_max_bytes,
    ))
    return result.exit_code, result.lines, result.line_count, result.byte_count, result.log_truncated


def _publish_checkpoint(workspace: Path, checkpoints: Path, attempt: AuthoringRoundAttempt) -> tuple[str, str, str, int]:
    if not (workspace / "index.html").is_file() or (workspace / "index.html").is_symlink():
        raise AuthoringExecutionError("index_missing")
    checkpoints.mkdir(parents=True, exist_ok=True)
    stage = checkpoints / f".stage-{attempt.id}"
    final = checkpoints / f"cp-{attempt.round_position}-{attempt.id}"
    if stage.exists() or final.exists():
        raise AuthoringExecutionError("checkpoint_collision")
    stage.mkdir()
    manifest = []
    try:
        for source in sorted(workspace.rglob("*")):
            if source.is_symlink():
                raise AuthoringExecutionError("checkpoint_symlink")
            if not source.is_file():
                continue
            relative = source.relative_to(workspace)
            target = stage / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            payload = target.read_bytes()
            manifest.append({"path": relative.as_posix(), "sha256": _hash_bytes(payload), "size": len(payload)})
        if not (stage / "index.html").is_file():
            raise AuthoringExecutionError("index_missing")
        manifest_bytes = json.dumps(manifest, separators=(",", ":"), sort_keys=True).encode("utf-8")
        (stage / ".manifest.json").write_bytes(manifest_bytes)
        artifact_bytes = b"".join(f"{item['path']}:{item['sha256']}\n".encode("utf-8") for item in manifest)
        os.replace(stage, final)
        if not (final / "index.html").is_file() or (final / "index.html").is_symlink():
            raise AuthoringExecutionError("checkpoint_invalid")
        return _hash_bytes(manifest_bytes), _hash_bytes(artifact_bytes), "index.html", len(manifest)
    except Exception:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
        raise


def _checkpoint_path(checkpoints: Path, checkpoint: AuthoringCheckpoint) -> Path:
    return checkpoints / f"cp-{checkpoint.round_position}-{checkpoint.attempt_id}"


def _verify_checkpoint(checkpoints: Path, checkpoint: AuthoringCheckpoint) -> bool:
    root = _checkpoint_path(checkpoints, checkpoint)
    manifest_path = root / ".manifest.json"
    if root.is_symlink() or not root.is_dir() or not manifest_path.is_file() or manifest_path.is_symlink():
        return False
    try:
        raw = manifest_path.read_bytes()
        manifest = json.loads(raw)
        if not isinstance(manifest, list) or _hash_bytes(raw) != checkpoint.manifest_sha256:
            return False
        artifact = []
        for item in manifest:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not isinstance(item.get("sha256"), str):
                return False
            source = (root / item["path"]).resolve()
            if not source.is_relative_to(root.resolve()) or not source.is_file() or source.is_symlink():
                return False
            payload = source.read_bytes()
            if _hash_bytes(payload) != item["sha256"] or len(payload) != item.get("size"):
                return False
            artifact.append(f"{item['path']}:{item['sha256']}\n".encode("utf-8"))
        return (root / checkpoint.entry_path).is_file() and _hash_bytes(b"".join(artifact)) == checkpoint.artifact_sha256
    except (OSError, ValueError, json.JSONDecodeError):
        return False


def _restore_checkpoint(workspace: Path, checkpoints: Path, checkpoint: AuthoringCheckpoint) -> None:
    source = _checkpoint_path(checkpoints, checkpoint)
    if not _verify_checkpoint(checkpoints, checkpoint):
        raise AuthoringExecutionError("checkpoint_invalid")
    replacement = workspace.with_name(f"{workspace.name}.restore-{uuid.uuid4().hex}")
    shutil.copytree(source, replacement, ignore=shutil.ignore_patterns(".manifest.json"))
    if workspace.exists():
        shutil.rmtree(workspace)
    os.replace(replacement, workspace)


async def _append_event(db: AsyncSession, attempt: AuthoringRoundAttempt, event_type: str, generation: int, *, from_status: str | None = None, to_status: str | None = None, reason_code: str | None = None) -> None:
    sequence = (await db.scalar(select(func.count(AuthoringAttemptEvent.id)).where(AuthoringAttemptEvent.attempt_id == attempt.id))) + 1
    db.add(AuthoringAttemptEvent(attempt_id=attempt.id, sequence=sequence, event_type=event_type, from_status=from_status, to_status=to_status, reason_code=reason_code, state_generation=generation))


async def _load_lane(db: AsyncSession, draft_id: str, lane_set_id: str, lane_id: str) -> tuple[AuthoringLaneSet, AuthoringLane]:
    result = await db.execute(
        select(AuthoringLaneSet)
        .where(AuthoringLaneSet.id == lane_set_id, AuthoringLaneSet.draft_id == draft_id)
        .options(
            selectinload(AuthoringLaneSet.lanes).selectinload(AuthoringLane.execution),
        )
    )
    lane_set = result.unique().scalar_one_or_none()
    lane = next((item for item in lane_set.lanes if item.id == lane_id), None) if lane_set else None
    if lane_set is None or lane is None:
        raise AuthoringExecutionError("not_found")
    return lane_set, lane


async def start_round_attempt(db: AsyncSession, draft_id: str, lane_set_id: str, lane_id: str, round_position: int, expected_draft_revision: int, expected_state_generation: int) -> dict:
    lane_set, lane = await _load_lane(db, draft_id, lane_set_id, lane_id)
    if lane_set.draft_revision != expected_draft_revision:
        raise AuthoringExecutionError("stale_revision")
    if lane_set.initialization_state != "ready" or round_position < 1:
        raise AuthoringExecutionError("lane_unavailable")
    spec = authoring_adapters.get_authoring_adapter_spec(lane.adapter_id)
    if spec is None:
        raise AuthoringExecutionError("adapter_unavailable")
    availability = await authoring_adapters.authoring_adapter_status(spec)
    if not availability.eligible or not availability.version:
        raise AuthoringExecutionError("adapter_unavailable")
    execution = lane.execution or AuthoringLaneExecution(lane_id=lane.id)
    if lane.execution is None:
        db.add(execution)
        await db.flush()
    if execution.state_generation != expected_state_generation or execution.status not in {"ready", "succeeded", "failed", "cancelled", "timed_out", "interrupted"} or execution.next_round_position != round_position:
        raise AuthoringExecutionError("stale_state")
    prompt = _round_prompt(lane_set, round_position)
    ordinal = (await db.scalar(select(func.count(AuthoringRoundAttempt.id)).where(AuthoringRoundAttempt.lane_id == lane.id, AuthoringRoundAttempt.round_position == round_position))) + 1
    predecessor = (await db.scalar(select(AuthoringCheckpoint).where(AuthoringCheckpoint.lane_id == lane.id, AuthoringCheckpoint.round_position == round_position - 1))) if round_position > 1 else None
    workspace, checkpoints = _lane_paths(lane_set.id, lane.ordinal)
    if round_position > 1:
        if predecessor is None:
            raise AuthoringExecutionError("predecessor_missing")
        try:
            _restore_checkpoint(workspace, checkpoints, predecessor)
        except AuthoringExecutionError:
            execution.status, execution.active_attempt_id, execution.blocking_reason_code = "blocked", None, "checkpoint_invalid"
            await db.commit()
            raise
    attempt = AuthoringRoundAttempt(lane_id=lane.id, round_position=round_position, attempt_ordinal=ordinal, status="starting", predecessor_checkpoint_id=predecessor.id if predecessor else None, prompt_sha256=_hash_bytes(prompt.encode("utf-8")), adapter_id=lane.adapter_id, adapter_version=lane.adapter_version, generation_parameters_json=lane.generation_parameters_json, environment_policy_id=lane.environment_policy_id, owner_token=secrets.token_hex(16), started_at=_now())
    db.add(attempt)
    execution.status, execution.active_attempt_id, execution.state_generation = "starting", attempt.id, execution.state_generation + 1
    await _append_event(db, attempt, "admitted", execution.state_generation, to_status="starting")
    await db.commit()
    try:
        binary, argv, env, stdin = _snapshot_invocation(lane, workspace, prompt)
        exit_code, lines, line_count, byte_count, truncated = await _run_owned_process(binary, argv, workspace, env, stdin)
        attempt.log_tail_json, attempt.log_line_count, attempt.log_byte_count, attempt.log_truncated = lines, line_count, byte_count, truncated
        attempt.exit_code = exit_code
        if exit_code is None:
            raise AuthoringExecutionError("wall_timeout")
        if exit_code != 0:
            raise AuthoringExecutionError("process_failed")
        manifest_sha, artifact_sha, entry_path, file_count = _publish_checkpoint(workspace, checkpoints, attempt)
        checkpoint = AuthoringCheckpoint(lane_id=lane.id, round_position=round_position, attempt_id=attempt.id, predecessor_checkpoint_id=attempt.predecessor_checkpoint_id, prompt_sha256=attempt.prompt_sha256, manifest_sha256=manifest_sha, artifact_sha256=artifact_sha, entry_path=entry_path, file_count=file_count)
        db.add(checkpoint)
        attempt.status, attempt.finished_at = "succeeded", _now()
        execution.status, execution.active_attempt_id, execution.next_round_position, execution.state_generation = "succeeded", None, round_position + 1, execution.state_generation + 1
        await _append_event(db, attempt, "published", execution.state_generation, from_status="starting", to_status="succeeded")
        await db.commit()
    except AuthoringExecutionError as error:
        terminal_status = "timed_out" if error.code == "wall_timeout" else "failed"
        attempt.status, attempt.terminal_reason, attempt.finished_at = terminal_status, error.code, _now()
        execution.status, execution.active_attempt_id, execution.state_generation = terminal_status, None, execution.state_generation + 1
        await _append_event(db, attempt, "terminal", execution.state_generation, from_status="starting", to_status=terminal_status, reason_code=error.code)
        await db.commit()
        raise
    except asyncio.CancelledError:
        attempt.status, attempt.terminal_reason, attempt.finished_at = "cancelled", "cancelled", _now()
        execution.status, execution.active_attempt_id, execution.state_generation = "cancelled", None, execution.state_generation + 1
        await _append_event(db, attempt, "terminal", execution.state_generation, from_status="starting", to_status="cancelled", reason_code="cancelled")
        await db.commit()
        raise
    return {"attempt_id": attempt.id, "state_generation": execution.state_generation}


async def retry_attempt(db: AsyncSession, draft_id: str, lane_set_id: str, attempt_id: str, expected_draft_revision: int, expected_state_generation: int) -> dict:
    attempt = await db.scalar(select(AuthoringRoundAttempt).where(AuthoringRoundAttempt.id == attempt_id))
    if attempt is None or attempt.status not in {"failed", "cancelled", "timed_out", "interrupted"}:
        raise AuthoringExecutionError("stale_state")
    lane_set, lane = await _load_lane(db, draft_id, lane_set_id, attempt.lane_id)
    return await start_round_attempt(db, draft_id, lane_set.id, lane.id, attempt.round_position, expected_draft_revision, expected_state_generation)


async def resume_lane(db: AsyncSession, draft_id: str, lane_set_id: str, lane_id: str, expected_draft_revision: int, expected_state_generation: int) -> dict:
    lane_set, lane = await _load_lane(db, draft_id, lane_set_id, lane_id)
    execution = lane.execution
    if execution is None:
        raise AuthoringExecutionError("stale_state")
    return await start_round_attempt(db, draft_id, lane_set.id, lane.id, execution.next_round_position, expected_draft_revision, expected_state_generation)


async def cancel_attempt(db: AsyncSession, draft_id: str, lane_set_id: str, attempt_id: str, expected_draft_revision: int, expected_state_generation: int) -> dict:
    attempt = await db.scalar(select(AuthoringRoundAttempt).where(AuthoringRoundAttempt.id == attempt_id))
    if attempt is None:
        raise AuthoringExecutionError("not_found")
    lane_set, lane = await _load_lane(db, draft_id, lane_set_id, attempt.lane_id)
    execution = lane.execution
    if lane_set.draft_revision != expected_draft_revision or execution is None or execution.state_generation != expected_state_generation or execution.active_attempt_id != attempt.id:
        raise AuthoringExecutionError("stale_state")
    attempt.status, attempt.terminal_reason, attempt.finished_at = "cancelled", "cancelled", _now()
    execution.status, execution.active_attempt_id, execution.state_generation = "cancelled", None, execution.state_generation + 1
    await _append_event(db, attempt, "cancelled", execution.state_generation, from_status="cancelling", to_status="cancelled", reason_code="cancelled")
    await db.commit()
    return {"attempt_id": attempt.id, "state_generation": execution.state_generation}


async def recover_authoring_execution(db: AsyncSession) -> None:
    """Rebuild lane truth from durable rows and immutable checkpoint bytes."""
    result = await db.execute(select(AuthoringLane).options(
        selectinload(AuthoringLane.execution),
        selectinload(AuthoringLane.attempts).selectinload(AuthoringRoundAttempt.events),
        selectinload(AuthoringLane.checkpoints),
        selectinload(AuthoringLane.lane_set),
    ))
    for lane in result.unique().scalars():
        execution = lane.execution
        if execution is None:
            continue
        workspace, checkpoints = _lane_paths(lane.lane_set_id, lane.ordinal)
        required = next((checkpoint for checkpoint in lane.checkpoints if checkpoint.round_position == execution.next_round_position - 1), None)
        if required is not None and not _verify_checkpoint(checkpoints, required):
            if execution.status != "blocked" or execution.blocking_reason_code != "checkpoint_invalid":
                execution.status, execution.active_attempt_id, execution.blocking_reason_code = "blocked", None, "checkpoint_invalid"
                active = next((item for item in lane.attempts if item.id == execution.active_attempt_id), None)
                if active is not None:
                    await _append_event(db, active, "recovery_blocked", execution.state_generation, reason_code="checkpoint_invalid")
            continue
        if execution.status in {"starting", "running", "cancelling"}:
            attempt = next((item for item in lane.attempts if item.id == execution.active_attempt_id), None)
            if attempt is None:
                attempt = next((item for item in reversed(lane.attempts) if item.status in {"starting", "running", "cancelling"}), None)
            if attempt is not None and attempt.status in {"starting", "running", "cancelling"}:
                attempt.status, attempt.terminal_reason, attempt.finished_at = "interrupted", "interrupted", _now()
                execution.status, execution.active_attempt_id, execution.state_generation = "interrupted", None, execution.state_generation + 1
                await _append_event(db, attempt, "recovery_interrupted", execution.state_generation, to_status="interrupted", reason_code="interrupted")
    await db.commit()


def _attempt_projection(item: AuthoringRoundAttempt) -> dict:
    return {"id": item.id, "round_position": item.round_position, "attempt_ordinal": item.attempt_ordinal, "status": item.status, "prompt_sha256": item.prompt_sha256, "exit_code": item.exit_code, "terminal_reason": item.terminal_reason, "bounded_log": {"line_count": item.log_line_count, "byte_count": item.log_byte_count, "truncated": item.log_truncated}, "created_at": item.created_at, "started_at": item.started_at, "finished_at": item.finished_at}


def _checkpoint_projection(item: AuthoringCheckpoint) -> dict:
    return {"id": item.id, "round_position": item.round_position, "prompt_sha256": item.prompt_sha256, "manifest_sha256": item.manifest_sha256, "artifact_sha256": item.artifact_sha256, "entry_path": item.entry_path, "file_count": item.file_count, "publish_state": item.publish_state, "published_at": item.published_at}


async def get_execution_projection(db: AsyncSession, draft_id: str, lane_set_id: str) -> dict:
    result = await db.execute(select(AuthoringLaneSet).where(AuthoringLaneSet.id == lane_set_id, AuthoringLaneSet.draft_id == draft_id).options(selectinload(AuthoringLaneSet.lanes).selectinload(AuthoringLane.execution), selectinload(AuthoringLaneSet.lanes).selectinload(AuthoringLane.attempts).selectinload(AuthoringRoundAttempt.events), selectinload(AuthoringLaneSet.lanes).selectinload(AuthoringLane.checkpoints)))
    lane_set = result.unique().scalar_one_or_none()
    if lane_set is None:
        raise AuthoringExecutionError("not_found")
    lanes = []
    for lane in sorted(lane_set.lanes, key=lambda item: item.ordinal):
        execution = lane.execution or AuthoringLaneExecution(lane_id=lane.id)
        blocked = execution.blocking_reason_code == "checkpoint_invalid"
        action = ["refresh_state"] if blocked else ["start"] if execution.status in {"ready", "succeeded", "failed", "cancelled", "timed_out", "interrupted"} else []
        lanes.append({"lane_id": lane.id, "status": execution.status, "next_round_position": execution.next_round_position, "state_generation": execution.state_generation, "attempts": [_attempt_projection(item) for item in reversed(lane.attempts)], "checkpoints": [_checkpoint_projection(item) for item in lane.checkpoints], "available_actions": action, "blocking_reason": {"code": "checkpoint_invalid", "message": "Checkpoint verification failed. Restore the verified checkpoint before continuing."} if blocked else None, "preview_url": None})
    return {"lane_set_id": lane_set.id, "draft_id": lane_set.draft_id, "draft_revision": lane_set.draft_revision, "lanes": lanes}

"""Durable, ID-only round execution for frozen authoring lanes."""

import asyncio
import hashlib
import json
import os
import secrets
import shutil
import signal
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import AuthoringCheckpoint, AuthoringLane, AuthoringLaneExecution, AuthoringLaneSet, AuthoringRoundAttempt
from app.services import authoring_adapters, authoring_lanes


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


async def _run_owned_process(binary: str, argv: list[str], workspace: Path, env: dict[str, str], stdin: bytes) -> tuple[int, list[str], int, int, bool]:
    kwargs = {"cwd": str(workspace), "env": env, "stdin": asyncio.subprocess.PIPE, "stdout": asyncio.subprocess.PIPE, "stderr": asyncio.subprocess.PIPE}
    if os.name != "nt":
        process = await asyncio.create_subprocess_exec(binary, *argv, start_new_session=True, **kwargs)
    else:
        process = await asyncio.create_subprocess_exec(binary, *argv, **kwargs)
    assert process.stdin is not None
    process.stdin.write(stdin)
    await process.stdin.drain()
    process.stdin.close()
    stdout, stderr = await process.communicate()
    lines = (stdout + stderr).decode("utf-8", errors="replace").splitlines()
    total_lines, total_bytes = len(lines), len(stdout) + len(stderr)
    retained: list[str] = []
    retained_bytes = 0
    for line in reversed(lines):
        encoded = (line + "\n").encode("utf-8")
        if len(retained) >= 200 or retained_bytes + len(encoded) > 24 * 1024:
            break
        retained.append(line)
        retained_bytes += len(encoded)
    retained.reverse()
    return process.returncode or 0, retained, total_lines, total_bytes, len(retained) != total_lines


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
    if execution.state_generation != expected_state_generation or execution.status not in {"ready", "succeeded"} or execution.next_round_position != round_position:
        raise AuthoringExecutionError("stale_state")
    prompt = _round_prompt(lane_set, round_position)
    ordinal = (await db.scalar(select(func.count(AuthoringRoundAttempt.id)).where(AuthoringRoundAttempt.lane_id == lane.id, AuthoringRoundAttempt.round_position == round_position))) + 1
    predecessor = (await db.scalar(select(AuthoringCheckpoint).where(AuthoringCheckpoint.lane_id == lane.id, AuthoringCheckpoint.round_position == round_position - 1))) if round_position > 1 else None
    if round_position > 1 and predecessor is None:
        raise AuthoringExecutionError("predecessor_missing")
    attempt = AuthoringRoundAttempt(lane_id=lane.id, round_position=round_position, attempt_ordinal=ordinal, status="starting", predecessor_checkpoint_id=predecessor.id if predecessor else None, prompt_sha256=_hash_bytes(prompt.encode("utf-8")), adapter_id=lane.adapter_id, adapter_version=lane.adapter_version, generation_parameters_json=lane.generation_parameters_json, environment_policy_id=lane.environment_policy_id, owner_token=secrets.token_hex(16), started_at=_now())
    db.add(attempt)
    execution.status, execution.active_attempt_id, execution.state_generation = "starting", attempt.id, execution.state_generation + 1
    await db.commit()
    workspace, checkpoints = _lane_paths(lane_set.id, lane.ordinal)
    try:
        binary, argv, env, stdin = _snapshot_invocation(lane, workspace, prompt)
        exit_code, lines, line_count, byte_count, truncated = await _run_owned_process(binary, argv, workspace, env, stdin)
        attempt.log_tail_json, attempt.log_line_count, attempt.log_byte_count, attempt.log_truncated = lines, line_count, byte_count, truncated
        attempt.exit_code = exit_code
        if exit_code != 0:
            raise AuthoringExecutionError("process_failed")
        manifest_sha, artifact_sha, entry_path, file_count = _publish_checkpoint(workspace, checkpoints, attempt)
        checkpoint = AuthoringCheckpoint(lane_id=lane.id, round_position=round_position, attempt_id=attempt.id, predecessor_checkpoint_id=attempt.predecessor_checkpoint_id, prompt_sha256=attempt.prompt_sha256, manifest_sha256=manifest_sha, artifact_sha256=artifact_sha, entry_path=entry_path, file_count=file_count)
        db.add(checkpoint)
        attempt.status, attempt.finished_at = "succeeded", _now()
        execution.status, execution.active_attempt_id, execution.next_round_position, execution.state_generation = "succeeded", None, round_position + 1, execution.state_generation + 1
        await db.commit()
    except AuthoringExecutionError as error:
        attempt.status, attempt.terminal_reason, attempt.finished_at = "failed", error.code, _now()
        execution.status, execution.active_attempt_id, execution.state_generation = "failed", None, execution.state_generation + 1
        await db.commit()
        raise
    return {"attempt_id": attempt.id, "state_generation": execution.state_generation}


def _attempt_projection(item: AuthoringRoundAttempt) -> dict:
    return {"id": item.id, "round_position": item.round_position, "attempt_ordinal": item.attempt_ordinal, "status": item.status, "prompt_sha256": item.prompt_sha256, "exit_code": item.exit_code, "terminal_reason": item.terminal_reason, "bounded_log": {"line_count": item.log_line_count, "byte_count": item.log_byte_count, "truncated": item.log_truncated}, "created_at": item.created_at, "started_at": item.started_at, "finished_at": item.finished_at}


def _checkpoint_projection(item: AuthoringCheckpoint) -> dict:
    return {"id": item.id, "round_position": item.round_position, "prompt_sha256": item.prompt_sha256, "manifest_sha256": item.manifest_sha256, "artifact_sha256": item.artifact_sha256, "entry_path": item.entry_path, "file_count": item.file_count, "publish_state": item.publish_state, "published_at": item.published_at}


async def get_execution_projection(db: AsyncSession, draft_id: str, lane_set_id: str) -> dict:
    result = await db.execute(select(AuthoringLaneSet).where(AuthoringLaneSet.id == lane_set_id, AuthoringLaneSet.draft_id == draft_id).options(selectinload(AuthoringLaneSet.lanes).selectinload(AuthoringLane.execution), selectinload(AuthoringLaneSet.lanes).selectinload(AuthoringLane.attempts), selectinload(AuthoringLaneSet.lanes).selectinload(AuthoringLane.checkpoints)))
    lane_set = result.unique().scalar_one_or_none()
    if lane_set is None:
        raise AuthoringExecutionError("not_found")
    lanes = []
    for lane in sorted(lane_set.lanes, key=lambda item: item.ordinal):
        execution = lane.execution or AuthoringLaneExecution(lane_id=lane.id)
        action = ["start"] if execution.status in {"ready", "succeeded"} else []
        lanes.append({"lane_id": lane.id, "status": execution.status, "next_round_position": execution.next_round_position, "state_generation": execution.state_generation, "attempts": [_attempt_projection(item) for item in reversed(lane.attempts)], "checkpoints": [_checkpoint_projection(item) for item in lane.checkpoints], "available_actions": action})
    return {"lane_set_id": lane_set.id, "draft_id": lane_set.draft_id, "draft_revision": lane_set.draft_revision, "lanes": lanes}

"""Backfill schema 2 Qoder same-session outputs into archive-v3 packages."""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import uuid
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services.archive_package_v3 import (  # noqa: E402
    PACKAGE_FINAL_NAME,
    PACKAGE_STAGE_NAME,
    ArchivePackageV3Error,
    atomic_write_bytes,
    atomic_write_json,
    finalize_package,
    find_qoder_session_file,
    parse_qoder_session,
    publish_checkpoint,
    safe_relative_path,
    session_slice_dict,
    sha256_file,
    snapshot_session_file,
    verify_checkpoint,
    verify_package,
    write_session_slice,
)
from app.services.archive_package_v3 import (
    file_reference as _package_reference,
)
from scripts.run_archive_tasks import (  # noqa: E402
    build_id_for_harness,
    TaskOutputLock,
    sha256_tree,
)

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif")
SKIP_DIRECTORIES = {"node_modules", ".git", ".venv", "__pycache__"}
TERMINAL_ROUND_STATES = {"complete", "failed"}
TERMINAL_ATTEMPT_STATES = {"finished", "interrupted"}


class BackfillError(ValueError):
    """A stable backfill failure that is safe to print."""

    def __init__(self, code: str, detail: str | None = None):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass(frozen=True, slots=True)
class SourceFile:
    path: str
    size: int
    mode: int
    mtime_ns: int
    sha256: str


@dataclass(frozen=True, slots=True)
class EventLine:
    start: int
    end: int
    line: int
    event: dict[str, Any] | None


def _event_type(event: dict[str, Any]) -> str:
    for key in ("type", "eventType", "event_type", "kind", "name"):
        value = event.get(key)
        if isinstance(value, str) and value:
            return value.casefold().replace("_", "-")
    return "unknown"


def _walk(value: object):
    yield value
    if isinstance(value, dict):
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)


def _credential_path(relative: Path) -> bool:
    names = {part.casefold() for part in relative.parts}
    filename = relative.name.casefold()
    return bool(
        filename == ".env"
        or filename.startswith(".env.")
        or filename in {
            "credentials",
            "credentials.json",
            "secrets.json",
            "id_rsa",
            "id_ed25519",
        }
        or any(part in {".aws", ".qoder", ".ssh"} for part in names)
    )


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _regular_file(path: Path, *, code: str = "source_file_invalid") -> os.stat_result:
    try:
        details = path.lstat()
    except OSError as error:
        raise BackfillError(code, str(path)) from error
    if path.is_symlink() or not stat.S_ISREG(details.st_mode):
        raise BackfillError(code, str(path))
    return details


def _secure_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)


def _copy_regular(source: Path, destination: Path) -> None:
    before = _regular_file(source)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with source.open("rb") as reader, destination.open("xb") as writer:
        opened = os.fstat(reader.fileno())
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise BackfillError("source_changed", str(source))
        shutil.copyfileobj(reader, writer, length=1024 * 1024)
        writer.flush()
        os.fsync(writer.fileno())
    os.chmod(destination, 0o600)
    after = _regular_file(source)
    if (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ) != (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    ):
        raise BackfillError("source_changed", str(source))


def _source_paths(task_output: Path) -> Iterable[tuple[str, Path]]:
    report = task_output / "report.json"
    _regular_file(report, code="report_missing")
    yield "report.json", report
    for directory_name in ("artifacts", "ws"):
        directory = task_output / directory_name
        try:
            details = directory.lstat()
        except OSError as error:
            raise BackfillError("source_tree_missing", str(directory)) from error
        if directory.is_symlink() or not stat.S_ISDIR(details.st_mode):
            raise BackfillError("source_tree_invalid", str(directory))
        for current, directories, names in os.walk(directory, followlinks=False):
            current_path = Path(current)
            kept = []
            for name in sorted(directories):
                child = current_path / name
                child_details = child.lstat()
                if child.is_symlink() or not stat.S_ISDIR(child_details.st_mode):
                    raise BackfillError("source_special_file", str(child))
                relative = child.relative_to(task_output)
                if _credential_path(relative):
                    raise BackfillError("sensitive_source", relative.as_posix())
                kept.append(name)
            directories[:] = kept
            for name in sorted(names):
                path = current_path / name
                relative_path = path.relative_to(task_output)
                if _credential_path(relative_path):
                    raise BackfillError("sensitive_source", relative_path.as_posix())
                _regular_file(path)
                yield relative_path.as_posix(), path


def snapshot_source(task_output: Path) -> dict[str, SourceFile]:
    snapshot: dict[str, SourceFile] = {}
    for relative, path in _source_paths(task_output):
        details = path.stat()
        snapshot[relative] = SourceFile(
            path=relative,
            size=details.st_size,
            mode=stat.S_IMODE(details.st_mode),
            mtime_ns=details.st_mtime_ns,
            sha256=sha256_file(path),
        )
    return snapshot


@functools.lru_cache(maxsize=1)
def generator_fingerprints() -> dict[str, str]:
    paths = {
        "backfill_archive_v3.py": Path(__file__),
        "archive_package_v3.py": ROOT / "app" / "services" / "archive_package_v3.py",
        "run_archive_tasks.py": ROOT / "scripts" / "run_archive_tasks.py",
    }
    return {name: sha256_file(path) for name, path in paths.items()}


def source_snapshot_sha256(snapshot: dict[str, SourceFile]) -> str:
    payload = {
        path: asdict(item)
        for path, item in sorted(snapshot.items())
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def validate_source_unchanged(
    task_output: Path, baseline: dict[str, SourceFile]
) -> None:
    current = snapshot_source(task_output)
    if current != baseline:
        changed = sorted(set(current) ^ set(baseline))
        changed.extend(
            path for path in sorted(set(current) & set(baseline)) if current[path] != baseline[path]
        )
        raise BackfillError("source_changed", changed[0] if changed else str(task_output))


def _valid_uuid4(value: object) -> bool:
    try:
        parsed = uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return False
    return parsed.version == 4 and str(parsed) == str(value).casefold()


def load_schema2_report(task_output: Path) -> dict[str, Any]:
    try:
        report = json.loads((task_output / "report.json").read_bytes())
    except (OSError, json.JSONDecodeError) as error:
        raise BackfillError("report_invalid", str(task_output / "report.json")) from error
    if not isinstance(report, dict) or report.get("schema_version") != 2:
        raise BackfillError("report_schema_not_2", str(task_output))
    if report.get("session_mode") != "same":
        raise BackfillError("session_mode_not_same", str(task_output))
    if not _valid_uuid4(report.get("session_id")):
        raise BackfillError("invalid_session_id", str(task_output))
    rounds = report.get("rounds")
    if not isinstance(rounds, list) or not rounds:
        raise BackfillError("rounds_invalid", str(task_output))
    inputs = report.get("inputs")
    input_prompts = inputs.get("prompts") if isinstance(inputs, dict) else None
    if not isinstance(input_prompts, list) or len(input_prompts) != len(rounds):
        raise BackfillError("input_prompts_invalid", str(task_output))
    for expected_round, record in enumerate(rounds, 1):
        if not isinstance(record, dict) or record.get("round") != expected_round:
            raise BackfillError("round_invalid", f"{task_output}: round {expected_round}")
        if record.get("status") not in TERMINAL_ROUND_STATES:
            raise BackfillError("round_not_terminal", f"{task_output}: round {expected_round}")
        input_prompt = input_prompts[expected_round - 1]
        if (
            not isinstance(input_prompt, dict)
            or input_prompt.get("round") != expected_round
            or input_prompt.get("file") != record.get("prompt_file")
            or input_prompt.get("sha256") != record.get("prompt_sha256")
        ):
            raise BackfillError(
                "prompt_provenance_mismatch",
                f"{task_output}: round {expected_round}",
            )
        expected_snapshot = f"artifacts/round{expected_round:02d}_index.html"
        if (
            record.get("status") == "complete"
            and record.get("snapshot") != expected_snapshot
        ):
            raise BackfillError(
                "snapshot_provenance_mismatch",
                f"{task_output}: round {expected_round}",
            )
        attempts = record.get("attempts")
        if not isinstance(attempts, list) or not attempts:
            raise BackfillError("attempts_invalid", f"{task_output}: round {expected_round}")
        for expected_attempt, attempt in enumerate(attempts, 1):
            if not isinstance(attempt, dict) or attempt.get("attempt") != expected_attempt:
                raise BackfillError(
                    "attempt_invalid",
                    f"{task_output}: round {expected_round} attempt {expected_attempt}",
                )
            if attempt.get("status") not in TERMINAL_ATTEMPT_STATES:
                raise BackfillError(
                    "attempt_not_terminal",
                    f"{task_output}: round {expected_round} attempt {expected_attempt}",
                )
            if not isinstance(attempt.get("started_at"), str) or not isinstance(
                attempt.get("finished_at"), str
            ):
                raise BackfillError(
                    "attempt_time_missing",
                    f"{task_output}: round {expected_round} attempt {expected_attempt}",
                )
    return report


def flatten_attempts(report: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    return [
        (record, attempt)
        for record in report["rounds"]
        for attempt in record["attempts"]
    ]


def validate_session_file(path: Path, session_id: str, workspace: Path) -> Path:
    path = path.expanduser().resolve()
    _regular_file(path, code="session_missing")
    try:
        with path.open("rb") as handle:
            first_line = handle.readline(1024 * 1024 + 1)
        event = json.loads(first_line)
    except (OSError, json.JSONDecodeError, UnicodeError) as error:
        raise BackfillError("session_header_invalid", str(path)) from error
    directories = event.get("directories") if isinstance(event, dict) else None
    if (
        not isinstance(event, dict)
        or event.get("sessionId") != session_id
        or not isinstance(directories, list)
        or workspace.resolve()
        not in {
            Path(item).expanduser().resolve()
            for item in directories
            if isinstance(item, str) and item
        }
    ):
        raise BackfillError("session_header_mismatch", str(path))
    return path


def locate_session(
    report: dict[str, Any], task_output: Path, explicit: Path | None
) -> Path:
    workspace = task_output / "ws"
    if explicit is not None:
        return validate_session_file(explicit, report["session_id"], workspace)
    try:
        found = find_qoder_session_file(report["session_id"], workspace)
    except ArchivePackageV3Error as error:
        raise BackfillError(error.code, str(task_output)) from error
    return validate_session_file(found, report["session_id"], workspace)


def parse_event_lines(raw: bytes) -> list[EventLine]:
    output: list[EventLine] = []
    offset = 0
    for line_number, line in enumerate(raw.splitlines(keepends=True), 1):
        event = None
        try:
            parsed = json.loads(line)
            if isinstance(parsed, dict):
                event = parsed
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass
        output.append(EventLine(offset, offset + len(line), line_number, event))
        offset += len(line)
    if offset < len(raw):
        output.append(EventLine(offset, len(raw), len(output) + 1, None))
    return output


def _parse_time(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        numeric = float(value)
        return numeric / 1000 if numeric > 10_000_000_000 else numeric
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        try:
            numeric = float(value)
            return numeric / 1000 if numeric > 10_000_000_000 else numeric
        except ValueError:
            return None


def _semantic_markers(lines: list[EventLine]) -> tuple[list[int], list[int]]:
    users: list[int] = []
    prompts: list[int] = []
    for item in lines:
        event = item.event
        if event is None:
            continue
        event_type = _event_type(event)
        if event_type == "last-prompt":
            prompts.append(item.start)
        human_input = event.get("humanInput")
        origin = event.get("origin")
        is_external = bool(
            event_type in {"user", "user-message"}
            and isinstance(event.get("uuid"), str)
            and (
                isinstance(human_input, dict)
                or (isinstance(origin, dict) and origin.get("kind") == "human")
            )
        )
        if is_external:
            users.append(item.start)
    return users, prompts


def reconstruct_invocations(
    raw: bytes, attempts: list[tuple[dict[str, Any], dict[str, Any]]]
) -> tuple[list[dict[str, Any]], list[str]]:
    lines = parse_event_lines(raw)
    runtime: list[tuple[int, object, float | None]] = []
    seen_timestamps: set[str] = set()
    for item in lines:
        event = item.event
        if event is None or _event_type(event) != "runtime-config":
            continue
        timestamp = event.get("timestamp")
        identity = json.dumps(timestamp, sort_keys=True, default=str)
        if identity in seen_timestamps:
            continue
        seen_timestamps.add(identity)
        runtime.append((item.start, timestamp, _parse_time(timestamp)))

    warnings: list[str] = []
    users, prompts = _semantic_markers(lines)
    count = len(attempts)
    runtime_starts = [item[0] for item in runtime]
    if runtime_starts:
        runtime_starts[0] = 0
    exact_count = len(runtime_starts) == count
    semantic_ok = exact_count
    if exact_count:
        for index, ((_, attempt), (_, _, runtime_time)) in enumerate(zip(attempts, runtime)):
            started = _parse_time(attempt.get("started_at"))
            finished = _parse_time(attempt.get("finished_at"))
            if runtime_time is None or started is None or finished is None:
                semantic_ok = False
            elif runtime_time < started - 600 or runtime_time > finished + 600:
                semantic_ok = False
            start = runtime_starts[index]
            end = runtime_starts[index + 1] if index + 1 < count else len(raw)
            if not any(start <= marker < end for marker in users):
                semantic_ok = False
    if exact_count and semantic_ok:
        starts = runtime_starts
        mode = "reconstructed"
        confidence = "high"
    else:
        warnings.append(
            f"invocation boundaries inferred: {len(runtime_starts)} unique runtime-config timestamps for {count} attempts"
        )
        candidates = sorted(set([0, *runtime_starts[1:], *users]))
        if len(candidates) < count:
            raise BackfillError(
                "trace_boundaries_unrecoverable",
                f"{len(candidates)} invocation starts for {count} attempts",
            )
        starts = [0]
        for attempt_index in range(1, count):
            remaining = [value for value in candidates if value > starts[-1]]
            if not remaining:
                raise BackfillError(
                    "trace_boundaries_unrecoverable",
                    f"attempt {attempt_index + 1}",
                )
            target_time = _parse_time(attempts[attempt_index][1].get("started_at"))
            timed = []
            for candidate in remaining:
                event_time = next(
                    (
                        _parse_time(item.event.get("timestamp"))
                        for item in lines
                        if item.start == candidate and item.event is not None
                    ),
                    None,
                )
                if target_time is not None and event_time is not None:
                    timed.append((abs(event_time - target_time), candidate))
            starts.append(min(timed)[1] if timed else remaining[0])
        mode = "inferred"
        confidence = "medium"

    output = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(raw)
        runtime_record = next((item for item in runtime if item[0] == start), None)
        if index == 0 and runtime:
            runtime_record = runtime[0]
        output.append(
            {
                "start": start,
                "end": end,
                "status": mode,
                "confidence": confidence,
                "runtime_timestamp": runtime_record[1] if runtime_record else None,
                "semantic_markers": {
                    "external_users": sum(start <= marker < end for marker in users),
                    "last_prompts": sum(start <= marker < end for marker in prompts),
                },
            }
        )
    return output, warnings


def _write_text(stage: Path, path: Path, value: str) -> None:
    atomic_write_bytes(path, value.encode("utf-8"), root=stage)


def _prompt_bytes(
    task_output: Path,
    round_number: int,
    expected_sha256: object,
) -> bytes:
    path = task_output / "artifacts" / f"round{round_number:02d}_prompt.md"
    _regular_file(path, code="prompt_missing")
    payload = path.read_bytes()
    if not isinstance(expected_sha256, str) or hashlib.sha256(payload).hexdigest() != expected_sha256:
        raise BackfillError("prompt_hash_mismatch", str(path))
    return payload


def _image_candidates(raw: bytes, workspace: Path) -> list[str]:
    found: set[str] = set()
    for line in parse_event_lines(raw):
        event = line.event
        if event is None:
            continue
        for value in _walk(event):
            if (
                not isinstance(value, dict)
                or str(value.get("type", "")).casefold().replace("-", "_")
                != "tool_use"
            ):
                continue
            if str(value.get("name", "")).casefold() != "read":
                continue
            tool_input = value.get("input")
            file_path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
            if (
                isinstance(file_path, str)
                and file_path.casefold().split("?", 1)[0].endswith(IMAGE_SUFFIXES)
            ):
                found.add(file_path)
    return sorted(found)


def capture_attachments(
    stage: Path,
    evidence: Path,
    trace: bytes,
    workspace: Path,
) -> tuple[dict[str, Any], int]:
    attachment_dir = evidence / "attachments"
    _secure_directory(attachment_dir)
    records = []
    missing = 0
    workspace_root = workspace.resolve()
    temp_roots = {
        Path(tempfile.gettempdir()).resolve(),
        Path("/tmp").resolve(),
        Path("/private/tmp").resolve(),
    }
    for index, value in enumerate(_image_candidates(trace, workspace), 1):
        source_digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
        record: dict[str, Any] = {"source_sha256": source_digest}
        candidate = Path(value).expanduser()
        if not candidate.is_absolute():
            candidate = workspace / candidate
        try:
            if candidate.is_symlink():
                raise BackfillError("attachment_not_regular")
            resolved = candidate.resolve(strict=True)
        except (OSError, BackfillError):
            record["status"] = "missing"
            record["reason"] = "not_found_or_not_regular"
            missing += 1
            records.append(record)
            continue
        allowed_temp = next(
            (root for root in temp_roots if _is_relative_to(resolved, root)),
            None,
        )
        if not _is_relative_to(resolved, workspace_root) and allowed_temp is None:
            record["status"] = "missing"
            record["reason"] = "outside_allowed_roots"
            missing += 1
        elif resolved.is_symlink() or not resolved.is_file():
            record["status"] = "missing"
            record["reason"] = "not_regular"
            missing += 1
        else:
            safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", resolved.name)
            target = attachment_dir / f"{index:03d}-{safe_name}"
            _copy_regular(resolved, target)
            record["status"] = "reconstructed"
            record["file"] = _package_reference(stage, target)
        records.append(record)
    payload = {
        "status": "reconstructed" if records and not missing else "partial",
        "attachments": records,
        "notes": ["Only existing workspace and temporary image files were copied."],
    }
    atomic_write_json(evidence / "attachments.json", payload, root=stage)
    return payload, missing


def _copy_formal_evidence(
    task_output: Path,
    stage: Path,
    evidence: Path,
    record: dict[str, Any],
    attempt: dict[str, Any],
    *,
    is_last_attempt: bool,
) -> dict[str, Any]:
    smoke = attempt.get("smoke")
    if not isinstance(smoke, dict):
        smoke = record.get("smoke") if isinstance(record.get("smoke"), dict) else None
    smoke_path = evidence / "smoke.json"
    atomic_write_json(
        smoke_path,
        smoke
        or {"alive": False, "attempted": False, "reason": "historical smoke unavailable"},
        root=stage,
    )
    screenshot_ref = None
    source_ref = record.get("screenshot")
    default = task_output / "artifacts" / f"round{record['round']:02d}.png"
    source = task_output / source_ref if isinstance(source_ref, str) else default
    try:
        source.resolve().relative_to((task_output / "artifacts").resolve())
    except ValueError:
        source = default
    if is_last_attempt and source.is_file() and not source.is_symlink():
        target = evidence / "formal-round.png"
        _copy_regular(source, target)
        screenshot_ref = _package_reference(stage, target)
    browser_path = evidence / "browser.json"
    atomic_write_json(
        browser_path,
        {
            "status": "reconstructed" if smoke is not None else "partial",
            "historical_smoke": _package_reference(stage, smoke_path),
            "formal_screenshot": screenshot_ref,
            "browser_rerun": False,
        },
        root=stage,
    )
    return {
        "smoke": _package_reference(stage, smoke_path),
        "browser": _package_reference(stage, browser_path),
        **({"formal_screenshot": screenshot_ref} if screenshot_ref else {}),
    }


def _target_relative(path_value: object, workspace: Path) -> Path | None:
    if not isinstance(path_value, str) or not path_value or "\x00" in path_value:
        return None
    path = Path(path_value).expanduser()
    if path.is_absolute():
        try:
            return path.resolve().relative_to(workspace.resolve())
        except ValueError:
            return None
    try:
        return Path(safe_relative_path(path))
    except ArchivePackageV3Error:
        return None


def _tracked_backups(next_trace: bytes) -> dict[str, Any] | None:
    for line in parse_event_lines(next_trace):
        if line.event is None:
            continue
        for value in _walk(line.event):
            if not isinstance(value, dict):
                continue
            tracked = value.get("trackedFileBackups")
            if isinstance(tracked, dict) and (
                "file-history" in _event_type(value)
                or "file-history" in _event_type(line.event)
                or "snapshot" in value
                or "snapshot" in line.event
            ):
                return tracked
    return None


def _copy_workspace_candidate(source: Path, target: Path) -> list[str]:
    excluded: list[str] = []
    _secure_directory(target)
    for current, directories, names in os.walk(source, followlinks=False):
        current_path = Path(current)
        kept = []
        for name in sorted(directories):
            child = current_path / name
            relative = child.relative_to(source)
            details = child.lstat()
            if child.is_symlink() or not stat.S_ISDIR(details.st_mode):
                raise BackfillError("source_special_file", str(child))
            if name in SKIP_DIRECTORIES or _credential_path(relative):
                excluded.append(relative.as_posix())
                continue
            kept.append(name)
            _secure_directory(target / relative)
        directories[:] = kept
        for name in sorted(names):
            item = current_path / name
            relative = item.relative_to(source)
            if _credential_path(relative):
                excluded.append(relative.as_posix())
                continue
            _regular_file(item)
            _copy_regular(item, target / relative)
    return excluded


def _seed_initial_workspace(
    candidate: Path,
    report: dict[str, Any],
) -> tuple[list[str], list[str]]:
    excluded: list[str] = []
    warnings: list[str] = []
    task_dir_value = (report.get("inputs") or {}).get("task_dir")
    task_dir = Path(task_dir_value).expanduser() if isinstance(task_dir_value, str) else None
    assets = task_dir / "assets" if task_dir is not None else None
    expected_assets = (report.get("inputs") or {}).get("assets_sha256")
    if assets is not None and assets.is_dir() and not assets.is_symlink():
        if isinstance(expected_assets, str) and sha256_tree(assets) != expected_assets:
            warnings.append("source assets hash no longer matches report")
        else:
            excluded.extend(_copy_workspace_candidate(assets, candidate / "assets"))
            three = candidate / "assets" / "_shared" / "three"
            repo_three = ROOT / "benchmarks" / "_shared" / "three"
            if (
                repo_three.is_dir()
                and (three / "build").is_dir()
                and not (three / "jsm").is_dir()
            ):
                shutil.rmtree(three)
                excluded.extend(_copy_workspace_candidate(repo_three, three))
    elif expected_assets is not None:
        warnings.append("source assets are unavailable for baseline reconstruction")
    return excluded, warnings


def _copy_missing_html_dependencies(
    candidate: Path,
    workspace: Path,
    html: str,
) -> list[str]:
    copied: list[str] = []
    references = set(
        re.findall(
            r'''(?:src|href)=["']([^"']+)["']|import\s*\(\s*["']([^"']+)["']\s*\)''',
            html,
            flags=re.IGNORECASE,
        )
    )
    for pair in sorted(references):
        raw = next((item for item in pair if item), "")
        if not raw or raw.startswith(("data:", "http:", "https:", "//")):
            continue
        relative = _target_relative(raw.removeprefix("./").removeprefix("/"), workspace)
        if relative is None or _credential_path(relative):
            continue
        source = workspace / relative
        target = candidate / relative
        if target.exists() or not source.is_file() or source.is_symlink():
            continue
        _copy_regular(source, target)
        copied.append(relative.as_posix())
    return copied


def _copy_missing_final_files(candidate: Path, workspace: Path) -> list[str]:
    copied: list[str] = []
    for current, directories, names in os.walk(workspace, followlinks=False):
        current_path = Path(current)
        directories[:] = [
            name
            for name in directories
            if name not in SKIP_DIRECTORIES
            and not _credential_path((current_path / name).relative_to(workspace))
        ]
        for name in names:
            source = current_path / name
            relative = source.relative_to(workspace)
            target = candidate / relative
            if (
                _credential_path(relative)
                or target.exists()
                or source.is_symlink()
                or not source.is_file()
            ):
                continue
            _copy_regular(source, target)
            copied.append(relative.as_posix())
    return copied


def _apply_history(
    candidate: Path,
    workspace: Path,
    session_id: str,
    tracked: dict[str, Any],
) -> list[str]:
    warnings: list[str] = []
    history_root = Path.home() / ".qoder" / "file-history" / session_id
    for raw_path, metadata in tracked.items():
        relative = _target_relative(raw_path, workspace)
        if relative is None:
            continue
        if _credential_path(relative):
            warnings.append(f"excluded sensitive file-history target: {relative.as_posix()}")
            continue
        target = candidate / relative
        backup_name = metadata.get("backupFileName") if isinstance(metadata, dict) else None
        existed = metadata.get("exists") if isinstance(metadata, dict) else None
        absent = metadata is None or metadata is False or existed is False
        if absent:
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            elif target.exists() or target.is_symlink():
                target.unlink()
            continue
        if not backup_name:
            final_source = workspace / relative
            if final_source.is_file() and not final_source.is_symlink():
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                if target.exists():
                    target.unlink()
                _copy_regular(final_source, target)
            else:
                warnings.append(
                    f"file-history has no backup or final candidate for {relative.as_posix()}"
                )
            continue
        try:
            backup_relative = safe_relative_path(str(backup_name))
        except ArchivePackageV3Error:
            warnings.append(f"unsafe file-history backup for {relative.as_posix()}")
            continue
        backup = history_root / backup_relative
        try:
            backup.resolve().relative_to(history_root.resolve())
            _regular_file(backup, code="file_history_backup_missing")
        except (ValueError, BackfillError):
            warnings.append(f"missing file-history backup for {relative.as_posix()}")
            continue
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if target.exists():
            target.unlink()
        _copy_regular(backup, target)
    return warnings


def publish_round_checkpoints(
    task_output: Path,
    stage: Path,
    build: Path,
    report: dict[str, Any],
    invocations: list[dict[str, Any]],
    raw: bytes,
) -> tuple[list[dict[str, Any]], list[str]]:
    workspace = task_output / "ws"
    flat = flatten_attempts(report)
    flat_positions = {id(attempt): index for index, (_, attempt) in enumerate(flat)}
    checkpoints = []
    warnings: list[str] = []
    previous: Path | None = None
    for record in report["rounds"]:
        round_number = record["round"]
        last_attempt = record["attempts"][-1]
        position = flat_positions[id(last_attempt)]
        checkpoint_parent = build / "checkpoints" / f"cp{round_number:02d}"
        checkpoint_path = checkpoint_parent / "game"
        with tempfile.TemporaryDirectory(prefix="archive-backfill-", dir=stage.parent) as directory:
            candidate = Path(directory) / "game"
            recovery_notes: list[str] = []
            if position + 1 < len(invocations):
                excluded, baseline_notes = _seed_initial_workspace(candidate, report)
                recovery_notes.extend(baseline_notes)
                next_invocation = invocations[position + 1]
                next_trace = raw[next_invocation["start"] : next_invocation["end"]]
                tracked = _tracked_backups(next_trace)
                if tracked is None:
                    recovery_notes.append("next invocation has no usable file-history snapshot")
                else:
                    recovery_notes.extend(
                        _apply_history(candidate, workspace, report["session_id"], tracked)
                    )
            else:
                excluded = _copy_workspace_candidate(workspace, candidate)
            snapshot = task_output / "artifacts" / f"round{round_number:02d}_index.html"
            if snapshot.is_file() and not snapshot.is_symlink():
                expected_snapshot = record.get("snapshot_sha256")
                if (
                    not isinstance(expected_snapshot, str)
                    or sha256_file(snapshot) != expected_snapshot
                ):
                    raise BackfillError("snapshot_hash_mismatch", str(snapshot))
                target_index = candidate / "index.html"
                target_index.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                if target_index.exists():
                    target_index.unlink()
                _copy_regular(snapshot, target_index)
                supplemented = _copy_missing_html_dependencies(
                    candidate,
                    workspace,
                    snapshot.read_text(encoding="utf-8", errors="replace"),
                )
                if supplemented:
                    recovery_notes.append(
                        "supplemented direct HTML dependencies: "
                        + ", ".join(supplemented)
                    )
            elif record.get("status") == "complete":
                raise BackfillError("accepted_checkpoint_missing_index", f"round {round_number}")
            observed = sha256_tree(candidate)
            expected = record.get("workspace_sha256")
            if isinstance(expected, str) and observed != expected:
                final_supplemented = _copy_missing_final_files(candidate, workspace)
                if final_supplemented:
                    recovery_notes.append(
                        "supplemented missing final-workspace candidates: "
                        + ", ".join(final_supplemented)
                    )
                    observed = sha256_tree(candidate)
            exact = isinstance(expected, str) and observed == expected
            confidence = "high" if exact else "low"
            completeness = "complete" if exact else "partial"
            mismatch = [] if exact else [{"expected": expected, "observed": observed}]
            if not (candidate / "index.html").is_file():
                warnings.append(f"round {round_number}: checkpoint unavailable (index.html missing)")
                checkpoints.append(
                    {
                        "round": round_number,
                        "status": "missing",
                        "confidence": "low",
                        "completeness": "partial",
                        "hash_mismatches": mismatch,
                    }
                )
                continue
            metadata = {
                "round": round_number,
                "round_status": record["status"],
                "generation_mode": "backfill",
                "status": "reconstructed" if exact else "inferred",
                "confidence": confidence,
                "completeness": completeness,
                "expected_workspace_sha256": expected,
                "observed_workspace_sha256": observed,
                "hash_mismatches": mismatch,
                "recovery_notes": recovery_notes,
                "excluded_credentials": excluded,
            }
            published = publish_checkpoint(
                candidate,
                checkpoint_parent,
                "game",
                metadata=metadata,
                previous_checkpoint=previous,
            )
            previous = checkpoint_path
            checkpoints.append(
                {
                    "round": round_number,
                    "status": "reconstructed" if exact else "inferred",
                    "confidence": confidence,
                    "completeness": completeness,
                    "hash_mismatches": mismatch,
                    "path": checkpoint_path.relative_to(stage).as_posix(),
                    "checkpoint_id": published["checkpoint_id"],
                    "manifest_sha256": published["manifest_sha256"],
                    "artifact_sha256": published["artifact_sha256"],
                    "file_count": published["file_count"],
                }
            )
            if not exact:
                warnings.append(f"round {round_number}: checkpoint workspace hash mismatch")
            warnings.extend(f"round {round_number}: {item}" for item in recovery_notes)
    return checkpoints, warnings


def _build_roots(container: Path, harness: str) -> tuple[Path, Path, Path]:
    stage = container / PACKAGE_STAGE_NAME
    final = container / PACKAGE_FINAL_NAME
    return stage, final, stage / "builds" / build_id_for_harness(harness)


def _backfill_stage_marker(
    report: dict[str, Any],
    source_snapshot_digest: str,
) -> dict[str, Any]:
    return {
        "format": "archive-v3",
        "version": 3,
        "generation_mode": "backfill",
        "task": report.get("task"),
        "session_id": report.get("session_id"),
        "source_snapshot_sha256": source_snapshot_digest,
        "generator": generator_fingerprints(),
    }


def _remove_owned_backfill_stage(
    stage: Path,
    expected_marker: dict[str, Any],
) -> None:
    marker = stage / PACKAGE_STAGE_NAME
    try:
        payload = json.loads(marker.read_bytes())
    except (OSError, json.JSONDecodeError) as error:
        raise BackfillError("stage_exists_resume_refused", str(stage)) from error
    if payload != expected_marker:
        raise BackfillError("stage_exists_resume_refused", str(stage))
    for path in [stage, *stage.rglob("*")]:
        try:
            os.chmod(path, 0o700 if path.is_dir() else 0o600)
        except OSError:
            pass
    shutil.rmtree(stage)


def _verify_backfilled_trace_chain(package: Path, build: dict[str, Any]) -> None:
    session = build.get("session") or {}
    full_reference = session.get("trace")
    if not isinstance(full_reference, dict):
        raise BackfillError("session_trace_missing", str(package))
    full_path = package / safe_relative_path(str(full_reference.get("path", "")))
    expected_start = 0
    digest = hashlib.sha256()
    total = 0
    for attempt in build.get("attempts", []):
        invocation_path = (
            package
            / safe_relative_path(str(attempt.get("logs", "")))
            / "invocation.json"
        )
        invocation = json.loads(invocation_path.read_bytes())
        interval = invocation.get("byte_range") or {}
        if interval.get("start") != expected_start:
            raise BackfillError("session_trace_gap", str(invocation_path))
        reference = (attempt.get("archive_files") or {}).get("native_trace")
        if not isinstance(reference, dict):
            raise BackfillError("attempt_trace_missing", str(invocation_path))
        trace_path = package / safe_relative_path(str(reference.get("path", "")))
        payload = trace_path.read_bytes()
        if (
            interval.get("end") - interval.get("start") != len(payload)
            or len(payload) != reference.get("size")
            or hashlib.sha256(payload).hexdigest() != reference.get("sha256")
        ):
            raise BackfillError("attempt_trace_mismatch", str(trace_path))
        digest.update(payload)
        total += len(payload)
        expected_start = interval["end"]
    if (
        total != full_reference.get("size")
        or expected_start != full_reference.get("size")
        or digest.hexdigest() != full_reference.get("sha256")
        or sha256_file(full_path) != full_reference.get("sha256")
    ):
        raise BackfillError("session_trace_chain_mismatch", str(package))


def verify_backfill_package(
    package: Path,
    source_report: Path | None = None,
    source_snapshot_digest: str | None = None,
) -> dict[str, Any]:
    verified = verify_package(package)
    try:
        package_metadata = json.loads((package / "package.json").read_bytes())
    except (OSError, json.JSONDecodeError) as error:
        raise BackfillError("package_metadata_invalid", str(package)) from error
    if (
        package_metadata.get("generation_mode") != "backfill"
        or package_metadata.get("confidentiality", {}).get("distribution_safe") is not False
        or package_metadata.get("confidentiality", {}).get("native_traces") != "confidential"
    ):
        raise BackfillError("package_metadata_invalid", str(package))
    if (
        source_report is not None
        and package_metadata.get("source_report_sha256") != sha256_file(source_report)
    ):
        raise BackfillError("source_report_mismatch", str(source_report))
    if (
        source_snapshot_digest is not None
        and package_metadata.get("source_snapshot_sha256")
        != source_snapshot_digest
    ):
        raise BackfillError("source_snapshot_mismatch", str(source_report or package))
    if package_metadata.get("generator") != generator_fingerprints():
        raise BackfillError("generator_mismatch", str(package))

    checkpoints_exact = 0
    checkpoints_partial = 0
    missing_attachments = 0
    warnings: list[str] = []
    builds = package_metadata.get("builds")
    if not isinstance(builds, list) or not builds:
        raise BackfillError("package_metadata_invalid", str(package))
    for build_name in builds:
        try:
            build_path = package / safe_relative_path(build_name) / "build.json"
            build = json.loads(build_path.read_bytes())
        except (ArchivePackageV3Error, OSError, json.JSONDecodeError) as error:
            raise BackfillError("build_metadata_invalid", str(package)) from error
        _verify_backfilled_trace_chain(package, build)
        for checkpoint in build.get("checkpoints", []):
            path_value = checkpoint.get("path")
            if checkpoint.get("status") == "missing":
                if path_value is not None or checkpoint.get("completeness") != "partial":
                    raise BackfillError("checkpoint_declaration_invalid", str(package))
                checkpoints_partial += 1
                continue
            if not isinstance(path_value, str):
                raise BackfillError("checkpoint_path_missing", str(package))
            checkpoint_path = package / safe_relative_path(path_value)
            checkpoint_result = verify_checkpoint(checkpoint_path)
            expected = {
                "checkpoint_id": checkpoint.get("checkpoint_id"),
                "manifest_sha256": checkpoint.get("manifest_sha256"),
                "artifact_sha256": checkpoint.get("artifact_sha256"),
                "file_count": checkpoint.get("file_count"),
            }
            observed = {
                key: checkpoint_result.get(key)
                for key in expected
            }
            if observed != expected:
                raise BackfillError("checkpoint_verification_failed", path_value)
            if checkpoint.get("completeness") == "complete":
                checkpoints_exact += 1
            else:
                checkpoints_partial += 1
        for attempt in build.get("attempts", []):
            attachments = (attempt.get("attachments") or {}).get("attachments") or []
            missing_attachments += sum(item.get("status") == "missing" for item in attachments)
        warnings.extend(str(item) for item in build.get("warnings", []))
    return {
        **verified,
        "backfill_summary": {
            "checkpoints_exact": checkpoints_exact,
            "checkpoints_partial": checkpoints_partial,
            "missing_attachments": missing_attachments,
            "warnings": warnings,
        },
    }


def _backfill_task_locked(
    task_output: Path,
    container: Path,
    *,
    session_file: Path | None = None,
    dry_run: bool = False,
    verify_only: bool = False,
) -> dict[str, Any]:
    task_output = task_output.resolve()
    baseline = snapshot_source(task_output)
    baseline_sha256 = source_snapshot_sha256(baseline)
    report = load_schema2_report(task_output)
    stage, final, build = _build_roots(container, report["harness"])
    stage_marker = _backfill_stage_marker(report, baseline_sha256)
    stage_created = False
    try:
        if final.exists() or final.is_symlink():
            if stage.exists() or stage.is_symlink():
                raise BackfillError("stage_final_collision", str(container))
            verified = verify_backfill_package(
                final,
                task_output / "report.json",
                baseline_sha256,
            )
            summary = verified["backfill_summary"]
            return {
                "task": report.get("task") or task_output.name,
                "source": str(task_output),
                "package": str(final),
                "status": "verified" if verify_only else "already_complete",
                "rounds": len(report["rounds"]),
                "attempts": len(flatten_attempts(report)),
                **summary,
                "manifest_sha256": verified["manifest_sha256"],
            }
        if verify_only:
            raise BackfillError("package_missing", str(final))
        if stage.is_symlink():
            raise BackfillError("stage_exists_resume_refused", str(stage))
        if stage.exists():
            _remove_owned_backfill_stage(stage, stage_marker)

        session = locate_session(report, task_output, session_file)
        session_before = snapshot_session_file(session)
        raw = session.read_bytes()
        attempts = flatten_attempts(report)
        invocations, warnings = reconstruct_invocations(raw, attempts)
        plan = {
            "task": report.get("task") or task_output.name,
            "source": str(task_output),
            "package": str(final),
            "status": "planned",
            "rounds": len(report["rounds"]),
            "attempts": len(attempts),
            "boundary_status": invocations[0]["status"] if invocations else "missing",
            "boundary_confidence": invocations[0]["confidence"] if invocations else "low",
            "checkpoints_exact": 0,
            "checkpoints_partial": 0,
            "missing_attachments": 0,
            "warnings": warnings,
        }
        if dry_run:
            return plan

        _secure_directory(container)
        _secure_directory(stage)
        stage_created = True
        for relative in ("logs", "conversations", "evidence", "checkpoints", "sessions"):
            _secure_directory(build / relative)
        atomic_write_json(
            stage / PACKAGE_STAGE_NAME,
            stage_marker,
            root=stage,
        )

        session_target = build / "sessions" / "native-session.jsonl"
        session_slice = write_session_slice(
            session,
            session_target,
            start=0,
            end=session_before.size,
            root=stage,
        )
        session_summary = {
            "status": "reconstructed",
            "confidence": plan["boundary_confidence"],
            "protocol": "native_cli",
            "session_id": report["session_id"],
            "trace": _package_reference(stage, session_target),
            "slice": session_slice_dict(session_slice),
            "parser": parse_qoder_session(raw),
        }
        atomic_write_json(build / "sessions" / "session.json", session_summary, root=stage)

        attempt_summaries = []
        missing_attachments = 0
        for (record, attempt), invocation in zip(attempts, invocations):
            round_number = record["round"]
            attempt_number = attempt["attempt"]
            relative = Path(f"round-{round_number:02d}") / f"attempt-{attempt_number:02d}"
            logs = build / "logs" / relative
            evidence = build / "evidence" / relative
            conversation = build / "conversations" / relative
            for directory in (logs, evidence, conversation):
                _secure_directory(directory)
            trace = raw[invocation["start"] : invocation["end"]]
            atomic_write_bytes(logs / "native-trace.jsonl", trace, root=stage)
            source_prompt = _prompt_bytes(
                task_output,
                round_number,
                record.get("prompt_sha256"),
            )
            for name in ("source.md", "submitted.md", "effective.md"):
                atomic_write_bytes(logs / name, source_prompt, root=stage)
            invocation_payload = {
                "harness": report.get("harness"),
                "action": attempt.get("action"),
                "session_id": report["session_id"],
                "generation_mode": "backfill",
                "capture": invocation["status"],
                "confidence": invocation["confidence"],
                "byte_range": {"start": invocation["start"], "end": invocation["end"]},
                "runtime_timestamp": invocation["runtime_timestamp"],
                "semantic_markers": invocation["semantic_markers"],
                "prompts": {
                    "source": "reconstructed",
                    "submitted": "inferred_from_source",
                    "effective": "inferred_from_source",
                },
            }
            atomic_write_json(logs / "invocation.json", invocation_payload, root=stage)
            _write_text(stage, logs / "stdout.tail.log", str(attempt.get("stdout_tail") or ""))
            _write_text(stage, logs / "stderr.tail.log", str(attempt.get("stderr_tail") or ""))
            parsed = parse_qoder_session(trace)
            atomic_write_json(logs / "usage.json", parsed.get("usage") or {}, root=stage)
            metrics = attempt.get("metrics") if isinstance(attempt.get("metrics"), dict) else {}
            atomic_write_json(logs / "metrics.json", metrics, root=stage)
            stored_attempt = {
                key: value
                for key, value in attempt.items()
                if key not in {"stdout_tail", "stderr_tail", "archive_files"}
            }
            stored_attempt["backfill"] = {
                "capture": invocation["status"],
                "confidence": invocation["confidence"],
                "stdout": {"status": "reconstructed", "scope": "tail"},
                "stderr": {"status": "reconstructed", "scope": "tail"},
                "metrics": {
                    "status": "reconstructed" if metrics else "partial",
                    "source": "schema2_report",
                },
            }
            atomic_write_json(logs / "attempt.json", stored_attempt, root=stage)
            atomic_write_json(
                conversation / "session.json",
                {
                    "status": invocation["status"],
                    "confidence": invocation["confidence"],
                    "parser": parsed,
                },
                root=stage,
            )
            evidence_refs = _copy_formal_evidence(
                task_output,
                stage,
                evidence,
                record,
                attempt,
                is_last_attempt=attempt is record["attempts"][-1],
            )
            attachments, missing = capture_attachments(
                stage, evidence, trace, task_output / "ws"
            )
            missing_attachments += missing
            archive_files = {
                name: _package_reference(stage, path)
                for name, path in {
                    "source": logs / "source.md",
                    "submitted": logs / "submitted.md",
                    "effective": logs / "effective.md",
                    "invocation": logs / "invocation.json",
                    "stdout": logs / "stdout.tail.log",
                    "stderr": logs / "stderr.tail.log",
                    "native_trace": logs / "native-trace.jsonl",
                    "usage": logs / "usage.json",
                    "metrics": logs / "metrics.json",
                    "attempt": logs / "attempt.json",
                    "conversation": conversation / "session.json",
                    "attachments": evidence / "attachments.json",
                }.items()
            }
            attempt_summaries.append(
                {
                    "round": round_number,
                    "attempt": attempt_number,
                    "capture": invocation["status"],
                    "confidence": invocation["confidence"],
                    "logs": logs.relative_to(stage).as_posix(),
                    "conversation": conversation.relative_to(stage).as_posix(),
                    "evidence": evidence_refs,
                    "attachments": attachments,
                    "archive_files": archive_files,
                }
            )

        checkpoints, checkpoint_warnings = publish_round_checkpoints(
            task_output, stage, build, report, invocations, raw
        )
        warnings.extend(checkpoint_warnings)
        checkpoint_exact = sum(item["completeness"] == "complete" for item in checkpoints)
        checkpoint_partial = sum(item["completeness"] != "complete" for item in checkpoints)
        prompts = [
            {
                "round": record["round"],
                "file": record.get("prompt_file"),
                "sha256": record.get("prompt_sha256"),
                "source": f"builds/{build.name}/logs/round-{record['round']:02d}/attempt-01/source.md",
            }
            for record in report["rounds"]
        ]
        archived_rounds = json.loads(json.dumps(report["rounds"]))
        summaries_by_attempt = {
            (summary["round"], summary["attempt"]): summary
            for summary in attempt_summaries
        }
        checkpoints_by_round = {item["round"]: item for item in checkpoints}
        for archived_round in archived_rounds:
            archived_round["checkpoint"] = checkpoints_by_round[archived_round["round"]]
            for archived_attempt in archived_round["attempts"]:
                summary = summaries_by_attempt[
                    (archived_round["round"], archived_attempt["attempt"])
                ]
                archived_attempt["archive_files"] = summary["archive_files"]
                archived_attempt["backfill_capture"] = {
                    "status": summary["capture"],
                    "confidence": summary["confidence"],
                }
        atomic_write_json(
            build / "task.json",
            {
                "task": report.get("task"),
                "inputs": {
                    "source_task_name": Path(
                        str((report.get("inputs") or {}).get("task_dir", ""))
                    ).name,
                    "prompts": (report.get("inputs") or {}).get("prompts", []),
                    "assets_sha256": (report.get("inputs") or {}).get("assets_sha256"),
                },
                "prompts": prompts,
            },
            root=stage,
        )
        atomic_write_json(
            build / "build.json",
            {
                "build_id": build.name,
                "generation_mode": "backfill",
                "harness": report.get("harness"),
                "session_mode": "same",
                "status": report.get("status"),
                "rounds": archived_rounds,
                "attempts": attempt_summaries,
                "checkpoints": checkpoints,
                "warnings": warnings,
                "session": session_summary,
            },
            root=stage,
        )
        source_report_sha256 = baseline["report.json"].sha256
        package_metadata = {
            "format": "archive-v3",
            "version": 3,
            "task": report.get("task") or task_output.name,
            "builds": [f"builds/{build.name}"],
            "generation_mode": "backfill",
            "source_report_sha256": source_report_sha256,
            "source_snapshot_sha256": baseline_sha256,
            "generator": generator_fingerprints(),
            "confidentiality": {
                "native_traces": "confidential",
                "contains_credentials": "unknown",
                "distribution_safe": False,
                "credential_scan": "path_policy_only",
            },
        }
        atomic_write_json(stage / "package.json", package_metadata, root=stage)
        session_after = snapshot_session_file(session)
        if session_before != session_after:
            raise BackfillError("session_changed", str(session))
        validate_source_unchanged(task_output, baseline)
        finalized = finalize_package(
            stage,
            final,
            metadata={
                "task": package_metadata["task"],
                "generation_mode": "backfill",
                "distribution_safe": False,
                "native_traces": "confidential",
                "source_report_sha256": source_report_sha256,
                "source_snapshot_sha256": baseline_sha256,
                "generator": package_metadata["generator"],
            },
        )
        verify_backfill_package(
            final,
            task_output / "report.json",
            baseline_sha256,
        )
        return {
            **plan,
            "status": "generated",
            "checkpoints_exact": checkpoint_exact,
            "checkpoints_partial": checkpoint_partial,
            "missing_attachments": missing_attachments,
            "warnings": warnings,
            "manifest_sha256": finalized["manifest_sha256"],
        }
    except Exception:
        if stage_created and stage.exists() and not stage.is_symlink():
            for path in [stage, *stage.rglob("*")]:
                try:
                    os.chmod(path, 0o700 if path.is_dir() else 0o600)
                except OSError:
                    pass
            shutil.rmtree(stage, ignore_errors=True)
        raise
    finally:
        validate_source_unchanged(task_output, baseline)


def backfill_task(
    task_output: Path,
    container: Path,
    *,
    session_file: Path | None = None,
    dry_run: bool = False,
    verify_only: bool = False,
) -> dict[str, Any]:
    if dry_run:
        return _backfill_task_locked(
            task_output,
            container,
            session_file=session_file,
            dry_run=True,
            verify_only=verify_only,
        )
    if container.is_symlink() or (container.exists() and not container.is_dir()):
        raise BackfillError("output_container_invalid", str(container))
    container.mkdir(parents=True, exist_ok=True, mode=0o700)
    if container.is_symlink():
        raise BackfillError("output_container_symlink", str(container))
    lock = TaskOutputLock(container / ".backfill.lock")
    lock.acquire()
    try:
        return _backfill_task_locked(
            task_output,
            container,
            session_file=session_file,
            dry_run=False,
            verify_only=verify_only,
        )
    finally:
        lock.release()


def discover_task_outputs(root: Path) -> list[Path]:
    root = root.resolve()
    if not root.is_dir() or root.is_symlink():
        raise BackfillError("discover_root_invalid", str(root))
    candidates = []
    direct = root / "report.json"
    paths = [direct] if direct.is_file() else []
    paths.extend(path for path in root.rglob("report.json") if path != direct)
    for report_path in paths:
        if report_path.is_symlink() or not report_path.is_file():
            continue
        try:
            report = json.loads(report_path.read_bytes())
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(report, dict) and report.get("schema_version") == 2:
            candidates.append(report_path.parent.resolve())
    return sorted(set(candidates))


def _resolve_task_outputs(explicit: list[str], discover_roots: list[str]) -> list[Path]:
    outputs: list[Path] = []
    for value in explicit:
        path = Path(value)
        if not path.is_absolute():
            raise BackfillError("task_output_not_absolute", value)
        outputs.append(path.resolve())
    for value in discover_roots:
        path = Path(value)
        if not path.is_absolute():
            raise BackfillError("discover_root_not_absolute", value)
        outputs.extend(discover_task_outputs(path))
    unique = list(dict.fromkeys(outputs))
    if not unique:
        raise BackfillError("no_task_outputs")
    names = [path.name for path in unique]
    if len(names) != len(set(names)):
        raise BackfillError("duplicate_task_basename")
    return unique


def _container_for(task_output: Path, output_root: Path | None) -> Path:
    return task_output if output_root is None else output_root / task_output.name


def _validate_separation(task_outputs: list[Path], output_root: Path | None) -> None:
    if output_root is None:
        return
    if output_root.is_symlink() or (output_root.exists() and not output_root.is_dir()):
        raise BackfillError("output_root_invalid", str(output_root))
    resolved_output = output_root.resolve()
    for source in task_outputs:
        unresolved_container = resolved_output / source.name
        if unresolved_container.is_symlink():
            raise BackfillError("output_container_symlink", str(unresolved_container))
        if unresolved_container.exists() and not unresolved_container.is_dir():
            raise BackfillError("output_container_invalid", str(unresolved_container))
        container = unresolved_container.resolve()
        if not _is_relative_to(container, resolved_output):
            raise BackfillError("output_container_outside_root", str(unresolved_container))
        if _is_relative_to(container, source) or _is_relative_to(source, container):
            raise BackfillError("output_root_overlaps_source", str(source))


def summarize_batch(tasks: list[dict[str, Any]]) -> dict[str, Any]:
    warnings = [
        f"{item['task']}: {warning}"
        for item in tasks
        for warning in item.get("warnings", [])
    ]
    return {
        "status": "ok",
        "tasks": tasks,
        "summary": {
            "tasks": len(tasks),
            "rounds": sum(int(item.get("rounds", 0)) for item in tasks),
            "attempts": sum(int(item.get("attempts", 0)) for item in tasks),
            "checkpoints_exact": sum(int(item.get("checkpoints_exact", 0)) for item in tasks),
            "checkpoints_partial": sum(int(item.get("checkpoints_partial", 0)) for item in tasks),
            "missing_attachments": sum(int(item.get("missing_attachments", 0)) for item in tasks),
            "warnings": warnings,
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-output", action="append", default=[], metavar="ABS_PATH")
    parser.add_argument("--discover-root", action="append", default=[], metavar="ABS_PATH")
    parser.add_argument("--output-root", metavar="ABS_PATH")
    parser.add_argument("--session-file", metavar="ABS_PATH")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--verify-only", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.dry_run and args.verify_only:
            raise BackfillError("mode_conflict", "--dry-run and --verify-only")
        task_outputs = _resolve_task_outputs(args.task_output, args.discover_root)
        output_root = Path(args.output_root) if args.output_root else None
        if output_root is not None and not output_root.is_absolute():
            raise BackfillError("output_root_not_absolute", args.output_root)
        if not args.dry_run and not args.verify_only and output_root is None:
            raise BackfillError("output_root_required")
        _validate_separation(task_outputs, output_root)
        generator_fingerprints()
        session_file = Path(args.session_file) if args.session_file else None
        if session_file is not None:
            if not session_file.is_absolute():
                raise BackfillError("session_file_not_absolute", args.session_file)
            if len(task_outputs) != 1:
                raise BackfillError("session_file_requires_single_task")
        tasks = []
        failures = 0
        resolved_output = output_root.resolve() if output_root else None
        for task_output in task_outputs:
            try:
                tasks.append(
                    backfill_task(
                        task_output,
                        _container_for(task_output, resolved_output),
                        session_file=session_file,
                        dry_run=args.dry_run,
                        verify_only=args.verify_only,
                    )
                )
            except Exception as error:
                failures += 1
                tasks.append(
                    {
                        "task": task_output.name,
                        "source": str(task_output),
                        "status": "error",
                        "error": getattr(error, "code", type(error).__name__),
                        "detail": str(error),
                        "rounds": 0,
                        "attempts": 0,
                        "warnings": [],
                    }
                )
        payload = summarize_batch(tasks)
        payload["status"] = "partial" if failures else "ok"
        payload["summary"]["failures"] = failures
        if resolved_output is not None and not args.dry_run:
            _secure_directory(resolved_output)
            persisted = json.loads(json.dumps(payload))
            for item in persisted["tasks"]:
                item.pop("source", None)
                item.pop("detail", None)
                package = item.get("package")
                if isinstance(package, str):
                    item["package"] = Path(package).parent.name + "/archive-v3"
            atomic_write_json(
                resolved_output / "backfill-summary.json",
                persisted,
                root=resolved_output,
            )
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 2 if failures else 0
    except (BackfillError, ArchivePackageV3Error, OSError, ValueError) as error:
        code = getattr(error, "code", type(error).__name__)
        print(
            json.dumps({"status": "error", "error": code, "detail": str(error)}, ensure_ascii=False, sort_keys=True),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

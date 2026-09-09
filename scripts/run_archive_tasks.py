"""Run prompt-only archive tasks with an explicit multi-round session protocol."""

import argparse
import asyncio
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import (  # noqa: E402
    get_harness_definition,
    get_harness_spec,
    harness_supports_sessions,
)
from app.services.executor import (  # noqa: E402
    continue_harness,
    execute_harness,
    harness_environment,
    qoder_session_exists,
)
from probe_longhorizon.det_runner import serve_dir, stop  # noqa: E402
from probe_longhorizon.run_probe import crash_report, classify_infra  # noqa: E402
from probe_longhorizon.smoke import smoke_check  # noqa: E402

SCHEMA_VERSION = 2
FULL_REWRITE_THRESHOLD = 0.5
PROMPT_NAME = re.compile(
    r"^(?:c(\d+)_model_input|round(\d+)_prompt|C(\d+))\.md$"
)
NON_RETRYABLE_INFRA = {"auth", "quota", "binary_missing", "cancelled"}
SENSITIVE_ENV_NAME = re.compile(
    r"(?:TOKEN|KEY|SECRET|PASSWORD|CREDENTIAL)", re.IGNORECASE
)

CONTINUE_NEUTRAL = """You are continuing work on an EXISTING project in {sandbox_path}/.

The project already contains working code from earlier rounds. Before writing anything:
1. List the files in {sandbox_path}/ and READ {sandbox_path}/index.html to see what is already built.

The user's new message for this round is below. Apply it on top of what already exists.

HARD RULES:
- Do NOT rewrite index.html from scratch as a different game; make incremental edits.
- Do NOT remove or break features from earlier rounds unless the new message explicitly says so.
- Keep the same technical stack and the same import map.
- Keep exposing window.__arena_state every frame, updated with the fields the requests specify.

{feedback}
"""


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def log(task: str, message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}][{task}] {message}", flush=True)


def redact_diagnostic(value: str | None, limit: int) -> str:
    text = (value or "")[-limit:]
    secrets = {
        item
        for name, item in os.environ.items()
        if SENSITIVE_ENV_NAME.search(name) and len(item) >= 8
    }
    for secret in sorted(secrets, key=len, reverse=True):
        text = text.replace(secret, "[redacted]")
    text = re.sub(
        r"(?i)(bearer\s+)[a-z0-9._~+/=-]+",
        r"\1[redacted]",
        text,
    )
    text = re.sub(
        r"(?i)((?:api[_-]?key|token|secret|password)\s*[:=]\s*)\S+",
        r"\1[redacted]",
        text,
    )
    return text


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_tree(path: Path) -> str:
    digest = hashlib.sha256()
    if not path.exists():
        return digest.hexdigest()
    skip_dirs = {"node_modules", ".git", "__pycache__", ".venv"}
    for item in sorted(p for p in path.rglob("*") if p.is_file()):
        relative_path = item.relative_to(path)
        if any(part in skip_dirs for part in relative_path.parts[:-1]):
            continue
        relative = relative_path.as_posix()
        digest.update(relative.encode())
        digest.update(b"\0")
        digest.update(sha256_file(item).encode())
        digest.update(b"\0")
    return digest.hexdigest()


def protocol_sha256() -> str:
    digest = hashlib.sha256()
    for path in (
        Path(__file__),
        ROOT / "app" / "config.py",
        ROOT / "app" / "services" / "executor.py",
        ROOT / "app" / "services" / "scoring.py",
        ROOT / "probe_longhorizon" / "det_runner.py",
        ROOT / "probe_longhorizon" / "run_probe.py",
        ROOT / "probe_longhorizon" / "smoke.py",
        ROOT / "runtime_module" / "arena_runtime" / "harness_invocation.py",
        ROOT / "runtime_module" / "arena_runtime" / "owned_process.py",
    ):
        digest.update(path.relative_to(ROOT).as_posix().encode())
        digest.update(b"\0")
        digest.update(sha256_file(path).encode())
        digest.update(b"\0")
    return digest.hexdigest()


def atomic_write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        os.chmod(temporary, 0o600)
        json.dump(value, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    os.chmod(path, 0o600)


def natural_prompts(task_dir: Path) -> list[Path]:
    numbered: dict[int, Path] = {}
    locations = [task_dir]
    prompt_dir = task_dir / "prompts"
    if prompt_dir.is_dir():
        locations.append(prompt_dir)
    for location in locations:
        for path in location.iterdir():
            if not path.is_file():
                continue
            match = PROMPT_NAME.fullmatch(path.name)
            if not match:
                continue
            number = int(next(group for group in match.groups() if group is not None))
            if number in numbered:
                raise ValueError(f"duplicate round {number} in {task_dir}")
            numbered[number] = path
    expected = list(range(1, len(numbered) + 1))
    if sorted(numbered) != expected:
        raise ValueError(f"round prompts must be consecutive from 1 in {task_dir}")
    return [numbered[number] for number in expected]


def input_manifest(task_dir: Path, prompts: list[Path]) -> dict:
    symlinks = [path for path in task_dir.rglob("*") if path.is_symlink()]
    if symlinks:
        raise ValueError(f"task inputs must not contain symlinks: {symlinks[0]}")
    assets = task_dir / "assets"
    return {
        "task_dir": str(task_dir.resolve()),
        "prompts": [
            {"round": index, "file": path.name, "sha256": sha256_file(path)}
            for index, path in enumerate(prompts, 1)
        ],
        "assets_sha256": sha256_tree(assets) if assets.is_dir() else None,
    }


def batch_manifest(provenance: dict) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "harness": provenance["harness"],
        "session_mode": provenance["session_mode"],
        "run_config": provenance["run_config"],
        "protocol_sha256": provenance["protocol_sha256"],
        "inputs": provenance["inputs"],
    }


def command_output(argv: list[str]) -> str:
    result = subprocess.run(
        argv,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return (result.stdout or result.stderr).strip()[:500]


def git_provenance() -> dict:
    return {
        "head": command_output(["git", "rev-parse", "HEAD"]),
        "dirty": bool(
            command_output(["git", "status", "--porcelain", "--untracked-files=no"])
        ),
    }


async def verify_chromium() -> None:
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            headless=True,
            args=[
                "--password-store=basic",
                "--use-mock-keychain",
                "--use-gl=angle",
                "--enable-unsafe-swiftshader",
            ],
        )
        await browser.close()


async def preflight(
    task_dirs: list[Path],
    harness: str,
    session_mode: str,
    out_root: Path,
    *,
    resume: bool,
    run_config: dict | None = None,
    check_browser: bool = True,
) -> dict:
    if session_mode not in {"same", "fresh"}:
        raise ValueError(f"unknown session mode '{session_mode}'")
    spec = get_harness_spec(harness)
    definition = get_harness_definition(harness)
    if spec is None or definition is None:
        raise ValueError(f"unknown harness preset '{harness}'")
    if session_mode == "same" and not harness_supports_sessions(harness):
        raise ValueError(f"harness '{harness}' does not support same-session execution")

    binary = shutil.which(spec.binary, path=harness_environment()["PATH"])
    if binary is None:
        raise ValueError(f"binary '{spec.binary}' not found in PATH")

    for task_dir in task_dirs:
        if task_dir.is_symlink():
            raise ValueError(f"task directory must not be a symlink: {task_dir}")
    resolved_tasks = [path.resolve() for path in task_dirs]
    resolved_output = out_root.resolve()
    names = [path.name for path in resolved_tasks]
    if len(names) != len(set(names)):
        raise ValueError("task directory basenames must be unique")
    for task_dir in resolved_tasks:
        if resolved_output.is_relative_to(task_dir) or task_dir.is_relative_to(
            resolved_output
        ):
            raise ValueError(f"output root must not overlap task inputs: {task_dir}")
    if not resume and resolved_output.exists() and any(resolved_output.iterdir()):
        raise ValueError(f"fresh output root is not empty: {resolved_output}")

    manifests = {}
    for task_dir in resolved_tasks:
        if not task_dir.is_dir():
            raise ValueError(f"task directory does not exist: {task_dir}")
        prompts = natural_prompts(task_dir)
        if not prompts:
            raise ValueError(
                f"task directory has no supported round prompts: {task_dir}"
            )
        manifests[task_dir.name] = input_manifest(task_dir, prompts)
        task_out = out_root / task_dir.name
        report_path = task_out / "report.json"
        if resume and task_out.exists():
            if task_out.is_symlink() or any(
                path.is_symlink() for path in task_out.rglob("*")
            ):
                raise ValueError(f"resume output must not contain symlinks: {task_out}")
            if not report_path.is_file():
                raise ValueError(f"incomplete task output has no report: {report_path}")
        elif not resume and task_out.exists():
            raise ValueError(f"fresh output already exists: {task_out}")

    if check_browser:
        await verify_chromium()

    provenance = {
        "harness": harness,
        "display_name": spec.display_name,
        "binary": str(Path(binary).resolve()),
        "cli_version": command_output([binary, "--version"]),
        "argv": list(definition.evaluation.argv),
        "session_mode": session_mode,
        "session_start_flag": definition.evaluation.session_start_flag,
        "session_resume_flag": definition.evaluation.session_resume_flag,
        "git": git_provenance(),
        "runner_sha256": sha256_file(Path(__file__)),
        "protocol_sha256": protocol_sha256(),
        "run_config": run_config or {},
        "inputs": manifests,
    }
    if resume:
        batch_path = out_root / "run.json"
        try:
            recorded_batch = json.loads(batch_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"cannot load batch manifest {batch_path}: {exc}") from exc
        if recorded_batch != batch_manifest(provenance):
            raise ValueError(f"resume batch provenance mismatch: {batch_path}")
        for task_dir in resolved_tasks:
            task_out = out_root / task_dir.name
            if not task_out.exists():
                continue
            try:
                report = json.loads(
                    (task_out / "report.json").read_text(encoding="utf-8")
                )
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(
                    f"cannot load resume report for {task_dir.name}: {exc}"
                ) from exc
            validate_report(
                report,
                task_dir,
                harness,
                session_mode,
                manifests[task_dir.name],
                provenance,
                task_out,
            )
    return provenance


def new_report(
    task_dir: Path,
    harness: str,
    session_mode: str,
    provenance: dict,
) -> dict:
    now = utc_now()
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": str(uuid.uuid4()),
        "task": task_dir.name,
        "task_dir": str(task_dir.resolve()),
        "harness": harness,
        "session_mode": session_mode,
        "session_id": str(uuid.uuid4()) if session_mode == "same" else None,
        "session_established": False,
        "status": "pending",
        "created_at": now,
        "updated_at": now,
        "provenance": {
            key: provenance[key]
            for key in (
                "display_name",
                "binary",
                "cli_version",
                "argv",
                "session_start_flag",
                "session_resume_flag",
                "git",
                "runner_sha256",
                "protocol_sha256",
                "run_config",
                "command",
            )
        },
        "inputs": provenance["inputs"][task_dir.name],
        "rounds": [],
    }


def validate_report(
    report: dict,
    task_dir: Path,
    harness: str,
    session_mode: str,
    manifest: dict,
    provenance: dict,
    task_out: Path,
) -> None:
    if report.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"unsupported report schema for {task_dir.name}")
    expected = {
        "task": task_dir.name,
        "task_dir": str(task_dir.resolve()),
        "harness": harness,
        "session_mode": session_mode,
        "inputs": manifest,
    }
    for key, value in expected.items():
        if report.get(key) != value:
            raise ValueError(f"resume provenance mismatch for {task_dir.name}: {key}")
    if session_mode == "same":
        try:
            parsed_session_id = uuid.UUID(report.get("session_id", ""))
        except (ValueError, TypeError) as exc:
            raise ValueError(
                f"invalid or missing session id for {task_dir.name}"
            ) from exc
        if parsed_session_id.version != 4:
            raise ValueError(f"session id must be UUIDv4 for {task_dir.name}")
        if not isinstance(report.get("session_established"), bool):
            raise ValueError(f"invalid session state for {task_dir.name}")
    elif report.get("session_id") is not None:
        raise ValueError(f"fresh-session report has a session id for {task_dir.name}")

    recorded_provenance = report.get("provenance", {})
    for key in (
        "binary",
        "cli_version",
        "argv",
        "session_start_flag",
        "session_resume_flag",
        "runner_sha256",
        "protocol_sha256",
        "run_config",
    ):
        if recorded_provenance.get(key) != provenance.get(key):
            raise ValueError(f"resume runtime mismatch for {task_dir.name}: {key}")

    prompt_records = manifest["prompts"]
    records = report.get("rounds", [])
    if not isinstance(records, list) or len(records) > len(prompt_records):
        raise ValueError(f"invalid report rounds for {task_dir.name}")
    terminal_statuses = {"complete", "complete_with_failures"}
    if report.get("status") in terminal_statuses:
        if len(records) != len(prompt_records) or any(
            record.get("status") not in {"complete", "failed"}
            for record in records
        ):
            raise ValueError(
                f"incomplete rounds in terminal report for {task_dir.name}"
            )
        expected_status = (
            "complete"
            if all(record.get("status") == "complete" for record in records)
            else "complete_with_failures"
        )
        if report.get("status") != expected_status:
            raise ValueError(f"invalid terminal status for {task_dir.name}")
        if report.get("summary") != summarize(report, len(prompt_records)):
            raise ValueError(f"summary mismatch for terminal report {task_dir.name}")
    unfinished_seen = False
    for expected_round, record in enumerate(records, 1):
        expected_prompt = prompt_records[expected_round - 1]
        if record.get("round") != expected_round:
            raise ValueError(f"non-consecutive report rounds for {task_dir.name}")
        if (
            record.get("prompt_file") != expected_prompt["file"]
            or record.get("prompt_sha256") != expected_prompt["sha256"]
        ):
            raise ValueError(
                f"round provenance mismatch for {task_dir.name} round {expected_round}"
            )
        staged_prompt = task_out / "artifacts" / f"round{expected_round:02d}_prompt.md"
        if (
            not staged_prompt.is_file()
            or sha256_file(staged_prompt) != expected_prompt["sha256"]
        ):
            raise ValueError(
                f"staged prompt mismatch for {task_dir.name} round {expected_round}"
            )
        status = record.get("status")
        if status not in {"complete", "failed"}:
            if unfinished_seen:
                raise ValueError(f"multiple unfinished rounds for {task_dir.name}")
            unfinished_seen = True
            continue
        if unfinished_seen:
            raise ValueError(
                f"finalized round follows an unfinished round for {task_dir.name}"
            )
        if not isinstance(record.get("workspace_sha256"), str):
            raise ValueError(
                f"missing workspace evidence for {task_dir.name} round {expected_round}"
            )
        expected_snapshot = Path("artifacts") / f"round{expected_round:02d}_index.html"
        snapshot_sha256 = None
        if record.get("snapshot") is not None:
            if record.get("snapshot") != str(expected_snapshot):
                raise ValueError(
                    f"invalid snapshot path for {task_dir.name} round {expected_round}"
                )
            snapshot = task_out / expected_snapshot
            snapshot_sha256 = sha256_file(snapshot) if snapshot.is_file() else None
            if snapshot_sha256 != record.get("snapshot_sha256"):
                raise ValueError(
                    f"snapshot mismatch for {task_dir.name} round {expected_round}"
                )
        attempts = record.get("attempts")
        last_attempt = attempts[-1] if isinstance(attempts, list) and attempts else None
        if not last_attempt or last_attempt.get("status") not in {
            "finished",
            "interrupted",
        }:
            raise ValueError(
                f"incomplete attempt evidence for {task_dir.name} round {expected_round}"
            )
        if status == "complete":
            outcome = last_attempt.get("outcome")
            accepted = bool(
                outcome == "completed"
                or (outcome == "timeout" and last_attempt.get("index_changed"))
            )
            if not (
                accepted
                and (last_attempt.get("smoke") or {}).get("alive")
                and snapshot_sha256 is not None
                and last_attempt.get("index_sha256") == snapshot_sha256
                and record.get("no_op")
                == (outcome == "completed" and not last_attempt.get("index_changed"))
            ):
                raise ValueError(
                    f"incomplete success evidence for {task_dir.name} round {expected_round}"
                )
        elif not isinstance(record.get("failure_reason"), str):
            raise ValueError(
                f"missing failure evidence for {task_dir.name} round {expected_round}"
            )


def load_or_create_report(
    task_dir: Path,
    harness: str,
    session_mode: str,
    task_out: Path,
    provenance: dict,
    *,
    resume: bool,
) -> dict:
    report_path = task_out / "report.json"
    manifest = provenance["inputs"][task_dir.name]
    if not resume:
        return new_report(task_dir, harness, session_mode, provenance)
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot load resume report {report_path}: {exc}") from exc
    validate_report(
        report,
        task_dir,
        harness,
        session_mode,
        manifest,
        provenance,
        task_out,
    )
    return report


async def screenshot(url: str, path: Path) -> None:
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            args=[
                "--password-store=basic",
                "--use-mock-keychain",
                "--use-gl=angle",
                "--enable-unsafe-swiftshader",
            ]
        )
        try:
            page = await (
                await browser.new_context(viewport={"width": 1280, "height": 720})
            ).new_page()
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(2500)
            await page.screenshot(path=str(path))
        finally:
            await browser.close()


def stage_inputs(
    task_dir: Path,
    prompts: list[Path],
    artifacts: Path,
    workspace: Path,
    manifest: dict,
    *,
    prepare_assets: bool,
) -> None:
    for source, expected in zip(prompts, manifest["prompts"]):
        destination = artifacts / f"round{expected['round']:02d}_prompt.md"
        if prepare_assets:
            payload = source.read_bytes()
            if hashlib.sha256(payload).hexdigest() != expected["sha256"]:
                raise ValueError(f"prompt changed after preflight: {source}")
            destination.write_bytes(payload)
        elif (
            not destination.is_file() or sha256_file(destination) != expected["sha256"]
        ):
            raise ValueError(f"staged prompt mismatch: {destination}")

    if not prepare_assets:
        return
    assets = task_dir / "assets"
    if assets.is_dir():
        destination = workspace / "assets"
        shutil.copytree(assets, destination, dirs_exist_ok=True)
        if sha256_tree(destination) != manifest["assets_sha256"]:
            raise ValueError(f"assets changed during staging: {assets}")

    three_dst = workspace / "assets" / "_shared" / "three"
    repo_three = ROOT / "benchmarks" / "_shared" / "three"
    if (
        repo_three.is_dir()
        and (three_dst / "build").is_dir()
        and not (three_dst / "jsm").is_dir()
    ):
        shutil.rmtree(three_dst, ignore_errors=True)
        shutil.copytree(repo_three, three_dst)


def finalized_prefix(report: dict, task_out: Path) -> int:
    finalized = 0
    for record in report["rounds"]:
        if record.get("status") not in {"complete", "failed"}:
            break
        if snapshot_path := record.get("snapshot"):
            snapshot = task_out / snapshot_path
            if not snapshot.is_file() or sha256_file(snapshot) != record.get(
                "snapshot_sha256"
            ):
                raise ValueError(f"snapshot changed after round {record['round']}")
        finalized += 1
    return finalized


def file_similarity(first: Path, second: Path) -> float:
    return difflib.SequenceMatcher(
        None,
        first.read_text(errors="replace").splitlines(),
        second.read_text(errors="replace").splitlines(),
    ).ratio()


def summarize(report: dict, total_rounds: int) -> dict:
    finalized = [
        record
        for record in report["rounds"]
        if record.get("status") in {"complete", "failed"}
    ]
    complete = [record for record in finalized if record.get("status") == "complete"]
    failed = [record for record in finalized if record.get("status") == "failed"]
    return {
        "rounds_total": total_rounds,
        "rounds_processed": len(finalized),
        "rounds_completed": len(complete),
        "rounds_failed": len(failed),
        "rounds_alive": sum(
            bool((record.get("smoke") or {}).get("alive")) for record in finalized
        ),
        "timeouts_accepted": sum(
            bool(record.get("timeout_accepted")) for record in complete
        ),
        "no_op_rounds": sum(bool(record.get("no_op")) for record in complete),
    }


def attempt_ready_to_finalize(attempt: dict, index_path: Path) -> bool:
    if not (
        attempt.get("status") == "finished"
        and attempt.get("outcome") in {"completed", "timeout"}
        and (attempt.get("smoke") or {}).get("alive")
        and index_path.is_file()
        and attempt.get("index_sha256") == sha256_file(index_path)
    ):
        return False
    return attempt.get("outcome") == "completed" or bool(
        attempt.get("index_changed")
    )


class TaskOutputLock:
    def __init__(self, path: Path):
        self.path = path
        self.handle = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                if self.handle.tell() == 0:
                    self.handle.write(b"\0")
                    self.handle.flush()
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError) as exc:
            self.handle.close()
            self.handle = None
            raise RuntimeError(
                f"task output is already locked: {self.path.parent}"
            ) from exc

    def release(self) -> None:
        if self.handle is None:
            return
        if os.name == "nt":
            import msvcrt

            self.handle.seek(0)
            msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        self.handle.close()
        self.handle = None


async def run_task(
    task_dir: Path,
    harness: str,
    out_root: Path,
    gen_timeout: int,
    retries: int,
    provenance: dict,
    *,
    resume: bool,
    session_mode: str,
    browser_semaphore: asyncio.Semaphore | None = None,
    max_interrupt_resumes: int = 1,
) -> dict:
    lock = TaskOutputLock(out_root / task_dir.name / ".run.lock")
    lock.acquire()
    try:
        return await _run_task(
            task_dir,
            harness,
            out_root,
            gen_timeout,
            retries,
            provenance,
            resume=resume,
            session_mode=session_mode,
            browser_semaphore=browser_semaphore,
            max_interrupt_resumes=max_interrupt_resumes,
        )
    finally:
        lock.release()


async def _run_task(
    task_dir: Path,
    harness: str,
    out_root: Path,
    gen_timeout: int,
    retries: int,
    provenance: dict,
    *,
    resume: bool,
    session_mode: str,
    browser_semaphore: asyncio.Semaphore | None = None,
    max_interrupt_resumes: int = 1,
) -> dict:
    name = task_dir.name
    task_out = out_root / name
    workspace = task_out / "ws"
    artifacts = task_out / "artifacts"
    report_path = task_out / "report.json"
    prompts = natural_prompts(task_dir)

    resume_existing = resume and report_path.is_file()
    report = load_or_create_report(
        task_dir,
        harness,
        session_mode,
        task_out,
        provenance,
        resume=resume_existing,
    )
    spec = get_harness_spec(harness)
    if (
        resume_existing
        and session_mode == "same"
        and report.get("session_established")
        and spec is not None
        and spec.binary == "qodercli"
        and not await asyncio.to_thread(
            qoder_session_exists,
            report["session_id"],
            workspace,
        )
    ):
        raise ValueError(f"Qoder session evidence is missing for {name}")
    if report.get("status") in {"complete", "complete_with_failures"} or (
        report.get("status") == "failed"
        and any(record.get("chain_aborted") for record in report.get("rounds", []))
    ):
        expected_hash = (
            report["rounds"][-1].get("workspace_sha256") if report["rounds"] else None
        )
        if (
            expected_hash
            and await asyncio.to_thread(
                sha256_tree,
                task_out / "ws",
            )
            != expected_hash
        ):
            raise ValueError(f"workspace changed after completed run for {name}")
        return report

    artifacts.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)
    if not resume_existing:
        atomic_write_json(report_path, report)
    if not report.get("workspace_prepared"):
        await asyncio.to_thread(
            stage_inputs,
            task_dir,
            prompts,
            artifacts,
            workspace,
            report["inputs"],
            prepare_assets=True,
        )
        report["workspace_prepared"] = True
        report["workspace_baseline_sha256"] = await asyncio.to_thread(
            sha256_tree,
            workspace,
        )
        report["updated_at"] = utc_now()
        atomic_write_json(report_path, report)
    else:
        await asyncio.to_thread(
            stage_inputs,
            task_dir,
            prompts,
            artifacts,
            workspace,
            report["inputs"],
            prepare_assets=False,
        )

    for record in report["rounds"]:
        if record.get("status") == "running":
            record["status"] = "interrupted"
            for attempt in record.get("attempts", []):
                if attempt.get("status") == "running":
                    attempt["status"] = "interrupted"
                    attempt["finished_at"] = utc_now()

    done = finalized_prefix(report, task_out)
    if not report["rounds"] and report.get("workspace_baseline_sha256"):
        workspace_hash = await asyncio.to_thread(sha256_tree, workspace)
        if workspace_hash != report["workspace_baseline_sha256"]:
            raise ValueError(f"workspace changed before first round for {name}")
    if done and len(report["rounds"]) == done:
        expected_hash = report["rounds"][-1].get("workspace_sha256")
        workspace_hash = await asyncio.to_thread(sha256_tree, workspace)
        if expected_hash and workspace_hash != expected_hash:
            raise ValueError(f"workspace changed after finalized round for {name}")

    server, port = serve_dir(workspace)
    url = f"http://127.0.0.1:{port}/index.html"

    async def browser_call(function, *args):
        if browser_semaphore is None:
            return await function(*args)
        async with browser_semaphore:
            return await function(*args)

    report["url"] = url
    report["status"] = "running"
    report["updated_at"] = utc_now()
    atomic_write_json(report_path, report)
    log(name, f"{len(prompts)} rounds, harness={harness}, session_mode={session_mode}")

    current_record = None
    current_attempt = None
    try:
        for index, prompt_file in enumerate(prompts):
            round_number = index + 1
            if round_number <= done:
                log(
                    name,
                    f"round {round_number}/{len(prompts)}: verified finalized -> skip",
                )
                continue

            prompt_copy = artifacts / f"round{round_number:02d}_prompt.md"
            text = prompt_copy.read_text(encoding="utf-8")
            if len(report["rounds"]) > index:
                record = report["rounds"][index]
            else:
                record = {
                    "round": round_number,
                    "prompt_file": prompt_file.name,
                    "prompt_sha256": sha256_file(prompt_copy),
                    "prompt_chars": len(text),
                    "status": "pending",
                    "attempts": [],
                }
                report["rounds"].append(record)
            current_record = record

            log(
                name,
                f"=== round {round_number}/{len(prompts)} ({prompt_file.name}) ===",
            )
            index_path = workspace / "index.html"
            last_attempt = record["attempts"][-1] if record["attempts"] else None
            smoke = (last_attempt or {}).get("smoke") or record.get("smoke")
            round_passed = bool(
                last_attempt and attempt_ready_to_finalize(last_attempt, index_path)
            )
            while not round_passed and (
                sum(
                    attempt.get("status") == "finished"
                    for attempt in record["attempts"]
                )
                < retries + 1
                and sum(
                    attempt.get("status") == "interrupted"
                    for attempt in record["attempts"]
                )
                <= max_interrupt_resumes
            ):
                attempt_number = len(record["attempts"]) + 1
                prior_attempts = [
                    attempt
                    for item in report["rounds"]
                    for attempt in item.get("attempts", [])
                ]
                first_call = not prior_attempts
                if session_mode == "same":
                    if first_call:
                        action = "start"
                    elif report["session_established"]:
                        action = "resume"
                    else:
                        session_exists = await asyncio.to_thread(
                            qoder_session_exists,
                            report["session_id"],
                            workspace,
                        )
                        if session_exists:
                            report["session_established"] = True
                            action = "resume"
                        elif all(
                            attempt.get("status") == "interrupted"
                            or attempt.get("outcome") == "timeout"
                            for attempt in prior_attempts
                        ):
                            action = "start"
                        else:
                            raise RuntimeError(
                                f"native session {report['session_id']} was not created"
                            )
                    session_kwargs = {
                        "session_id": report["session_id"],
                        "session_mode": action,
                    }
                else:
                    action = "execute" if first_call else "continue"
                    session_kwargs = {}

                task_text = text
                if smoke and not smoke.get("alive"):
                    task_text = text + crash_report(smoke)

                before_index_sha256 = (
                    sha256_file(index_path) if index_path.is_file() else None
                )
                attempt = {
                    "attempt": attempt_number,
                    "action": action,
                    "status": "running",
                    "started_at": utc_now(),
                    "index_before_sha256": before_index_sha256,
                }
                record["attempts"].append(attempt)
                current_attempt = attempt
                record["status"] = "running"
                report["status"] = "running"
                report["updated_at"] = utc_now()
                atomic_write_json(report_path, report)

                run_id = f"{report['run_id']}_{name}_r{round_number}a{attempt_number}"
                if action in {"start", "execute"}:
                    result = await execute_harness(
                        harness,
                        task_text,
                        workspace,
                        timeout=gen_timeout,
                        run_id=run_id,
                        **session_kwargs,
                    )
                else:
                    result = await continue_harness(
                        harness,
                        task_text,
                        workspace,
                        timeout=gen_timeout,
                        run_id=run_id,
                        prompt_template=(
                            None if session_mode == "same" else CONTINUE_NEUTRAL
                        ),
                        **session_kwargs,
                    )

                attempt.update(
                    {
                        key: result.get(key)
                        for key in (
                            "success",
                            "outcome",
                            "exit_code",
                            "artifact_changed",
                            "generation_time_ms",
                            "files_created",
                        )
                    }
                )
                attempt["error"] = redact_diagnostic(result.get("error"), 800)
                attempt["stdout_tail"] = redact_diagnostic(
                    result.get("stdout_tail"), 1500
                )
                attempt["stderr_tail"] = redact_diagnostic(
                    result.get("stderr_tail"), 800
                )
                attempt["artifact_present"] = index_path.is_file()
                attempt["index_sha256"] = (
                    sha256_file(index_path) if index_path.is_file() else None
                )
                attempt["index_changed"] = bool(
                    attempt["index_sha256"]
                    and attempt["index_sha256"] != before_index_sha256
                )
                infra = classify_infra(
                    result.get("stdout_tail"),
                    result.get("stderr_tail"),
                    result.get("error"),
                )
                attempt["infra"] = (
                    [infra[0], redact_diagnostic(infra[1], 300)] if infra else None
                )
                attempt["finished_at"] = utc_now()
                attempt["status"] = "finished"
                if session_mode == "same" and action == "start":
                    session_observed = result.get("outcome") == "completed"
                    if result.get("outcome") == "timeout":
                        session_observed = await asyncio.to_thread(
                            qoder_session_exists,
                            report["session_id"],
                            workspace,
                        )
                    attempt["session_observed"] = session_observed
                    if session_observed:
                        report["session_established"] = True

                completed_artifact = bool(
                    result.get("outcome") == "completed"
                    and attempt["artifact_present"]
                )
                changed_timeout_artifact = bool(
                    result.get("outcome") == "timeout" and attempt["index_changed"]
                )
                can_smoke = (
                    (completed_artifact or changed_timeout_artifact)
                    and (session_mode != "same" or report["session_established"])
                )
                smoke = await browser_call(smoke_check, url) if can_smoke else None
                attempt["smoke"] = smoke
                accepted_timeout = changed_timeout_artifact and bool(
                    smoke and smoke.get("alive")
                )
                attempt["timeout_accepted"] = accepted_timeout
                attempt["no_op"] = bool(
                    result.get("outcome") == "completed"
                    and smoke
                    and smoke.get("alive")
                    and not attempt["index_changed"]
                )
                round_passed = attempt_ready_to_finalize(attempt, index_path)
                report["updated_at"] = utc_now()
                atomic_write_json(report_path, report)
                log(
                    name,
                    f"round {round_number} attempt {attempt_number}: "
                    f"action={action} outcome={result.get('outcome')} "
                    f"index_changed={attempt['index_changed']} "
                    f"alive={bool(smoke and smoke.get('alive'))}",
                )
                if round_passed:
                    break
                infra_kind = attempt["infra"][0] if attempt["infra"] else None
                if infra_kind in NON_RETRYABLE_INFRA:
                    break

            last_attempt = record["attempts"][-1] if record["attempts"] else None
            infra_kind = (
                last_attempt["infra"][0]
                if last_attempt and last_attempt.get("infra")
                else None
            )
            if not round_passed and infra_kind in NON_RETRYABLE_INFRA:
                record["status"] = "failed"
                record["chain_aborted"] = True
                record["failure_reason"] = f"non-retryable infrastructure: {infra_kind}"
                record["workspace_sha256"] = await asyncio.to_thread(
                    sha256_tree,
                    workspace,
                )
                report["status"] = "failed"
                report["summary"] = summarize(report, len(prompts))
                report["updated_at"] = utc_now()
                atomic_write_json(report_path, report)
                log(name, f"ABORTING: {record['failure_reason']}")
                break

            if not round_passed:
                record["status"] = "failed"
                record["failure_reason"] = (
                    f"round failed after {len(record['attempts'])} attempts"
                )
                record["smoke"] = (last_attempt or {}).get("smoke")
                record["timeout_accepted"] = False
                record["no_op"] = False
                if index_path.is_file():
                    snapshot = artifacts / f"round{round_number:02d}_index.html"
                    await asyncio.to_thread(shutil.copy2, index_path, snapshot)
                    record["snapshot"] = str(snapshot.relative_to(task_out))
                    record["snapshot_sha256"] = sha256_file(snapshot)
                    record["index_bytes"] = index_path.stat().st_size
                record["workspace_sha256"] = await asyncio.to_thread(
                    sha256_tree,
                    workspace,
                )
                record["finalized_at"] = utc_now()
                report["summary"] = summarize(report, len(prompts))
                report["updated_at"] = utc_now()
                atomic_write_json(report_path, report)
                log(name, f"CONTINUING AFTER FAILURE: {record['failure_reason']}")
                continue

            snapshot = artifacts / f"round{round_number:02d}_index.html"
            await asyncio.to_thread(shutil.copy2, index_path, snapshot)
            record["snapshot"] = str(snapshot.relative_to(task_out))
            record["snapshot_sha256"] = sha256_file(snapshot)
            record["index_bytes"] = index_path.stat().st_size
            record["smoke"] = smoke
            record["timeout_accepted"] = bool(last_attempt.get("timeout_accepted"))
            record["no_op"] = bool(last_attempt.get("no_op"))
            previous_snapshot = next(
                (
                    task_out / prior["snapshot"]
                    for prior in reversed(report["rounds"][:index])
                    if prior.get("snapshot")
                ),
                None,
            )
            if previous_snapshot is not None:
                similarity = await asyncio.to_thread(
                    file_similarity,
                    previous_snapshot,
                    index_path,
                )
                record["index_similarity"] = round(similarity, 4)
                record["full_rewrite"] = similarity < FULL_REWRITE_THRESHOLD
            try:
                image = artifacts / f"round{round_number:02d}.png"
                await browser_call(screenshot, url, image)
                record["screenshot"] = str(image.relative_to(task_out))
            except Exception as exc:
                record["screenshot_error"] = f"{type(exc).__name__}: {exc}"
            record["workspace_sha256"] = await asyncio.to_thread(
                sha256_tree,
                workspace,
            )
            record["status"] = "complete"
            record["completed_at"] = utc_now()
            report["summary"] = summarize(report, len(prompts))
            report["updated_at"] = utc_now()
            atomic_write_json(report_path, report)

        if len(report["rounds"]) == len(prompts) and all(
            record.get("status") in {"complete", "failed"}
            for record in report["rounds"]
        ):
            report["status"] = (
                "complete"
                if all(record.get("status") == "complete" for record in report["rounds"])
                else "complete_with_failures"
            )
        report["summary"] = summarize(report, len(prompts))
        report["updated_at"] = utc_now()
        atomic_write_json(report_path, report)
        log(name, f"DONE: {report['summary']}")
        return report
    except asyncio.CancelledError:
        if current_attempt is not None and current_attempt.get("status") == "running":
            current_attempt["status"] = "interrupted"
            current_attempt["finished_at"] = utc_now()
        if current_record is not None:
            current_record["status"] = "interrupted"
        report["status"] = "interrupted"
        report["summary"] = summarize(report, len(prompts))
        report["updated_at"] = utc_now()
        atomic_write_json(report_path, report)
        raise
    except Exception as exc:
        if current_attempt is not None and current_attempt.get("status") == "running":
            current_attempt["status"] = "failed"
            current_attempt["finished_at"] = utc_now()
            current_attempt["error"] = f"{type(exc).__name__}: {exc}"
        if current_record is not None and current_record.get("status") == "running":
            current_record["status"] = "failed"
        report["status"] = "failed"
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["summary"] = summarize(report, len(prompts))
        report["updated_at"] = utc_now()
        atomic_write_json(report_path, report)
        raise
    finally:
        await asyncio.to_thread(stop, server)


async def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run prompt-only archive tasks with an explicit session protocol.",
        epilog=(
            "Use --session-mode same for the canonical Qoder 1M protocol. "
            "Runner --resume restores report progress; Qoder continuation uses -r internally."
        ),
    )
    parser.add_argument(
        "--harness",
        default="qodercli+qwen3.8-max-1m",
        help="registered Harness preset (default: qodercli+qwen3.8-max-1m)",
    )
    parser.add_argument(
        "--session-mode",
        choices=("same", "fresh"),
        required=True,
        help="same: one native CLI session per task; fresh: workspace-only continuation",
    )
    parser.add_argument(
        "--task",
        action="append",
        required=True,
        help="archive task directory; repeat for parallel tasks",
    )
    parser.add_argument(
        "--out", default=None, help="result root; required with --resume"
    )
    parser.add_argument(
        "--gen-timeout",
        type=int,
        default=14400,
        help="seconds allowed per model attempt (default: 14400 / 4 hours)",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=1,
        help="extra completed attempts per failed round",
    )
    parser.add_argument(
        "--max-interrupt-resumes",
        type=int,
        default=1,
        help="extra resumptions after interrupted calls",
    )
    parser.add_argument(
        "--max-concurrency",
        type=int,
        default=20,
        help="maximum concurrently active tasks",
    )
    parser.add_argument(
        "--browser-concurrency",
        type=int,
        default=4,
        help="maximum concurrent browser checks",
    )
    parser.add_argument(
        "--resume", action="store_true", help="resume a compatible report in --out"
    )
    parser.add_argument(
        "--preflight-only",
        action="store_true",
        help="validate without invoking a model",
    )
    parser.add_argument(
        "--allow-unsafe-local-agent",
        action="store_true",
        help="acknowledge that trusted prompts run a local CLI with permission checks disabled",
    )
    args = parser.parse_args()

    if not args.preflight_only and not args.allow_unsafe_local_agent:
        parser.error("model execution requires --allow-unsafe-local-agent")
    if args.resume and not args.out:
        parser.error("--resume requires an explicit --out")
    if args.gen_timeout <= 0:
        parser.error("--gen-timeout must be positive")
    if args.retries < 0:
        parser.error("--retries must be non-negative")
    if args.max_interrupt_resumes < 0:
        parser.error("--max-interrupt-resumes must be non-negative")
    if args.max_concurrency <= 0:
        parser.error("--max-concurrency must be positive")
    if args.browser_concurrency <= 0:
        parser.error("--browser-concurrency must be positive")

    task_dirs = [Path(value) for value in args.task]
    out_root = (
        Path(args.out).resolve()
        if args.out
        else ROOT / "sandbox" / f"archive_run_{time.strftime('%m%d_%H%M%S')}"
    )
    run_config = {
        "out_root": str(out_root),
        "gen_timeout": args.gen_timeout,
        "retries": args.retries,
        "max_interrupt_resumes": args.max_interrupt_resumes,
        "max_concurrency": args.max_concurrency,
        "browser_concurrency": args.browser_concurrency,
        "trusted_input_acknowledged": bool(args.allow_unsafe_local_agent),
    }
    try:
        provenance = await preflight(
            task_dirs,
            args.harness,
            args.session_mode,
            out_root,
            resume=args.resume,
            run_config=run_config,
        )
        provenance["command"] = [
            sys.executable,
            str(Path(__file__).resolve()),
            *sys.argv[1:],
        ]
    except ValueError as exc:
        parser.error(str(exc))

    if args.preflight_only:
        print(json.dumps(provenance, indent=2, ensure_ascii=False))
        return 0

    out_root.mkdir(parents=True, exist_ok=True)
    batch_lock = TaskOutputLock(out_root / ".run.lock")
    batch_lock.acquire()
    try:
        if not args.resume:
            atomic_write_json(out_root / "run.json", batch_manifest(provenance))
        task_semaphore = asyncio.Semaphore(args.max_concurrency)
        browser_semaphore = asyncio.Semaphore(args.browser_concurrency)

        async def run_limited(task_dir: Path):
            async with task_semaphore:
                return await run_task(
                    task_dir.resolve(),
                    args.harness,
                    out_root,
                    args.gen_timeout,
                    args.retries,
                    provenance,
                    resume=args.resume,
                    session_mode=args.session_mode,
                    browser_semaphore=browser_semaphore,
                    max_interrupt_resumes=args.max_interrupt_resumes,
                )

        results = await asyncio.gather(
            *[run_limited(task_dir) for task_dir in task_dirs],
            return_exceptions=True,
        )
        failures = []
        summaries = []
        for task_dir, result in zip(task_dirs, results):
            if isinstance(result, BaseException):
                failures.append(
                    {
                        "task": task_dir.name,
                        "error": f"{type(result).__name__}: {result}",
                    }
                )
            else:
                summaries.append({"task": task_dir.name, **result.get("summary", {})})
        print(
            json.dumps(
                {
                    "out_root": str(out_root),
                    "tasks": summaries,
                    "failures": failures,
                },
                indent=2,
            )
        )
        incomplete = any(
            item.get("rounds_completed") != item.get("rounds_total")
            for item in summaries
        )
        return 1 if failures or incomplete else 0
    finally:
        batch_lock.release()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

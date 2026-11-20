"""Checkpoint-start evaluation using the unchanged legacy judge agent.

Each mapped start forms one judge_run group; unbound criteria use a fresh load.
Attempts keep a frozen request, start/plugin inputs and per-group commits so an
interrupted evaluation can continue without selecting a new plugin.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

import httpx

from app.config import HARNESS_PRESETS
from app.services.checkpoint_start import StartFailed, jump_hook, resume_check_hook
from app.services.folder_eval import snapshot, web_files
from app.services.deprecated.judge import JUDGE_PROMPT, judge_prompt_hash, judge_run
from app.services.progress_plugin import install_plugin
from app.services.scene_checkpoint import ContinuationRefused, file_sha256, write_json_atomic
from app.services.scene_harness import InvalidAttempt, QuietHandler, digest_files
from app.services.scene_start import START_FIELDS, check_start_binding, evaluation_items
from app.services.scoring import JudgeUnmeasurable, dedupe_results

log = logging.getLogger(__name__)

EVALUATOR = "checkpoint_judge"
REQUEST_FORMAT = "checkpoint-judge-request/1"
CHECKPOINT_FORMAT = "checkpoint-judge/1"
GROUP_FORMAT = "checkpoint-group/1"
RESULT_FORMAT = "checkpoint-judge-result/1"
FUSION_KEYS = ("deterministic_verdict", "disputed", "judge_opinion", "assertion_results")
NO_VERDICT_REASONING = "Judge returned no verdict for this criterion"
INTERRUPT_REASONS = ("cancelled", "quota", "auth", "infrastructure", "server_restart", "judgment", "error")
UNKNOWN_CAUSES = ("plugin", "native_reach", "evidence", "prerequisite", "specification", "test_design")


class EvaluationInterrupted(JudgeUnmeasurable):
    def __init__(self, reason: str, detail: str = "", *, step: str | None = None):
        if reason not in INTERRUPT_REASONS:
            raise ValueError(f"unknown interrupt reason: {reason}")
        super().__init__(reason, detail)
        self.reason, self.step, self.directory = reason, step, None


def unknown_cause_counts(results) -> dict[str, int]:
    counts = dict.fromkeys(UNKNOWN_CAUSES, 0)
    for result in results:
        for row in result["diagnostics"]:
            if row.get("status") == "UNKNOWN":
                counts[row["unknown_cause"]] += 1
    return counts

REPOSITORY = Path(__file__).resolve().parents[3]
CODE_FILES = (
    "app/services/deprecated/judge.py", "app/services/browser_tool.py", "app/services/replay_recording.py",
    "app/services/checkpoint_start.py", "app/services/deprecated/checkpoint_judge.py",
    "app/services/deprecated/checkpoint_evaluation.py", "app/services/scene_evaluation.py", "app/services/scene_start.py",
    "app/services/progress_build.py", "app/services/progress_discovery.py",
    "app/services/progress_validation.py", "app/services/progress_plugin.py",
    "app/services/progress_contract.py", "app/services/start_mapping.py", "app/services/plugin_starts.py",
    "app/services/scoring.py", "app/services/folder_eval.py", "app/services/scene_harness.py",
    "app/services/scene_checkpoint.py", "app/services/rubric_specification.py",
    "app/services/rubric_decomposition/schema.py", "app/services/visual_floor.py", "app/schemas.py", "app/config.py",
)
_LOADED_CODE = {name: hashlib.sha256((REPOSITORY / name).read_bytes()).hexdigest() for name in CODE_FILES}

INTERRUPT_KINDS = {
    "quota": "quota", "auth": "auth", "binary_missing": "error", "page_load": "infrastructure",
    "stream_idle": "infrastructure", "service": "infrastructure", "timeout": "judgment",
    "no_verdict": "judgment",
}


def _reject_specification(specification: dict | None) -> None:
    if specification is not None:
        raise ValueError("checkpoint_judge supports ordinary criteria only; rubric_specification is not supported")


def item_criteria(items: list[dict], criteria: list[dict], specification: dict | None = None) -> dict[str, dict]:
    """Return independent copies of the ordinary criteria passed to judge_run."""
    _reject_specification(specification)
    by_id = {c["id"]: c for c in criteria}
    return {item["id"]: copy.deepcopy(by_id[item["id"]]) for item in items}


def build_groups(items: list[dict], starts: dict[str, str | None] | None,
                 texts: dict[str, dict]) -> list[dict]:
    """Group items by mapped start, retaining first-start and criterion order."""
    order: dict[str | None, list[str]] = {}
    for item in items:
        start = starts[item["id"]] if starts is not None else None
        order.setdefault(start, []).append(item["id"])
    return [
        {"key": f"g{n}", "start": start, "items": ids, "criteria": [texts[i] for i in ids]}
        for n, (start, ids) in enumerate(order.items(), 1)
    ]


def item_verdict(row: dict | None) -> tuple[str, str | None, str | None]:
    if row is not None and row.get("passed") is True:
        return "PASS", None, None
    if row is None or row.get("evidence_type") in ("not_evaluated", "undiscover"):
        return "UNKNOWN", "native_reach", (row or {}).get("evidence_type") or "not_evaluated"
    return "FAIL", None, None


def parent_status(parts: list[dict]) -> str:
    statuses = {part["status"] for part in parts}
    return "FAIL" if "FAIL" in statuses else "UNKNOWN" if "UNKNOWN" in statuses else "PASS"


def aggregate(groups: list[dict], outcomes: dict[str, dict], criteria: list[dict],
              specification: dict | None = None) -> list[dict]:
    """Map every ordinary parent criterion to exactly one checkpoint_judge row."""
    _reject_specification(specification)
    ids = [item_id for group in groups for item_id in group["items"]]
    expected = [criterion["id"] for criterion in criteria]
    if len(ids) != len(set(ids)) or set(ids) != set(expected):
        raise ValueError("groups must cover every evaluation item exactly once")

    diagnostics: dict[str, dict] = {}
    for group in groups:
        if group["key"] not in outcomes:
            raise ValueError(f"group {group['key']} has no outcome")
        outcome = outcomes[group["key"]]
        if outcome["status"] == "jump_failed":
            last = outcome["failures"][-1]
            rows, provenance = None, {}
        elif outcome["status"] == "judged":
            rows, provenance = {}, outcome.get("provenance") or {}
            for row in outcome["rows"]:
                rows.setdefault(row["criterion_id"], row)
        else:
            raise ValueError(f"group {group['key']} has unknown outcome status {outcome['status']!r}")

        for item_id in group["items"]:
            if rows is None:
                row = {}
                status, cause = "UNKNOWN", "plugin"
                reason = f"plugin_jump_failed: {last['stage']}: {last['error']}"
                reasoning = (f"The validated plugin jump to {group['start']} failed on both tries; "
                             "the host did not start the judge agent for this group.")
            else:
                row = rows.get(item_id)
                status, cause, reason = item_verdict(row)
                row = row or {}
                reasoning = row.get("judge_reasoning") or row.get("evidence_text") or NO_VERDICT_REASONING
            diagnostic = {
                "id": item_id, "atom_id": None, "case_id": None, "criterion_id": item_id,
                "start": group["start"], "group": group["key"], "status": status,
                "unknown_cause": cause, "unknown_reason": reason, "reasoning": str(reasoning),
                "confidence": row.get("confidence"), "failure_category": row.get("failure_category"),
                "evidence_type": row.get("evidence_type"), "judge_model": provenance.get("judge_model"),
                "judge_prompt_hash": provenance.get("judge_prompt_hash"),
            }
            diagnostic.update({key: copy.deepcopy(row[key]) for key in FUSION_KEYS if key in row})
            diagnostics[item_id] = diagnostic

    results = []
    for criterion in criteria:
        part = diagnostics[criterion["id"]]
        status = parent_status([part])
        results.append({
            "criterion_id": criterion["id"], "passed": status == "PASS",
            "evidence_type": "undiscover" if status == "UNKNOWN" else EVALUATOR,
            "failure_category": "none" if status == "PASS" else "incomplete",
            "judge_reasoning": f"{part['id']} [{status}]: {part['reasoning']}",
            "scene_status": status, "diagnostics": [part], "start": part["start"],
        })
    return results


def code_hashes() -> dict[str, str]:
    return dict(_LOADED_CODE)


def check_judge_harness(harness_id: str) -> None:
    preset = HARNESS_PRESETS.get(harness_id)
    if preset is None:
        raise ValueError(f"Unknown judge harness {harness_id!r}: the legacy judge agent needs a registered preset")
    if preset.get("evaluator_only"):
        raise ValueError(f"Judge harness {harness_id} is evaluator-only; the legacy judge agent cannot use it")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _emitter(on_step, number: int):
    async def emit(action: str, detail: str) -> None:
        if on_step is not None:
            await on_step({"action": action, "detail": detail, "scene_attempt": number})
    return emit


def _criteria_sha256(group: dict) -> str:
    return hashlib.sha256(json.dumps(group["criteria"], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _group_content_sha256(record: dict) -> str:
    content = {key: value for key, value in record.items() if key != "content_sha256"}
    encoded = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def load_group(work: Path, group: dict, harness_id: str) -> dict | None:
    """Load a valid group commit; set an invalid one aside instead of deleting it."""
    key = group["key"]
    path = work / "groups" / f"{key}.json"
    if not path.is_file():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get("content_sha256") != _group_content_sha256(record):
            raise ValueError("group checkpoint content integrity check failed")
        if record["format"] != GROUP_FORMAT:
            raise ValueError("unsupported group checkpoint format")
        if ((record["key"], record["start"], record["deterministic_fusion"], record["items"],
             record["criteria_sha256"], record["judge_harness"])
                != (key, group["start"], group["start"] is None, group["items"],
                    _criteria_sha256(group), harness_id)):
            raise ValueError("checkpoint belongs to another group, criteria or judge harness")
        if record["status"] == "judged":
            rows, judge_dir = record["rows"], record["judge_dir"]
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise ValueError("judged rows must be objects")
            row_ids = [row.get("criterion_id") for row in rows]
            if len(row_ids) != len(set(row_ids)) or set(row_ids) != set(group["items"]):
                raise ValueError("judged rows must cover the group's items exactly once")
            if (not isinstance(record["provenance"], dict) or not judge_dir.startswith(f"judge_{key}-")
                    or (work / judge_dir).parent != work or not (work / judge_dir).is_dir()):
                raise ValueError("judged group without provenance or its judge directory")
        elif record["status"] == "jump_failed":
            failures = record["failures"]
            if (not isinstance(failures, list) or len(failures) != 2
                    or not all(isinstance(f, dict) and "stage" in f and "error" in f for f in failures)):
                raise ValueError("a jump_failed group must record exactly two failed tries")
        else:
            raise ValueError(f"unknown group status {record['status']!r}")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        stale = work / "groups" / f"stale-{1 + sum(1 for _ in (work / 'groups').glob(f'stale-*-{key}.json'))}-{key}.json"
        path.replace(stale)
        log.warning("group checkpoint %s set aside as %s: %s", key, stale.name, error)
        return None
    return record


def save_group(work: Path, group: dict, harness_id: str, *, status: str, judge_dir: str,
               failures: list[dict], rows: list[dict] | None = None, provenance: dict | None = None,
               jump: dict | None = None) -> dict:
    record = {
        "format": GROUP_FORMAT, "key": group["key"], "start": group["start"], "items": group["items"],
        "deterministic_fusion": group["start"] is None,
        "criteria_sha256": _criteria_sha256(group), "judge_harness": harness_id, "status": status,
        "judge_dir": judge_dir,
    }
    if status == "judged":
        record.update(rows=rows, provenance=provenance)
    record.update(jump=jump, failures=failures, committed_at=_now())
    record["content_sha256"] = _group_content_sha256(record)
    (work / "groups").mkdir(exist_ok=True)
    write_json_atomic(work / "groups" / f"{group['key']}.json", record)
    return record


def _next_model_id(work: Path, key: str) -> str:
    numbers = [int(suffix) for path in work.glob(f"judge_{key}-*")
               if (suffix := path.name.rsplit("-", 1)[1]).isdigit()]
    model_id = f"{key}-{max(numbers, default=0) + 1}"
    (work / f"judge_{model_id}").mkdir()
    return model_id


@asynccontextmanager
async def _serve(root: Path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(root)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        try:
            await asyncio.to_thread(server.shutdown)
        finally:
            server.server_close()


async def _close_orphan(judge_dir: Path) -> None:
    port_file = judge_dir / ".browser_port"
    if not port_file.is_file():
        return
    try:
        port = int(port_file.read_text().strip())
        async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
            await client.post(f"http://127.0.0.1:{port}", json={"cmd": "close", "args": []})
    except Exception:
        pass


def _plugin_game(source: Path, package: dict, target: Path) -> dict[str, str]:
    snapshot(source, web_files(source), target)
    for name, data in install_plugin(source, package).items():
        (target / name).write_bytes(data)
    return digest_files(target)


async def _interrupt(work: Path, error: Exception, step: str, emit) -> EvaluationInterrupted:
    if isinstance(error, EvaluationInterrupted):
        interrupted = error
    elif isinstance(error, JudgeUnmeasurable):
        reason = INTERRUPT_KINDS.get(error.kind, "error")
        detail = error.detail if error.kind in ("quota", "auth") else f"{error.kind}: {error.detail}"
        interrupted = EvaluationInterrupted(reason, detail)
    else:
        interrupted = EvaluationInterrupted("error", f"{type(error).__name__}: {error}")
    interrupted.step = interrupted.step or step
    interrupted.directory = work.name
    write_json_atomic(work / "interrupted.json", {
        "reason": interrupted.reason, "error": interrupted.detail, "step": interrupted.step, "at": _now(),
    })
    await emit("scene_interrupted", f"Attempt paused ({interrupted.reason}); checkpoint kept: {interrupted.detail[:500]}")
    return interrupted


async def _run_group(work: Path, group: dict, package: dict | None, *, number: int, source: Path,
                     entry: str, prompt: str, harness_id: str, timeout: int, record_video: bool,
                     emit, on_step, judge) -> dict:
    key, start = group["key"], group["start"]
    root = work / "game-plugin" if start else source

    async def step(info: dict) -> None:
        if on_step is not None:
            await on_step({**info, "group": key, "start": start, "scene_attempt": number})

    failures, agent_failures = [], 0
    while True:
        model_id = _next_model_id(work, key)
        record, provenance = {}, {}
        hooks = ({"before_agent": jump_hook(package, start, record),
                  "after_agent": resume_check_hook(package, start, record)} if start else {})
        try:
            async with _serve(root) as origin:
                # Fresh-page assertions must not override judgments from a prepared checkpoint.
                rows = await judge(
                    html_url=f"{origin}/{quote(entry, safe='/')}", criteria=group["criteria"], prompt=prompt,
                    model_id=model_id, screenshot_dir=work / "screenshots", sandbox_html_path=root / entry,
                    judge_harness_id=harness_id, on_step=step, timeout=timeout,
                    provenance=provenance, record_video=record_video,
                    evidence_scope=(f"fresh_load_baseline_before_checkpoint:{start}" if start else "fresh_load"),
                    enable_deterministic_fusion=start is None, **hooks,
                )
        except StartFailed as error:
            failures.append({
                "try": len(failures) + 1, "stage": error.stage, "error": error.detail,
                "arrival": error.arrival, "judge_dir": f"judge_{model_id}", "jump": record,
            })
            if len(failures) < 2:
                await emit("checkpoint_jump_retry",
                           f"{key}: jump to {start} failed at {error.stage}; retrying once in a new session")
                continue
            return save_group(work, group, harness_id, status="jump_failed", failures=failures,
                              judge_dir=f"judge_{model_id}")
        except JudgeUnmeasurable as error:
            if error.kind == "cancelled":
                raise asyncio.CancelledError(error.detail) from error
            if error.retryable and agent_failures == 0:
                agent_failures += 1
                await emit("checkpoint_agent_retry", f"{key}: {error.kind}; retrying once")
                continue
            raise
        except asyncio.CancelledError:
            await _close_orphan(work / f"judge_{model_id}")
            raise
        rows, _, _ = dedupe_results(group["criteria"], rows)
        return save_group(work, group, harness_id, status="judged", rows=rows, provenance=provenance,
                          jump=record if start else None, failures=failures, judge_dir=f"judge_{model_id}")


async def _run_groups(work: Path, request: dict, package: dict | None, *, number: int, source: Path,
                      entry: str, prompt: str, harness_id: str, timeout: int, record_video: bool,
                      emit, on_step, judge, criteria: list[dict]) -> tuple[list[dict], dict]:
    outcomes, step = {}, "groups"
    try:
        for group in request["groups"]:
            step = f"group {group['key']}"
            outcome = load_group(work, group, harness_id)
            if outcome is None:
                await emit("checkpoint_group", f"{group['key']}: 起点 {group['start'] or '从头加载'}，{len(group['items'])} 项")
                outcome = await _run_group(
                    work, group, package, number=number, source=source, entry=entry, prompt=prompt,
                    harness_id=harness_id, timeout=timeout, record_video=record_video, emit=emit,
                    on_step=on_step, judge=judge,
                )
            outcomes[group["key"]] = outcome

        step = "publish"
        results = aggregate(request["groups"], outcomes, criteria)
        checkpoint = json.loads((work / "checkpoint.json").read_text(encoding="utf-8"))
        summary = [{
            "key": group["key"], "start": group["start"], "items": group["items"],
            "deterministic_fusion": group["start"] is None,
            "status": outcome["status"], "judge_dir": outcome["judge_dir"],
            "judge_model": (outcome.get("provenance") or {}).get("judge_model"),
            "judge_prompt_hash": (outcome.get("provenance") or {}).get("judge_prompt_hash"),
            "failure": ({"stage": outcome["failures"][-1]["stage"], "error": outcome["failures"][-1]["error"]}
                        if outcome["status"] == "jump_failed" else None),
        } for group in request["groups"] for outcome in [outcomes[group["key"]]]]
        metadata = {
            "start_binding": request["start_binding"], "unknown_causes": unknown_cause_counts(results),
            "groups": summary,
        }
        write_json_atomic(work / "result.json", {
            "format": RESULT_FORMAT, "results": results, "attempt": number, **metadata,
            "source_sha256": checkpoint["source_sha256"], "plugin_game_sha256": checkpoint["plugin_game_sha256"],
        })
        await emit("scene_valid", "Validated attempt ready for result publication")
    except Exception as error:
        interrupted = await _interrupt(work, error, step, emit)
        if interrupted is error:
            raise
        raise interrupted from error
    return results, {
        "evaluator": EVALUATOR, "directory": work.name, "attempt": number, "judge_harness": harness_id,
        "progress_harness": request["progress_harness"], "judge_prompt_hash": judge_prompt_hash(JUDGE_PROMPT),
        **metadata,
    }


def check_continuation(work: Path, *, source: Path, entry: str, criteria: list, prompt: str,
                       rubric_specification: dict | None, harness_id: str, record_video: bool) -> dict:
    """Admit only an identical frozen attempt; never acquire or remap a plugin."""
    _reject_specification(rubric_specification)
    work, source = Path(work).resolve(), Path(source).resolve()

    def refused(what):
        return ContinuationRefused(f"Cannot continue {work.name}: {what}; use 重新评测 (rejudge) instead")

    def digest(root):
        try:
            return digest_files(root)
        except (OSError, ValueError):
            return None

    try:
        checkpoint = json.loads((work / "checkpoint.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        checkpoint = None
    if not isinstance(checkpoint, dict) or checkpoint.get("format") != CHECKPOINT_FORMAT:
        raise refused("the attempt has no checkpoint-judge checkpoint")
    if (work / "result.json").exists():
        raise refused("the attempt already has a published result")
    if any(not path.resolve().is_relative_to(work) for path in work.rglob("*")):
        raise refused("the attempt contains links outside its directory")
    if (checkpoint.get("judge_harness"), checkpoint.get("record_video")) != (harness_id, bool(record_video)):
        raise refused("the judge harness or the video setting changed")
    if checkpoint.get("code_sha256") != code_hashes():
        raise refused("the evaluator code changed since the checkpoint; restart the server after code changes and rejudge")
    for name, key in (("request.json", "request_sha256"), ("start-binding.json", "start_binding_sha256"),
                      ("plugin.json", "plugin_sha256")):
        if file_sha256(work / name) != checkpoint.get(key):
            raise refused(f"{name} changed since the checkpoint")

    request = json.loads((work / "request.json").read_text(encoding="utf-8"))
    try:
        items = evaluation_items(criteria, prompt, None)
    except ValueError as error:
        raise refused(f"the task criteria, prompt or harness changed ({error})") from error
    expected = {
        "entry": entry, "criteria": criteria, "task_prompt": prompt, "judge_harness": harness_id, "items": items,
    }
    if any(request.get(key) != value for key, value in expected.items()) or "rubric_specification" in request:
        raise refused("the task criteria, prompt or harness changed")

    starts = start_binding = None
    if (work / "start-binding.json").is_file():
        binding = json.loads((work / "start-binding.json").read_text(encoding="utf-8"))
        package = json.loads((work / "plugin.json").read_text(encoding="utf-8")) if (work / "plugin.json").is_file() else None
        start_binding = {"binding": binding, "package": package}
        try:
            starts = check_start_binding(start_binding, items, source=source, entry=entry)
        except (ValueError, InvalidAttempt) as error:
            raise refused(f"the start binding no longer fits: {error}") from error
        if (request.get("item_starts") != starts
                or request.get("start_binding") != {key: binding[key] for key in START_FIELDS}):
            raise refused("the start binding no longer fits: the frozen request records other starts")
    elif ((work / "plugin.json").exists() or request.get("item_starts") is not None
          or request.get("start_binding") is not None):
        raise refused("the start binding no longer fits: the attempt has no saved start binding")

    if build_groups(items, starts, item_criteria(items, criteria)) != request.get("groups"):
        raise refused("the start groups no longer recompute identically")
    source_hashes = digest(source)
    if not source_hashes or source_hashes != checkpoint.get("source_sha256"):
        raise refused("the game source changed")
    plugin_game = checkpoint.get("plugin_game_sha256")
    if (digest(work / "game-plugin") != plugin_game) if plugin_game is not None else (work / "game-plugin").exists():
        raise refused("the plugin game copy changed")
    return {"request": request, "start_binding": start_binding, "checkpoint": checkpoint}


async def evaluate_checkpoint_judge(*, source: Path, entry: str, criteria: list[dict], prompt: str,
                                    destination: Path, harness_id: str, timeout: int = 900,
                                    record_video: bool = True, on_step=None, progress_harness: str | None = None,
                                    rubric_specification: dict | None = None, start_binding: dict | None = None,
                                    continue_from: Path | None = None, judge=None) -> tuple[list[dict], dict]:
    """Evaluate ordinary criteria, one unchanged judge_run call per start group."""
    _reject_specification(rubric_specification)
    judge = judge or judge_run
    check_judge_harness(harness_id)
    if continue_from is not None and start_binding is not None:
        raise ValueError("continue_from uses the attempt's saved start binding; do not pass start_binding")
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if continue_from is not None:
        work = Path(continue_from).resolve()
        if work.parent != destination:
            raise ContinuationRefused(
                f"Cannot continue {work.name}: it is not an attempt of this run; use 重新评测 (rejudge) instead")
        frozen = await asyncio.to_thread(
            check_continuation, work, source=source, entry=entry, criteria=criteria, prompt=prompt,
            rubric_specification=None, harness_id=harness_id, record_video=record_video,
        )
        request, number = frozen["request"], frozen["checkpoint"]["attempt"]
        package = frozen["start_binding"]["package"] if frozen["start_binding"] is not None else None
        emit = _emitter(on_step, number)
        await emit("scene_continue", f"Attempt {number}: continuing from its checkpoint; only missing groups run")
        return await _run_groups(
            work, request, package, number=number, source=source, entry=entry, prompt=prompt,
            harness_id=harness_id, timeout=timeout, record_video=record_video, emit=emit,
            on_step=on_step, judge=judge, criteria=criteria,
        )

    items = evaluation_items(criteria, prompt, None)
    starts = check_start_binding(start_binding, items, source=source, entry=entry) if start_binding is not None else None
    groups = build_groups(items, starts, item_criteria(items, criteria))
    binding, package = ((start_binding["binding"], start_binding["package"])
                        if start_binding is not None else (None, None))

    destination.mkdir(parents=True, exist_ok=True)
    number = 1 + sum(1 for path in destination.glob("attempt-*") if path.is_dir())
    work = destination / f"attempt-{number}-{uuid.uuid4().hex[:8]}"
    work.mkdir()
    emit = _emitter(on_step, number)
    request = {
        "format": REQUEST_FORMAT, "evaluator": EVALUATOR, "entry": entry, "criteria": criteria,
        "task_prompt": prompt, "judge_harness": harness_id, "progress_harness": progress_harness or harness_id,
        "record_video": bool(record_video), "items": items, "item_starts": starts,
        "start_binding": {key: binding[key] for key in START_FIELDS} if binding is not None else None,
        "groups": groups,
    }
    write_json_atomic(work / "request.json", request)
    if binding is not None:
        write_json_atomic(work / "start-binding.json", binding)
        if package is not None:
            write_json_atomic(work / "plugin.json", package)
    plugin_game = None
    if any(group["start"] for group in groups):
        plugin_game = await asyncio.to_thread(_plugin_game, source, package, work / "game-plugin")
    write_json_atomic(work / "checkpoint.json", {
        "format": CHECKPOINT_FORMAT, "attempt": number, "frozen_at": _now(),
        "request_sha256": file_sha256(work / "request.json"),
        "start_binding_sha256": file_sha256(work / "start-binding.json"),
        "plugin_sha256": file_sha256(work / "plugin.json"),
        "source_sha256": await asyncio.to_thread(digest_files, source), "plugin_game_sha256": plugin_game,
        "judge_harness": harness_id, "record_video": bool(record_video), "code_sha256": code_hashes(),
    })
    return await _run_groups(
        work, request, package, number=number, source=source, entry=entry, prompt=prompt,
        harness_id=harness_id, timeout=timeout, record_video=record_video, emit=emit,
        on_step=on_step, judge=judge, criteria=criteria,
    )

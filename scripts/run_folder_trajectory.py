"""Rejudge frozen checkpoints with bounded concurrency and immutable rubric provenance.

Preflight: python scripts/run_folder_trajectory.py SPEC --preflight-only
Run:       python scripts/run_folder_trajectory.py SPEC --id REPORT_ID --api URL
Resume the same report with --resume; never automatically re-POST an uncertain request.
"""
import argparse
import asyncio
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx

from app.config import get_harness_spec, settings
from app.routers.folder_eval_router import FolderEvalRequest
from app.services.folder_eval import scan_folder, web_files, folder_root
from app.services.rubric_decomposition import DecompositionRequest, InvalidDecomposition, decompose_rubrics
from app.services.rubric_specification import specification_hash, validate_rubric_specification
from app.services.trajectory_eval import RUBRIC_CP_PROTOCOL, compile_rounds, summarize

DEFAULT_RUBRIC_HARNESS = "codex+gpt-6.1-sol"
REPOSITORY = Path(__file__).resolve().parents[1]
TERMINAL_STATUSES = {"completed", "failed", "cancelled", "unmeasurable"}
EVALUATION_CODE_KEYS = ("runner_sha256", "evaluation_code_hashes", "judge_sha256", "browser_sha256")


def load_input_file(spec_path, item, field, inputs, *, json_file=False):
    filename = item.get(f"{field}_file")
    if filename is not None:
        if field in item:
            raise ValueError(f"Supply either {field} or {field}_file, not both")
        source = (spec_path.parent / filename).resolve()
        contents = source.read_text(encoding="utf-8-sig")
        item[field] = json.loads(contents) if json_file else contents
        inputs[str(source)] = digest(source)


def validate_checkpoint_specification(item, artifact, harness=DEFAULT_RUBRIC_HARNESS):
    artifact = validate_rubric_specification(artifact, item["criteria"], prompt=item["prompt"])
    request = DecompositionRequest.model_validate(item["decomposition_request"]).model_dump(mode="json")
    if artifact["input"] != request:
        raise ValueError("Frozen specification input differs from this checkpoint/history")
    if artifact["harness"] != harness:
        raise ValueError("Frozen specification differs from decomposition_harness")
    return artifact


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(spec_path):
    spec_path = Path(spec_path).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    inputs = {str(spec_path): digest(spec_path)}
    spec.setdefault("checkpoint_concurrency", 2)
    if type(spec["checkpoint_concurrency"]) is not int or not 1 <= spec["checkpoint_concurrency"] <= 4:
        raise ValueError("checkpoint_concurrency must be an integer from 1 to 4")
    rubric_mode = spec.get("scoring_protocol") == RUBRIC_CP_PROTOCOL
    if rubric_mode:
        spec.setdefault("title", spec.get("game_title", spec_path.stem))
        for key in ("judge_harness", "progress_harness", "decomposition_harness"):
            harness = spec.setdefault(key, DEFAULT_RUBRIC_HARNESS)
            preset = get_harness_spec(harness)
            if harness != DEFAULT_RUBRIC_HARNESS and (not preset or preset.binary != "codex"):
                raise ValueError(f"rubric_cp_v1 requires a Codex {key}")
        spec.setdefault("judge_timeout", 3600)
        spec.setdefault("record_video", True)
        spec.setdefault("task_timeout", 21600)
        if type(spec["task_timeout"]) is not int or spec["task_timeout"] < 60:
            raise ValueError("task_timeout must be an integer >= 60 seconds")
        for item in spec["rounds"]:
            load_input_file(spec_path, item, "prompt", inputs)
            load_input_file(spec_path, item, "criteria", inputs, json_file=True)
            load_input_file(spec_path, item, "rubric_specification", inputs, json_file=True)
            for history in item.get("history", []):
                load_input_file(spec_path, history, "prompt", inputs)
                load_input_file(spec_path, history, "criteria", inputs, json_file=True)
                history["task_prompt"] = history.pop("prompt", history.get("task_prompt", ""))
                history.pop("prompt_file", None)
                if "criteria" in history:
                    history["rubrics"] = [{"id": c["id"], "text": c.get("description", c.get("text")),
                                           "weight": c.get("weight")} for c in history.pop("criteria")]
                history.pop("criteria_file", None)
    else:
        for change in spec["rounds"]:
            if change.get("introduce_file"):
                source = (spec_path.parent / change["introduce_file"]).resolve()
                change["introduce"] += json.loads(source.read_text(encoding="utf-8"))
                inputs[str(source)] = digest(source)
    rounds = compile_rounds(spec)
    scan = scan_folder(spec["root"])
    for item in rounds:
        if item["entry"] not in scan["entries"]:
            raise ValueError(f"Missing entry: {item['entry']}")
        FolderEvalRequest(root=spec["root"], entries=[item["entry"]], criteria=item["criteria"],
                          judge_harness=spec["judge_harness"], judge_timeout=spec["judge_timeout"])
        if rubric_mode:
            item["decomposition_request"] = DecompositionRequest.model_validate(
                item["decomposition_request"]).model_dump(mode="json")
            if "rubric_specification" in item:
                item["rubric_specification"] = validate_checkpoint_specification(item, item["rubric_specification"], spec["decomposition_harness"])
                item["rubric_specification_sha256"] = specification_hash(item["rubric_specification"])
    root = folder_root(spec["root"])
    source_hashes = {p.relative_to(root).as_posix(): digest(p) for p in web_files(root)}
    prepared = {**spec, "rounds": rounds, "input_hashes": inputs, "source_hashes": source_hashes,
            "runner_sha256": digest(Path(__file__)),
            "judge_sha256": digest(REPOSITORY / "app/services/judge.py"),
            "browser_sha256": digest(REPOSITORY / "app/services/browser_tool.py")}
    if rubric_mode:
        names = ["app/services/trajectory_eval.py", "app/services/scene_harness.py", "app/services/atomic_scene.py",
                 "app/services/scene_evaluation.py", "app/services/scene_recovery.py", "app/services/rubric_specification.py",
                 "app/services/scoring.py", "app/services/folder_eval.py",
                 "app/routers/folder_eval_router.py", "app/routers/eval_router.py",
                 "app/config.py", "app/models.py", "app/schemas.py"]
        names += [p.relative_to(REPOSITORY).as_posix() for p in
                  sorted((REPOSITORY / "app/services/rubric_decomposition").glob("*.py"))]
        prepared["evaluation_code_hashes"] = {name: digest(REPOSITORY / name) for name in names}
    return prepared


def save(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


async def freeze_specification(item, data, path):
    """Publish once, recover a completed publication after interruption, and reuse it."""
    artifact = item.get("rubric_specification")
    artifact_path = item.get("rubric_specification_path")
    if artifact is not None:
        artifact = validate_checkpoint_specification(item, artifact, data["decomposition_harness"])
        if specification_hash(artifact) != item["rubric_specification_sha256"]:
            raise ValueError("Frozen specification fingerprint changed")
        if artifact_path:
            disk_artifact = json.loads(Path(artifact_path).read_text(encoding="utf-8"))
            if specification_hash(disk_artifact) != item["rubric_specification_sha256"]:
                raise ValueError("Saved specification fingerprint changed")
        return artifact
    cp_directory = path.parent / f"{path.stem}.specifications" / f"cp{item['checkpoint']}"
    publications = sorted(cp_directory.glob("attempt-*/detailed_rubrics.json"))
    if len(publications) > 1:
        raise ValueError("Multiple frozen specifications found for checkpoint; reconcile before resuming")
    if publications:
        artifact_path = publications[0]
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
    else:
        if item.get("task_id"):
            raise ValueError("Submitted checkpoint has no frozen specification; reconcile before resuming")
        cp_directory.mkdir(parents=True, exist_ok=True)
        attempt = 1
        while (cp_directory / f"attempt-{attempt:03d}").exists():
            attempt += 1
        destination = cp_directory / f"attempt-{attempt:03d}"
        # [EXPERIMENTAL probe-2026-10-09] 3 attempts = fresh generation + up to two
        # targeted revision passes against the reviewer's findings.
        artifact = await decompose_rubrics(item["decomposition_request"], destination,
                                          harness_id=data["decomposition_harness"], timeout=data["judge_timeout"],
                                          max_attempts=3)
        artifact_path = destination / "detailed_rubrics.json"
    artifact = validate_checkpoint_specification(item, artifact, data["decomposition_harness"])
    item.update(rubric_specification=artifact, rubric_specification_sha256=specification_hash(artifact),
                rubric_specification_path=str(artifact_path.resolve()))
    save(path, data)
    return artifact


def submission_payload(args, data, item):
    payload = {"root": data["root"], "entries": [item["entry"]], "criteria": item["criteria"],
               "display_title": f"{args.id} / cp{item['round']} · 纯评测+录像",
               "prompt": item.get("prompt", f"Evaluate checkpoint {item['round']} against only the supplied criteria. "
                                  "Do not generate or modify game files. Use runtime evidence and do not fabricate state."),
               "judge_harness": data["judge_harness"], "judge_timeout": data["judge_timeout"],
               "record_video": data["record_video"]}
    if data.get("scoring_protocol") == RUBRIC_CP_PROTOCOL:
        payload.update(scene_harness=True, progress_harness=data["progress_harness"],
                       rubric_specification=item["rubric_specification"])
    return payload


def has_published_results(rounds):
    for item in rounds:
        run = item.get("run") or {}
        metrics = run.get("metrics") or run.get("metrics_json") or {}
        if (run.get("score") is not None or run.get("judge_results") or
                item.get("scene_evidence") or run.get("scene_evidence") or metrics.get("scene_evidence") or
                (metrics.get("evaluation_attempt") or {}).get("status") == "completed" or
                item.get("task_status") == "completed"):
            return True
    return False


def check_resume(previous, prepared, *, accept_evaluation_code_change=False):
    keys = ["input_hashes", "source_hashes", "judge_harness", "judge_timeout", "record_video",
            "runner_sha256", "judge_sha256", "browser_sha256", "checkpoint_concurrency"]
    if prepared.get("scoring_protocol") == RUBRIC_CP_PROTOCOL:
        keys += ["scoring_protocol", "progress_harness", "decomposition_harness", "task_timeout", "evaluation_code_hashes"]
    for key in keys:
        if previous.get(key) != prepared.get(key):
            if accept_evaluation_code_change and key in EVALUATION_CODE_KEYS:
                continue
            raise ValueError(f"Resume fingerprint mismatch: {key}")
    if prepared.get("scoring_protocol") == RUBRIC_CP_PROTOCOL:
        immutable = ("scoring_protocol", "round", "checkpoint", "entry", "prompt", "criteria", "decomposition_request")
        old_rounds = [{key: item.get(key) for key in immutable} for item in previous["rounds"]]
        new_rounds = [{key: item.get(key) for key in immutable} for item in prepared["rounds"]]
        if old_rounds != new_rounds:
            raise ValueError("Resume fingerprint mismatch: checkpoint inputs")
    if accept_evaluation_code_change:
        if prepared.get("scoring_protocol") != RUBRIC_CP_PROTOCOL:
            raise ValueError("Accepting evaluator code changes requires rubric_cp_v1")
        if previous.get("root") != prepared.get("root"):
            raise ValueError("Resume fingerprint mismatch: root")
        if any(previous.get(key) != prepared.get(key) for key in EVALUATION_CODE_KEYS):
            if has_published_results(previous["rounds"]):
                raise ValueError("Cannot change evaluator code after a published evaluation result")
            return {"old": {key: copy.deepcopy(previous.get(key)) for key in EVALUATION_CODE_KEYS},
                    "new": {key: copy.deepcopy(prepared.get(key)) for key in EVALUATION_CODE_KEYS}}
    return None


def apply_evaluation_code_revision(data, revision):
    if has_published_results(data["rounds"]):
        raise ValueError("Cannot change evaluator code after a published evaluation result")
    if any(data.get(key) != revision["old"][key] for key in EVALUATION_CODE_KEYS):
        raise ValueError("Evaluator code fingerprints changed since revision validation")
    data.setdefault("evaluation_code_revisions", []).append(
        {**copy.deepcopy(revision), "accepted_at_utc": datetime.now(timezone.utc).isoformat()})
    data.update(copy.deepcopy(revision["new"]))


async def get_task_with_retry(client, url):
    for attempt in range(3):
        try:
            return await client.get(url)
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
            if attempt == 2:
                raise
            await asyncio.sleep(2 ** (attempt + 1))


async def execute(args, data, path):
    semaphore = asyncio.Semaphore(data.get("checkpoint_concurrency", 2))
    async with httpx.AsyncClient(base_url=args.api, trust_env=False, timeout=120) as client:
        if data.get("scoring_protocol") == RUBRIC_CP_PROTOCOL:
            response = await client.get("/openapi.json")
            try:
                response.raise_for_status()
                schemas = response.json().get("components", {}).get("schemas", {})
                supported = ("rubric_specification" in schemas.get("FolderEvalRequest", {}).get("properties", {}) and
                             "rubric_specification_sha256" in schemas.get("EvalTaskResponse", {}).get("properties", {}))
            except (httpx.HTTPStatusError, ValueError, AttributeError, TypeError):
                supported = False
            if not supported:
                raise RuntimeError("评测服务尚不支持冻结评分规格；请重启更新后的评测服务，再运行本批次。")
        revision = getattr(args, "evaluation_code_revision", None)
        if revision:
            # A stopped runner's cached report may be older than the API results.
            # Check all existing tasks before accepting new code or starting work.
            for item in data["rounds"]:
                if not item.get("task_id"):
                    continue
                response = await get_task_with_retry(client, f"/api/eval/{item['task_id']}")
                response.raise_for_status()
                task = response.json()
                if task.get("rubric_specification_sha256") != item.get("rubric_specification_sha256"):
                    raise ValueError("Server specification fingerprint differs from the frozen checkpoint")
                current = [{"task_status": task["status"], "run": run} for run in task.get("runs", [])]
                if task["status"] == "completed" or has_published_results(current):
                    raise ValueError("Cannot change evaluator code after a published evaluation result")
                if task["status"] not in TERMINAL_STATUSES:
                    raise ValueError("Wait for existing evaluations to stop before changing evaluator code")
            apply_evaluation_code_revision(data, revision)
            save(path, data)
            args.evaluation_code_revision = None
        async def run(item):
            async with semaphore:
                if item.get("submitting") and not item.get("task_id"):
                    raise RuntimeError("Uncertain prior POST; inspect Tasks and reconcile task_id before resuming")
                if data.get("scoring_protocol") == RUBRIC_CP_PROTOCOL:
                    try:
                        await freeze_specification(item, data, path)
                    except InvalidDecomposition as error:
                        item.update(specification_error=str(error), task_status="unmeasurable")
                        save(path, data)
                        print(f"cp{item['round']} specification failed: {error}", flush=True)
                        return
                    if item.pop("specification_error", None) is not None:
                        item.pop("task_status", None)
                        save(path, data)
                if not item.get("task_id"):
                    item["submitting"] = True
                    save(path, data)
                    response = await client.post("/api/folder-eval", json=submission_payload(args, data, item))
                    response.raise_for_status()
                    task = response.json()
                    item.update(task_id=task["id"], submitting=False)
                    save(path, data)
                    print(f"cp{item['round']} created {task['id']}", flush=True)
                last = None
                started = asyncio.get_running_loop().time()
                while True:
                    try:
                        response = await get_task_with_retry(client, f"/api/eval/{item['task_id']}")
                    except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as error:
                        item["polling_error"] = (f"Task GET failed after 3 attempts ({type(error).__name__}); "
                                                 "resume reuses the saved task ID")
                        save(path, data)
                        raise
                    response.raise_for_status()
                    item.pop("polling_error", None)
                    task = response.json()
                    if (data.get("scoring_protocol") == RUBRIC_CP_PROTOCOL and
                            task.get("rubric_specification_sha256") != item["rubric_specification_sha256"]):
                        item["polling_error"] = "Server specification fingerprint differs from the frozen checkpoint"
                        save(path, data)
                        raise ValueError(item["polling_error"])
                    if task["status"] != last:
                        last = task["status"]
                        print(f"cp{item['round']} {last}", flush=True)
                    if last in TERMINAL_STATUSES:
                        item["task_status"] = last
                        item["run"] = task["runs"][0] if task["runs"] else None
                        save(path, data)
                        break
                    if asyncio.get_running_loop().time() - started >= data.get("task_timeout", 21600):
                        item["polling_error"] = "Task polling timed out; resume reuses the saved task ID"
                        save(path, data)
                        raise TimeoutError(f"cp{item['round']}: {item['polling_error']}")
                    await asyncio.sleep(15)
        await asyncio.gather(*(run(item) for item in data["rounds"]))
        if data.get("scoring_protocol") == RUBRIC_CP_PROTOCOL:
            data["summary"] = summarize(data["rounds"])
        else:
            report = await client.get(f"/api/trajectories/{args.id}")
            report.raise_for_status()
            data["summary"] = report.json()
        root = Path(data["root"])
        if data.get("scoring_protocol") == RUBRIC_CP_PROTOCOL:
            try:
                current_sources = {p.relative_to(root).as_posix(): digest(p) for p in web_files(root)}
                data["source_unchanged"] = current_sources == data["source_hashes"]
            except (OSError, ValueError):
                data["source_unchanged"] = False
            if not data["source_unchanged"]:
                data["summary"].update(complete=False, trajectory=None, integrity_error="source_changed")
                save(path, data)
                raise RuntimeError("Game sources changed during evaluation; report provenance is invalid. "
                                   "Restore the original sources before resuming, or use a new report ID.")
        else:
            data["source_unchanged"] = all((root / name).is_file() and digest(root / name) == sha for name, sha in data["source_hashes"].items())
        save(path, data)
        print(json.dumps({"complete": data["summary"]["complete"], "source_unchanged": data["source_unchanged"]}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spec", type=Path)
    parser.add_argument("--preflight-only", action="store_true")
    parser.add_argument("--id")
    parser.add_argument("--api", default="http://127.0.0.1:8404")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--accept-evaluation-code-change", action="store_true",
                        help="With --resume, audit evaluator code changes only before any result is published")
    args = parser.parse_args()
    if args.accept_evaluation_code_change and not args.resume:
        parser.error("--accept-evaluation-code-change requires --resume")
    data = prepare(args.spec.resolve())
    print(json.dumps({"rounds": [{"round": r["round"], "rubrics": len(r["criteria"])}
                                 if data.get("scoring_protocol") == RUBRIC_CP_PROTOCOL else
                                 {"round": r["round"], "new": len(r["new_ids"]), "reg": len(r["regression_ids"]),
                                  "rem": len(r["absence_ids"])} for r in data["rounds"]],
                      "source_files": len(data["source_hashes"]), "record_video": data["record_video"],
                      "checkpoint_concurrency": data["checkpoint_concurrency"]}), flush=True)
    if args.preflight_only:
        return
    if not args.id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in args.id):
        parser.error("--id must be a nonempty alphanumeric report ID (hyphens/underscores allowed)")
    path = settings.data_dir / "trajectories" / f"{args.id}.json"
    if args.resume:
        old = json.loads(path.read_text(encoding="utf-8"))
        try:
            args.evaluation_code_revision = check_resume(
                old, data, accept_evaluation_code_change=args.accept_evaluation_code_change)
        except ValueError as error:
            parser.error(str(error))
        data = old
    elif path.exists():
        parser.error("Report exists; use --resume or a new ID")
    path.parent.mkdir(parents=True, exist_ok=True)
    save(path, data)
    asyncio.run(execute(args, data, path))


if __name__ == "__main__":
    main()

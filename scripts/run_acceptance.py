"""Acceptance driver: run the modern scoring variants of one game build, one task at a time.

Plan only:  python scripts/run_acceptance.py MANIFEST --id ID
Dry run:    python scripts/run_acceptance.py MANIFEST --id ID --dry-run
Submit:     python scripts/run_acceptance.py MANIFEST --id ID --yes

The manifest selects `variants`, never the retired {decompose, plugin} toggles.
`atomic_plugin` explicitly combines scene_harness, a frozen specification, an existing
checkpoint binding and host-owned policies for every case. It is never enabled by default.

Resume the same output id with --resume --yes. An interrupted checkpoint evaluation
is continued in place through POST /api/eval/{task_id}/resume-checkpoint-evaluation
with {"run_id": ..., "continue_from": interruption.directory}. An uncertain POST is
never re-sent automatically. The batch stops when a run ends on quota, auth or cancel.

Only the folder-eval HTTP API is called; the Arena server makes every model call.
Output: <output>/manifest.json, runs.jsonl and tasks/<task_id>.json, read by
scripts/acceptance_report.py.
"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import string
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx

from app.config import HARNESS_PRESETS, settings
from app.routers.folder_eval_router import FolderEvalRequest
from app.services.folder_eval import folder_root, scan_folder, web_files
from app.services.atomic_plugin import validate_case_policies
from app.services.rubric_specification import specification_hash, validate_rubric_specification
from app.services.scene_start import evaluation_items
from app.services.start_mapping import DEFAULT_HARNESS as PROGRESS_HARNESS
from app.services.start_mapping import case_items, select_plugin

REPOSITORY = Path(__file__).resolve().parents[1]
TERMINAL_STATUSES = {"completed", "failed", "cancelled", "unmeasurable"}
STOP_KINDS = ("quota", "auth", "cancelled")
POLL_SECONDS = 15
ID_CHARS = set(string.ascii_letters + string.digits + "_-")
RESUME_PATH = "/api/eval/{task_id}/resume-checkpoint-evaluation"

# One row per scoring configuration this API can actually express.
VARIANTS: dict[str, dict] = {
    "legacy": {"scoring_mode": "legacy", "specification": False, "binding": False},
    "atomic": {"scoring_mode": "scene_harness", "specification": True, "binding": False},
    "checkpoint_fresh": {"scoring_mode": "checkpoint_judge", "specification": False, "binding": False},
    "checkpoint_bound": {"scoring_mode": "checkpoint_judge", "specification": False, "binding": True},
    "atomic_plugin": {"scoring_mode": "scene_harness", "specification": True, "binding": True},
}
# Historical manifests keep their recorded unsupported rows; new manifests describe this API.
UNSUPPORTED_COMBINATIONS = []
DEFAULTS = {
    "api": "http://127.0.0.1:8404",
    "judge_harness": "codex+gpt-6-astra",
    "progress_harness": PROGRESS_HARNESS,
    "judge_timeout": 3600,
    "record_video": True,
    "task_timeout": 21600,
    "repeats": 1,
    "variants": ["legacy", "atomic", "checkpoint_fresh", "checkpoint_bound"],
}
REQUIRED = ("root", "entry", "rubrics_file")
OPTIONAL = ("rubric_specification_file", "checkpoint_binding", "atomic_case_policies_file")
# Retired fields the old driver sent. They must never reappear in a payload (nor in a manifest).
RETIRED_KEYS = ("progress_plugin", "plugin_harness", "decompose_rubrics", "decompose", "plugin")
# folder_eval_router accepts this literal for scene judge / progress even though it is not
# a HARNESS_PRESETS entry (scene_harness invokes it as model "gpt-6.1-sol"). Mirror the
# server instead of refusing a harness the server would accept.
LEGACY_CODEX_HARNESS = "codex+gpt-6.1-sol"
CAPABILITIES = {
    "FolderEvalRequest": ("scoring_mode", "scene_harness", "rubric_specification", "checkpoint_bindings",
                          "progress_harness"),
    "EvalTaskResponse": ("rubric_specification_sha256",),
    "RunMetrics": ("scoring_mode", "checkpoint_evidence", "scene_evidence"),
}


class BatchStop(RuntimeError):
    """Stop the batch: no further run may be submitted until a human acts."""


def harness_binary(harness_id: str) -> str | None:
    """The binary the server would actually run for this harness id, or None when unknown."""
    if harness_id == LEGACY_CODEX_HARNESS:
        return "codex"
    preset = HARNESS_PRESETS.get(harness_id)
    return preset.get("binary") if preset else None


def digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def save_json(path: Path, value) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def save_rows(path: Path, rows: list[dict]) -> None:
    """One row per planned run, rewritten atomically on every change (never appended)."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    os.replace(temporary, path)


def load_rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def evaluation_code_hashes() -> dict[str, str]:
    return {path.relative_to(REPOSITORY).as_posix(): digest(path)
            for path in sorted((REPOSITORY / "app").rglob("*.py"))}


def source_hashes(root: Path) -> dict[str, str]:
    """The files the server snapshots; re-hashed after the batch to prove the game was not modified."""
    return {path.relative_to(root).as_posix(): digest(path) for path in web_files(root)}


def load_input_file(manifest_path: Path, data: dict, key: str, inputs: dict) -> dict:
    path = (manifest_path.parent / data[key]).resolve()
    inputs[str(path)] = digest(path)
    data[key] = str(path)
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError(f"{key} must contain a JSON object")
    return payload


def load_case_policies(manifest_path: Path, data: dict, spec: dict, inputs: dict) -> list[dict]:
    """Freeze the policy file and original history bytes without creating a policy or calling a model."""
    path = (manifest_path.parent / data["atomic_case_policies_file"]).resolve()
    inputs[str(path)] = digest(path)
    data["atomic_case_policies_file"] = str(path)
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    parsed = validate_case_policies(spec, raw)
    by_key = {(policy.atom_id, policy.case_id): policy.model_dump(mode="json") for policy in parsed}
    policies = [by_key[(item["atom_id"], item["case_id"])] for item in case_items(spec)]
    for policy in policies:
        for ref in policy["history_refs"]:
            if not isinstance(ref.get("path"), str) or not ref["path"].strip():
                raise ValueError("history refs require an original path")
            original = (path.parent / ref["path"]).resolve()
            actual = digest(original)
            if ref.get("sha256") != actual:
                raise ValueError(f"original history hash mismatch: {original}")
            ref["path"] = str(original)
            inputs[str(original)] = actual
    return policies


def check_variants(data: dict) -> None:
    variants = data["variants"]
    if not isinstance(variants, list) or not variants:
        raise ValueError("variants must be a nonempty list")
    if any(not isinstance(name, str) or not name for name in variants):
        raise ValueError("Every variant must be a nonempty string")
    if len(set(variants)) != len(variants):
        raise ValueError("Duplicate variant")
    unsupported = {row["name"]: row["reason"] for row in UNSUPPORTED_COMBINATIONS}
    for name in variants:
        if name in unsupported:
            raise ValueError(f"Variant {name} is unsupported: {unsupported[name]}; "
                             "this batch will not silently substitute another scoring mode")
        if name not in VARIANTS:
            raise ValueError(f"Unknown variant {name!r}; known variants are {sorted(VARIANTS)}")


def prepare(manifest_path, *, repeats: int | None = None) -> dict:
    """Validate the manifest offline and freeze everything a resume must not change."""
    manifest_path = Path(manifest_path).resolve()
    data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("Manifest must be a JSON object")
    # Retired keys first: they are also "unknown", but the caller needs to hear that the
    # field was replaced, not that it was misspelled.
    retired = sorted(set(data) & set(RETIRED_KEYS))
    if retired:
        raise ValueError(f"Retired manifest keys {retired}: use variants/scoring_mode; "
                         "progress_plugin and plugin_harness no longer exist")
    unknown = sorted(set(data) - set(DEFAULTS) - set(REQUIRED) - set(OPTIONAL))
    if unknown:
        raise ValueError(f"Unknown manifest keys: {unknown}")
    missing = [key for key in REQUIRED if key not in data]
    if missing:
        raise ValueError(f"Missing manifest keys: {missing}")
    data = {**copy.deepcopy(DEFAULTS), **data}
    if repeats is not None:
        data["repeats"] = repeats
    if not isinstance(data["api"], str) or not data["api"].startswith(("http://", "https://")):
        raise ValueError("api must be an http(s) URL")
    check_variants(data)
    if harness_binary(data["judge_harness"]) is None:
        raise ValueError("judge_harness must be a registered legacy judge preset")
    if (HARNESS_PRESETS.get(data["judge_harness"]) or {}).get("evaluator_only"):
        raise ValueError("judge_harness must not be an evaluator-only preset")
    if harness_binary(data["progress_harness"]) != "codex":
        raise ValueError("progress_harness must be a Codex preset")
    if type(data["record_video"]) is not bool:
        raise ValueError("record_video must be true or false")
    for key, low in (("judge_timeout", 60), ("task_timeout", 60), ("repeats", 1)):
        if type(data[key]) is not int or data[key] < low:
            raise ValueError(f"{key} must be an integer >= {low}")
    atomic = bool({"atomic", "atomic_plugin"} & set(data["variants"]))
    if atomic and harness_binary(data["judge_harness"]) != "codex":
        raise ValueError("The atomic/atomic_plugin variants require a Codex judge harness (automatic scene preparation)")
    if data["judge_timeout"] < 900 and atomic:
        raise ValueError("The atomic/atomic_plugin variants run a full scene preparation; judge_timeout must be >= 900")

    inputs: dict[str, str] = {str(manifest_path): digest(manifest_path)}
    source = load_input_file(manifest_path, data, "rubrics_file", inputs)
    # ImportedCriterion refuses weight null; omitting it gives the server's weight 1 (effective_weight).
    data["criteria"] = [{"id": row["id"], "description": row["text"],
                         **({"weight": row["weight"]} if row.get("weight") is not None else {})}
                        for row in source["rubrics"]]
    if len({row["id"] for row in data["criteria"]}) != len(data["criteria"]):
        raise ValueError("Rubric ids must be unique")
    data["prompt"] = source["task_prompt"]

    spec = None
    if data.get("rubric_specification_file"):
        spec = validate_rubric_specification(load_input_file(manifest_path, data, "rubric_specification_file", inputs),
                                             data["criteria"], prompt=data["prompt"])
    if atomic and spec is None:
        raise ValueError("rubric_specification_file is required for the atomic/atomic_plugin variants")
    if spec is not None and not atomic:
        raise ValueError("rubric_specification_file is only used by the atomic variant; "
                         "select that variant or drop the file")
    if spec is not None and spec["harness"] not in HARNESS_PRESETS:
        raise ValueError("Frozen specification records an unknown decomposition harness")
    data["rubric_specification"] = spec
    data["rubric_specification_sha256"] = specification_hash(spec) if spec else None
    # Recorded, not checked: the frozen spec may come from any Codex decomposition harness.
    data["rubric_specification_harness"] = spec["harness"] if spec else None
    if "atomic_plugin" in data["variants"]:
        if not data.get("atomic_case_policies_file"):
            raise ValueError("atomic_case_policies_file is required for atomic_plugin")
        data["atomic_case_policies"] = load_case_policies(manifest_path, data, spec, inputs)
        data["atomic_case_policies_sha256"] = specification_hash(data["atomic_case_policies"])
    elif data.get("atomic_case_policies_file") is not None:
        raise ValueError("atomic_case_policies_file is only used by atomic_plugin")

    root = folder_root(str((manifest_path.parent / data["root"]).resolve()))
    data["root"] = str(root)
    if data["entry"] not in scan_folder(str(root))["entries"]:
        raise ValueError(f"Missing entry: {data['entry']}")

    binding = None
    if data.get("checkpoint_binding") is not None:
        if not isinstance(data["checkpoint_binding"], dict) or set(data["checkpoint_binding"]) != {"job_id", "attempt_id"}:
            raise ValueError('checkpoint_binding requires only {"job_id": ..., "attempt_id": ...}')
        binding = {"job_id": data["checkpoint_binding"]["job_id"],
                   "attempt_id": data["checkpoint_binding"]["attempt_id"]}
        for key, value in binding.items():
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"checkpoint_binding.{key} must be a nonempty string")
    bound = bool({"checkpoint_bound", "atomic_plugin"} & set(data["variants"]))
    if binding is not None and not bound:
        raise ValueError("checkpoint_binding is only used by the checkpoint_bound variant or atomic_plugin")
    if binding is None and bound:
        raise ValueError("The checkpoint_bound/atomic_plugin variant requires checkpoint_binding")
    data["checkpoint_binding"] = binding
    data["checkpoint_binding_identity"] = None
    if binding is not None:
        _, status, selected_attempt, package = select_plugin(binding["job_id"], binding["attempt_id"])
        data["checkpoint_binding"] = {"job_id": binding["job_id"], "attempt_id": selected_attempt}
        data["checkpoint_binding_identity"] = {
            "job_id": binding["job_id"], "attempt_id": selected_attempt, "entry": data["entry"],
            "plugin_id": package.get("plugin_id") if package else None,
            "source_sha256": hashlib.sha256(json.dumps(
                source_hashes(root), sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            "plugin_source_sha256": (package or status.get("request") or {}).get("source_sha256"),
        }
        if status.get("id") != binding["job_id"]:
            raise ValueError("Plugin binding job does not exist")
        expected = (package or status.get("request") or {}).get("entry")
        if expected != data["entry"]:
            raise ValueError(f"Plugin binding entry {expected!r} differs from {data['entry']!r}")
        if (package or status.get("request") or {}).get("source_sha256") != source_hashes(root):
            raise ValueError("Plugin binding source does not match this game snapshot")

    rubrics = [item["id"] for item in evaluation_items(data["criteria"], data["prompt"], None)]
    atoms = None
    if spec is not None:
        # Unresolved specification rows are items too (UNKNOWN with a specification cause).
        atoms = [item["id"] for item in evaluation_items(data["criteria"], data["prompt"], spec)] + [
            f"{parent['criterion_id']}/unresolved-{index}" for parent in spec["detailed_rubrics"]["rubrics"]
            for index, _ in enumerate(parent["unresolved"], 1)]
    data["expected_item_ids"] = {"rubrics": rubrics, "atoms": atoms}
    data["variant_modes"] = {name: VARIANTS[name]["scoring_mode"] for name in data["variants"]}
    data["unsupported_combinations"] = copy.deepcopy(UNSUPPORTED_COMBINATIONS)
    for name in data["variants"]:
        FolderEvalRequest.model_validate(submission_payload(data, name, "validate"))
    data.update(input_hashes=inputs, source_hashes=source_hashes(root),
                evaluation_code_hashes=evaluation_code_hashes(),
                driver_sha256=digest(Path(__file__).resolve()))
    return data


def recorded(data: dict) -> dict:
    """What manifest.json stores: everything prepared except the spec body (its hash is kept)."""
    return json.loads(json.dumps({key: value for key, value in data.items() if key != "rubric_specification"},
                                 ensure_ascii=False))


def submission_payload(data: dict, variant: str, title: str) -> dict:
    """Never sends a retired field. The scoring mode is always explicit."""
    spec = VARIANTS[variant]
    payload = {"root": data["root"], "entries": [data["entry"]], "criteria": data["criteria"],
               "prompt": data["prompt"], "display_title": title,
               "judge_harness": data["judge_harness"], "judge_timeout": data["judge_timeout"],
               "record_video": data["record_video"],
               "scoring_mode": spec["scoring_mode"], "scene_harness": spec["scoring_mode"] == "scene_harness"}
    if spec["scoring_mode"] != "legacy":
        payload["progress_harness"] = data["progress_harness"]
    if spec["specification"]:
        payload["rubric_specification"] = data["rubric_specification"]
    if spec["binding"]:
        binding = dict(data["checkpoint_binding"])
        if variant == "atomic_plugin":
            binding["case_policies"] = data["atomic_case_policies"]
        payload["checkpoint_bindings"] = {data["entry"]: binding}
    return payload


def plan_rows(data: dict, run_id: str) -> list[dict]:
    """Repeat-major: a full set of variants finishes before the next repeat starts."""
    rows = []
    for repeat in range(1, data["repeats"] + 1):
        for name in data["variants"]:
            rows.append({"order": len(rows) + 1, "repeat": repeat, "variant": name,
                         "scoring_mode": VARIANTS[name]["scoring_mode"],
                         "display_title": f"acceptance {run_id} · {name} · r{repeat}"})
    return rows


def check_resume(previous: dict, data: dict) -> None:
    current = recorded(data)
    for key in sorted(set(previous) | set(current)):
        if key != "api" and previous.get(key) != current.get(key):
            raise ValueError(f"Resume fingerprint mismatch: {key}")


def check_capabilities(client: httpx.Client, variants=()) -> None:
    response = client.get("/openapi.json")
    try:
        response.raise_for_status()
        document = response.json()
        schemas = document["components"]["schemas"]
        missing = [f"{name}.{field}" for name, fields in CAPABILITIES.items() for field in fields
                   if field not in schemas.get(name, {}).get("properties", {})]
        if "atomic_plugin" in variants and "case_policies" not in schemas.get(
                "CheckpointBinding", {}).get("properties", {}):
            missing.append("CheckpointBinding.case_policies")
        if "post" not in document["paths"].get(RESUME_PATH, {}):
            missing.append(RESUME_PATH)
    except (httpx.HTTPStatusError, ValueError, KeyError, AttributeError, TypeError):
        missing = ["openapi.json"]
    if missing:
        raise RuntimeError(f"Arena API lacks modern acceptance support (missing {', '.join(missing)}); "
                           "restart the updated Arena server")


def get_task_with_retry(client: httpx.Client, url: str, sleep=time.sleep) -> httpx.Response:
    for attempt in range(3):
        try:
            return client.get(url)
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
            if attempt == 2:
                raise
            sleep(2 ** (attempt + 1))


def check_task(data: dict, row: dict, task: dict) -> str | None:
    """The server must evaluate exactly this variant with exactly the frozen inputs."""
    runs = task.get("runs") or []
    if not runs:
        return None
    metrics = runs[0].get("metrics") or {}
    recorded_mode = metrics.get("scoring_mode")
    if recorded_mode is not None and recorded_mode != row["scoring_mode"]:
        return f"Server scoring_mode {recorded_mode} differs from the planned {row['scoring_mode']}"
    if row["variant"] in {"atomic", "atomic_plugin"}:
        expected = data["rubric_specification_sha256"]
        if task.get("rubric_specification_sha256") != expected:
            return (f"Server specification hash {task.get('rubric_specification_sha256')} differs from {expected}")
    elif task.get("rubric_specification_sha256") is not None:
        return "Server recorded a frozen rubric specification for a rubric-level variant"
    binding = metrics.get("checkpoint_binding")
    if row["variant"] in {"checkpoint_bound", "atomic_plugin"}:
        if not isinstance(binding, dict) or binding.get("job_id") != data["checkpoint_binding"]["job_id"]:
            return "Server checkpoint_binding does not match the planned plugin job"
        if binding.get("attempt_id") != data["checkpoint_binding"]["attempt_id"]:
            return "Server checkpoint_binding attempt differs from the planned attempt"
        evidence = ((metrics.get("scene_evidence") or {}).get("atomic_plugin") or {}
                    if row["variant"] == "atomic_plugin" else
                    (metrics.get("checkpoint_evidence") or {}).get("start_binding") or {})
        if row["variant"] == "atomic_plugin":
            if binding.get("case_policies") != data["atomic_case_policies"]:
                return "Server atomic case policies differ from the planned policies"
            if metrics.get("scene_evidence") and not evidence:
                return "Server scene evidence has no atomic plugin binding"
            if evidence and evidence.get("policies_sha256") != data["atomic_case_policies_sha256"]:
                return "Published atomic plugin policy hash differs from the planned policies"
            if evidence and evidence.get("specification_sha256") != data["rubric_specification_sha256"]:
                return "Published atomic plugin binding used a different frozen specification"
            identity = data.get("checkpoint_binding_identity") or {}
            if evidence and evidence.get("plugin_id") != identity.get("plugin_id"):
                return "Published atomic plugin ID differs from the frozen plugin package"
            if evidence and evidence.get("source_sha256") != identity.get("plugin_source_sha256"):
                return "Published atomic plugin source differs from the frozen game snapshot"
        if evidence:
            if evidence.get("plugin_job") != data["checkpoint_binding"]["job_id"]:
                return "Published checkpoint evidence used a different plugin job"
            if evidence.get("plugin_attempt") != data["checkpoint_binding"]["attempt_id"]:
                return "Published checkpoint evidence used a different plugin attempt"
    elif binding:
        return "Server recorded a checkpoint binding for an unbound variant"
    return None


def stop_reason(run: dict) -> str | None:
    """quota/auth/cancel end the batch: every later run would fail the same way."""
    attempt = (run.get("metrics") or run.get("metrics_json") or {}).get("evaluation_attempt") or {}
    structured = attempt.get("failure_kind") or (attempt.get("start") or {}).get("error_kind")
    if structured in STOP_KINDS:
        return structured
    error = run.get("error") or attempt.get("error") or ""
    kind = str(error).split(":", 1)[0].strip()
    if kind in STOP_KINDS:
        return kind
    # An interruption can carry its reason without an error string; returning `kind`
    # there would be "" and the batch would keep submitting into a dead quota.
    reason = attempt.get("reason")
    if attempt.get("status") == "interrupted" and reason in STOP_KINDS:
        return reason
    return None


def run_one(client: httpx.Client, data: dict, row: dict, rows: list[dict], directory: Path, *,
            sleep=time.sleep) -> None:
    """Submit (unless already submitted) and poll one run to a terminal task status."""
    path = directory / "runs.jsonl"
    if row.get("task_status") in TERMINAL_STATUSES:
        return
    if row.get("submitting") and not row.get("task_id"):
        raise BatchStop(f"Uncertain prior POST; find the task titled {row['display_title']!r} in Arena, "
                        "set its task_id in runs.jsonl, then resume")
    if row.get("checkpoint_resume_submitting"):
        raise BatchStop("Uncertain prior checkpoint resume POST; inspect the task before resuming")
    if not row.get("task_id"):
        row.update(submitting=True, error=None)
        save_rows(path, rows)
        response = client.post("/api/folder-eval", json=submission_payload(data, row["variant"], row["display_title"]))
        if 400 <= response.status_code < 500:
            try:
                detail = response.json().get("detail")
            except ValueError:
                detail = response.text
            row.update(submitting=False, error=f"HTTP {response.status_code}: {detail}")
            save_rows(path, rows)
            raise BatchStop(f"#{row['order']} {row['variant']} r{row['repeat']} refused: {row['error']}")
        response.raise_for_status()
        task = response.json()
        row.update(task_id=task["id"], run_id=(task.get("runs") or [{}])[0].get("id"),
                   submitting=False, submitted_at=now())
        save_rows(path, rows)
        print(f"#{row['order']} {row['variant']} r{row['repeat']} created {task['id']}", flush=True)
    last = None
    awaiting_resume = None
    started = time.monotonic()
    while True:
        try:
            response = get_task_with_retry(client, f"/api/eval/{row['task_id']}", sleep)
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as error:
            row["polling_error"] = (f"Task GET failed after 3 attempts ({type(error).__name__}); "
                                    "resume re-polls the saved task ID")
            save_rows(path, rows)
            raise
        response.raise_for_status()
        task = response.json()
        row.pop("polling_error", None)
        mismatch = check_task(data, row, task)
        if mismatch:
            row["polling_error"] = mismatch
            save_rows(path, rows)
            raise ValueError(mismatch)
        if task["status"] != last:
            last = task["status"]
            print(f"#{row['order']} {row['variant']} r{row['repeat']} {last}", flush=True)
        interrupted_run = next((
            candidate for candidate in task.get("runs", [])
            if ((candidate.get("metrics") or candidate.get("metrics_json") or {}).get(
                "evaluation_attempt") or {}).get("status") == "interrupted"), None)
        interruption = ((interrupted_run.get("metrics") or interrupted_run.get("metrics_json") or {})
                        .get("evaluation_attempt") or {}) if interrupted_run else {}
        if last in TERMINAL_STATUSES and interruption:
            if row["scoring_mode"] != "checkpoint_judge":
                raise BatchStop("This evaluation mode cannot use checkpoint continuation")
            identity = {"directory": interruption.get("directory"), "attempt": interruption.get("attempt")}
            if not isinstance(identity["directory"], str) or type(identity["attempt"]) is not int:
                raise BatchStop("Checkpoint interruption has no stable directory/attempt identity")
            if item_resumed(row) == identity and awaiting_resume != identity:
                raise BatchStop("This checkpoint interruption was already resumed; inspect the task before retrying")
            if awaiting_resume != identity:
                row["checkpoint_resume_submitting"] = identity
                save_rows(path, rows)
                try:
                    response = client.post(f"/api/eval/{row['task_id']}/resume-checkpoint-evaluation",
                                           json={"run_id": interrupted_run["id"],
                                                 "continue_from": interruption["directory"]})
                    response.raise_for_status()
                except httpx.HTTPStatusError:
                    row.pop("checkpoint_resume_submitting", None)
                    save_rows(path, rows)
                    raise
                row["checkpoint_resume"] = identity
                row.pop("checkpoint_resume_submitting", None)
                awaiting_resume = identity
                started = time.monotonic()
                last = None
                save_rows(path, rows)
                print(f"#{row['order']} {row['variant']} r{row['repeat']} checkpoint resume requested", flush=True)
                continue
        elif last in TERMINAL_STATUSES:
            row.update(task_status=last)
            kind = finish_row(row, task)
            # Persist the terminal row and its snapshot *before* a quota/auth stop
            # propagates: the run that triggered the stop is the one worth keeping.
            save_rows(path, rows)
            save_json(directory / "tasks" / f"{row['task_id']}.json", task)
            if kind is not None:
                raise BatchStop(f"#{row['order']} {row['variant']} r{row['repeat']} ended on {kind} "
                                f"({(row.get('error') or '')[:300]}); no further runs submitted. "
                                "Restore the model quota/login, then continue with --resume --yes")
            return
        else:
            awaiting_resume = None
        if time.monotonic() - started >= data["task_timeout"]:
            row["polling_error"] = "Task polling timed out; resume re-polls the saved task ID"
            save_rows(path, rows)
            raise TimeoutError(f"#{row['order']} {row['variant']} r{row['repeat']}: {row['polling_error']}")
        sleep(POLL_SECONDS)


def item_resumed(row: dict):
    return row.get("checkpoint_resume")


def finish_row(row: dict, task: dict) -> str | None:
    """Record what the server published. Nothing here re-scores or rewrites a verdict.

    Returns the stop kind (quota/auth/cancelled) when this run must halt the batch; the
    caller persists the row first so the terminal state is never lost.
    """
    run = (task.get("runs") or [{}])[0]
    metrics = run.get("metrics") or {}
    attempt = metrics.get("evaluation_attempt") or {}
    evidence = metrics.get("checkpoint_evidence") or {}
    start_binding = ((metrics.get("scene_evidence") or {}).get("atomic_plugin") or {}
                     if row["variant"] == "atomic_plugin" else evidence.get("start_binding") or {})
    finished = datetime.now(timezone.utc)
    submitted = row.get("submitted_at")
    binding = metrics.get("checkpoint_binding") or {}
    row.update(run_id=run.get("id", row.get("run_id")), run_status=run.get("status"), score=run.get("score"),
               scoring_mode_recorded=metrics.get("scoring_mode"),
               rubric_specification_sha256=task.get("rubric_specification_sha256"),
               checkpoint_binding_id=start_binding.get("binding_id"),
               binding_applied=(row["variant"] in {"checkpoint_bound", "atomic_plugin"} and bool(start_binding)),
               atomic_plugin=start_binding if row["variant"] == "atomic_plugin" else None,
               binding_job=binding.get("job_id"), binding_attempt=binding.get("attempt_id"),
               evaluation_status=attempt.get("status"), interrupt_reason=attempt.get("reason"),
               error=run.get("error") or attempt.get("error"),
               finished_at=finished.isoformat(),
               elapsed_s=round((finished - datetime.fromisoformat(submitted)).total_seconds())
               if submitted else None,
               source_unchanged=None)
    return stop_reason(run)


def execute(client: httpx.Client, data: dict, rows: list[dict], directory: Path, *, sleep=time.sleep) -> dict:
    """Serial, repeat-major: one task finishes before the next is submitted."""
    check_capabilities(client, data["variants"])
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "tasks").mkdir(exist_ok=True)
    for row in rows:
        run_one(client, data, row, rows, directory, sleep=sleep)
    root = Path(data["root"])
    try:
        unchanged = source_hashes(root) == data["source_hashes"]
    except (OSError, ValueError):
        unchanged = False
    completed = sum(row.get("task_status") == "completed" and row.get("run_status") == "completed" for row in rows)
    return {"runs": len(rows), "completed": completed, "source_unchanged": unchanged,
            "output": str(directory)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--id", required=True, help="Output directory name under data/acceptance/")
    parser.add_argument("--api", help="Override the manifest API URL (not part of the resume fingerprint)")
    parser.add_argument("--output", type=Path, help="Override the output directory")
    parser.add_argument("--repeat", type=int, help="Override the manifest repeat count (part of the fingerprint)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Validate the manifest and the API schema; submit nothing")
    mode.add_argument("--yes", action="store_true", help="Submit the planned runs (real model time on the server)")
    parser.add_argument("--resume", action="store_true", help="Continue an existing output id")
    args = parser.parse_args(argv)
    if set(args.id) - ID_CHARS:
        parser.error("--id must be alphanumeric (hyphens and underscores allowed)")
    try:
        data = prepare(args.manifest, repeats=args.repeat)
    except Exception as error:
        print(f"Invalid manifest: {error}", file=sys.stderr)
        return 1
    api = args.api or data["api"]
    directory = args.output or (settings.data_dir / "acceptance" / args.id)
    rows = plan_rows(data, args.id)
    if args.resume:
        try:
            check_resume(json.loads((directory / "manifest.json").read_text(encoding="utf-8")), data)
            rows = load_rows(directory / "runs.jsonl")
        except (OSError, ValueError) as error:
            print(f"Cannot resume: {error}", file=sys.stderr)
            return 1
    elif directory.exists() and not args.dry_run:
        print(f"Output exists: {directory}; use --resume or a new --id", file=sys.stderr)
        return 1
    terminal = sum(row.get("task_status") in TERMINAL_STATUSES for row in rows)
    print(json.dumps({"runs": len(rows), "variants": data["variants"], "repeats": data["repeats"],
                      "already_terminal": terminal, "to_submit": len(rows) - terminal,
                      "to_continue": sum(row.get("evaluation_status") == "interrupted" for row in rows)
                      if args.resume else 0,
                      "unsupported_combinations": data["unsupported_combinations"],
                      "api": api, "output": str(directory)}, ensure_ascii=False), flush=True)
    if not args.dry_run and not args.yes:
        print(f"Re-run with --yes to submit {len(rows) - terminal} runs (or --dry-run to check the API)",
              file=sys.stderr)
        return 1
    try:
        with httpx.Client(base_url=api, trust_env=False, timeout=120) as client:
            if args.dry_run:
                check_capabilities(client, data["variants"])
                print("Dry run OK: manifest valid and the API supports the modern variants; nothing submitted",
                      flush=True)
                return 0
            if not args.resume:
                save_json(directory / "manifest.json", recorded(data))
                save_rows(directory / "runs.jsonl", rows)
            result = execute(client, data, rows, directory)
    except (httpx.HTTPError, BatchStop, RuntimeError, ValueError, TimeoutError, OSError) as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result["completed"] == len(rows) and result["source_unchanged"] else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())

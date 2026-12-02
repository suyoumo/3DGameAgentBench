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
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx

from app.config import settings
from app.routers.folder_eval_router import FolderEvalRequest
from app.services.atomic_plugin import validate_case_policies
from app.services import evaluation_policy, terra_judge
from app.services.deepseek_judge import external_api_harness
from app.services.judge_provenance import object_sha256
from app.services.folder_eval import scan_folder, web_files, folder_root
from app.services.start_mapping import select_plugin
from app.services.rubric_decomposition import DecompositionRequest, InvalidDecomposition, decompose_rubrics
from app.services.rubric_specification import specification_hash, validate_rubric_specification
from app.services.scene_harness import (CODEX_XHIGH_SUFFIX, HARDBENCH_V5_XHIGH_JUDGE_HARNESS,
                                        InvalidAttempt, scene_codex_model, source_prompt_chars)
from app.services.scoring import JudgeUnmeasurable
from app.services.trajectory_eval import (FINAL_CHECKPOINT_SCOPE, RUBRIC_CP_PROTOCOL, compile_rounds, summarize,
                                          invalidate_rubric_summary)
from app.services.trajectory_evaluator import (
    EVALUATOR_MISMATCH, EvaluatorMismatch, LOADED_EVALUATOR_SHA256, drift_warn_only, evaluator_files,
    require_loaded_evaluator, require_pinned_judge, require_task_evaluator,
)

DEFAULT_RUBRIC_HARNESS = HARDBENCH_V5_XHIGH_JUDGE_HARNESS
REPOSITORY = Path(__file__).resolve().parents[1]
TERMINAL_STATUSES = {"completed", "failed", "cancelled", "unmeasurable"}
EVALUATION_CODE_KEYS = ("runner_sha256", "evaluation_code_hashes", "judge_sha256", "browser_sha256")
MODEL_ROLES = ("judge_harness", "progress_harness", "decomposition_harness")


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


def checkpoint_source(data, item):
    root = folder_root(data["root"])
    if not data.get("isolated_checkpoints"):
        return root, item["entry"]
    prefix = f"cp{item['checkpoint']:02d}"
    subroot = root / prefix
    parts = Path(item["entry"]).parts
    if (not parts or parts[0] != prefix or len(parts) < 2 or ".." in parts
            or subroot.is_symlink() or not subroot.is_dir()):
        raise ValueError(f"Invalid isolated checkpoint source: {item['entry']}")
    return subroot, Path(*parts[1:]).as_posix()


def trajectory_source_hashes(data, rounds):
    root = folder_root(data["root"])
    roots = ([checkpoint_source(data, item)[0] for item in rounds]
             if data.get("isolated_checkpoints") else [root])
    return {p.relative_to(root).as_posix(): digest(p) for directory in roots for p in web_files(directory)}


def checkpoint_binding_fingerprints(bindings, rounds, source_hashes):
    """Freeze scene plugin bindings and their complete per-case policies."""
    if not isinstance(bindings, dict):
        raise ValueError("checkpoint_bindings must be an object keyed by entry")
    entries = {item["entry"] for item in rounds}
    if unknown := sorted(set(bindings) - entries):
        raise ValueError(f"checkpoint_bindings entries are not selected checkpoints: {unknown}")
    normalized, identities, hashes = {}, {}, {}
    for entry, binding in sorted(bindings.items()):
        if not isinstance(binding, dict) or not {"job_id", "attempt_id", "case_policies"} <= set(binding):
            raise ValueError(f"checkpoint_bindings[{entry!r}] requires job_id, attempt_id and case_policies")
        if set(binding) != {"job_id", "attempt_id", "case_policies"}:
            raise ValueError(f"checkpoint_bindings[{entry!r}] contains unknown fields")
        job_id, attempt_id = binding["job_id"], binding["attempt_id"]
        if not isinstance(job_id, str) or not job_id.strip() or (
                attempt_id is not None and (not isinstance(attempt_id, str) or not attempt_id.strip())):
            raise ValueError(f"Invalid plugin job/attempt for {entry}")
        _, status, selected_attempt, package = select_plugin(job_id, attempt_id)
        selected = package or status["request"]
        if status.get("id") != job_id or selected.get("entry") != entry:
            raise ValueError(f"Plugin binding job or entry does not match {entry}")
        if selected.get("source_sha256") != source_hashes:
            raise ValueError(f"Plugin binding source does not match {entry}")
        policies = None
        for item in rounds:
            if item["entry"] != entry:
                continue
            specification = item.get("rubric_specification")
            if specification is None:
                raise ValueError("Scene plugin bindings require an already frozen rubric specification")
            current = [policy.model_dump(mode="json") for policy in
                       validate_case_policies(specification, binding["case_policies"])]
            if policies is not None and current != policies:
                raise ValueError(f"One entry cannot use different case policies across checkpoints: {entry}")
            policies = current
        normalized[entry] = {"job_id": job_id, "attempt_id": selected_attempt, "case_policies": policies}
        identity = {"job_id": job_id, "attempt_id": selected_attempt, "entry": entry,
                    "plugin_id": package.get("plugin_id") if package else None,
                    "source_sha256": selected["source_sha256"],
                    "policies_sha256": specification_hash(policies)}
        identities[entry] = identity
        hashes[entry] = hashlib.sha256(json.dumps(
            identity, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return normalized, identities, hashes


def prepare(spec_path):
    spec_path = Path(spec_path).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    if "arena_binding" in spec:
        raise ValueError("arena_binding is runner report state, not a manifest input")
    inputs = {str(spec_path): digest(spec_path)}
    spec.setdefault("checkpoint_concurrency", 2)
    if type(spec["checkpoint_concurrency"]) is not int or not 1 <= spec["checkpoint_concurrency"] <= 4:
        raise ValueError("checkpoint_concurrency must be an integer from 1 to 4")
    rubric_mode = spec.get("scoring_protocol") == RUBRIC_CP_PROTOCOL
    if spec.get("schema_version") == "rubric-decomposition/v1":
        raise ValueError("Rubric-only export; bind game entries and prompts with scripts/prepare_hardbench_v5.py")
    scoring_mode = spec.get("scoring_mode")
    if scoring_mode == "checkpoint_judge":
        raise ValueError("checkpoint_judge is deprecated; use rubric_cp_v1 with scene_harness")
    if scoring_mode not in {None, "legacy", "scene_harness"}:
        raise ValueError("scoring_mode must be legacy or scene_harness")
    if rubric_mode and scoring_mode not in {None, "scene_harness"}:
        raise ValueError("rubric_cp_v1 requires scene_harness")
    if not rubric_mode and scoring_mode is None:
        raise ValueError("Set scoring_mode=scene_harness, or explicitly select deprecated scoring_mode=legacy")
    if spec.get("checkpoint_bindings") and not rubric_mode:
        raise ValueError("checkpoint_bindings require rubric_cp_v1 with scene_harness")
    if rubric_mode:
        scoring_mode = "scene_harness"
        spec["evaluator_sha256"] = require_loaded_evaluator(
            spec.get("evaluator_sha256", LOADED_EVALUATOR_SHA256))
        spec.setdefault("title", spec.get("game_title", spec_path.stem))
        for key in MODEL_ROLES:
            harness = spec.setdefault(key, DEFAULT_RUBRIC_HARNESS)
            if (harness not in terra_judge.HARNESSES
                    and not external_api_harness(harness)
                    and not scene_codex_model(harness, allow_xhigh=True)):
                raise ValueError(f"rubric_cp_v1 requires a Codex, a direct Terra @xhigh, or a "
                                 f"vetted deepseek-api model (MiniMax/Step/Kimi/GLM) for {key}")
        spec.setdefault("judge_timeout", 3600)
        spec.setdefault("record_video", True)
        spec.setdefault("task_timeout", 21600)
        if type(spec["task_timeout"]) is not int or spec["task_timeout"] < 60:
            raise ValueError("task_timeout must be an integer >= 60 seconds")
        for item in spec["rounds"]:
            load_input_file(spec_path, item, "prompt", inputs)
            load_input_file(spec_path, item, "criteria", inputs, json_file=True)
            load_input_file(spec_path, item, "rubric_specification", inputs, json_file=True)
            # Inline candidate and candidate-file are alternatives; load_input_file rejects both.
            if "rubric_candidate" not in item:
                load_input_file(spec_path, item, "rubric_candidate", inputs, json_file=True)
            # The shard splitter names the file `rubric_candidate_file` (not the `<field>_file`
            # convention), and all 2,132 shards of one real batch used it. Without this the
            # request carried no frozen specification and every POST answered 400
            # "An evaluator fingerprint requires a frozen scene specification".
            if "rubric_candidate" not in item and item.get("rubric_candidate_file"):
                name = item.pop("rubric_candidate_file")
                source = (spec_path.parent / name).resolve()
                item["rubric_candidate"] = json.loads(source.read_text(encoding="utf-8-sig"))
                inputs[str(source)] = digest(source)
            if "rubric_candidate" in item and "rubric_specification" in item:
                # Once the candidate has been reviewed, both keys are present in the trajectory:
                # the candidate is the input and the specification is its result. Rejecting that
                # state made a resumed run refuse its own published artifact. The specification
                # wins, because it is the frozen one the evaluation is bound to.
                item.pop("rubric_candidate", None)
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
    if direct := terra_judge.select(*(spec.get(key) for key in MODEL_ROLES)):
        if not rubric_mode:
            raise ValueError("Direct judge API requires rubric_cp_v1")
        current = terra_judge.DirectJudge.configured(direct).identity
        if spec.setdefault("judge_api", current) != current:
            raise ValueError("Direct judge API settings differ from trajectory binding")
    elif "judge_api" in spec:
        raise ValueError("Unexpected judge_api binding without a direct API selector")
    all_rounds = compile_rounds(spec)
    rounds = all_rounds
    selected = list(zip(rounds, spec["rounds"]))
    if "evaluation_scope" in spec:
        if (not rubric_mode or spec["evaluation_scope"] != FINAL_CHECKPOINT_SCOPE
                or spec.get("final_checkpoint") != len(rounds)):
            raise ValueError("evaluation_scope=final_checkpoint requires rubric_cp_v1 bound through its final checkpoint")
        # Earlier checkpoints remain history in the final decomposition request; they are not evaluated.
        selected = selected[-1:]
        rounds = [rounds[-1]]
    if "evaluation_policy" in spec:
        if not rubric_mode:
            raise ValueError("evaluation_policy requires rubric_cp_v1")
        spec["evaluation_policy"] = evaluation_policy.validate_policy(spec["evaluation_policy"])
    if "evaluation_policy_source" in spec and ("evaluation_policy" not in spec
                                               or spec["evaluation_policy_source"] not in evaluation_policy.SOURCES):
        raise ValueError("evaluation_policy_source names where an evaluation_policy was picked from")
    if spec.get("isolated_checkpoints") and (not rubric_mode or spec.get("checkpoint_bindings")):
        raise ValueError("Isolated checkpoint sources require rubric_cp_v1 without external plugin bindings")
    scan = None if spec.get("isolated_checkpoints") else scan_folder(spec["root"])
    for item, original in selected:
        source, entry = checkpoint_source(spec, item)
        if entry not in (scan or scan_folder(str(source)))["entries"]:
            raise ValueError(f"Missing entry: {item['entry']}")
        FolderEvalRequest(root=str(source), entries=[entry], criteria=item["criteria"],
                          judge_harness=spec["judge_harness"], judge_timeout=spec["judge_timeout"])
        if rubric_mode:
            item["decomposition_request"] = DecompositionRequest.model_validate(
                item["decomposition_request"]).model_dump(mode="json")
            if "rubric_candidate" in original:
                from scripts.prepare_hardbench_v5 import validate_candidate

                candidate = original["rubric_candidate"]
                validate_candidate(candidate, item["decomposition_request"], item["criteria"])
                item["rubric_candidate"] = candidate
            if "rubric_specification" in item:
                item["rubric_specification"] = validate_checkpoint_specification(item, item["rubric_specification"], spec["decomposition_harness"])
                item["rubric_specification_sha256"] = specification_hash(item["rubric_specification"])
    source_hashes = trajectory_source_hashes(spec, rounds)
    prior_rounds = ([r for r in all_rounds
                     if r["checkpoint"] < max(item["checkpoint"] for item in rounds) and r.get("entry")]
                    if spec.get("isolated_checkpoints") and rounds else [])
    for prior in prior_rounds:
        prior_source, prior_entry = checkpoint_source(spec, prior)
        if prior_entry not in scan_folder(str(prior_source))["entries"]:
            raise ValueError(f"Missing entry: {prior['entry']}")
    prepared = {**spec, "rounds": rounds, "input_hashes": inputs, "source_hashes": source_hashes,
            "runner_sha256": digest(Path(__file__)),
            "judge_sha256": digest(REPOSITORY / "app/services/deprecated/judge.py") if scoring_mode == "legacy" else None,
            "browser_sha256": digest(REPOSITORY / "app/services/browser_tool.py") if scoring_mode == "legacy" else None}
    if prior_rounds:
        prepared["readonly_baseline_entries"] = {f"cp{r['checkpoint']:02d}": r["entry"] for r in prior_rounds}
        if spec.get("evaluation_scope") == FINAL_CHECKPOINT_SCOPE:
            prepared["readonly_baseline_hashes"] = trajectory_source_hashes(spec, prior_rounds)
    if rubric_mode:
        prepared["evaluation_code_hashes"] = {name: digest(REPOSITORY / name) for name in evaluator_files()}
    elif scoring_mode == "scene_harness":
        names = ["app/services/trajectory_eval.py", "app/services/scene_harness.py", "app/services/scene_repeat.py", "app/services/atomic_scene.py",
                 "app/services/scene_evaluation.py", "app/services/scene_recovery.py", "app/services/rubric_specification.py",
                 "app/services/scoring.py", "app/services/score_statistics.py", "app/services/folder_eval.py",
                 "app/routers/folder_eval_router.py", "app/routers/eval_router.py",
                 "app/config.py", "app/models.py", "app/schemas.py"]
        names += [p.relative_to(REPOSITORY).as_posix() for p in
                  sorted((REPOSITORY / "app/services/rubric_decomposition").glob("*.py"))]
        # Advisory audit scoping, targeted repair and model-call waits decide what runs and is withheld.
        names += ["app/services/scene_advisory.py", "app/services/scene_targeted_repair.py",
                  "app/services/model_call_retry.py"]
        if any("rubric_candidate" in item for item in rounds):
            names.append("scripts/prepare_hardbench_v5.py")
        if (spec.get("progress_harness") or "").endswith(CODEX_XHIGH_SUFFIX):
            names.append("app/services/scene_adaptive.py")
        if "judge_api" in spec:
            names += ["app/services/terra_judge.py", "app/services/deepseek_judge.py",
                      "app/services/judge_provenance.py", "app/services/judge_request_parameters.py"]
        prepared["evaluation_code_hashes"] = {name: digest(REPOSITORY / name) for name in names}
    if spec.get("checkpoint_bindings"):
        normalized, identities, hashes = checkpoint_binding_fingerprints(
            spec["checkpoint_bindings"], rounds, source_hashes)
        prepared["checkpoint_bindings"] = normalized
        prepared["checkpoint_binding_identities"] = identities
        prepared["checkpoint_binding_hashes"] = hashes
    return prepared


def save(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


async def freeze_specification(item, data, path):
    """Publish once, recover a completed publication after interruption, and reuse it."""
    artifact = item.get("rubric_specification")
    artifact_path = item.get("rubric_specification_path")
    api_review = data["judge_api"] if data["decomposition_harness"] == terra_judge.HARNESS else None
    if artifact is not None:
        artifact = validate_checkpoint_specification(item, artifact, data["decomposition_harness"])
        if specification_hash(artifact) != item["rubric_specification_sha256"]:
            raise ValueError("Frozen specification fingerprint changed")
        if artifact_path:
            disk_artifact = json.loads(Path(artifact_path).read_text(encoding="utf-8"))
            if specification_hash(disk_artifact) != item["rubric_specification_sha256"]:
                raise ValueError("Saved specification fingerprint changed")
        if "rubric_candidate" in item:
            from scripts.prepare_hardbench_v5 import validate_publication

            validate_publication(item["rubric_candidate"], artifact, artifact_path, judge_api=api_review)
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
        if "rubric_candidate" in item:
            from scripts.prepare_hardbench_v5 import review_candidate

            review_harness = _review_harness(data)
            key = _review_cache_key(
                item["rubric_candidate"],
                item["decomposition_request"],
                item["criteria"],
                review_harness,
                evaluator_sha256=data.get("evaluator_sha256"),
                judge_api=api_review,
            )
            cached = _review_from_cache(key)
            if cached is not None:
                artifact = cached["artifact"]
                destination.mkdir(parents=True, exist_ok=True)
                (destination / "cache-hit.json").write_text(
                    json.dumps({"cache_key": key, "harness": cached.get("harness")}), encoding="utf-8")
                (destination / "detailed_rubrics.json").write_text(
                    json.dumps(artifact, ensure_ascii=False), encoding="utf-8")
            else:
                try:
                    artifact = await review_candidate(
                        item["rubric_candidate"], item["decomposition_request"], item["criteria"], destination,
                        harness=review_harness, timeout=data["judge_timeout"])
                except (ValueError, JudgeUnmeasurable, InvalidAttempt) as error:
                    raise InvalidDecomposition(f"HardBench v5 review not published: {error}") from error
                _store_review(key, artifact, review_harness)
        else:
            artifact = await decompose_rubrics(item["decomposition_request"], destination,
                                              harness_id=data["decomposition_harness"], timeout=data["judge_timeout"],
                                              max_attempts=3, review_mode=data.get("review_mode", "strict"))
        artifact_path = destination / "detailed_rubrics.json"
    artifact = validate_checkpoint_specification(item, artifact, data["decomposition_harness"])
    if "rubric_candidate" in item:
        from scripts.prepare_hardbench_v5 import validate_publication

        validate_publication(item["rubric_candidate"], artifact, artifact_path, judge_api=api_review)
    item.update(rubric_specification=artifact, rubric_specification_sha256=specification_hash(artifact),
                rubric_specification_path=str(artifact_path.resolve()))
    save(path, data)
    return artifact



REVIEW_CACHE_ENV = "HARDBENCH_REVIEW_CACHE"

def _review_cache_dir():
    """Cross-model cache for the specification review.

    The review reads only the task package (candidate + request + criteria) and never the
    evaluated model's artifact, so its result is identical for every model given the same
    content and the same reviewer identity. Sharing it across models/run-ids/sharding removes
    N_model x duplicated reviews per task without changing any verdict.
    """
    import os
    configured = os.environ.get(REVIEW_CACHE_ENV)
    return Path(configured).expanduser() if configured else None


def _review_harness(data):
    """Reviewer identity for the specification review.

    The review cannot change the candidate and only emits diagnostics, so its reasoning depth
    does not affect the rubric. HARDBENCH_REVIEW_LOWER_EFFORT=1 drops the Codex @xhigh suffix
    (same model, medium effort); the resulting harness is recorded in the artifact and in the
    publication binding, so the run identity stays truthful.
    """
    import os
    harness = data["decomposition_harness"]
    if os.environ.get("HARDBENCH_REVIEW_LOWER_EFFORT", "").strip() in {"1", "true", "yes"}:
        harness = harness.removesuffix(CODEX_XHIGH_SUFFIX)
    return harness


def _review_cache_endpoint_identity(harness: str, judge_api=None) -> dict:
    """Capture non-secret transport/endpoint parameters that affect the reviewer response."""
    import os

    ident: dict[str, object] = {}
    if judge_api is not None:
        ident["judge_api"] = judge_api
    # Include provider endpoint/protocol/effort/token-limit settings when configured so switching
    # gateways, protocols, or reasoning effort never hits a stale review cache entry.
    for env_key in (
        "JUDGE_BASE_URL",
        "JUDGE_API_PROTOCOL",
        "JUDGE_REASONING_EFFORT",
        "JUDGE_MAX_OUTPUT_TOKENS",
        "ARENA_C0D3X_BASE_URL",
        "ARENA_C0D3X_MODEL",
        "ARENA_JUDGE_TRANSPORT",
    ):
        val = os.environ.get(env_key)
        if val:
            ident[env_key] = val
    return ident


def _review_cache_key(
    candidate,
    request,
    criteria,
    harness,
    *,
    evaluator_sha256: str | None = None,
    judge_api=None,
):
    import hashlib
    from scripts.prepare_hardbench_v5 import REVIEW_RULES, VERSION as PREP_VERSION
    from app.services.rubric_decomposition.prompt import REVIEW_PROMPT

    if evaluator_sha256 is None:
        evaluator_sha256 = LOADED_EVALUATOR_SHA256
    review_prompt_sha256 = hashlib.sha256((REVIEW_PROMPT + REVIEW_RULES).encode("utf-8")).hexdigest()
    payload = json.dumps({
        "candidate": candidate,
        "request": request,
        "criteria": criteria,
        "harness": harness,
        "evaluator_sha256": evaluator_sha256,
        "review_prompt_sha256": review_prompt_sha256,
        "prep_version": PREP_VERSION,
        "endpoint": _review_cache_endpoint_identity(harness, judge_api=judge_api),
        "schema": "spec-review-cache/v2",
    }, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _review_from_cache(key):
    cache = _review_cache_dir()
    if cache is None:
        return None
    path = cache / f"{key}.json"
    if not path.is_file():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    if record.get("cache_key") != key or not isinstance(record.get("artifact"), dict):
        return None
    return record


def _store_review(key, artifact, harness):
    import os
    import uuid

    cache = _review_cache_dir()
    if cache is None:
        return
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"{key}.json"
    staged = cache / f"{key}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    staged.write_text(json.dumps({"cache_key": key, "harness": harness, "artifact": artifact},
                                 ensure_ascii=False), encoding="utf-8")
    staged.replace(path)

def submission_payload(args, data, item, *, arena_evaluator_sha256=None):
    source, entry = checkpoint_source(data, item) if data.get("isolated_checkpoints") else (data["root"], item["entry"])
    payload = {"root": str(source), "entries": [entry], "criteria": item["criteria"],
               "display_title": f"{args.id} / cp{item['round']} · 纯评测+录像",
               "prompt": item.get("prompt", f"Evaluate checkpoint {item['round']} against only the supplied criteria. "
                                  "Do not generate or modify game files. Use runtime evidence and do not fabricate state."),
               "judge_harness": data["judge_harness"], "judge_timeout": data["judge_timeout"],
               "record_video": data["record_video"]}
    scoring_mode = data.get("scoring_mode")
    if data.get("scoring_protocol") != RUBRIC_CP_PROTOCOL and scoring_mode not in {"scene_harness", "legacy"}:
        raise ValueError("A new trajectory submission requires explicit scoring_mode=scene_harness or legacy")
    if scoring_mode is not None:
        payload.update(scoring_mode=scoring_mode, scene_harness=scoring_mode == "scene_harness")
        if data.get("progress_harness") is not None:
            payload["progress_harness"] = data["progress_harness"]
    if data.get("scoring_protocol") == RUBRIC_CP_PROTOCOL:
        payload.update(scoring_mode="scene_harness", scene_harness=True,
                       evaluator_sha256=arena_evaluator_sha256 or data["evaluator_sha256"],
                       progress_harness=data["progress_harness"],
                       rubric_specification=item["rubric_specification"])
        if terra_judge.select(data["judge_harness"], data["progress_harness"]):
            payload["judge_api_sha256"] = object_sha256(data["judge_api"])
        if item["entry"] in data.get("checkpoint_bindings", {}):
            payload["checkpoint_bindings"] = {item["entry"]: data["checkpoint_bindings"][item["entry"]]}
        if data.get("evaluation_policy") is not None:
            payload["evaluation_policy"] = data["evaluation_policy"]
        if data.get("isolated_checkpoints") and item["checkpoint"] > 1:
            baselines = {}
            for label, full_entry in sorted((data.get("readonly_baseline_entries") or {}).items()):
                cp_num = int(label[2:])
                if cp_num < item["checkpoint"]:
                    prior_source, prior_entry = checkpoint_source(data, {"checkpoint": cp_num, "entry": full_entry})
                    baselines[label] = {"root": str(prior_source), "entry": prior_entry}
            if baselines:
                payload["readonly_baselines"] = baselines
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
    keys = ["judge_api", "input_hashes", "source_hashes", "judge_harness", "judge_timeout", "record_video",
            "runner_sha256", "judge_sha256", "browser_sha256", "checkpoint_concurrency"]
    if prepared.get("scoring_protocol") == RUBRIC_CP_PROTOCOL:
        keys += ["scoring_protocol", "evaluator_sha256", "progress_harness", "decomposition_harness", "task_timeout", "evaluation_code_hashes", "review_mode", "final_checkpoint",
                 "evaluation_scope", "evaluation_policy"]
    if prepared.get("scoring_mode") is not None or previous.get("scoring_mode") is not None:
        keys.append("scoring_mode")
    if prepared.get("scoring_mode") == "scene_harness" and prepared.get("scoring_protocol") != RUBRIC_CP_PROTOCOL:
        keys += ["evaluation_code_hashes", "progress_harness"]
    if prepared.get("checkpoint_bindings") or previous.get("checkpoint_bindings"):
        keys += ["checkpoint_bindings", "checkpoint_binding_identities", "checkpoint_binding_hashes",
                 "evaluation_code_hashes", "progress_harness"]
    if prepared.get("readonly_baseline_entries") or previous.get("readonly_baseline_entries"):
        keys.append("readonly_baseline_entries")
    if prepared.get("readonly_baseline_hashes") or previous.get("readonly_baseline_hashes"):
        keys.append("readonly_baseline_hashes")
    for key in keys:
        if previous.get(key) != prepared.get(key):
            if accept_evaluation_code_change and key in EVALUATION_CODE_KEYS:
                continue
            if key == "evaluator_sha256" and drift_warn_only():
                print(
                    f"[warn] Resume evaluator_sha256 drift (ARENA_EVALUATOR_DRIFT=warn): "
                    f"previous={previous.get(key)} current={prepared.get(key)}; continuing.",
                    file=sys.stderr,
                )
                continue
            raise ValueError(f"Resume fingerprint mismatch: {key}")
    if prepared.get("scoring_protocol") == RUBRIC_CP_PROTOCOL:
        immutable = ("scoring_protocol", "round", "checkpoint", "entry", "prompt", "criteria", "decomposition_request", "final_checkpoint")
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


async def attest_arena_evaluator(client, expected):
    response = await client.get("/api/folder-eval/evaluator")
    try:
        body = response.json()
    except ValueError:
        body = None
    actual = body["evaluator_sha256"] if isinstance(body, dict) and body.keys() == {"evaluator_sha256"} else None
    if response.status_code != 200 or not isinstance(actual, str) or not re.fullmatch(r"[0-9a-f]{64}", actual):
        raise EvaluatorMismatch(f"Arena does not attest to a valid evaluator fingerprint (HTTP {response.status_code})")
    if expected is not None and actual != expected:
        if drift_warn_only():
            print(
                f"[warn] Arena evaluator drift (ARENA_EVALUATOR_DRIFT=warn): "
                f"expected={expected} arena={actual}; continuing.",
                file=sys.stderr,
            )
            return actual
        raise EvaluatorMismatch(
            f"Arena does not attest to evaluator {expected}; it attests to {actual}. "
            "Use the Arena checkout bound to this run.")
    return actual


async def check_server_capabilities(client, data, *, allow_arena_version_difference=False):
    rubric = data.get("scoring_protocol") == RUBRIC_CP_PROTOCOL
    scoring_mode = data.get("scoring_mode")
    if not rubric and scoring_mode is None:
        return
    response = await client.get("/openapi.json")
    try:
        response.raise_for_status()
        document = response.json()
        properties = document["components"]["schemas"]["FolderEvalRequest"]["properties"]
        supported = True
        if rubric:
            supported = ("rubric_specification" in properties and "rubric_specification_sha256" in
                         document["components"]["schemas"]["EvalTaskResponse"]["properties"])
            if allow_arena_version_difference:
                supported = supported and "evaluator_sha256" in properties and isinstance(
                    document["paths"]["/api/folder-eval/bound"]["post"], dict)
        if scoring_mode is not None:
            supported = supported and "scoring_mode" in properties
        if data.get("checkpoint_bindings"):
            supported = supported and "checkpoint_bindings" in properties and "case_policies" in (
                document["components"]["schemas"]["CheckpointBinding"]["properties"])
        if data.get("evaluation_policy") is not None:
            # An older Arena drops the field and would evaluate under its own behaviour instead.
            supported = supported and "evaluation_policy" in properties
        if data.get("readonly_baseline_entries"):
            supported = supported and "readonly_baselines" in properties
    except (httpx.HTTPStatusError, ValueError, KeyError, AttributeError, TypeError):
        supported = False
    if not supported:
        detail = "冻结评分规格与 scene 插件绑定" if rubric else "显式 scoring_mode"
        if data.get("evaluation_policy") is not None:
            detail += "与评估方法策略（evaluation_policy）"
        if data.get("readonly_baseline_entries"):
            detail += "与前轮只读基线（readonly_baselines）"
        raise RuntimeError(f"评测服务尚不支持{detail}；请重启更新后的评测服务，再运行本批次。")
    if rubric:
        require_loaded_evaluator(data["evaluator_sha256"])
        require_pinned_judge()
        arena_evaluator = await attest_arena_evaluator(
            client, None if allow_arena_version_difference else data["evaluator_sha256"])
    else:
        arena_evaluator = None
    if direct := terra_judge.select(data.get("judge_harness"), data.get("progress_harness")):
        if "judge_api_sha256" not in properties:
            raise RuntimeError("Arena does not support pinned direct judge API settings")
        response = await client.get("/api/folder-eval/judge-api", params={"harness": direct})
        if response.status_code != 200 or response.json() != data["judge_api"]:
            raise RuntimeError("Arena judge API settings unavailable or different from the frozen run")
    return arena_evaluator


def check_api_task(data, task, *, arena_evaluator_sha256=None):
    runs = task.get("runs") or []
    if data.get("scoring_protocol") == RUBRIC_CP_PROTOCOL:
        roles = {key: data[key] for key in ("judge_harness", "progress_harness")}
        require_task_evaluator(arena_evaluator_sha256 or data["evaluator_sha256"], roles, task)
        if data.get("evaluation_policy") is not None and (len(runs) != 1 or (
                (runs[0].get("metrics") or {}).get("evaluation_policy") != data["evaluation_policy"])):
            raise ValueError("Arena task differs from the bound evaluation policy")
    if not terra_judge.select(data.get("judge_harness"), data.get("progress_harness")):
        return
    if (any(task.get(k) != data[k] for k in ("judge_harness", "progress_harness")) or len(runs) != 1
            or (runs[0].get("metrics") or {}).get("judge_api_sha256") != object_sha256(data["judge_api"])):
        raise ValueError("Arena task differs from the frozen judge API fingerprint")


async def execute(args, data, path):
    semaphore = asyncio.Semaphore(data.get("checkpoint_concurrency", 2))
    rubric = data.get("scoring_protocol") == RUBRIC_CP_PROTOCOL
    portable = getattr(args, "allow_arena_version_difference", False)
    if portable and not rubric:
        raise ValueError("--allow-arena-version-difference requires rubric_cp_v1")
    if "arena_binding" in data and not portable:
        raise ValueError("Resuming an Arena-bound portability report requires --allow-arena-version-difference")
    if portable and "arena_binding" not in data and (
            any(item.get("task_id") or item.get("submitting") for item in data["rounds"])
            or has_published_results(data["rounds"])):
        raise EvaluatorMismatch("Cannot bind a portability report with existing tasks or results; use the original mode")

    async with httpx.AsyncClient(base_url=args.api, trust_env=False, timeout=120) as client:
        if portable:
            api_sha256 = object_sha256(str(client.base_url))
            saved_binding = data.get("arena_binding")
            if "arena_binding" in data and (
                    not isinstance(saved_binding, dict) or saved_binding.get("api_sha256") != api_sha256):
                raise EvaluatorMismatch("Arena endpoint differs from the saved Arena binding")
        arena_evaluator = await check_server_capabilities(client, data, allow_arena_version_difference=portable)
        if portable:
            binding = {"api_sha256": api_sha256, "evaluator_sha256": arena_evaluator,
                       "version_mismatch": arena_evaluator != data["evaluator_sha256"]}
            if saved_binding is None:
                data["arena_binding"] = binding
                save(path, data)
            elif saved_binding != binding:
                raise EvaluatorMismatch("Arena evaluator differs from the saved Arena binding")
            if binding["version_mismatch"]:
                print(f"Warning: Arena evaluator {arena_evaluator} differs from local evaluator "
                      f"{data['evaluator_sha256']}; both are pinned for this report.", file=sys.stderr)

        def verified_task(response, item):
            if rubric and response.status_code == 404:
                raise EvaluatorMismatch("Arena cannot find the bound task; check the Arena database for this run")
            response.raise_for_status()
            task = response.json()
            if rubric and task.get("id") != item["task_id"]:
                raise EvaluatorMismatch("Arena returned the wrong task ID")
            check_api_task(data, task, arena_evaluator_sha256=arena_evaluator)
            if rubric and task.get("rubric_specification_sha256") != item.get("rubric_specification_sha256"):
                raise EvaluatorMismatch("Server specification fingerprint differs from the frozen checkpoint")
            return task

        def record_mismatch(item, error):
            item["polling_error"] = str(error)
            if not portable and "summary" in data:
                invalidate_rubric_summary(data["summary"], EVALUATOR_MISMATCH)
            save(path, data)

        revision = getattr(args, "evaluation_code_revision", None)
        verify_before_dispatch = rubric and any(not item.get("task_id") for item in data["rounds"])
        if revision or verify_before_dispatch:
            for item in data["rounds"]:
                if not item.get("task_id"):
                    continue
                response = await get_task_with_retry(client, f"/api/eval/{item['task_id']}")
                try:
                    task = verified_task(response, item)
                except EvaluatorMismatch as error:
                    record_mismatch(item, error)
                    raise
                if not revision:
                    continue
                current = [{"task_status": task["status"], "run": run} for run in task.get("runs", [])]
                if task["status"] == "completed" or has_published_results(current):
                    raise ValueError("Cannot change evaluator code after a published evaluation result")
                if task["status"] not in TERMINAL_STATUSES:
                    raise ValueError("Wait for existing evaluations to stop before changing evaluator code")
        if revision:
            apply_evaluation_code_revision(data, revision)
            save(path, data)
            args.evaluation_code_revision = None

        terminal_updates = {}

        async def run(item):
            async with semaphore:
                if item.get("submitting") and not item.get("task_id"):
                    if getattr(args, "reconcile_uncertain_post", False) and item.get("submit_error"):
                        # The operator has checked Arena for the recorded task title and found no
                        # task: the POST never landed. Clear the flag so this shard can be retried.
                        item["submitting"] = False
                        item["reconciled_submit_error"] = item.pop("submit_error")
                        save(path, data)
                    else:
                        raise RuntimeError("Uncertain prior POST; inspect Tasks and reconcile "
                                           "task_id before resuming")
                if rubric:
                    require_loaded_evaluator(data["evaluator_sha256"])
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
                    payload = submission_payload(args, data, item, arena_evaluator_sha256=arena_evaluator)
                    item["submitting"] = True
                    save(path, data)
                    endpoint = "/api/folder-eval/bound" if rubric else "/api/folder-eval"
                    response = await client.post(endpoint, json=payload)
                    if rubric and response.status_code == 409:
                        try:
                            detail = response.json()["detail"]
                        except (ValueError, KeyError, TypeError):
                            detail = None
                        if isinstance(detail, dict) and detail.get("code") == EVALUATOR_MISMATCH:
                            # Arena signals this only before task creation. A transport
                            # error or an unrecognized response remains uncertain.
                            item["submitting"] = False
                            error = EvaluatorMismatch(detail.get("message", "Arena rejected the evaluator fingerprint"))
                            record_mismatch(item, error)
                            raise error
                    if response.status_code >= 400:
                        # Keep the status: a definite HTTP answer is what a later reconciliation
                        # needs, and a transport error without one stays genuinely uncertain.
                        item["submit_error"] = f"HTTP {response.status_code}"
                        if 400 <= response.status_code < 500 and response.status_code != 409:
                            # The service parsed and refused this payload, so it created no task.
                            # Holding submitting=True here would demand a manual reconciliation for
                            # a POST that provably never landed, and would poison every later retry
                            # with "Uncertain prior POST" instead of showing the rejection again.
                            item["submitting"] = False
                            item["rejected_submit"] = item.pop("submit_error")
                        save(path, data)
                    response.raise_for_status()
                    task = response.json()
                    task_id = task["id"]
                    if portable and (not isinstance(task_id, str) or not task_id.strip()):
                        raise EvaluatorMismatch("Arena POST returned no usable task ID; submission is uncertain")
                    item.update(task_id=task_id, submitting=False)
                    save(path, data)
                    if portable:
                        try:
                            verified_task(response, item)
                        except EvaluatorMismatch as error:
                            record_mismatch(item, error)
                            raise
                    print(f"cp{item['round']} created {task['id']}", flush=True)
                last = None
                started = asyncio.get_running_loop().time()
                poll_interval = 2.0
                while True:
                    try:
                        response = await get_task_with_retry(client, f"/api/eval/{item['task_id']}")
                    except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as error:
                        item["polling_error"] = (f"Task GET failed after 3 attempts ({type(error).__name__}); "
                                                 "resume reuses the saved task ID")
                        save(path, data)
                        raise
                    item.pop("polling_error", None)
                    try:
                        task = verified_task(response, item)
                    except EvaluatorMismatch as error:
                        record_mismatch(item, error)
                        raise
                    if task["status"] != last:
                        last = task["status"]
                        print(f"cp{item['round']} {last}", flush=True)
                        poll_interval = 2.0
                    if last in TERMINAL_STATUSES:
                        update = {"task_status": last, "run": task["runs"][0] if task["runs"] else None}
                        if portable:
                            # Task GET can return old database rows even after Arena restarts.
                            await attest_arena_evaluator(client, arena_evaluator)
                            terminal_updates[item["round"]] = update
                        else:
                            item.update(update)
                            save(path, data)
                        break
                    if asyncio.get_running_loop().time() - started >= data.get("task_timeout", 21600):
                        item["polling_error"] = "Task polling timed out; resume reuses the saved task ID"
                        save(path, data)
                        raise TimeoutError(f"cp{item['round']}: {item['polling_error']}")
                    await asyncio.sleep(poll_interval)
                    poll_interval = min(15.0, poll_interval * 1.5)
        fingerprint = object_sha256(data["judge_api"]) if "judge_api" in data else None
        direct_harness = terra_judge.select(*(data.get(k) for k in MODEL_ROLES)) or terra_judge.HARNESS
        with terra_judge.pin_direct_judge(fingerprint, direct_harness):
            await asyncio.gather(*(run(item) for item in data["rounds"]))
        local_summary = rubric
        if local_summary:
            if portable:
                # Do not replace previously accepted receipts if final attestation fails.
                await attest_arena_evaluator(client, arena_evaluator)
                for item in data["rounds"]:
                    if item["round"] in terminal_updates:
                        item.update(terminal_updates[item["round"]])
            data["summary"] = summarize(data["rounds"], final_checkpoint=data.get("final_checkpoint"),
                                        scope=data.get("evaluation_scope"))
            if data.get("evaluation_policy") is not None:
                data["summary"]["evaluation_policy"] = data["evaluation_policy"]
            try:
                require_loaded_evaluator(data["evaluator_sha256"])
            except EvaluatorMismatch:
                invalidate_rubric_summary(data["summary"], EVALUATOR_MISMATCH)
                save(path, data)
                raise
        else:
            report = await client.get(f"/api/trajectories/{args.id}")
            report.raise_for_status()
            data["summary"] = report.json()
        root = Path(data["root"])
        if local_summary:
            try:
                current_sources = trajectory_source_hashes(data, data["rounds"])
                unchanged = current_sources == data["source_hashes"]
                if unchanged and "readonly_baseline_hashes" in data:
                    prior_items = [{"checkpoint": int(k[2:]), "entry": v}
                                   for k, v in sorted((data.get("readonly_baseline_entries") or {}).items())]
                    unchanged = trajectory_source_hashes(data, prior_items) == data["readonly_baseline_hashes"]
                data["source_unchanged"] = unchanged
            except (OSError, ValueError):
                data["source_unchanged"] = False
            if not data["source_unchanged"]:
                invalidate_rubric_summary(data["summary"], "source_changed")
                save(path, data)
                raise RuntimeError("Game sources changed during evaluation; report provenance is invalid. "
                                   "Restore the original sources before resuming, or use a new report ID.")
        else:
            data["source_unchanged"] = all((root / name).is_file() and digest(root / name) == sha for name, sha in data["source_hashes"].items())
        save(path, data)
        print(json.dumps({"complete": data["summary"]["complete"], "source_unchanged": data["source_unchanged"]}), flush=True)



def runtime_preflight(data, spec_path):
    """Record, per checkpoint, which evidence channels the artifact can actually support.

    Runs before any build/audit/judgment is paid for. The result is advisory routing data
    (state route available? does input move exported state? does the page load?) written next to
    the spec, so a run can send state-only atoms to the deterministic assertion pass and stop
    sending a game with no state export through the full state-evidence pipeline.
    """
    import subprocess
    results = {}
    for item in data["rounds"]:
        source, entry = checkpoint_source(data, item)
        target = (Path(source) / entry).resolve()
        record = {"round": item["round"], "entry": str(target)}
        if not target.is_file():
            record["error"] = "entry missing"
            results[item["round"]] = record
            continue
        try:
            completed = subprocess.run(
                [sys.executable, str(REPOSITORY / "scripts/preflight_game_runtime.py"), str(target)],
                capture_output=True, text=True, timeout=180, cwd=str(REPOSITORY))
            record["exit"] = completed.returncode
            if completed.returncode == 0:
                record.update(json.loads(completed.stdout))
            else:
                record["error"] = completed.stderr[-2000:]
        except Exception as error:  # noqa: BLE001 - preflight must never block the run
            record["error"] = f"{type(error).__name__}: {error}"
        results[item["round"]] = record
    out = spec_path.with_name(spec_path.stem + ".runtime-preflight.json")
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    return out, results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spec", type=Path)
    parser.add_argument("--preflight-only", action="store_true")
    parser.add_argument("--runtime-preflight", action="store_true",
                        help="Also record each checkpoint's usable evidence channels (loads, exports state, "
                             "tracks input) before evaluation; advisory routing data, never a verdict")
    parser.add_argument("--id")
    parser.add_argument("--report-dir", type=Path,
                        help="Store a rubric_cp_v1 report and its reviewed specifications here")
    parser.add_argument("--api", default="http://127.0.0.1:8404")
    parser.add_argument("--allow-arena-version-difference", action="store_true",
                        help="Allow an independently attested Arena version for rubric_cp_v1; pin it in the report")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--reconcile-uncertain-post", action="store_true",
                        help="With --resume: clear an uncertain POST whose HTTP status was recorded, "
                             "after the operator has confirmed Arena holds no such task")
    parser.add_argument("--accept-evaluation-code-change", action="store_true",
                        help="With --resume, audit evaluator code changes only before any result is published")
    args = parser.parse_args()
    if args.accept_evaluation_code_change and not args.resume:
        parser.error("--accept-evaluation-code-change requires --resume")
    data = prepare(args.spec.resolve())
    if args.runtime_preflight:
        out, results = runtime_preflight(data, args.spec.resolve())
        print(json.dumps({"runtime_preflight": str(out),
                          "rounds": {str(k): (v.get("advice") or {}).get("state_route", v.get("error", "unknown"))
                                     for k, v in results.items()}}, ensure_ascii=False))
    if args.allow_arena_version_difference and data.get("scoring_protocol") != RUBRIC_CP_PROTOCOL:
        parser.error("--allow-arena-version-difference requires rubric_cp_v1")
    source_chars = {}
    if data.get("scoring_protocol") == RUBRIC_CP_PROTOCOL or data.get("scoring_mode") == "scene_harness":
        for item in data["rounds"]:
            try:
                source_chars[item["round"]] = source_prompt_chars(*checkpoint_source(data, item))
            except InvalidAttempt as error:
                parser.error(f"round {item['round']}: {error}")
    print(json.dumps({"rounds": [{"round": r["round"], "rubrics": len(r["criteria"])}
                                 if data.get("scoring_protocol") == RUBRIC_CP_PROTOCOL else
                                 {"round": r["round"], "new": len(r["new_ids"]), "reg": len(r["regression_ids"]),
                                  "rem": len(r["absence_ids"])} for r in data["rounds"]],
                      "source_files": len(data["source_hashes"]), "record_video": data["record_video"],
                      "checkpoint_concurrency": data["checkpoint_concurrency"],
                      **({"evaluator_sha256": data["evaluator_sha256"],
                          "judge_harness": data["judge_harness"]} if "evaluator_sha256" in data else {}),
                      **({"judge_api": data["judge_api"]} if "judge_api" in data else {}),
                      **({"evaluation_scope": data["evaluation_scope"]} if "evaluation_scope" in data else {}),
                      **({"evaluation_policy": data["evaluation_policy"]} if "evaluation_policy" in data else {}),
                      **({"evaluation_policy_source": data["evaluation_policy_source"]}
                         if "evaluation_policy_source" in data else {}),
                      "source_prompt_chars": source_chars, "prompt_char_limit": 950_000}), flush=True)
    over = sorted(round_ for round_, chars in source_chars.items() if chars > 950_000)
    if over and scene_codex_model(data["judge_harness"], allow_xhigh=True):
        parser.error(f"Model-view source alone exceeds the 950000-character prompt budget in rounds {over}")
    if args.report_dir is not None:
        directory = args.report_dir.resolve()
        if data.get("scoring_protocol") != RUBRIC_CP_PROTOCOL:
            parser.error("--report-dir requires rubric_cp_v1; legacy summaries use the server report directory")
        if directory.is_relative_to(Path(data["root"]).resolve()):
            parser.error("--report-dir must be outside the evaluated game")
    else:
        directory = settings.data_dir / "trajectories"
    if args.preflight_only:
        return
    if not args.id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in args.id):
        parser.error("--id must be a nonempty alphanumeric report ID (hyphens/underscores allowed)")
    path = directory / f"{args.id}.json"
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

"""Package selected HardBench rubrics once; bind and evaluate a new game's checkpoints."""
import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from app.services.evaluation_copy import copy_evaluation_file
from app.services.archive_package_v3 import verify_checkpoint
from app.services.folder_eval import scan_folder, web_files
from app.services import evaluation_policy, terra_judge
from app.services.judge_provenance import atomic_write_json, object_sha256
from app.services.scene_harness import CODEX_XHIGH_SUFFIX, HARDBENCH_V5_XHIGH_JUDGE_HARNESS, scene_codex_model
from app.services.trajectory_evaluator import LOADED_EVALUATOR_SHA256, require_loaded_evaluator
from app.services.trajectory_eval import FINAL_CHECKPOINT_SCOPE
from scripts.prepare_hardbench_v5 import prepare_trajectory


DEFAULT_OUTPUT_DIR = Path.home() / "Desktop" / "3DGameAgentBench_DataSet" / "正式提交"


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _spec_integrity(package, task):
    """交付的父条款与保留的原始证据对不上时，在花钱前报出来。

    只查题包里已经存在的数据，不调用模型：转写时丢了字面值，或要求"逐字"却没给出
    要比对什么，分解模型只能自行编一条无法满足的原子条款。
    """
    from app.services.spec_evidence_integrity import transcription_findings

    path = package / str(task) / f"{task}.json"
    if not path.is_file():
        return []
    findings = transcription_findings(read(path))
    return [f"round {f['round']} {f['criterion_id']} {f['kind']}: {f.get('literal') or ''} "
            f"{f['detail']}".strip() for f in findings]


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def relative_file(root, name):
    p = Path(name)
    target = root / p
    if (p.is_absolute() or ".." in p.parts or not target.is_file()
            or not target.resolve().is_relative_to(root.resolve())):
        raise ValueError(f"Missing or unsafe input: {name}")
    return target


def write_launcher(package):
    """Refresh only the executable launcher in an existing package directory."""
    with TemporaryDirectory(dir=package) as temp:
        launcher = Path(temp) / "evaluate"
        launcher.write_text(
            '#!/bin/sh\nset -eu\nhere=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)\n'
            f'default_repo={shlex.quote(str(REPO))}\n'
            'repo=$(CDPATH= cd -- "${BENCH_REPO:-$default_repo}" && pwd -P)\n'
            'python=${BENCH_PYTHON:-"$repo/.venv/bin/python"}\n'
            'entry="$repo/scripts/hardbench_results.py"\n'
            'export PYTHONPATH="$repo:$repo/runtime_module:$repo/authoring_module${PYTHONPATH:+:$PYTHONPATH}"\n'
            'if [ ! -f "$entry" ] || ! "$python" -P - "$repo" <<\'PY\'\n'
            'import sys\n'
            'from importlib.util import find_spec\n'
            'from pathlib import Path\n'
            'spec = find_spec("app.services.trajectory_evaluator")\n'
            'expected_path = Path(sys.argv[1]) / "app/services/trajectory_evaluator.py"\n'
            'if spec is None or not spec.origin or Path(spec.origin).resolve() != expected_path:\n'
            '    sys.exit("Evaluator module does not resolve to BENCH_REPO")\n'
            'from app.services.trajectory_evaluator import LOADED_EVALUATOR_SHA256, require_loaded_evaluator\n'
            'require_loaded_evaluator(LOADED_EVALUATOR_SHA256)\n'
            'PY\nthen\n'
            '  printf "HardBench: evaluator identity unavailable; check BENCH_REPO and BENCH_PYTHON\\n" >&2\n'
            '  exit 2\nfi\n'
            'exec "$python" "$entry" run --package "$here" "$@"\n', encoding="utf-8")
        launcher.chmod(0o755)
        launcher.replace(package / "evaluate")


def build(group, assignments, dest, projections=None, policy=None, rounds=None):
    dest = dest.resolve()
    if dest.exists():
        raise ValueError(f"Package already exists: {dest}")
    tasks = {}
    with TemporaryDirectory(dir=dest.parent) as temp:
        stage = Path(temp) / "package"
        stage.mkdir(mode=0o700)
        for src in sorted(group.glob("T*.json")):
            doc = read(src)
            key = doc["task_key"]
            if not re.fullmatch(r"T\d{3}", key) or key != src.stem or key in tasks:
                raise ValueError(f"Invalid or duplicate task: {src}")
            private = stage / key
            private.mkdir()
            shutil.copyfile(src, private / src.name)
            hashes = {src.name: sha(private / src.name)}
            names = set()
            rows = doc["rounds"]
            if (doc["schema_version"] != "rubric-decomposition/v1" or not rows
                    or [row["round"] for row in rows] != list(range(1, len(rows) + 1))):
                raise ValueError(f"{key}: invalid v5 rounds")
            for row in rows:
                for field in ("prompt_path", "rubric_path"):
                    name = row[field]
                    parts = Path(name).parts
                    rel = (Path(*parts[1:]) if parts[:1] == ("分工包",) else Path(doc["group"]) / name)
                    source = relative_file(assignments, rel)
                    if source.parent.parent.parent.name != "题目源文件" or not source.parent.parent.name.startswith(key + "_"):
                        raise ValueError(f"Cross-task source: {source}")
                    names.add(source.parent.parent.name)
                    if Path(name).is_absolute() or ".." in parts or name in hashes:
                        raise ValueError(f"Unsafe or duplicate path: {name}")
                    target = private / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, target)
                    hashes[name] = sha(target)
            if len(names) != 1:
                raise ValueError(f"{key}: mixed task source directories")
            source_name = names.pop()
            slug = source_name.split("_", 1)[1]
            tasks[key] = {"title": doc["title"], "aliases": [key, doc["title"], source_name, slug,
                           f"T{int(key[1:])}_{slug}"], "rounds": len(rows), "hashes": hashes}
        if not tasks:
            raise ValueError("No Txxx.json rubric exports in group")
        index = {"format": "hardbench-evaluator-pack/v1", "tasks": tasks}
        if projections:
            shutil.copyfile(projections, stage / "blind-projections.json")
            index["projection_sha256"] = sha(stage / "blind-projections.json")
        if policy is not None or rounds is not None:
            # The package marker: every task in it runs under this policy unless named otherwise.
            marker = policy if rounds is None else {
                "name": policy or evaluation_policy.DEFAULT,
                "settings": {"advisory_model_rounds": rounds}}
            evaluation_policy.resolve(package={"tasks": {}}, requested=marker)
            index["evaluation_policy"] = marker
        atomic_write_json(stage / "package.json", index)
        write_launcher(stage)
        shutil.copyfile(REPO / "docs/hardbench-result-runbook.md", stage / "README.md")
        stage.rename(dest)
    return dest


def _extract_model_from_adapter(harness, adapter):
    models = {adapter[key] for key in ("selected_model_id", "acp_model_id") if adapter.get(key)}
    if len(models) == 1:
        return next(iter(models))
    gen_model = (harness.get("generation_parameters") or {}).get("model")
    if isinstance(gen_model, str) and gen_model.strip():
        return gen_model.strip()
    argv = adapter.get("argv") or []
    for idx, tok in enumerate(argv):
        if tok in ("-m", "--model") and idx + 1 < len(argv) and isinstance(argv[idx + 1], str):
            return argv[idx + 1]
    return harness.get("adapter_id")


def _trimmed_authoring_package_binding(root, explicit_build_dir=None):
    """Bind a trimmed final-round-only arena-authoring-task-package.

    Trimmed archives omit `.arena-task-package.json`, `runtime/`, and earlier rounds'
    `cp1..cp(N-1)/game/` directories while keeping `package.json`, `task.json`, `manifest.json`,
    `builds/<build>/build.json`, `cpN/checkpoint.json`, and `cpN/game/`.
    Integrity of all manifest-listed files under `cpN/game/` is still strictly verified.
    """
    from arena_authoring.services import authoring_packages as packages

    header = root / "package.json"
    if not header.is_file():
        return None
    package = packages._read_json(root, "package.json")
    if package.get("format") != packages.FORMAT_NAME:
        return None
    if not (root / "task.json").is_file() or not (root / packages.MANIFEST_NAME).is_file():
        return None
    if any((p / name).exists() for p in (root, explicit_build_dir or root)
           for name in ("run.json", "批次结果.json")) or (root / "build.json").exists():
        raise ValueError("Ambiguous authoring package metadata")

    task = packages._read_json(root, "task.json")
    builds = {}
    numbers = set()
    for ref in package.get("builds") or []:
        path = ref["path"]
        number = ref["number"]
        if (type(number) is not int or number < 1 or number in numbers
                or not packages._safe_relative(path) or "\\" in path or path in builds
                or len(Path(path).parts) != 2 or Path(path).parts[0] != "builds"):
            raise ValueError("Invalid or duplicate authoring build path")
        builds[path] = ref
        numbers.add(number)
    if not builds:
        raise ValueError("Authoring package lists no builds")
    if explicit_build_dir is not None:
        path = explicit_build_dir.relative_to(root).as_posix()
        if path not in builds:
            raise ValueError("Selected build is not listed in the authoring package")
    elif len(builds) != 1:
        raise ValueError("Authoring package must contain exactly one build, or pass an explicit builds/<build> directory")
    else:
        path = next(iter(builds))

    build_file = f"{path}/build.json"
    if any((root / path / name).exists() for name in ("run.json", "批次结果.json", "task.json")):
        raise ValueError("Ambiguous authoring build metadata")
    doc = packages._read_json(root, build_file)
    ref = builds[path]
    snapshot = doc.get("task_snapshot") or {}
    execution = doc.get("execution") or {}
    harness = doc.get("harness") or {}
    count = int(ref.get("rounds") or snapshot.get("round_count") or len(doc.get("checkpoints") or []))
    if count < 1 or execution.get("status") not in {"succeeded", "completed"}:
        raise ValueError("Incomplete or failed authoring build")
    if not harness.get("adapter_id"):
        raise ValueError("Missing authoring harness identity")
    adapter = harness.get("adapter_snapshot") or {}

    prompts = None
    snap_rounds = snapshot.get("rounds")
    if isinstance(snap_rounds, list) and len(snap_rounds) == count and all(
        isinstance(r.get("prompt"), str) and r["prompt"].strip() for r in snap_rounds
    ):
        prompts = [r["prompt"] for r in snap_rounds]
    elif (root / "rounds-and-scoring.json").is_file():
        ras = packages._read_json(root, "rounds-and-scoring.json")
        ras_rounds = ras.get("rounds")
        if isinstance(ras_rounds, list) and len(ras_rounds) == count and all(
            isinstance(r.get("prompt"), str) and r["prompt"].strip() for r in ras_rounds
        ):
            prompts = [r["prompt"] for r in ras_rounds]

    manifest = packages._read_json(root, packages.MANIFEST_NAME)
    manifest_files = {row["path"]: row for row in manifest.get("files") or []}
    if len(manifest_files) != len(manifest.get("files") or []):
        raise ValueError("Duplicate authoring manifest path")

    build_dir = root / path
    build_parts = Path(path).parts
    final_cp = count
    cp_dir = build_dir / "checkpoints" / f"cp{final_cp}"
    if not cp_dir.is_dir() or cp_dir.is_symlink():
        raise ValueError(f"Missing final checkpoint directory: cp{final_cp}")
    cp_json_rel = f"{path}/checkpoints/cp{final_cp}/checkpoint.json"
    # Verify manifest hashes for task.json / build.json / checkpoint.json when listed in manifest.
    for meta_rel in (
        "task.json",
        f"{path}/build.json",
        cp_json_rel,
    ):
        if meta_rel in manifest_files:
            meta_file = root / meta_rel
            if meta_file.is_symlink() or not meta_file.is_file():
                raise ValueError(f"Trimmed authoring package metadata missing or symlink: {meta_rel}")
            if sha(meta_file) != manifest_files[meta_rel]["sha256"]:
                raise ValueError(f"Trimmed authoring package metadata hash mismatch: {meta_rel}")
    checkpoint = packages._read_json(root, cp_json_rel)
    if checkpoint.get("publish_state") != "ready" or checkpoint.get("round_position") != final_cp:
        raise ValueError(f"Final authoring checkpoint is not ready: cp{final_cp}")

    game_dir = cp_dir / "game"
    if not game_dir.is_dir() or game_dir.is_symlink():
        raise ValueError(f"Missing final checkpoint game directory: cp{final_cp}/game")

    expected_final_hashes = {}
    omitted_non_servable = []
    for name, row in manifest_files.items():
        parts = Path(name).parts
        if (len(parts) > 5 and parts[:2] == build_parts and parts[2] == "checkpoints"
                and parts[3] == f"cp{final_cp}" and parts[4] == "game"):
            rel_parts = parts[5:]
            rel_in_game = Path(*rel_parts).as_posix()
            disk_file = game_dir
            for seg in rel_parts:
                disk_file = disk_file / seg
                if disk_file.is_symlink():
                    # Never silently skip a manifest-listed game file or intermediate dir replaced by a symlink.
                    raise ValueError(f"Trimmed authoring package final game file must not be a symlink: {name}")
            if not disk_file.is_file():
                # Trimmed exports may omit hidden/tool cache paths (e.g. .arena/, .git/, node_modules/)
                # that web_files() never serves anyway.
                if any(p.startswith(".") or p == "node_modules" for p in rel_parts):
                    omitted_non_servable.append(rel_in_game)
                    continue
                raise ValueError(f"Trimmed authoring package missing final game file: {name}")
            if sha(disk_file) != row["sha256"]:
                raise ValueError(f"Trimmed authoring package final game hash mismatch: {name}")
            expected_final_hashes[rel_in_game] = row["sha256"]

    actual_files = web_files(game_dir)
    actual_hashes = {f.relative_to(game_dir).as_posix(): sha(f) for f in actual_files}
    unlisted = sorted(set(actual_hashes) - set(expected_final_hashes))
    if unlisted:
        raise ValueError(f"Trimmed authoring package contains unlisted final game files: {unlisted[:5]}")
    entry = checkpoint.get("entry_path")
    if not entry or entry not in actual_hashes:
        raise ValueError(f"Final authoring checkpoint entry cannot be served: cp{final_cp}/{entry}")

    missing_prior = [
        cp for cp in range(1, final_cp)
        if not (build_dir / "checkpoints" / f"cp{cp}" / "game").is_dir()
    ]

    entries = {final_cp: (entry, actual_hashes)}
    receipt = {
        "kind": "authoring_package_build_final_only",
        "final_checkpoint_only_submission": True,
        "missing_prior_checkpoints": missing_prior,
        "game_name": snapshot.get("title") or task.get("title"),
        "run_id": doc.get("source_lane_id") or package.get("package_id"),
        "lane_set_id": doc.get("source_lane_set_id"),
        "adapter_id": harness["adapter_id"],
        "adapter_version": harness.get("adapter_version"),
        "model": _extract_model_from_adapter(harness, adapter),
        "model_provider": adapter.get("selected_model_provider"),
        "thought_level": adapter.get("acp_thought_level"),
        "build_path": path,
        "package_id": package.get("package_id"),
        "package_manifest_sha256": sha(root / packages.MANIFEST_NAME),
        "metadata_sha256": sha(root / build_file),
        "task_sha256": sha(root / "task.json"),
        "final_checkpoint": final_cp,
        "final_checkpoint_manifest_sha256": checkpoint.get("source_manifest_sha256"),
        "unlisted_final_game_files": unlisted,
    }
    if prompts is not None:
        receipt["frozen_prompt_text_hash_kind"] = "arena_authoring_frozen_task_text_utf8_sha256"
        receipt["frozen_prompt_text_hashes"] = [hashlib.sha256(p.encode("utf-8")).hexdigest() for p in prompts]
    else:
        receipt["prompt_verification"] = "trimmed_submission_without_frozen_prompts"
    return receipt, build_dir, entries, prompts


def _authoring_package_binding(result, *, final_round_only=False):
    try:
        return _read_authoring_package_binding(result, final_round_only=final_round_only)
    except (AttributeError, IndexError, KeyError, TypeError) as error:
        raise ValueError(f"Malformed build or package metadata: {result}") from error


def _read_authoring_package_binding(result, *, final_round_only=False):
    from arena_authoring.services import authoring_checkpoints as checkpoints
    from arena_authoring.services import authoring_exports, authoring_packages as packages

    explicit = result.parent.name == "builds" and not (result / "package.json").is_file()
    root = result.parent.parent if explicit else result
    header = root / "package.json"
    try:
        package = packages._read_json(root, "package.json") if header.is_file() else {}
    except packages.AuthoringPackageError:
        if (root / packages.MARKER_NAME).exists():
            raise
        package = {}  # An unrelated game package.json is not a runner receipt.
    if package.get("format") != packages.FORMAT_NAME and not (root / packages.MARKER_NAME).exists():
        if (result / "build.json").is_file():
            doc = read(relative_file(result, "build.json"))
            if "source_lane_id" in doc or isinstance(doc.get("harness"), dict):
                raise ValueError("Authoring build requires its original package root and manifest")
        return None
    if result.is_symlink():
        raise ValueError(f"Linked authoring input: {result}")
    try:
        verified = packages._verify_package_folder(root)
    except (packages.AuthoringPackageError, ValueError, KeyError):
        if final_round_only:
            return _trimmed_authoring_package_binding(root, result if explicit else None)
        raise
    version = package.get("version")
    if (type(version) is not int or version not in packages.SUPPORTED_VERSIONS
            or (package.get("format"), package.get("package_id"), package.get("task")) != (
                packages.FORMAT_NAME, verified["package_id"], "task.json")):
        raise ValueError("Conflicting authoring package header")
    if any((p / name).exists() for p in (root, result)
           for name in ("run.json", "批次结果.json")) or (root / "build.json").exists():
        raise ValueError("Ambiguous authoring package metadata")
    task = packages._read_json(root, "task.json")
    builds = {}
    numbers = set()
    for ref in package["builds"]:
        path = ref["path"]
        number = ref["number"]
        if (type(number) is not int or number < 1 or number in numbers
                or not packages._safe_relative(path) or "\\" in path or path in builds
                or len(Path(path).parts) != 2 or Path(path).parts[0] != "builds"):
            raise ValueError("Invalid or duplicate authoring build path")
        builds[path] = ref
        numbers.add(number)
    if set(builds) != {p.parent.relative_to(root).as_posix() for p in (root / "builds").glob("*/build.json")}:
        raise ValueError("Authoring package build inventory conflicts with its header")
    if not explicit and len(builds) != 1:
        raise ValueError("Authoring package must contain exactly one build, or pass an explicit builds/<build> directory")
    path = result.relative_to(root).as_posix() if explicit else next(iter(builds))
    if path not in builds:
        raise ValueError("Selected build is not listed in the authoring package")
    build_file = f"{path}/build.json"
    if any((root / path / name).exists() for name in ("run.json", "批次结果.json", "task.json")):
        raise ValueError("Ambiguous authoring build metadata")
    doc = packages._read_json(root, build_file)
    ref, snapshot, execution, harness = builds[path], doc["task_snapshot"], doc["execution"], doc["harness"]
    rounds = snapshot["rounds"]
    count = len(rounds)
    positions = list(range(1, count + 1))
    if (not positions or execution["status"] != "succeeded" or execution["next_round_position"] != count + 1
            or ref["rounds"] != count or ref["checkpoints"] != count
            or snapshot["id"] != task["source_draft_id"] or not snapshot["id"]
            or not snapshot["title"] or snapshot["revision"] != doc["draft_revision"]
            or snapshot["round_count"] != count or not doc["source_lane_id"] or not doc["source_lane_set_id"]):
        raise ValueError("Incomplete or conflicting authoring build identity")
    adapter = harness["adapter_snapshot"]
    if (not harness["adapter_id"] or not harness["adapter_version"]
            or (harness["adapter_id"], harness["adapter_version"]) != (ref["adapter_id"], ref["adapter_version"])
            or adapter["id"] != harness["adapter_id"]
            or (adapter.get("probe") or {}).get("version", harness["adapter_version"]) != harness["adapter_version"]):
        raise ValueError("Conflicting authoring harness identity")
    models = {adapter[key] for key in ("selected_model_id", "acp_model_id") if adapter.get(key)}
    if len(models) > 1:
        raise ValueError("Conflicting authoring model identity")
    prompts = [row["prompt"] for row in rounds]
    if any(not isinstance(prompt, str) or not prompt.strip() for prompt in prompts):
        raise ValueError("Missing authoring frozen prompt")
    manifest = packages._read_json(root, packages.MANIFEST_NAME)
    manifest_files = {row["path"]: row for row in manifest["files"]}
    if len(manifest_files) != len(manifest["files"]):
        raise ValueError("Duplicate authoring manifest path")
    if sha(root / packages.MANIFEST_NAME) != verified["manifest_sha256"]:
        raise ValueError("Authoring package manifest changed during verification")
    build_dir = root / path
    expected_games = {}
    build_parts = Path(path).parts
    for name, row in manifest_files.items():
        parts = Path(name).parts
        if len(parts) > 5 and parts[:2] == build_parts and parts[2] == "checkpoints" and parts[4] == "game":
            expected_games.setdefault(parts[3], []).append({**row, "path": Path(*parts[5:]).as_posix()})
    attempts = {row["id"]: row for row in doc["attempts"]}
    if len(attempts) != len(doc["attempts"]):
        raise ValueError("Duplicate authoring attempt identity")
    if [item["round_position"] for item in doc["checkpoints"]] != positions:
        raise ValueError("Authoring build must cover each round exactly once")
    entries, execution_hashes, checkpoint_ids = {}, [], set()
    predecessor = None
    for cp, item in zip(positions, doc["checkpoints"], strict=True):
        prefix = f"{path}/checkpoints/cp{cp}"
        if item["path"] != f"{prefix}/checkpoint.json":
            raise ValueError("Conflicting authoring checkpoint path")
        checkpoint = packages._read_json(root, item["path"])
        checkpoint_id = checkpoint["source_checkpoint_id"]
        attempt = attempts[checkpoint["source_attempt_id"]]
        prompt_hash = checkpoint["prompt_sha256"]
        if (not checkpoint_id or checkpoint_id in checkpoint_ids or checkpoint["publish_state"] != "ready"
                or attempt["status"] != "succeeded" or checkpoint["round_position"] != cp
                or attempt["round_position"] != cp or not re.fullmatch(r"[0-9a-f]{64}", prompt_hash)
                or attempt["prompt_sha256"] != prompt_hash
                or checkpoint["source_predecessor_checkpoint_id"] != predecessor
                or attempt["predecessor_checkpoint_id"] != predecessor
                or any(attempt[key] != harness[key] for key in (
                    "adapter_id", "adapter_version", "generation_parameters", "environment_policy_id"))):
            raise ValueError(f"Conflicting authoring checkpoint or attempt: cp{cp}")
        files = list(expected_games.get(f"cp{cp}", []))
        game_hashes = {row["path"]: row["sha256"] for row in files}
        for excluded in checkpoint["excluded"]:
            name = excluded["path"]
            if not packages._safe_relative(name) or name in game_hashes or (
                    excluded["reason"] != authoring_exports._excluded_reason(name) or not excluded["reason"]):
                raise ValueError(f"Invalid authoring checkpoint exclusion: cp{cp}")
            files.append({key: excluded[key] for key in ("path", "size", "sha256")})
        files.sort(key=lambda row: row["path"])
        paths = {row["path"] for row in files}
        entry = checkpoint["entry_path"]
        # The export splits the original file inventory into game/ and exclusions.
        source_manifest = {"version": checkpoints.MANIFEST_VERSION, "checkpoint_id": checkpoint_id,
                           "attempt_id": attempt["id"], "lane_id": doc["source_lane_id"], "round_position": cp,
                           "predecessor_checkpoint_id": predecessor, "prompt_sha256": prompt_hash,
                           "entry_path": entry, "files": files}
        if (entry not in game_hashes or entry != checkpoints._resolve_entry_path(paths, cp)
                or len(paths) != len(files) or len(files) != checkpoint["file_count"]
                or checkpoints._artifact_sha256(files) != checkpoint["source_artifact_sha256"]
                or object_sha256(source_manifest) != checkpoint["source_manifest_sha256"]):
            raise ValueError(f"Authoring game differs from its source checkpoint: cp{cp}")
        entries[cp] = (entry, game_hashes)
        execution_hashes.append(prompt_hash)
        checkpoint_ids.add(checkpoint_id)
        predecessor = checkpoint_id
    receipt = {"kind": "authoring_package_build", "game_name": snapshot["title"], "run_id": doc["source_lane_id"],
               "lane_set_id": doc["source_lane_set_id"], "adapter_id": harness["adapter_id"],
               "adapter_version": harness["adapter_version"], "model": next(iter(models), None),
               "model_provider": adapter.get("selected_model_provider"),
               "thought_level": adapter.get("acp_thought_level"), "build_path": path,
               "package_id": verified["package_id"], "package_manifest_sha256": verified["manifest_sha256"],
               "metadata_sha256": manifest_files[build_file]["sha256"],
               "task_sha256": manifest_files["task.json"]["sha256"],
               "execution_prompt_hashes": execution_hashes,
               "execution_prompt_hash_kind": "arena_authoring_base_prompt_utf8_sha256",
               "frozen_prompt_text_hash_kind": "arena_authoring_frozen_task_text_utf8_sha256",
               "frozen_prompt_text_hashes": [hashlib.sha256(prompt.encode("utf-8")).hexdigest() for prompt in prompts]}
    return receipt, build_dir, entries, prompts


def _verify_authoring_prompts(receipt, frozen_prompts, prompt_files):
    modes = []
    for cp, (frozen, file) in enumerate(zip(frozen_prompts, prompt_files, strict=True), 1):
        raw_text = file.read_bytes().decode("utf-8")
        # The authoring batch source reader uses universal newlines.
        original = raw_text.replace("\r\n", "\n").replace("\r", "\n")
        if frozen in (raw_text, original):
            modes.append("frozen_task_text")
        elif (frozen.startswith(f"# Batch authoring infrastructure for {receipt['game_name']}, round {cp}\n\n")
              and frozen.partition("\n\n# Original round request\n\n")[2] == original):
            modes.append("batch_original_round_request")
        else:
            raise ValueError(f"Authoring build ran different frozen prompt text: cp{cp}")
    receipt["prompt_verification"] = modes


def model_binding(result, *, final_round_only=False):
    authoring = _authoring_package_binding(result, final_round_only=final_round_only)
    if authoring:
        return authoring[0]
    # Only structured runner receipts supply model identity. A directory name never does.
    files = [p for p in (result / "run.json", result / "批次结果.json", result / "build.json") if p.is_file()]
    if len(files) > 1:
        raise ValueError("Ambiguous run metadata")
    if not files:
        return {"kind": "unattributed_snapshot"}
    file = relative_file(result, files[0].name)
    doc = read(file)
    if file.name == "build.json":
        task = read(relative_file(result, "task.json"))
        if doc.get("status") != "complete" or not doc.get("harness") or not doc.get("build_id"):
            raise ValueError("Incomplete archive build receipt")
        if not doc["rounds"] or any(r.get("status") != "complete" for r in doc["rounds"]):
            raise ValueError("Incomplete archive round receipt")
        return {"kind": "archive_build", "game_name": task["task"], "run_id": doc["build_id"],
                "adapter_id": doc["harness"], "metadata_sha256": sha(file),
                "task_sha256": sha(result / "task.json"),
                "checkpoint_hashes": [r["checkpoint"]["manifest_sha256"] for r in doc["rounds"]],
                "prompt_hashes": [p["sha256"] for p in task["prompts"]]}
    if doc.get("status") != "completed" or not doc.get("run_id") or not doc.get("adapter_id"):
        raise ValueError("Incomplete authoring run receipt; supply one completed target directory")
    harness = doc.get("harness_run") or {}
    return {"kind": "authoring_target", "game_name": doc["game_name"], "run_id": doc["run_id"],
            "target_id": doc.get("target_id"), "adapter_id": doc["adapter_id"],
            "model": harness.get("model") or harness.get("acp_model_id"),
            "thought_level": harness.get("acp_thought_level"), "metadata_sha256": sha(file),
            "total_rounds": doc["total_rounds"], "completed_rounds": doc["completed_rounds"],
            "prompt_verification": "authoring_receipt_has_no_per_round_prompt_hashes"}


def choose_task(tasks, result, receipt, requested):
    matches = set()
    for name in (receipt.get("game_name"), *[p.name for p in (result, *list(result.parents)[:2])]):
        if not name:
            continue
        matches.update(k for k, task in tasks.items() if name in task["aliases"])
        token = re.match(r"^(T\d{3})(?:$|[_ -])", name)
        if token:
            matches.add(token[1])
    if requested:
        matches.add(requested)
    if len(matches) != 1 or next(iter(matches)) not in tasks:
        raise ValueError(f"Missing or conflicting task identity ({sorted(matches)}); use the matching --task Txxx")
    return matches.pop()


def game_files(result, n, archive_hashes=None, *, authoring=None, final_round_only=False):
    authoring = authoring or _authoring_package_binding(result, final_round_only=final_round_only)
    trimmed_authoring = False
    if authoring:
        receipt_a, result, authoring_entries, _ = authoring
        trimmed_authoring = bool(receipt_a.get("final_checkpoint_only_submission"))
        if archive_hashes is not None:
            raise ValueError("Authoring build cannot be combined with archive checkpoint hashes")
        if trimmed_authoring:
            if not final_round_only or set(authoring_entries) != {n}:
                raise ValueError("Trimmed authoring build requires --final-round-only and must contain the final round")
        elif len(authoring_entries) != n:
            raise ValueError("Authoring build does not cover the requested rounds")
    else:
        authoring_entries = {}
    containers = [p for p in (result / "checkpoints", result / "rounds", result / "每轮快照") if p.is_dir()]
    if not containers and final_round_only and not authoring_entries and archive_hashes is None:
        # Allow a bare final-round game directory (no cp1..cpN-1 checkpoints required).
        if result.is_symlink():
            raise ValueError(f"Linked game root: {result}")
        files = web_files(result)
        if (result / "index.html") in files:
            entry = "index.html"
        else:
            entries = scan_folder(str(result))["entries"]
            if len(entries) != 1:
                raise ValueError(f"{result}: cannot select a unique game entry: {entries}")
            entry = entries[0]
        prefix = Path(f"cp{n:02d}")
        mapping = {prefix / f.relative_to(result): f for f in files}
        yield n, (prefix / entry).as_posix(), mapping
        return
    if len(containers) != 1:
        raise ValueError("Expected exactly one checkpoints/, rounds/ or 每轮快照/ directory in the result")
    container, = containers
    if container.is_symlink():
        raise ValueError(f"Linked checkpoint container: {container}")
    rounds = {}
    for p in container.iterdir():
        match = re.fullmatch(r"(?:cp|round-?)(\d+)", p.name, re.I)
        if match:
            cp = int(match[1])
            if cp in rounds or p.is_symlink() or not p.is_dir():
                raise ValueError(f"Ambiguous or invalid checkpoint: {p}")
            rounds[cp] = p
    if final_round_only:
        if n not in rounds:
            raise ValueError(f"Expected final checkpoint cp{n}; found {sorted(rounds)}.")
        # Keep all 1..n rounds when every prior round also has game files; otherwise yield only cp{n}.
        if trimmed_authoring:
            selected_cps = [n]
        elif set(rounds) == set(range(1, n + 1)) and all(
            ((rounds[cp] / "game").is_dir() or bool(scan_folder(str(rounds[cp]))["entries"]))
            for cp in range(1, n)
        ):
            selected_cps = list(range(1, n + 1))
        else:
            selected_cps = [n]
    else:
        if set(rounds) != set(range(1, n + 1)):
            raise ValueError(f"Expected checkpoints 1..{n}; found {sorted(rounds)}. Never substitute final/.")
        selected_cps = list(range(1, n + 1))
    for cp in selected_cps:
        p = rounds[cp]
        game = p / "game" if (p / "game").is_dir() else p
        if game.is_symlink():
            raise ValueError(f"Linked game root: {game}")
        prefix = Path(f"cp{cp:02d}")
        # Legacy archive HTML uses ../../assets/ as well as /assets/. Retain both URLs.
        layout = p.relative_to(result) if container.name == "rounds" and game == p else Path()
        files = web_files(game)
        if archive_hashes is not None:
            verified = verify_checkpoint(game)
            if len(archive_hashes) != n or verified["manifest_sha256"] != archive_hashes[cp - 1]:
                raise ValueError(f"{game}: checkpoint differs from the accepted archive receipt")
            entry = verified["entry_path"]
            if game / entry not in files:
                raise ValueError(f"{game}: recorded entry cannot be served")
        elif authoring_entries:
            entry, hashes = authoring_entries[cp]
            if game != p / "game" or game / entry not in files:
                raise ValueError(f"{game}: recorded authoring entry cannot be served")
            if any(sha(f) != hashes.get(f.relative_to(game).as_posix()) for f in files):
                raise ValueError(f"{game}: authoring game changed after manifest verification")
        elif (game / "index.html") in files:
            entry = "index.html"
        else:
            entries = scan_folder(str(game))["entries"]
            if len(entries) != 1:
                raise ValueError(f"{game}: cannot select a unique game entry: {entries}")
            entry = entries[0]
        mapping = {prefix / layout / f.relative_to(game): f for f in files
                   if not (archive_hashes is not None and f == game / "checkpoint.json")}
        assets = result / "assets"
        if layout != Path() and assets.is_dir() and not assets.is_symlink():
            mapping.update({prefix / f.relative_to(result): f for f in web_files(assets)})
        yield cp, (prefix / layout / entry).as_posix(), mapping


def bind(package, result, requested, work_base, *, authoring=None,
         judge_harness=HARDBENCH_V5_XHIGH_JUDGE_HARNESS, final_round_only=False, policy=None, rounds=None):
    if judge_harness in terra_judge.HARNESSES:
        api = {"judge_api": terra_judge.DirectJudge.configured(judge_harness).identity}
    elif judge_harness.endswith(CODEX_XHIGH_SUFFIX) and scene_codex_model(judge_harness, allow_xhigh=True):
        api = {}
    else:
        raise ValueError(f"HardBench v5 requires a Codex @xhigh judge harness or {terra_judge.HARNESS}")
    package, result = package.resolve(), result.resolve(strict=True)
    index = read(relative_file(package, "package.json"))
    if index["format"] != "hardbench-evaluator-pack/v1":
        raise ValueError("Unsupported evaluator package")
    if authoring is None:
        authoring = _authoring_package_binding(result, final_round_only=final_round_only)
    selected = authoring[1] if authoring else result
    receipt = dict(authoring[0]) if authoring else model_binding(result, final_round_only=final_round_only)
    key = choose_task(index["tasks"], selected, receipt, requested)
    task = index["tasks"][key]
    # The evaluation method is part of this run's identity, like the evaluator fingerprint.
    # Where the policy was picked from is recorded beside the identity, not inside it.
    origin = evaluation_policy.resolve(key, package=index, requested=policy, rounds=rounds)
    resolved = evaluation_policy.bindable(origin)
    private = package / key
    for name, expected in task["hashes"].items():
        if sha(relative_file(private, name)) != expected:
            raise ValueError(f"{key}: package input hash mismatch: {name}")
    sidecar = None
    if "projection_sha256" in index:
        sidecar = relative_file(package, "blind-projections.json")
        if sha(sidecar) != index["projection_sha256"]:
            raise ValueError("Blind projection hash mismatch")
    source = private / f"{key}.json"
    rows = read(source)["rounds"]
    if len(rows) != task["rounds"]:
        raise ValueError("Package round count mismatch")
    if receipt["kind"] == "authoring_target" and (receipt["total_rounds"] != len(rows)
            or sorted(receipt["completed_rounds"]) != list(range(1, len(rows) + 1))):
        raise ValueError("Run receipt does not cover all requested rounds")
    if "prompt_hashes" in receipt and receipt["prompt_hashes"] != [task["hashes"][r["prompt_path"]] for r in rows]:
        raise ValueError("Archive ran different prompt bytes; verify the task/version")
    if authoring and authoring[3] is not None:
        _verify_authoring_prompts(receipt, authoring[3], [private / row["prompt_path"] for row in rows])
    outputs = list(game_files(
        result, len(rows), receipt.get("checkpoint_hashes"), authoring=authoring, final_round_only=final_round_only
    ))
    outputs_by_cp = {cp: entry for cp, entry, _ in outputs}
    final_only_submission = bool(final_round_only and len(outputs) == 1 and len(rows) > 1)
    source_hashes = {dest.as_posix(): sha(src) for _, _, mapping in outputs for dest, src in mapping.items()}
    harnesses = dict.fromkeys(("judge_harness", "decomposition_harness", "progress_harness"), judge_harness)
    evaluator = require_loaded_evaluator(LOADED_EVALUATOR_SHA256)
    binding = {"task": key, "result": str(selected), "evaluator_sha256": evaluator,
               "run": receipt, "package_hash": object_sha256(index),
               "source_hashes": source_hashes, "harnesses": harnesses,
               "evaluation_policy": resolved, **api}
    # Absent means the whole trajectory; final-only runs have a separate identity.
    scope = {"evaluation_scope": FINAL_CHECKPOINT_SCOPE} if final_round_only else {}
    if final_only_submission:
        scope["final_checkpoint_only_submission"] = True
    binding.update(scope)
    run_id = f"hb5-{key}-{object_sha256(binding)[:20]}"
    work = work_base.resolve() / key / run_id
    result_root = selected.parents[1] if authoring else selected
    if work.resolve() != work or work.is_relative_to(result_root) or work.is_relative_to(package):
        raise ValueError("Evaluation work directory must be outside the result and the private package")
    spec = work / "inputs/trajectory.json"
    if work.exists():
        saved = read(work / "result-binding.json")
        if saved.get("identity") != binding:
            raise ValueError("Run binding differs from existing work or preparation was interrupted")
        for name, expected in saved["inputs"].items():
            if sha(relative_file(work, name)) != expected:
                raise ValueError(f"Prepared input changed: {name}")
        for cp, _, _ in outputs:
            directory = work / "game" / f"cp{cp:02d}"
            expected = {k: v for k, v in source_hashes.items() if k.startswith(directory.name + "/")}
            if {f.relative_to(work / "game").as_posix(): sha(f) for f in web_files(directory)} != expected:
                raise ValueError(f"Prepared game snapshot changed: {directory}")
        return work, run_id
    work.mkdir(parents=True, mode=0o700)
    try:
        game_root = work / "game"
        for _, _, mapping in outputs:
            for dest, original in mapping.items():
                path = game_root / dest
                path.parent.mkdir(parents=True, exist_ok=True)
                copy_evaluation_file(original, path)
                if sha(path) != source_hashes[dest.as_posix()]:
                    raise ValueError(f"Game changed while copying: {original}")
        bindings = {**harnesses, **scope, **api, "evaluator_sha256": evaluator, "root": str(game_root),
                    "evaluation_policy": resolved, "isolated_checkpoints": True, "rounds": [
                        {"checkpoint": cp, "entry": outputs_by_cp.get(cp),
                         "prompt_file": str(private / row["prompt_path"]),
                         "rubric_file": str(private / row["rubric_path"])}
                        for cp, row in enumerate(rows, 1)]}
        if sidecar is not None:
            bindings["projection_file"] = str(sidecar)
        bindings["evaluation_policy_source"] = origin["source"]
        atomic_write_json(work / "bindings.json", bindings)
        prepare_trajectory(source, work / "bindings.json", spec.parent)
        inputs = {p.relative_to(work).as_posix(): sha(p) for p in [work / "bindings.json", *spec.parent.glob("*.json")]}
        atomic_write_json(work / "result-binding.json",
                          {"identity": binding, "inputs": inputs, "evaluation_policy_source": origin["source"]},
                          exclusive=True)
    except BaseException:
        shutil.rmtree(work)
        raise
    return work, run_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-evaluator", help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="action", required=True)
    pack = sub.add_parser("build")
    for opt in ("group", "assignments", "output"):
        pack.add_argument("--" + opt, required=True, type=Path)
    pack.add_argument("--projections", type=Path)
    pack.add_argument("--evaluation-policy", dest="policy",
                      help="Name of the evaluation policy to record as this package's marker")
    pack.add_argument("--evaluation-rounds", dest="rounds", type=int, choices=range(1, 6),
                      help="Record this write-plan budget (1..5 rounds) in the package marker")
    run = sub.add_parser("run")
    run.add_argument("result", type=Path)
    run.add_argument("--package", required=True, type=Path)
    run.add_argument("--task")
    run.add_argument("--output-dir", "--work-root", dest="output_dir", type=Path, default=DEFAULT_OUTPUT_DIR,
                     help="Parent of per-task reports, reviewed specifications and resume state")
    run.add_argument("--judge-harness", default=HARDBENCH_V5_XHIGH_JUDGE_HARNESS,
                     help=f"Codex @xhigh or {terra_judge.HARNESS} for all evaluation model roles")
    run.add_argument("--final-round-only", action="store_true",
                     help="Evaluate only the final checkpoint; the report has no trajectory score")
    run.add_argument("--evaluation-policy", dest="policy",
                     help="Named evaluation policy; it overrides the package marker and the task-number rules. "
                          "The policy is part of the run ID.")
    run.add_argument("--evaluation-rounds", dest="rounds", type=int, choices=range(1, 6),
                     help="Write-plan budget for this run (1..5 rounds, one complete build plus targeted "
                          "repairs); it overrides the policy's advisory_model_rounds and is part of the run ID.")
    run.add_argument("--preflight-only", action="store_true")
    run.add_argument("--api", default="http://127.0.0.1:8404")
    args = parser.parse_args()
    try:
        if args.expected_evaluator is not None:
            require_loaded_evaluator(args.expected_evaluator)
        if args.action == "build":
            print(build(args.group, args.assignments, args.output, args.projections,
                        policy=args.policy, rounds=args.rounds))
            return
        output = args.output_dir.resolve()
        result = args.result.resolve(strict=True)
        authoring = _authoring_package_binding(result, final_round_only=args.final_round_only)
        selected = authoring[1] if authoring else result
        result_root = selected.parents[1] if authoring else selected
        if any(output.is_relative_to(p) for p in (result_root, args.package.resolve())):
            raise ValueError("Keep work outside the run result and private package")
        output.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock_key = object_sha256(str(selected))
        with (output / f".{lock_key}.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("Another process is evaluating this result") from None
            work, run_id = bind(args.package, result, args.task, output, authoring=authoring,
                                judge_harness=args.judge_harness, final_round_only=args.final_round_only,
                                policy=args.policy, rounds=args.rounds)
            report = work / f"{run_id}.json"
            command = [sys.executable, str(REPO / "scripts/run_folder_trajectory.py"),
                       str(work / "inputs/trajectory.json"), "--id", run_id, "--api", args.api,
                       "--report-dir", str(work)]
            if args.expected_evaluator is None:
                command.append("--allow-arena-version-difference")
            if args.preflight_only:
                command.append("--preflight-only")
            elif report.exists():
                command.append("--resume")
            print(f"{run_id}: {work}", flush=True)
            for finding in _spec_integrity(args.package, args.task):
                print("Spec integrity: " + finding, file=sys.stderr, flush=True)
            status = subprocess.run(command, cwd=REPO, check=False).returncode
            if not status and not args.preflight_only:
                saved = read(report)
                known_gaps = _known_evidence_gaps(work, saved)
                if known_gaps:
                    saved["summary"].update(execution_status="completed_with_known_gaps",
                                            known_gap_atom_ids_by_checkpoint=known_gaps)
                    atomic_write_json(report, saved)
        if status or args.preflight_only:
            return status
        print(f"Report: {report}", flush=True)
        if known_gaps:
            print("Evaluation finished with known import-time evidence gaps; no complete score is available.",
                  file=sys.stderr)
            return 0
        if saved.get("source_unchanged") is not True or not saved.get("summary", {}).get("complete"):
            print("Incomplete evaluation; inspect the checkpoint statuses before using this score.", file=sys.stderr)
            return 3
        return 0
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(2, f"HardBench: {exc}\n")


def _known_evidence_gaps(work, report):
    """Identify import gaps from a report the runner has just verified and saved."""
    try:
        summary = report["summary"]
        if (report["source_unchanged"] is not True or summary["complete"] is not False
                or summary["finished"] is not True or summary.get("integrity_error")
                or summary.get("provenance_valid") is False):
            return {}
        binding = read(work / "result-binding.json")
        frozen = binding["identity"]
        audit_path = work / "inputs/import-audit.json"
        if sha(audit_path) != binding["inputs"]["inputs/import-audit.json"]:
            return {}
        imported = read(audit_path)["rounds"]
        if frozen.get("evaluation_scope") == FINAL_CHECKPOINT_SCOPE:
            imported = imported[-1:]
        if (not any(r["counts"].get("UNRESOLVED_EVIDENCE_POLICY") for r in imported)
                or [r["checkpoint"] for r in report["rounds"]] != [r["checkpoint"] for r in imported]):
            return {}

        from app.services.atomic_scene import atomic_cases

        gaps, source_hashes = {}, {}
        for item, audit in zip(report["rounds"], imported, strict=True):
            cp = item["checkpoint"]
            prefix = f"cp{cp:02d}/"
            sources = {name[len(prefix):]: digest for name, digest in frozen["source_hashes"].items()
                       if name.startswith(prefix)}
            source_hashes.update({prefix + name: digest for name, digest in sources.items()})
            candidate_path = relative_file(work / "inputs", audit["candidate"])
            candidate = item["rubric_candidate"]
            spec_sha = item["rubric_specification_sha256"]
            run = item["run"]
            metrics = run["metrics"]
            evidence = metrics["scene_evidence"]
            attempt = metrics["evaluation_attempt"]
            known_atoms = [(a["parent_id"], a["atom_id"]) for a in audit["atoms"]
                           if a["status"] == "UNRESOLVED_EVIDENCE_POLICY"]
            status, attempt_status, error = (("unmeasurable", "incomplete", "incomplete_scene_judgments")
                                             if known_atoms else ("completed", "completed", None))
            if (item.get("submitting") or item.get("specification_error") or item.get("polling_error") or attempt.get("error")
                    or not item["task_id"] or not run["id"]
                    or report["input_hashes"][str(candidate_path)] != binding["inputs"][f"inputs/{audit['candidate']}"]
                    or candidate != read(candidate_path)
                    or not sources or evidence["source_fingerprint_sha256"] != object_sha256(sources)
                    or evidence["spec_sha256"] != spec_sha
                    or evidence["rubric_specification_sha256"] != spec_sha
                    or item["task_status"] != status or run["status"] != status
                    or run.get("error") != error or attempt["status"] != attempt_status):
                return {}
            cases = atomic_cases(candidate)
            parents = candidate["detailed_rubrics"]["rubrics"]
            rows = {row["criterion_id"]: row for row in run["judge_results"]}
            if len(rows) != len(run["judge_results"]) or rows.keys() != {p["criterion_id"] for p in parents}:
                return {}
            gap_ids = iter(known_atoms)
            for parent in parents:
                cid = parent["criterion_id"]
                row = rows[cid]
                fusion = row["fusion"]
                planned = {(c["atom_id"], c["case_id"]) for c in cases if c["criterion_id"] == cid}
                unresolved = parent["unresolved"]
                diagnostics = {d["id"]: d for d in fusion["diagnostics"]}
                if (len(diagnostics) != len(fusion["diagnostics"])
                        or fusion["required_case_count"] != len(planned) or fusion["completed_case_count"] != len(planned)
                        or fusion["missing_case_ids"] or fusion["unknown_case_ids"]
                        or fusion["judgments_completed"] is not (bool(planned) and not unresolved)
                        or fusion["unresolved_requirement_count"] != len(unresolved)):
                    return {}
                verdict = "UNKNOWN" if unresolved else "PASS"
                for atom_id, case_id in planned:
                    part = diagnostics.pop(f"{atom_id}/{case_id}")
                    state = part["status"]
                    # Even a completed runtime UNKNOWN is not a frozen import gap.
                    if ((part["criterion_id"], part["atom_id"], part["case_id"]) != (cid, atom_id, case_id)
                            or not part["scenario_id"] or part["judgment_completed"] is not True
                            or state not in {"PASS", "FAIL"} or part.get("score_status", state) != state
                            or part.get("unknown_reason") or part.get("cause")
                            or part["evidence_contract"]["execution_status"] != "completed"
                            or part["repeat_summary"]["judgments_completed"] is not True
                            or part["repeat_summary"]["verdicts"] != [state, state]):
                        return {}
                    if state == "FAIL":
                        verdict = "FAIL"
                for i, issue in enumerate(unresolved, 1):
                    part = diagnostics.pop(f"{cid}/unresolved-{i}")
                    expected = {"criterion_id": cid, "atom_id": None, "case_id": None, "scenario_id": None,
                                "status": "UNKNOWN", "unknown_reason": "unresolved_specification", "evidence_refs": [],
                                "source_quote": issue["source_quote"], "reasoning": issue["reason"]}
                    parent_id, atom_id = next(gap_ids, (None, None))
                    if (parent_id != cid or not issue["reason"].startswith(f"{atom_id}: ")
                            or part["judgment_completed"] is not False or part.get("cause")
                            or part["evidence_contract"]["execution_status"] != "not_executed"
                            or any(part[key] != value for key, value in expected.items())):
                        return {}
                if (diagnostics or fusion["scene_status"] != verdict
                        or row["evidence_type"] != ("undiscover" if verdict == "UNKNOWN" else "scene_harness")
                        or row["status"] != verdict.lower()
                        or row["passed"] is not (verdict == "PASS")):
                    return {}
            if next(gap_ids, None) is not None:
                return {}
            if known_atoms:
                gaps[str(cp)] = [atom_id for _, atom_id in known_atoms]
        if report["source_hashes"] == source_hashes and summary["missing_checkpoints"] == [int(cp) for cp in gaps]:
            return gaps
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        pass
    return {}


if __name__ == "__main__":
    sys.exit(main())

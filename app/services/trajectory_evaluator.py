"""Code identity for the HardBench rubric trajectory, including its Arena worker."""
from importlib.util import find_spec
import logging
import os
from pathlib import Path

from app.services.evidence_contract import EVALUATOR_FILES, REPOSITORY, canonical_hash, file_sha256

LOCAL_PACKAGES = {"arena_runtime": "runtime_module", "arena_authoring": "authoring_module"}
logger = logging.getLogger(__name__)


def evaluator_files():
    orchestration = {
        "app/main.py",
        "app/database.py",
        "app/models.py",
        "app/routers/eval_router.py",
        "app/routers/folder_eval_router.py",
        "app/routers/trajectory_router.py",
        "app/services/archive_package_v3.py",
        "app/services/executor.py",
        "app/services/orchestrator.py",
        "app/services/plugin_starts.py",
        "app/services/progress_build.py",
        "app/services/progress_discovery.py",
        "app/services/terra_judge.py",
        "app/services/trajectory_eval.py",
        "app/services/trajectory_evaluator.py",
        "scripts/hardbench_results.py",
        "scripts/hardbench_release/build_entries_lock.py",
        "scripts/hardbench_release/eval_monitor/run_managed_eval_v31.py",
        "scripts/hardbench_release/rejudge_fixed_evidence_v31.py",
        "scripts/hardbench_release/run_3models_45c_v31.py",
        "scripts/hardbench_release/run_multi_models_4ch_v31.py",
        "scripts/hardbench_release/run_smart_source_unlock_v31.py",
        "scripts/run_hybrid_code_unlock.py",
        "scripts/prepare_hardbench_v5.py",
        "scripts/run_folder_trajectory.py",
        "scripts/run_route_a_cartographer.py",
        "scripts/run_scene_job.py",
    }
    orchestration.update(path.relative_to(REPOSITORY).as_posix()
                         for path in (REPOSITORY / "app/services/rubric_decomposition").glob("*.py"))
    for package, directory in LOCAL_PACKAGES.items():
        orchestration.update(path.relative_to(REPOSITORY).as_posix()
                             for path in (REPOSITORY / directory / package).rglob("*.py"))
    lean = {path.relative_to(REPOSITORY).as_posix()
            for pattern in ("*.py", "*.js")
            for path in (REPOSITORY / "app/services/lean_assertion").glob(pattern)}
    # The lean channels write verdicts, so their code belongs inside the fingerprint. It was
    # outside it: editing agent_loop/recovery changed what a report means while its
    # evaluator_sha256 stayed the same, and two different agent implementations produced
    # indistinguishable reports.
    return sorted(orchestration.union(EVALUATOR_FILES).union(lean))


def evaluator_sha256():
    return canonical_hash({name: file_sha256(REPOSITORY / name) for name in evaluator_files()})


class EvaluatorMismatch(ValueError):
    """The runner, Arena worker or task is not bound to the expected code."""


EVALUATOR_MISMATCH = "evaluator_mismatch"


# Capture once per worker; hashing only on demand could bless an unrestarted process.
LOADED_EVALUATOR_SHA256 = evaluator_sha256()


def drift_warn_only():
    """ARENA_EVALUATOR_DRIFT=warn: report fingerprint drift instead of refusing work.

    Long batches must not stall because an evaluator file was edited mid-run. Every report
    still records the evaluator_sha256 it ran under, so drifted results stay traceable.
    """
    return os.environ.get("ARENA_EVALUATOR_DRIFT", "strict") == "warn"


def _drift(message):
    if not drift_warn_only():
        raise EvaluatorMismatch(message)
    logger.warning("evaluator drift (ARENA_EVALUATOR_DRIFT=warn, continuing): %s", message)


def require_loaded_evaluator(expected):
    if expected != LOADED_EVALUATOR_SHA256:
        _drift(f"Evaluator code mismatch: expected {expected}, Arena loaded {LOADED_EVALUATOR_SHA256}. "
               "Start Arena from the same release checkout as the evaluator.")
    try:
        unchanged = evaluator_sha256() == LOADED_EVALUATOR_SHA256
    except OSError as error:
        raise EvaluatorMismatch("Cannot verify Arena evaluator files; restart from the release checkout.") from error
    if not unchanged:
        _drift("Arena evaluator files changed since startup; restart Arena from the release checkout.")
    for package, directory in LOCAL_PACKAGES.items():
        spec = find_spec(package)
        expected_path = REPOSITORY / directory / package / "__init__.py"
        if spec is None or spec.origin is None or Path(spec.origin).resolve() != expected_path:
            raise EvaluatorMismatch(
                f"{package} does not resolve to this release checkout. "
                "Install this checkout's editable dependencies or put its module directories on PYTHONPATH.")
    return LOADED_EVALUATOR_SHA256


def require_task_evaluator(expected, roles, task):
    runs = task.get("runs") or []
    if (any(task.get(key) != value for key, value in roles.items()) or len(runs) != 1
            or (runs[0].get("metrics") or {}).get("evaluator_sha256") != expected):
        raise EvaluatorMismatch("Arena task differs from the frozen evaluator fingerprint or model roles")
    run = runs[0]
    metrics = run["metrics"]
    if (task.get("status") == "completed" or run.get("score") is not None or metrics.get("scene_evidence")) and (
            (metrics.get("scoring") or {}).get("evaluator_sha256") != expected):
        raise EvaluatorMismatch("Arena result is missing the frozen evaluator publication receipt")


def require_pinned_judge():
    if os.environ.get("ARENA_JUDGE_TRANSPORT") == "zcode-agent":
        raise EvaluatorMismatch("HardBench cannot use the zcode-agent judge override; unset ARENA_JUDGE_TRANSPORT.")

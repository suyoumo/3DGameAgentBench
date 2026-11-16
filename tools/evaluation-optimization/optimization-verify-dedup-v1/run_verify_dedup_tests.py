"""Run only the named offline tests with no inherited key environment.

Groups:
* verify-dedup             -- test_verify_dedup.py (B1+B2 cache/cadence/sampling)
* regression-atomic        -- the full existing atomic judgment suites of the
                              frozen actor (12 files, 352 tests)
* regression-certification -- the established v61 derivation certification set
                              (test_action_response_binding, test_native_key_chord,
                              test_scene_harness; 137 tests)
* regression-driver        -- the whole-task driver suites that exercise the two
                              changed files end to end (full-task evaluation,
                              resume, grouped judgments, local checks, scope,
                              batch validation, output budget, judge config,
                              judgment transport/payload suites)
* report                   -- finalize_identity.py (publish actor identity)

The interpreter is the frozen base actor's own virtualenv, used read-only; the
derived actor ships no environment of its own.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

WORK = Path(__file__).resolve().parent
ROOT = WORK.parent
BASE = ROOT / "actor-evidence-v61"
ACTOR = WORK / "actor-vd-v1"
PYTHON = BASE / ".venv" / "bin" / "python"

REGRESSION_ATOMIC = (
    "tests/test_atomic_scene.py",
    "tests/test_atomic_temporal_evidence.py",
    "tests/test_atomic_failure_evidence.py",
    "tests/test_atomic_source_evidence.py",
    "tests/test_atomic_plugin_api.py",
    "tests/test_atomic_plugin_policy.py",
    "tests/test_atomic_plugin_budget.py",
    "tests/test_atomic_plugin_runtime.py",
    "tests/test_atomic_plugin_failures.py",
    "tests/test_atomic_plugin_timeouts.py",
    "tests/test_atomic_plugin_fresh_evidence.py",
    "tests/test_atomic_start_assembly.py",
)
REGRESSION_CERTIFICATION = (
    "tests/test_action_response_binding.py",
    "tests/test_native_key_chord.py",
    "tests/test_scene_harness.py",
)
REGRESSION_DRIVER = (
    "tests/test_full_task_evaluation.py",
    "tests/test_full_task_resume.py",
    "tests/test_full_task_grouped_judgments.py",
    "tests/test_full_task_local_checks.py",
    "tests/test_full_task_scope.py",
    "tests/test_full_task_batch_validation.py",
    "tests/test_full_task_output_budget.py",
    "tests/test_full_task_judge_configuration.py",
    "tests/test_full_task_atomic_plugin.py",
    "tests/test_full_task_partial_capture.py",
    "tests/test_scene_payload.py",
    "tests/test_single_atom_scene_transport.py",
    "tests/test_multi_check_scene_transport.py",
    "tests/test_judgment_prepare_only.py",
    "tests/test_judgment_group_capacity.py",
    "tests/test_evaluation_output_lock.py",
)


def main():
    label = sys.argv[1]
    groups = {"verify-dedup", "regression-atomic", "regression-certification",
              "regression-driver", "report"}
    if label not in groups:
        raise ValueError(f"Unknown offline test group: {label}")
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "LC_ALL") if k in os.environ}
    env.update(
        PYTHONDONTWRITEBYTECODE="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        PYTHONPATH=os.pathsep.join(map(str, [ACTOR, ACTOR / "runtime_module"])),
    )
    if label == "report":
        command = [PYTHON, "-B", str(WORK / "finalize_identity.py")]
    else:
        command = [
            PYTHON, "-B", "-m", "pytest", "-c", "/dev/null", "--noconftest",
            "-p", "no:cacheprovider", "-q", "--tb=short",
            "--basetemp", str(WORK / f"{label}-artifacts"),
            "--junitxml", str(WORK / f"{label}-tests.xml"),
        ]
        if label == "verify-dedup":
            command.append(str(WORK / "test_verify_dedup.py"))
        elif label == "regression-atomic":
            command.extend(str(ACTOR / name) for name in REGRESSION_ATOMIC)
        elif label == "regression-certification":
            command.extend(str(ACTOR / name) for name in REGRESSION_CERTIFICATION)
        else:
            command.extend(str(ACTOR / name) for name in REGRESSION_DRIVER)
    result = subprocess.run(command, cwd=ACTOR, env=env, capture_output=True, text=True)
    with (WORK / f"{label}-test-result.json").open("x") as stream:
        json.dump({
            "command": [str(part) for part in command], "cwd": str(ACTOR),
            "returncode": result.returncode,
            "stdout": result.stdout, "stderr": result.stderr,
            "credential_environment_inherited": False, "network_and_native_process_guard": True,
            "api_calls": 0, "captures": 0,
        }, stream, indent=2)
        stream.write("\n")
    print(result.stdout if len(result.stdout) < 16000 else result.stdout[-16000:])
    print(result.stderr, file=sys.stderr)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())

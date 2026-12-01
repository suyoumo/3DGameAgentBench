import json
import os
import time

from scripts.run_batch_supervisor import sweep
from scripts.run_final_only_shards import stop_reason


def test_an_unattested_fingerprint_stops_the_queue():
    log = ("app.services.trajectory_evaluator.EvaluatorMismatch: Arena does not attest "
           "to a valid evaluator fingerprint (HTTP 409)")
    assert stop_reason(log) == "evaluator_mismatch"


def test_a_healthy_shard_log_does_not_stop_the_queue():
    assert stop_reason("cp1 created\ncp1 pending\ncp1 judging\n") is None


def _report(root, provider, status, *, age_seconds):
    path = (root / "T001" / "model" / "parent_shards" / "p" / f"report_{provider}"
            / f"p_{provider}.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"rounds": [{"task_status": status}]}))
    stamp = time.time() - age_seconds
    os.utime(path, (stamp, stamp))
    return path


def test_sweep_keeps_a_report_rewritten_by_a_live_run(tmp_path):
    live = _report(tmp_path, "mmar", "running", age_seconds=60)
    assert sweep(tmp_path, "mmar") == 0
    assert live.is_file()


def test_sweep_drops_an_old_unfinished_report(tmp_path):
    stale = _report(tmp_path, "mmar", "running", age_seconds=3600)
    assert sweep(tmp_path, "mmar") == 1
    assert not stale.exists()


def test_a_drift_warning_does_not_stop_the_batch():
    """warn mode promises "continuing"; its text also matches the fatal fingerprint markers."""
    from scripts.run_final_only_shards import stop_reason
    warning = (
        "WARNING evaluator drift (ARENA_EVALUATOR_DRIFT=warn, continuing): "
        "Evaluator code mismatch: expected 7be08bc2, Arena loaded c8bba6a2. "
        "Start Arena from the same release checkout as the evaluator.\n"
        "cp1 created 66e235b7\ncp1 judging\ncp1 completed\n")
    assert stop_reason(warning) is None


def test_a_real_fingerprint_failure_still_stops_the_batch():
    from scripts.run_final_only_shards import stop_reason
    fatal = ("httpx.HTTPStatusError: Arena does not attest to a valid evaluator fingerprint; "
             "it attests to c8bba6a2.\n")
    assert stop_reason(fatal) == "evaluator_mismatch"


def test_a_fatal_marker_beside_a_drift_warning_still_stops():
    from scripts.run_final_only_shards import stop_reason
    both = ("WARNING evaluator drift (ARENA_EVALUATOR_DRIFT=warn, continuing): "
            "Evaluator code mismatch: expected 7be08bc2\n"
            "EvaluatorMismatch: Arena does not attest to a valid evaluator fingerprint\n")
    assert stop_reason(both) == "evaluator_mismatch"

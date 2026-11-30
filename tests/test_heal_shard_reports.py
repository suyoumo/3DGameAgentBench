import json

from scripts.heal_shard_reports import is_stale, report_paths


def report(tmp_path, status, error=""):
    path = tmp_path / "T001" / "model" / "parent_shards" / "parent_shard_C1" / "report_x" / "s.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"rounds": [{"task_status": status, "specification_error": error}]}))
    return path


def test_completed_report_is_kept(tmp_path):
    assert is_stale(json.loads(report(tmp_path, "completed").read_text())) is False


def test_interrupted_report_is_retried(tmp_path):
    assert is_stale(json.loads(report(
        tmp_path, "unmeasurable", "attempt incomplete").read_text())) is True


def test_provider_rejecting_its_own_model_name_is_not_a_verdict(tmp_path):
    error = ('HardBench v5 review not published: request_rejected: Judge HTTP 400: '
             '{"error":{"message":"The supported API model names are deepseek-flash, '
             'deepseek-v4-pro, but you passed MiniMax-M3.1-Flash."}}')
    assert is_stale(json.loads(report(tmp_path, "unmeasurable", error).read_text())) is True


def test_plan_invalid_stays_final(tmp_path):
    assert is_stale(json.loads(report(
        tmp_path, "unmeasurable", "invalid attempts: route impossible").read_text())) is False


def test_review_rejection_stays_final(tmp_path):
    assert is_stale(json.loads(report(
        tmp_path, "unmeasurable", "HardBench v5 review not published: unsafe preparation").read_text()
    )) is False


def test_atom_split_reports_are_healed(tmp_path):
    split = (tmp_path / "T001" / "model" / "parent_shards" / "p" / "atom_splits" / "event"
             / "parent_shard_C1" / "report_x" / "s.json")
    split.parent.mkdir(parents=True)
    split.write_text(json.dumps({"rounds": [{"task_status": "unmeasurable",
                                             "specification_error": "attempt incomplete"}]}))
    parent = report(tmp_path, "completed")
    found = list(report_paths(tmp_path))
    assert split in found and parent in found


def test_a_gateway_timeout_is_retried(tmp_path):
    error = ("HardBench v5 review not published: request_rejected: "
             "service: Judge HTTP 504: <html><title>504 Gateway Time-out</title>")
    assert is_stale(json.loads(report(tmp_path, "unmeasurable", error).read_text())) is True


def test_an_auth_failure_is_retried(tmp_path):
    error = ('HardBench v5 review not published: auth: Judge HTTP 401: '
             '{"type":"error","error":{"type":"authentication_error"}}')
    assert is_stale(json.loads(report(tmp_path, "unmeasurable", error).read_text())) is True


def test_a_truncated_judgment_is_retried(tmp_path):
    error = ("invalid_scene_attempt: 2 invalid attempts; no result updated. "
             "Last error: truncated: Judge output reached its token limit")
    assert is_stale(json.loads(report(tmp_path, "unmeasurable", error).read_text())) is True


def test_a_withheld_adapter_route_is_not_retried(tmp_path):
    path = (tmp_path / "T001" / "model" / "parent_shards" / "p" / "report_x" / "s.json")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"rounds": [{
        "task_status": "unmeasurable",
        "run": {"error": "incomplete_scene_judgments",
                "metrics": {"scene_evidence": {"admission_status": "blocked"}}}}]}))
    assert is_stale(json.loads(path.read_text())) is False

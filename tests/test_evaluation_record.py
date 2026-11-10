import asyncio
import json
import shutil
import urllib.error

import pytest

from app.services.deepseek_judge import invoke_deepseek_json
from app.services.evaluation_record import record_evaluation, record_scene_evaluation, summarize_evaluation
from app.services.evaluation_identity import exclusive_output
from app.services.scoring import JudgeUnmeasurable


class Response:
    def __init__(self, document):
        self.raw = json.dumps(document).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self):
        return self.raw


def call(tmp_path, monkeypatch, *, name="judgment", usage=None, answer='{"ok":true}', finish="stop"):
    monkeypatch.setenv("JUDGE_API_KEY", "test-secret")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    document = {"model": "step-5-preview", "usage": usage,
                "choices": [{"message": {"content": answer}, "finish_reason": finish}]}
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: Response(document))
    return invoke_deepseek_json(tmp_path, "Frozen prompt", name, "step-5-preview", 30, [])


def test_counts_failed_and_repaired_calls_once_not_aliases_or_copies(tmp_path, monkeypatch):
    with pytest.raises(JudgeUnmeasurable, match="token limit"):
        call(tmp_path, monkeypatch, usage={"prompt_tokens": 100, "completion_tokens": 20,
             "total_tokens": 120}, finish="length")
    call(tmp_path, monkeypatch, name="judgment-repair-02", usage={
        "prompt_tokens": 100, "completion_tokens": 30, "total_tokens": 130,
        "prompt_tokens_details": {"cached_tokens": 80},
        "completion_tokens_details": {"reasoning_tokens": 10}})
    shutil.copytree(tmp_path / "invocations", tmp_path / "accepted-copy" / "invocations")
    report = summarize_evaluation(tmp_path, verify=True)
    totals = report["all_recorded"]
    assert totals["calls"] == 2 and totals["statuses"] == {"failed": 1, "completed": 1}
    assert totals["tokens"]["total_tokens"] == {"known": 250, "reported_calls": 2, "unavailable_calls": 0}
    assert totals["tokens"]["prompt_tokens"]["known"] == 200
    assert totals["actual_models"] == ["step-5-preview"]
    assert all(c["integrity"] == "verified" for c in report["calls"])
    assert report["record_issues"] == []


def test_network_usage_unknown_is_not_zero_or_requested_model(tmp_path, monkeypatch):
    call(tmp_path, monkeypatch, usage={"total_tokens": 12})

    def fail(*a, **k):
        raise urllib.error.URLError("connection lost")
    monkeypatch.setattr("urllib.request.urlopen", fail)
    with pytest.raises(JudgeUnmeasurable):
        invoke_deepseek_json(tmp_path, "Frozen prompt", "judgment-repair-02", "step-5-preview", 30, [])
    report = summarize_evaluation(tmp_path, verify=True)
    totals = report["all_recorded"]
    assert totals["calls"] == 2 and not totals["tokens_complete"]
    assert totals["tokens"]["total_tokens"] == {"known": 12, "reported_calls": 1, "unavailable_calls": 1}
    assert totals["actual_model_unavailable_calls"] == 1
    assert next(c for c in report["calls"] if c["status"] == "failed")["usage"]["total_tokens"] is None
    assert report["record_issues"] == []


def test_anthropic_usage_adds_disjoint_cache_input_without_duplicating_thinking():
    from app.services.evaluation_record import _tokens

    counts = _tokens({"schema": "judge-invocation/v1", "api_protocol": "anthropic", "usage": {
        "input_tokens": 108, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 14813,
        "output_tokens": 91, "output_tokens_details": {"thinking_tokens": 60}}})
    assert counts["prompt_tokens"] == 14921
    assert counts["completion_tokens"] == 91
    assert counts["total_tokens"] == 15012
    assert counts["anthropic_input_breakdown"]["cache_read_input_tokens"] == 14813


def test_anthropic_missing_cache_usage_does_not_claim_complete_input_total():
    from app.services.evaluation_record import _tokens

    counts = _tokens({"api_protocol": "anthropic", "usage": {
        "input_tokens": 108, "output_tokens": 91}})
    assert counts["prompt_tokens"] is None
    assert counts["total_tokens"] is None
    assert counts["completion_tokens"] == 91
    assert counts["anthropic_input_breakdown"] == {
        "input_tokens": 108, "cache_creation_input_tokens": None, "cache_read_input_tokens": None}


def test_acquisition_cost_is_separate_from_independent_judgments(tmp_path, monkeypatch):
    decision = tmp_path / "acquisition" / "native" / "step-0001"
    decision.mkdir(parents=True)
    call(decision, monkeypatch, name="acquire-0001", usage={"total_tokens": 80})
    call(tmp_path, monkeypatch, name="judgment-0001-r1", usage={"total_tokens": 120})
    call(tmp_path, monkeypatch, name="judgment-0001-r2", usage={"total_tokens": 130})
    report = summarize_evaluation(tmp_path, verify=True)
    assert report["by_role"]["acquisition"]["calls"] == 1
    assert report["by_role"]["judgment"]["calls"] == 2
    assert report["all_recorded"]["tokens"]["total_tokens"]["known"] == 330
    assert report["record_issues"] == []


def test_resume_reports_only_new_calls_as_incremental_and_keeps_history(tmp_path, monkeypatch):
    with record_evaluation(tmp_path) as first:
        call(tmp_path, monkeypatch, usage={"total_tokens": 100})
    with record_evaluation(tmp_path) as second:
        pass  # Existing accepted cache; no new provider call.
    assert first["summary"]["this_run"]["new_calls"]["tokens"]["total_tokens"]["known"] == 100
    assert second["summary"]["this_run"]["new_calls"]["calls"] == 0
    assert second["summary"]["this_run"]["new_calls"]["tokens"]["total_tokens"]["known"] == 0
    assert second["summary"]["all_recorded"]["tokens"]["total_tokens"]["known"] == 100
    assert len(list((tmp_path / "evaluation-records").glob("*.json"))) == 2
    assert second["summary"]["this_run"]["wall_seconds"] >= 0
    assert second["summary"]["this_run"]["previously_recorded_calls"] == 1


def test_interrupted_run_retains_cost_but_rejected_preflight_preserves_summary(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError, match="interrupted"):
        with record_evaluation(tmp_path):
            call(tmp_path, monkeypatch, usage={"total_tokens": 100})
            raise RuntimeError("interrupted")
    path = tmp_path / "evaluation-record.json"
    saved = path.read_bytes()
    assert json.loads(saved)["this_run"]["status"] == "failed"
    with pytest.raises(ValueError):
        with record_evaluation(tmp_path):
            raise ValueError("identity changed")
    assert path.read_bytes() == saved


def test_parallel_call_sum_is_not_wall_time_and_legacy_missing_is_explicit(tmp_path):
    for index in (0, 1):
        (tmp_path / f"judgment-{index}-process.json").write_text(json.dumps({
            "model": "cli-model", "status": "completed", "started_unix": 10,
            "finished_unix": 20, "duration_seconds": 10, "pid": index}))
    report = summarize_evaluation(tmp_path)
    totals = report["all_recorded"]
    assert totals["timing"]["call_seconds_sum"] == 20
    assert totals["timing"]["recorded_call_span_seconds"] == 10
    assert totals["tokens"]["total_tokens"]["known"] is None
    assert all(call["duration_scope"] == "legacy_unspecified" for call in report["calls"])
    assert totals["tokens"]["total_tokens"]["unavailable_calls"] == 2
    assert totals["actual_models"] == []
    assert all(c["integrity"] == "legacy_unverified" for c in report["calls"])


def test_failed_usage_tamper_is_found_against_wire_bytes(tmp_path, monkeypatch):
    with pytest.raises(JudgeUnmeasurable):
        call(tmp_path, monkeypatch, usage={"total_tokens": 100}, finish="length")
    path = next((tmp_path / "invocations").glob("*/process.json"))
    data = json.loads(path.read_text())
    data["usage"]["total_tokens"] = 0
    path.write_text(json.dumps(data))
    report = summarize_evaluation(tmp_path, verify=True)
    assert report["calls"][0]["integrity"] == "failed"
    assert report["all_recorded"]["tokens"]["total_tokens"]["known"] is None
    assert any("usage differs" in issue["error"] for issue in report["record_issues"])


def test_malformed_record_is_reported_without_discarding_other_calls(tmp_path, monkeypatch):
    call(tmp_path, monkeypatch, usage={"total_tokens": 20})
    (tmp_path / "broken-process.json").write_text("{")
    report = summarize_evaluation(tmp_path, verify=True)
    assert report["all_recorded"]["calls"] == 1
    assert report["record_issues"][0]["path"] == "broken-process.json"


def test_three_channel_wrapper_persists_summary_and_separates_artifact_model(tmp_path, monkeypatch):
    @exclusive_output
    def evaluate(config):
        call(tmp_path, monkeypatch, usage={"total_tokens": 40})
        return {"model": "opus5.5", "verdict": "UNKNOWN"}
    result = evaluate({"output": str(tmp_path)})
    assert result["model"] == "opus5.5"
    assert result["evaluation_record"]["all_recorded"]["actual_models"] == ["step-5-preview"]
    assert json.loads((tmp_path / "result.json").read_text()) == result


def test_scene_wrapper_records_build_and_judge_and_preserves_result(tmp_path, monkeypatch):
    @record_scene_evaluation
    async def evaluate(*, destination):
        work = destination / "attempt-1"
        work.mkdir()
        call(work, monkeypatch, name="build", usage={"total_tokens": 10})
        call(work, monkeypatch, usage={"total_tokens": 20})
        (work / "result.json").write_text('{"results": []}')
        return [], {"directory": work.name}
    results, metadata = asyncio.run(evaluate(destination=tmp_path))
    assert results == []
    assert metadata["evaluation_record"]["all_recorded"]["tokens"]["total_tokens"]["known"] == 30
    report = json.loads((tmp_path / "evaluation-record.json").read_text())
    assert report["by_role"]["build"]["tokens"]["total_tokens"]["known"] == 10
    assert report["by_role"]["judgment"]["tokens"]["total_tokens"]["known"] == 20
    assert json.loads((tmp_path / "attempt-1/result.json").read_text())["results"] == []


def test_recovery_copy_is_historical_cost_not_new_calls(tmp_path, monkeypatch):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    call(old, monkeypatch, usage={"total_tokens": 400})

    @record_scene_evaluation
    async def evaluate(*, destination, recovery_from):
        work = destination / "recovered"
        shutil.copytree(recovery_from, work)
        call(work, monkeypatch, usage={"total_tokens": 30})
        return [], {"directory": work.name}

    _, metadata = asyncio.run(evaluate(destination=new, recovery_from=old))
    summary = metadata["evaluation_record"]
    assert summary["all_recorded"]["tokens"]["total_tokens"]["known"] == 430
    assert summary["this_run"]["new_calls"]["tokens"]["total_tokens"]["known"] == 30
    assert summary["this_run"]["previously_recorded_calls"] == 1


@pytest.mark.parametrize("body_fails", [False, True])
def test_unreadable_resource_baseline_never_blocks_scoring_or_bills_history(tmp_path, monkeypatch, body_fails):
    from app.services import evaluation_record
    def broken(*args, **kwargs):
        raise OSError("cannot scan receipts")
    monkeypatch.setattr(evaluation_record, "_read_calls", broken)
    entered = []
    def evaluate():
        with record_evaluation(tmp_path) as record:
            entered.append(True)
            if body_fails:
                raise ValueError("original evaluation error")
        return record
    with pytest.warns(RuntimeWarning, match="baseline unavailable"):
        if body_fails:
            with pytest.raises(ValueError, match="original evaluation error"):
                evaluate()
        else:
            assert "summary" not in evaluate()
    assert entered == [True]
    assert not (tmp_path / "evaluation-record.json").exists()


def test_summary_write_failure_preserves_successful_score_file(tmp_path, monkeypatch):
    from app.services import evaluation_identity
    @exclusive_output
    def evaluate(config):
        (tmp_path / "result.json").write_text('{"score":0.5}')
        return {"score": 0.5}
    def broken(*args, **kwargs):
        raise OSError("cannot add optional resource index")
    monkeypatch.setattr(evaluation_identity, "atomic_write_json", broken)
    with pytest.warns(RuntimeWarning, match="resource index unavailable"):
        result = evaluate({"output": str(tmp_path)})
    assert result["score"] == 0.5
    assert json.loads((tmp_path / "result.json").read_text()) == {"score": 0.5}

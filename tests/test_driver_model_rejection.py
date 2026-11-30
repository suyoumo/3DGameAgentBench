import json

from scripts.run_final_only_shards import MODEL_REJECTION, report_path, status_of


def test_provider_model_rejection_is_recognised():
    text = ('cp1 specification failed: HardBench v5 review not published: request_rejected: '
            'Judge HTTP 400: {"error":{"message":"The supported API model names are '
            'deepseek-flash, deepseek-v4-pro, but you passed MiniMax-M3.1-Flash."}}').lower()
    assert any(marker in text for marker in MODEL_REJECTION)


def test_a_plan_failure_is_not_a_model_rejection():
    text = "invalid attempts: route impossible".lower()
    assert not any(marker in text for marker in MODEL_REJECTION)


def test_report_path_and_status_round_trip(tmp_path):
    shard = tmp_path / "parent_shard_C1"
    report = report_path(shard, "glm")
    report.parent.mkdir(parents=True)
    assert status_of(shard, "glm") is None
    report.write_text(json.dumps({"rounds": [{"task_status": "unmeasurable"}]}))
    assert status_of(shard, "glm") == "unmeasurable"

import asyncio
import json

import pytest

from scripts import run_folder_trajectory as runner
from test_folder_trajectory_runner import artifact_for
from test_rubric_decomposition import request_data


def test_freeze_specification_forwards_review_mode(tmp_path):
    artifact = artifact_for(request_data())
    artifact["review_mode"] = "advisory"
    item = {"checkpoint": 1, "decomposition_request": artifact["input"],
            "criteria": [{"id": row["id"], "description": row["text"], "weight": row["weight"]}
                         for row in artifact["input"]["rubrics"]],
            "prompt": artifact["input"]["task_prompt"]}
    data = {"decomposition_harness": artifact["harness"], "judge_timeout": 300, "review_mode": "advisory"}
    calls = []

    async def decompose(request, destination, *, harness_id, timeout, max_attempts, review_mode):
        calls.append(review_mode)
        destination.mkdir(parents=True)
        (destination / "detailed_rubrics.json").write_text(json.dumps(artifact), encoding="utf-8")
        return artifact

    original = runner.decompose_rubrics
    runner.decompose_rubrics = decompose
    try:
        result = asyncio.run(runner.freeze_specification(item, data, tmp_path / "report.json"))
    finally:
        runner.decompose_rubrics = original

    assert result["review_mode"] == "advisory"
    assert calls == ["advisory"]


def test_resume_rejects_changed_review_mode():
    base = {
        "input_hashes": {}, "source_hashes": {}, "judge_harness": "h", "judge_timeout": 1,
        "record_video": True, "runner_sha256": "r", "judge_sha256": "j", "browser_sha256": "b",
        "checkpoint_concurrency": 1, "scoring_protocol": runner.RUBRIC_CP_PROTOCOL,
        "progress_harness": "p", "decomposition_harness": "d", "task_timeout": 2,
        "evaluation_code_hashes": {}, "review_mode": "strict", "rounds": [],
    }

    with pytest.raises(ValueError, match="review_mode"):
        runner.check_resume(base, {**base, "review_mode": "advisory"})

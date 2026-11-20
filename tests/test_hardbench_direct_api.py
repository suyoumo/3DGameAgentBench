import asyncio
import base64
import hashlib
import io
import json
import os
import subprocess
import sys
from http.client import HTTPSConnection
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.routers import folder_eval_router
from app.services import scene_harness
from app.services.judge_provenance import object_sha256, verify_invocation
from app.services.scene_adaptive import _model_settings
from app.services.scoring import JudgeUnmeasurable
from scripts import hardbench_results as hb, run_folder_trajectory as runner
from test_folder_eval import built, client, payload
from test_hardbench_results import example, source_fixture


HARNESS = "deepseek-api+gpt-6.1-terra@xhigh"
MODEL = "gpt-6.1-terra"
URL = "https://provider.invalid/v1/chat/completions"
KEY = "unit-test-credential-must-not-be-retained"


@pytest.fixture(autouse=True)
def direct_environment(monkeypatch):
    for name in list(os.environ):
        if name.startswith(("JUDGE_", "DEEPSEEK_", "ARENA_JUDGE_")):
            monkeypatch.delenv(name)
    for name, value in {"JUDGE_BASE_URL": URL.removesuffix("/chat/completions"), "JUDGE_API_KEY": KEY,
                        "JUDGE_API_PROTOCOL": "openai", "JUDGE_REASONING_EFFORT": "xhigh",
                        "JUDGE_MAX_OUTPUT_TOKENS": "32768"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(scene_harness, "start_model_process", AsyncMock(side_effect=AssertionError("CLI dispatch")))
    def no_network(*args, **kwargs):
        pytest.fail("Unexpected network connection")
    monkeypatch.setattr(HTTPSConnection, "connect", no_network)


def capture_provider(monkeypatch, provider, status=200, headers=None):
    sent = []
    def capture(connection, method, path, body, headers, **kwargs):
        assert (connection.host, method, path) == ("provider.invalid", "POST", "/v1/chat/completions")
        assert headers["Authorization"] == "Bearer " + KEY
        sent.append(body)

    def reply(connection):
        response = io.BytesIO(json.dumps(provider).encode())
        response.status = response.code = status
        response.reason = "mock"
        response.headers = headers or {}
        response.info = lambda: response.headers
        return response

    monkeypatch.setenv("https_proxy", "http://proxy.invalid:8888")
    monkeypatch.setattr(HTTPSConnection, "request", capture)
    monkeypatch.setattr(HTTPSConnection, "getresponse", reply)
    return sent


def test_final_review_wire_matches_frozen_identity_and_receipts(example, monkeypatch):
    pack, result, workspace = example
    work, run_id = hb.bind(pack, result, None, workspace, judge_harness=HARNESS, final_round_only=True)
    manifest = work / "inputs/trajectory.json"
    data = runner.prepare(manifest)
    item, = data["rounds"]
    assert item["checkpoint"] == 2
    assert all(data[key] == HARNESS for key in ("judge_harness", "decomposition_harness", "progress_harness"))
    identity = hb.read(work / "result-binding.json")["identity"]["judge_api"]
    assert identity == data["judge_api"] == hb.read(manifest)["judge_api"]
    expected = {"max_completion_tokens": 32768, "reasoning_effort": "xhigh",
                "response_format": {"type": "json_object"}, "stream": False}
    assert identity["request_parameters"] == expected
    alias = _model_settings(HARNESS)
    assert alias["model"] == MODEL and alias["request_parameters"] == expected
    assert alias["endpoint_sha256"] == identity["endpoint_sha256"] == hashlib.sha256(URL.encode()).hexdigest()
    review = {"rubrics": [{"criterion_id": row["id"], "issues": []}
                          for row in item["decomposition_request"]["rubrics"]]}
    provider = {"model": MODEL, "choices": [{"message": {"content": json.dumps(review)}}]}
    sent = capture_provider(monkeypatch, provider)
    report = work / f"{run_id}.json"
    asyncio.run(runner.freeze_specification(item, data, report))
    raw, = sent
    body = json.loads(raw)
    assert body.pop("model") == MODEL
    assert body.pop("messages") and body == expected
    invocation, = report.parent.glob("*.specifications/cp2/attempt-*/invocations/*")
    assert (invocation / "request.json").read_bytes() == raw
    verified = verify_invocation(invocation)
    process = verified["process"]
    assert verified["parsed"] == review
    assert process["request_parameters"]["sent"] == expected
    assert process["request_parameters"]["fields"]["temperature"]["status"] == "not_sent"
    assert process["max_output_tokens"] == 32768 and process["reasoning_effort"] == "xhigh"
    for name in ("api_protocol", "endpoint_sha256", "model", "transport"):
        assert identity[name] == process[name]
    assert runner.check_resume(hb.read(report), runner.prepare(manifest)) is None
    assert not any(KEY.encode() in path.read_bytes() for path in work.rglob("*") if path.is_file())
    process["endpoint_sha256"] = "0" * 64
    (invocation / "process.json").write_text(json.dumps(process))
    with pytest.raises(ValueError, match="frozen direct judge API"):
        asyncio.run(runner.freeze_specification(item, data, report))
    assert len(sent) == 1


def test_scene_judgment_sends_original_image_and_checks_pinned_settings(tmp_path, monkeypatch):
    from app.services.terra_judge import DirectJudge, pin_direct_judge

    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>Test</html>")
    (tmp_path / "request.json").write_text(json.dumps({"entry": "index.html"}))
    (tmp_path / "screenshots").mkdir()
    image = b"mock-original"
    (tmp_path / "screenshots/1.png").write_bytes(image)
    sent = capture_provider(monkeypatch, {"model": MODEL, "choices": [{"message": {"content": '{"ok":true}'}}]})
    with pin_direct_judge(object_sha256(DirectJudge.configured().identity)):
        result = asyncio.run(scene_harness.invoke_json(tmp_path, "Inspect JSON", "judgment", HARNESS, 9))
        assert verify_invocation(tmp_path / result.invocation_path)["parsed"] == {"ok": True}
        body, = sent
        content = json.loads(body)["messages"][-1]["content"]
        assert content[1] == {"type": "image_url", "image_url": {
            "url": "data:image/png;base64," + base64.b64encode(image).decode()}}
        monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "32")
        with pytest.raises(JudgeUnmeasurable, match="frozen run"):
            asyncio.run(scene_harness.invoke_json(tmp_path, "Retry", "judgment", HARNESS, 9))
        assert len(sent) == 1


@pytest.mark.parametrize(("status", "provider", "headers", "kind"), [
    (200, {"model": "other"}, {}, "model_mismatch"),
    (200, {"error": KEY}, {}, "auth"),
    (401, {"error": KEY}, {}, "auth"),
    (401, {}, {"x-request-id": KEY}, "auth"),
    (302, {}, {"location": "https://redirect.invalid/v1/chat/completions"}, "service")])
def test_no_fallback_or_credential_in_failure_receipts(tmp_path, monkeypatch, status, provider, headers, kind):
    (tmp_path / "request.json").write_text("{}")
    sent = capture_provider(monkeypatch, provider, status, headers)
    with pytest.raises(JudgeUnmeasurable) as failure:
        asyncio.run(scene_harness.invoke_json(tmp_path, "Review", "review", HARNESS, 9, data_only=True))
    assert failure.value.kind == kind and len(sent) == 1
    invocation, = (tmp_path / "invocations").iterdir()
    process = verify_invocation(invocation, require_completed=False)["process"]
    assert process["status"] == "failed" and KEY not in str(failure.value)
    assert not any(KEY.encode() in path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())


@pytest.mark.parametrize(("name", "value"), [
    ("JUDGE_BASE_URL", "https://other.invalid/v1"), ("JUDGE_MAX_OUTPUT_TOKENS", "8192")])
def test_direct_settings_bound_through_resume(example, monkeypatch, name, value):
    pack, result, workspace = example
    def bind():
        return hb.bind(pack, result, None, workspace, judge_harness=HARNESS)
    work, run_id = bind()
    manifest = work / "inputs/trajectory.json"
    before = runner.prepare(manifest)
    monkeypatch.setenv("JUDGE_API_KEY", "rotated-key")
    assert bind() == (work, run_id)
    monkeypatch.setenv(name, value)
    other, other_id = bind()
    assert other_id != run_id
    with pytest.raises(ValueError, match="judge API"):
        runner.prepare(manifest)
    changed = runner.prepare(other / "inputs/trajectory.json")
    with pytest.raises(ValueError, match="judge_api"):
        runner.check_resume(before, {**before, "judge_api": changed["judge_api"]},
                            accept_evaluation_code_change=True)


def test_packaged_preflight_only_prints_nonsecret_settings(example):
    pack, result, workspace = example
    run = subprocess.run([pack / "evaluate", result, "--output-dir", workspace, "--preflight-only",
                          "--final-round-only", "--judge-harness", HARNESS], capture_output=True, text=True,
                         env={**os.environ, "BENCH_REPO": str(hb.REPO), "BENCH_PYTHON": sys.executable},
                         check=True, timeout=30)
    settings = json.loads(run.stdout.splitlines()[-1])
    work, run_id = hb.bind(pack, result, None, workspace, judge_harness=HARNESS, final_round_only=True)
    assert settings["judge_api"] == hb.read(work / "result-binding.json")["identity"]["judge_api"]
    assert not (work / f"{run_id}.json").exists() and not list(work.rglob("invocations"))
    assert KEY not in run.stdout + run.stderr


@pytest.mark.parametrize(("name", "value"), [
    ("JUDGE_API_KEY", None), ("JUDGE_BASE_URL", None), ("JUDGE_API_PROTOCOL", "anthropic"),
    ("JUDGE_BASE_URL", "https://user:secret@provider.invalid/v1"), ("JUDGE_BASE_URL", "http://remote.invalid/v1"),
    ("JUDGE_REASONING_EFFORT", "high"), ("JUDGE_MAX_OUTPUT_TOKENS", "0"), ("JUDGE_DISABLE_THINKING", "1"),
    ("JUDGE_USE_CURL", "1"), ("ARENA_JUDGE_TRANSPORT", "zcode-agent")])
def test_incompatible_environment_fails_before_binding(example, monkeypatch, name, value):
    pack, result, workspace = example
    monkeypatch.delenv(name) if value is None else monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        hb.bind(pack, result, None, workspace, judge_harness=HARNESS)
    assert not workspace.exists()


def test_arena_requires_same_settings_before_background_work(example, client, built, monkeypatch):
    from app.services import scene_evaluation
    from test_rubric_specification import specification, parent_criteria

    pack, result, workspace = example
    work, _ = hb.bind(pack, result, None, workspace, judge_harness=HARNESS)
    data = runner.prepare(work / "inputs/trajectory.json")
    artifact = specification()
    background = AsyncMock()
    monkeypatch.setattr(folder_eval_router, "_rejudge_in_background", background)
    item = {**data["rounds"][0], "rubric_specification": artifact}
    submission = runner.submission_payload(SimpleNamespace(id="test"), data, item)
    body = {**submission, **payload(built), "prompt": artifact["input"]["task_prompt"],
            "criteria": parent_criteria(artifact)}
    api = client[0]
    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://arena") as c:
            await runner.check_server_capabilities(c, data)
    asyncio.run(check())
    assert body["judge_api_sha256"] == object_sha256(data["judge_api"])
    response = api.post("/api/folder-eval", json=body)
    assert response.status_code == 200, response.text
    background.assert_awaited_once()
    task = api.get(f"/api/eval/{response.json()['id']}").json()
    assert task["progress_harness"] == task["judge_harness"] == HARNESS
    runner.check_api_task(data, task)
    task["runs"][0]["metrics"]["judge_api_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="task differs"):
        runner.check_api_task(data, task)
    assert KEY not in response.text
    background.reset_mock()
    monkeypatch.setenv("JUDGE_MAX_OUTPUT_TOKENS", "512")
    with pytest.raises(RuntimeError, match="judge API"):
        asyncio.run(check())
    assert api.post("/api/folder-eval", json=body).status_code == 400
    background.assert_not_awaited()
    evaluator = AsyncMock(side_effect=AssertionError("must not dispatch under a different budget"))
    monkeypatch.setattr(scene_evaluation, "evaluate_scenes", evaluator)
    asyncio.run(scene_evaluation.run_scene_judging(task["id"], folder_eval_router.async_session, AsyncMock()))
    evaluator.assert_not_awaited()
    stopped = api.get(f"/api/eval/{task['id']}").json()
    assert stopped["status"] == "unmeasurable" and "frozen run" in stopped["runs"][0]["error"]

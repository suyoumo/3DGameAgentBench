import asyncio
import copy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

source = Path(__file__).resolve().parents[1] / "scripts/run_folder_trajectory.py"
spec = importlib.util.spec_from_file_location("trajectory_runner", source)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

from test_rubric_decomposition import request_data, response_data, review_data


def api_schema():
    return {
        "components": {"schemas": {
            "FolderEvalRequest": {"properties": {
                "rubric_specification": {"type": "object"}, "scoring_mode": {"type": "string"},
                "checkpoint_bindings": {"type": "object"},
            }},
            "CheckpointBinding": {"properties": {"case_policies": {"type": "array"}}},
            "EvalTaskResponse": {"properties": {"rubric_specification_sha256": {"type": "string"}}},
        }},
        "paths": {},
    }


def supported_api(handle, data=None):
    async def dispatch(request):
        if request.url.path == "/openapi.json":
            assert request.method == "GET"
            return httpx.Response(200, json=api_schema())
        if request.url.path == "/api/folder-eval/evaluator":
            return httpx.Response(200, json={"evaluator_sha256": data["evaluator_sha256"]})
        response = await handle(request)
        if data and data.get("scoring_protocol") == "rubric_cp_v1" and request.url.path.startswith("/api/eval/"):
            body = response.json()
            body.setdefault("id", request.url.path.rsplit("/", 1)[-1])
            for role in ("judge_harness", "progress_harness"):
                body.setdefault(role, data[role])
            for run in body["runs"]:
                metrics = run.setdefault("metrics", {})
                metrics.setdefault("evaluator_sha256", data["evaluator_sha256"])
                metrics.setdefault("scoring", {"evaluator_sha256": data["evaluator_sha256"]})
            return httpx.Response(response.status_code, json=body)
        return response
    return dispatch


@pytest.mark.parametrize("terminal", ["completed", "unmeasurable"])
def test_runner_only_imports_judges_and_retains_ids(tmp_path, monkeypatch, terminal):
    requested = []
    async def handle(request):
        requested.append((request.method, request.url.path))
        if request.method == "POST":
            body = json.loads(request.content)
            assert body["record_video"] is True
            assert body["scoring_mode"] == "legacy"
            assert body["entries"] == ["cp1/index.html"]
            return httpx.Response(200, json={"id": "task"})
        if request.url.path == "/api/eval/task":
            return httpx.Response(200, json={"status": terminal, "runs": [{"id": "run"}]})
        return httpx.Response(200, json={"complete": True})
    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle))))
    data = {"root": str(tmp_path), "source_hashes": {}, "judge_harness": "test", "judge_timeout": 60,
            "scoring_mode": "legacy",
            "record_video": True, "rounds": [{"round": 1, "entry": "cp1/index.html", "criteria": []}]}
    path = tmp_path / "report.json"
    args = SimpleNamespace(api="http://test", id="test")
    asyncio.run(runner.execute(args, data, path))
    assert json.loads(path.read_text())["rounds"][0]["task_id"] == "task"
    assert [p for method, p in requested if method == "POST"] == ["/api/folder-eval"]
    requested.clear()
    asyncio.run(runner.execute(args, data, path))
    assert all(method == "GET" for method, _ in requested)


def test_uncertain_post_is_not_retried(tmp_path):
    args = SimpleNamespace(api="http://invalid.test", id="test")
    with pytest.raises(RuntimeError, match="Uncertain"):
        asyncio.run(runner.execute(args, {"rounds": [{"submitting": True}]}, tmp_path / "test.json"))


def checkpoint_manifest(tmp_path):
    root = tmp_path / "games"
    for checkpoint in (1, 2):
        directory = root / f"cp{checkpoint}"
        directory.mkdir(parents=True)
        (directory / "index.html").write_text("<html>game</html>", encoding="utf-8")
        (tmp_path / f"round{checkpoint}_prompt.md").write_text(f"Prepared prompt {checkpoint}", encoding="utf-8")
        (tmp_path / f"cp{checkpoint}.json").write_text(json.dumps([
            {"id": f"r{checkpoint}", "description": f"Requirement {checkpoint}", "human_score": .5}
        ]), encoding="utf-8")
    manifest = {"scoring_protocol": "rubric_cp_v1", "final_checkpoint": 2, "title": "Prepared game", "root": str(root),
                "rounds": [{"checkpoint": i, "entry": f"cp{i}/index.html",
                            "prompt_file": f"round{i}_prompt.md", "criteria_file": f"cp{i}.json"}
                           for i in (1, 2)]}
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def artifact_for(request):
    from app.services.rubric_decomposition.schema import VERSION
    return {"module": "rubric_decomposition", "version": VERSION, "status": "SPECIFICATION_ONLY",
            "harness": runner.DEFAULT_RUBRIC_HARNESS, "prompt_sha256": "a" * 64, "review_prompt_sha256": "b" * 64,
            "input": copy.deepcopy(request),
            "detailed_rubrics": {"checkpoint": request["checkpoint"], "rubrics": [
                {"criterion_id": r["id"], "original_text": r["text"], "weight": r["weight"],
                 "requirements": [], "atoms": [], "unresolved": [
                     {"source_quote": r["text"], "reason": "Needs specification clarification"}]}
                for r in request["rubrics"]]},
            "semantic_review": {"rubrics": [{"criterion_id": r["id"], "issues": []}
                                             for r in request["rubrics"]]}}


def test_checkpoint_preflight_is_offline_and_reuses_prepared_prompts(tmp_path, monkeypatch):
    path = checkpoint_manifest(tmp_path)
    def forbidden(*args, **kwargs):
        pytest.fail("preflight must not call a model or HTTP client")
    monkeypatch.setattr(runner, "decompose_rubrics", forbidden)
    monkeypatch.setattr(runner.httpx, "AsyncClient", forbidden)
    monkeypatch.setattr(runner.sys, "argv", ["run_folder_trajectory.py", str(path), "--preflight-only"])
    runner.main()
    data = runner.prepare(path)
    assert data["judge_sha256"] is data["browser_sha256"] is None
    assert data["judge_harness"] == data["progress_harness"] == data["decomposition_harness"] == runner.DEFAULT_RUBRIC_HARNESS
    assert data["rounds"][1]["prompt"] == "Prepared prompt 2"
    request = data["rounds"][1]["decomposition_request"]
    assert request["history"][0]["task_prompt"] == "Prepared prompt 1"
    assert [r["id"] for r in request["rubrics"]] == ["r2"]
    assert "human_score" not in json.dumps(data["rounds"])
    assert len(data["input_hashes"]) == 5
    assert not list(tmp_path.glob("*.specifications"))


def test_checkpoint_preflight_rejects_source_over_the_prompt_budget(tmp_path, monkeypatch, capsys):
    path = checkpoint_manifest(tmp_path)
    monkeypatch.setattr(runner, "source_prompt_chars", lambda root, entry: 950_001 if entry == "cp2/index.html" else 10)
    monkeypatch.setattr(runner.sys, "argv", ["run_folder_trajectory.py", str(path), "--preflight-only"])
    with pytest.raises(SystemExit):
        runner.main()
    output = capsys.readouterr()
    assert json.loads(output.out)["source_prompt_chars"] == {"1": 10, "2": 950_001}
    assert "prompt budget in rounds [2]" in output.err


def test_change_trajectory_requires_explicit_mode(tmp_path, monkeypatch):
    path = checkpoint_manifest(tmp_path)
    manifest = json.loads(path.read_text())
    manifest.update(scoring_protocol="change_v1", judge_harness="codex+gpt-6-astra",
                    judge_timeout=900, record_video=False)
    manifest["rounds"] = [{"entry": "cp1/index.html",
                           "introduce": [{"id": "r1", "description": "Player can move"}]}]
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="scene_harness"):
        runner.prepare(path)
    path.write_text(json.dumps({**manifest, "scoring_mode": "scene_harness"}))
    data = runner.prepare(path)
    assert runner.submission_payload(SimpleNamespace(id="fixture"), data, data["rounds"][0])["scoring_mode"] == "scene_harness"
    assert data["judge_sha256"] is None
    path.write_text(json.dumps({**manifest, "scoring_mode": "legacy"}))
    with pytest.raises(ValueError, match="scene_harness|removed|legacy"):
        runner.prepare(path)


def test_checkpoint_runner_freezes_passes_contract_and_resume_does_not_redecompose(tmp_path, monkeypatch):
    manifest_path = checkpoint_manifest(tmp_path)
    data = runner.prepare(manifest_path)
    decomp_calls, posts, gets = [], [], []
    async def decompose(request, destination, *, harness_id, timeout, max_attempts, review_mode="strict"):
        assert harness_id == runner.DEFAULT_RUBRIC_HARNESS
        assert max_attempts == 3
        decomp_calls.append(request["checkpoint"])
        destination.mkdir(parents=True)
        artifact = artifact_for(request)
        (destination / "detailed_rubrics.json").write_text(json.dumps(artifact), encoding="utf-8")
        return artifact
    async def handle(request):
        if request.method == "POST":
            payload = json.loads(request.content)
            posts.append(payload)
            cp = payload["rubric_specification"]["input"]["checkpoint"]
            assert payload["scene_harness"] is True
            assert payload["evaluator_sha256"] == data["evaluator_sha256"]
            assert payload["judge_harness"] == payload["progress_harness"] == runner.DEFAULT_RUBRIC_HARNESS
            assert payload["prompt"] == f"Prepared prompt {cp}"
            assert [r["id"] for r in payload["criteria"]] == [f"r{cp}"]
            assert payload["rubric_specification"] == artifact_for(data["rounds"][cp - 1]["decomposition_request"])
            return httpx.Response(200, json={"id": f"task{cp}"})
        cp = int(request.url.path[-1])
        gets.append(request.url.path)
        return httpx.Response(200, json={"status": "completed",
            "rubric_specification_sha256": data["rounds"][cp - 1]["rubric_specification_sha256"], "runs": [
            {"id": f"run{cp}", "status": "completed", "score": 1, "judge_results": [
                {"criterion_id": f"r{cp}", "passed": True, "evidence_type": "scene_harness"}]}]})
    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle, data))))
    monkeypatch.setattr(runner, "decompose_rubrics", decompose)
    path = tmp_path / "report.json"
    args = SimpleNamespace(api="http://test", id="test")
    asyncio.run(runner.execute(args, data, path))
    assert sorted(decomp_calls) == [1, 2] and len(posts) == 2
    assert data["summary"]["trajectory"] == data["summary"]["final"] == 1
    assert "evaluation_scope" not in data and "evaluation_scope" not in data["summary"]
    restored = json.loads(path.read_text(encoding="utf-8"))
    runner.check_resume(restored, runner.prepare(manifest_path))
    asyncio.run(runner.execute(args, restored, path))
    assert sorted(decomp_calls) == [1, 2] and len(posts) == 2
    assert sorted(gets) == ["/api/eval/task1", "/api/eval/task1", "/api/eval/task2", "/api/eval/task2"]


@pytest.mark.parametrize("judged", [True, False])
def test_final_checkpoint_scope_scores_only_the_final_round_without_trajectory(tmp_path, monkeypatch, judged):
    manifest_path = checkpoint_manifest(tmp_path)
    manifest = json.loads(manifest_path.read_text())
    full = runner.prepare(manifest_path)
    manifest_path.write_text(json.dumps({**manifest, "evaluation_scope": "final_checkpoint"}))
    data = runner.prepare(manifest_path)
    assert [item["checkpoint"] for item in data["rounds"]] == [2]
    # Earlier rounds remain history, so the final checkpoint's frozen inputs are those of a full run.
    assert data["rounds"][0]["decomposition_request"] == full["rounds"][1]["decomposition_request"]
    unscoped = {key: value for key, value in data.items() if key != "evaluation_scope"}
    with pytest.raises(ValueError, match="evaluation_scope"):
        runner.check_resume(unscoped, data)
    with pytest.raises(ValueError, match="Resume fingerprint mismatch"):
        runner.check_resume(full, data)
    posts = []

    async def decompose(request, destination, **kwargs):
        destination.mkdir(parents=True)
        artifact = artifact_for(request)
        (destination / "detailed_rubrics.json").write_text(json.dumps(artifact), encoding="utf-8")
        return artifact

    async def handle(request):
        if request.method == "POST":
            posts.append(json.loads(request.content)["rubric_specification"]["input"]["checkpoint"])
            return httpx.Response(200, json={"id": "task2"})
        row = ({"criterion_id": "r2", "passed": True, "evidence_type": "scene_harness"} if judged else
               {"criterion_id": "r2", "evidence_type": "not_evaluated"})
        return httpx.Response(200, json={"status": "completed",
            "rubric_specification_sha256": data["rounds"][0]["rubric_specification_sha256"], "runs": [
            {"id": "run2", "status": "completed", "score": 1 if judged else None, "judge_results": [row]}]})

    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient",
                        lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle, data))))
    monkeypatch.setattr(runner, "decompose_rubrics", decompose)
    path = tmp_path / "report.json"
    asyncio.run(runner.execute(SimpleNamespace(api="http://test", id="test"), data, path))
    summary = json.loads(path.read_text(encoding="utf-8"))["summary"]
    assert posts == [2]
    assert (summary["evaluation_scope"], summary["evaluated_checkpoints"]) == ("final_checkpoint", [2])
    assert [row["checkpoint"] for row in summary["rounds"]] == [2]
    assert summary["trajectory"] is None and summary["trajectory_scores"] is None
    assert summary["complete"] is judged
    assert summary["final"] == summary["final_scores"]["combined"]["score"] == (1 if judged else None)
    assert summary["missing_checkpoints"] == ([] if judged else [2])
    runner.check_resume(json.loads(path.read_text(encoding="utf-8")), runner.prepare(manifest_path))
    for invalid in ({"evaluation_scope": "all"}, {"evaluation_scope": "final_checkpoint", "final_checkpoint": 3}):
        manifest_path.write_text(json.dumps({**manifest, **invalid}))
        with pytest.raises(ValueError, match="evaluation_scope"):
            runner.prepare(manifest_path)


def test_resume_recovers_published_specification_before_report_save(tmp_path, monkeypatch):
    data = runner.prepare(checkpoint_manifest(tmp_path))
    item = data["rounds"][0]
    artifact = artifact_for(item["decomposition_request"])
    destination = tmp_path / "report.specifications/cp1/attempt-001"
    destination.mkdir(parents=True)
    (destination / "detailed_rubrics.json").write_text(json.dumps(artifact), encoding="utf-8")
    def forbidden(*args, **kwargs):
        pytest.fail("published specification must be reused")
    monkeypatch.setattr(runner, "decompose_rubrics", forbidden)
    assert asyncio.run(runner.freeze_specification(item, data, tmp_path / "report.json")) == artifact
    assert item["rubric_specification_sha256"] == runner.specification_hash(artifact)


def test_external_frozen_specification_reused_across_model_manifests(tmp_path):
    path = checkpoint_manifest(tmp_path)
    first = runner.prepare(path)
    artifact = artifact_for(first["rounds"][0]["decomposition_request"])
    frozen_path = tmp_path / "frozen-cp1.json"
    frozen_path.write_text(json.dumps(artifact), encoding="utf-8")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["rounds"][0]["rubric_specification_file"] = frozen_path.name
    path.write_text(json.dumps(manifest), encoding="utf-8")
    prepared = runner.prepare(path)
    assert prepared["rounds"][0]["rubric_specification"] == artifact
    assert str(frozen_path) in prepared["input_hashes"]
    artifact["input"]["history"] = [{"checkpoint": 1, "task_prompt": "Invalid", "rubrics": []}]
    frozen_path.write_text(json.dumps(artifact), encoding="utf-8")
    with pytest.raises(ValueError):
        runner.prepare(path)


@pytest.mark.parametrize("changed", ["input_hashes", "source_hashes", "evaluation_code_hashes"])
def test_resume_rejects_changed_input_game_or_evaluator(tmp_path, changed):
    data = runner.prepare(checkpoint_manifest(tmp_path))
    old = copy.deepcopy(data)
    old[changed]["changed"] = "different"
    with pytest.raises(ValueError, match=changed):
        runner.check_resume(old, data)


def test_resume_rejects_mutated_frozen_specification(tmp_path):
    data = runner.prepare(checkpoint_manifest(tmp_path))
    item = data["rounds"][0]
    artifact = artifact_for(item["decomposition_request"])
    item.update(rubric_specification=artifact, rubric_specification_sha256=runner.specification_hash(artifact))
    artifact["attempt"] = 100
    with pytest.raises(ValueError, match="fingerprint changed"):
        asyncio.run(runner.freeze_specification(item, data, tmp_path / "report.json"))


def test_resume_rejects_edited_checkpoint_and_missing_submitted_specification(tmp_path):
    prepared = runner.prepare(checkpoint_manifest(tmp_path))
    changed = copy.deepcopy(prepared)
    changed["rounds"][0]["entry"] = "cp2/index.html"
    with pytest.raises(ValueError, match="checkpoint inputs"):
        runner.check_resume(changed, prepared)
    prepared["rounds"][0]["task_id"] = "already-submitted"
    with pytest.raises(ValueError, match="no frozen specification"):
        asyncio.run(runner.freeze_specification(prepared["rounds"][0], prepared, tmp_path / "report.json"))


@pytest.mark.parametrize("status, score", [("unmeasurable", None), ("completed", None)])
def test_unmeasurable_and_all_unknown_stop_polling_without_game_failure(tmp_path, monkeypatch, status, score):
    data = runner.prepare(checkpoint_manifest(tmp_path))
    data["rounds"] = data["rounds"][:1]
    item = data["rounds"][0]
    artifact = artifact_for(item["decomposition_request"])
    item.update(rubric_specification=artifact, rubric_specification_sha256=runner.specification_hash(artifact),
                task_id="task1")
    async def handle(request):
        assert request.method == "GET"
        return httpx.Response(200, json={"status": status,
            "rubric_specification_sha256": item["rubric_specification_sha256"], "runs": [
            {"id": "run1", "status": status, "score": score, "judge_results": [
                {"criterion_id": "r1", "passed": False, "evidence_type": "undiscover"}]}]})
    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle, data))))
    asyncio.run(runner.execute(SimpleNamespace(api="http://test", id="test"), data, tmp_path / "report.json"))
    assert data["summary"]["finished"] and not data["summary"]["complete"]
    assert data["summary"]["trajectory"] is None
    assert data["summary"]["rounds"][0]["counts"]["failed"] == 0


def test_polling_timeout_preserves_task_for_resume(tmp_path, monkeypatch):
    data = runner.prepare(checkpoint_manifest(tmp_path))
    data["rounds"] = data["rounds"][:1]
    data["task_timeout"] = 0
    item = data["rounds"][0]
    artifact = artifact_for(item["decomposition_request"])
    item.update(rubric_specification=artifact, rubric_specification_sha256=runner.specification_hash(artifact),
                task_id="task1")
    async def handle(request):
        assert request.method == "GET"
        return httpx.Response(200, json={"status": "judging",
            "rubric_specification_sha256": item["rubric_specification_sha256"], "runs": [{"id": "run1"}]})
    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle, data))))
    path = tmp_path / "report.json"
    with pytest.raises(TimeoutError, match="saved task ID"):
        asyncio.run(runner.execute(SimpleNamespace(api="http://test", id="test"), data, path))
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["rounds"][0]["task_id"] == "task1"
    assert "summary" not in saved


def test_resume_rejects_changed_atomic_evaluator_fingerprint(tmp_path, monkeypatch):
    path = checkpoint_manifest(tmp_path)
    original = runner.prepare(path)
    atomic_path = "app/services/atomic_scene.py"
    assert original["evaluation_code_hashes"][atomic_path] == runner.digest(runner.REPOSITORY / atomic_path)
    original_digest = runner.digest
    monkeypatch.setattr(runner, "digest", lambda p: "f" * 64 if p == runner.REPOSITORY / atomic_path else original_digest(p))
    changed = runner.prepare(path)
    with pytest.raises(ValueError, match="evaluation_code_hashes"):
        runner.check_resume(original, changed)


@pytest.mark.parametrize("change", ["modify", "add", "remove"])
def test_changed_game_sources_fail_report_and_resume(tmp_path, monkeypatch, change):
    manifest_path = checkpoint_manifest(tmp_path)
    data = runner.prepare(manifest_path)
    for item in data["rounds"]:
        artifact = artifact_for(item["decomposition_request"])
        item.update(rubric_specification=artifact, rubric_specification_sha256=runner.specification_hash(artifact),
                    task_id=f"task{item['checkpoint']}", task_status="completed")
    async def handle(request):
        assert request.method == "GET"
        cp = int(request.url.path[-1])
        if cp == 1:
            root = Path(data["root"])
            if change == "modify":
                (root / "cp1/index.html").write_text("Changed game", encoding="utf-8")
            elif change == "add":
                (root / "new.js").write_text("new game code", encoding="utf-8")
            else:
                # Keep the HTML entry present so offline preflight reaches the hash comparison.
                (root / "asset.js").unlink()
        return httpx.Response(200, json={"status": "completed",
            "rubric_specification_sha256": data["rounds"][cp - 1]["rubric_specification_sha256"], "runs": [
                {"id": f"run{cp}", "status": "completed", "score": 1, "judge_results": [
                    {"criterion_id": f"r{cp}", "passed": True, "evidence_type": "scene_harness"}]}]})
    if change == "remove":
        asset = Path(data["root"]) / "asset.js"
        asset.write_text("original asset", encoding="utf-8")
        data["source_hashes"]["asset.js"] = runner.digest(asset)
    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle, data))))
    path = tmp_path / "report.json"
    with pytest.raises(RuntimeError, match="sources changed"):
        asyncio.run(runner.execute(SimpleNamespace(api="http://test", id="test"), data, path))
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert not saved["source_unchanged"] and not saved["summary"]["complete"]
    assert saved["summary"]["trajectory"] is None
    assert saved["summary"]["integrity_error"] == "source_changed"
    with pytest.raises(ValueError, match="source_hashes"):
        runner.check_resume(saved, runner.prepare(manifest_path))


def test_resume_refreshes_repaired_terminal_task_without_reposting(tmp_path, monkeypatch):
    data = runner.prepare(checkpoint_manifest(tmp_path))
    data["rounds"] = data["rounds"][:1]
    item = data["rounds"][0]
    artifact = artifact_for(item["decomposition_request"])
    item.update(rubric_specification=artifact, rubric_specification_sha256=runner.specification_hash(artifact),
                task_id="task1", task_status="unmeasurable", run={"id": "run1", "status": "unmeasurable", "score": None})
    requests = []
    async def handle(request):
        requests.append(request.method)
        return httpx.Response(200, json={"status": "completed",
            "rubric_specification_sha256": item["rubric_specification_sha256"], "runs": [
                {"id": "run1", "status": "completed", "score": 1, "judge_results": [
                    {"criterion_id": "r1", "passed": True, "evidence_type": "scene_harness"}]}]})
    def forbidden(*args, **kwargs):
        pytest.fail("resume must reuse the frozen specification")
    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle, data))))
    monkeypatch.setattr(runner, "decompose_rubrics", forbidden)
    asyncio.run(runner.execute(SimpleNamespace(api="http://test", id="test"), data, tmp_path / "report.json"))
    assert requests == ["GET"] and item["task_status"] == "completed"
    assert data["summary"]["rounds"][0]["score"] == 1
    assert data["summary"]["trajectory"] is None and data["summary"]["final"] is None


@pytest.mark.parametrize("server_fingerprint", [None, "wrong-fingerprint"])
def test_resume_rejects_task_with_different_specification(tmp_path, monkeypatch, server_fingerprint):
    data = runner.prepare(checkpoint_manifest(tmp_path))
    data["rounds"] = data["rounds"][:1]
    item = data["rounds"][0]
    artifact = artifact_for(item["decomposition_request"])
    item.update(rubric_specification=artifact, rubric_specification_sha256=runner.specification_hash(artifact),
                task_id="wrong-task", task_status="completed")
    async def handle(request):
        assert request.method == "GET"
        return httpx.Response(200, json={"status": "completed", "runs": [{"id": "run1"}],
                                         "rubric_specification_sha256": server_fingerprint})
    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle, data))))
    with pytest.raises(ValueError, match="Server specification fingerprint"):
        asyncio.run(runner.execute(SimpleNamespace(api="http://test", id="test"), data, tmp_path / "report.json"))


@pytest.mark.parametrize("unsupported", ["request", "response", "missing", "http_error"])
def test_old_server_rejected_before_decomposition_or_submission(tmp_path, monkeypatch, unsupported):
    data = runner.prepare(checkpoint_manifest(tmp_path))
    schema = api_schema()
    if unsupported in {"request", "response"}:
        name = "FolderEvalRequest" if unsupported == "request" else "EvalTaskResponse"
        schema["components"]["schemas"][name]["properties"] = {}
    elif unsupported == "missing":
        schema = {}
    requests = []
    async def handle(request):
        requests.append((request.method, request.url.path))
        assert request.method == "GET" and request.url.path == "/openapi.json"
        return httpx.Response(404 if unsupported == "http_error" else 200, json=schema)
    def forbidden(*args, **kwargs):
        pytest.fail("An unsupported server must be rejected before any model invocation")
    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(handle)))
    monkeypatch.setattr(runner, "decompose_rubrics", forbidden)
    with pytest.raises(RuntimeError, match="重启更新后的评测服务"):
        asyncio.run(runner.execute(SimpleNamespace(api="http://test", id="test"), data, tmp_path / "report.json"))
    assert requests == [("GET", "/openapi.json")]
    assert not list(tmp_path.glob("*.specifications"))


@pytest.mark.parametrize(("status", "body"), [
    (404, {"detail": "Not Found"}), (200, {"evaluator_sha256": "0" * 64}),
    (409, {"detail": "Arena evaluator files changed since startup"}),
])
def test_matching_openapi_without_matching_evaluator_stops_before_model_calls(
        tmp_path, monkeypatch, status, body):
    data = runner.prepare(checkpoint_manifest(tmp_path))

    async def dispatch(request):
        assert request.method == "GET"
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json=api_schema())
        assert request.url.path == "/api/folder-eval/evaluator"
        return httpx.Response(status, json=body)

    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient",
                        lambda **kw: client(**kw, transport=httpx.MockTransport(dispatch)))
    monkeypatch.setattr(runner, "decompose_rubrics", lambda *a, **kw: pytest.fail("model called"))
    with pytest.raises(ValueError, match="does not attest"):
        asyncio.run(runner.execute(SimpleNamespace(api="http://test", id="test"), data, tmp_path / "report.json"))
    assert not list(tmp_path.glob("*.specifications"))


def test_resume_code_override_cannot_accept_another_evaluator(tmp_path):
    data = runner.prepare(checkpoint_manifest(tmp_path))
    for old in (None, "0" * 64):
        with pytest.raises(ValueError, match="evaluator_sha256"):
            runner.check_resume({**data, "evaluator_sha256": old}, data, accept_evaluation_code_change=True)


@pytest.mark.parametrize("concurrency", [1, 4])
def test_checkpoint_concurrency_is_prepared_and_fingerprinted(tmp_path, concurrency):
    path = checkpoint_manifest(tmp_path)
    prepared = runner.prepare(path)
    assert prepared["checkpoint_concurrency"] == 2
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["checkpoint_concurrency"] = concurrency
    path.write_text(json.dumps(manifest), encoding="utf-8")
    updated = runner.prepare(path)
    assert updated["checkpoint_concurrency"] == concurrency
    old = copy.deepcopy(updated)
    old["checkpoint_concurrency"] = 2
    with pytest.raises(ValueError, match="checkpoint_concurrency"):
        runner.check_resume(old, updated)


@pytest.mark.parametrize("concurrency", [0, -1, 5, True, 1.0, "1"])
def test_invalid_checkpoint_concurrency_rejected(tmp_path, concurrency):
    path = checkpoint_manifest(tmp_path)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["checkpoint_concurrency"] = concurrency
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="checkpoint_concurrency"):
        runner.prepare(path)


def freeze_test_inputs(data):
    for item in data["rounds"]:
        artifact = artifact_for(item["decomposition_request"])
        item.update(rubric_specification=artifact, rubric_specification_sha256=runner.specification_hash(artifact))


def completed_task(data, checkpoint):
    return {"status": "completed",
            "rubric_specification_sha256": data["rounds"][checkpoint - 1]["rubric_specification_sha256"],
            "runs": [{"id": f"run{checkpoint}", "status": "completed", "score": 1, "judge_results": [
                {"criterion_id": f"r{checkpoint}", "passed": True, "evidence_type": "scene_harness"}]}]}


@pytest.fixture
def portable_run(tmp_path, monkeypatch):
    manifest = checkpoint_manifest(tmp_path)
    manifest.write_text(json.dumps({**json.loads(manifest.read_text()), "evaluation_scope": "final_checkpoint"}))
    data = runner.prepare(manifest)
    freeze_test_inputs(data)
    args = SimpleNamespace(api="http://test", id="portable", allow_arena_version_difference=True)
    path = tmp_path / f"{args.id}.json"
    schema = api_schema()
    schema["components"]["schemas"]["FolderEvalRequest"]["properties"]["evaluator_sha256"] = {}
    schema["paths"]["/api/folder-eval/bound"] = {"post": {}}
    arena = SimpleNamespace(sha="0" * 64, requests=[], schema=schema, attestation=None, task=None)
    client = httpx.AsyncClient

    async def handle(request):
        arena.requests.append((request.method, request.url.path))
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json=arena.schema)
        if request.url.path == "/api/folder-eval/evaluator":
            if arena.attestation:
                return arena.attestation()
            return httpx.Response(200, json={"evaluator_sha256": arena.sha})
        if request.url.path == "/api/folder-eval/judge-api":
            return httpx.Response(200, json={"different": "judge settings"})
        item = data["rounds"][0]
        body = {"id": "task", "status": "queued", "judge_harness": data["judge_harness"],
                "progress_harness": data["progress_harness"],
                "rubric_specification_sha256": item["rubric_specification_sha256"],
                "runs": [{"id": "run", "metrics": {"evaluator_sha256": arena.sha}}]}
        if request.method == "POST":
            assert request.url.path == "/api/folder-eval/bound"
            assert json.loads(path.read_text())["arena_binding"]["evaluator_sha256"] == arena.sha
            payload = json.loads(request.content)
            assert payload["evaluator_sha256"] == arena.sha
            assert payload["rubric_specification"] == item["rubric_specification"]
        else:
            assert request.url.path == "/api/eval/task"
            body.update(status="completed")
            body["runs"][0].update(status="completed", score=1, judge_results=[
                {"criterion_id": "r2", "passed": True, "evidence_type": "scene_harness"}])
            body["runs"][0]["metrics"]["scoring"] = {"evaluator_sha256": arena.sha}
        if arena.task:
            arena.task(request.method, body)
        return httpx.Response(200, json=body)

    monkeypatch.setattr(runner.httpx, "AsyncClient",
                        lambda **kw: client(**kw, transport=httpx.MockTransport(handle)))
    monkeypatch.setattr(runner, "decompose_rubrics", lambda *a, **kw: pytest.fail("model called"))

    def execute(report=None):
        asyncio.run(runner.execute(args, data if report is None else report, path))

    return manifest, data, args, path, arena, execute


@pytest.mark.parametrize("versions_match", [False, True])
def test_portability_records_both_versions_and_resumes_without_reposting(
        portable_run, monkeypatch, capsys, versions_match):
    manifest, data, args, path, arena, execute = portable_run
    if versions_match:
        arena.sha = data["evaluator_sha256"]

    def first_poll(method, body):
        if method == "GET" and arena.requests.count(("GET", "/api/eval/task")) == 1:
            body["status"] = "judging"
            body["runs"][0]["score"] = None

    async def no_wait(delay):
        pass

    arena.task = first_poll
    monkeypatch.setattr(runner.asyncio, "sleep", no_wait)
    execute()
    saved = json.loads(path.read_text())
    assert saved["evaluator_sha256"] == data["evaluator_sha256"]
    assert saved["arena_binding"] == {"evaluator_sha256": arena.sha, "version_mismatch": not versions_match,
                                      "api_sha256": runner.object_sha256("http://test")}
    assert saved["summary"]["complete"] and saved["summary"]["final"] == 1
    assert saved["rounds"][0]["run"]["metrics"]["scoring"]["evaluator_sha256"] == arena.sha
    assert arena.requests == [
        ("GET", "/openapi.json"), ("GET", "/api/folder-eval/evaluator"), ("POST", "/api/folder-eval/bound"),
        ("GET", "/api/eval/task"), ("GET", "/api/eval/task"),
        ("GET", "/api/folder-eval/evaluator"), ("GET", "/api/folder-eval/evaluator"),
    ]
    assert capsys.readouterr().err.count("Warning: Arena evaluator") == int(not versions_match)
    runner.check_resume(saved, runner.prepare(manifest))
    execute(saved)
    assert [method for method, _ in arena.requests].count("POST") == 1
    args.allow_arena_version_difference = False
    with pytest.raises(ValueError, match="requires --allow-arena-version-difference"):
        execute(saved)


def test_portability_flag_is_explicit_and_resume_keeps_input_hashes(portable_run, monkeypatch, capsys):
    manifest, _, args, _, arena, _ = portable_run
    argv = ["run_folder_trajectory.py", str(manifest), "--id", args.id, "--api", args.api,
            "--report-dir", str(manifest.parent)]
    monkeypatch.setattr(runner.sys, "argv", argv)

    async def freeze(item, data, path):
        freeze_test_inputs(data)

    monkeypatch.setattr(runner, "freeze_specification", freeze)
    with pytest.raises(ValueError, match="does not attest"):
        runner.main()
    argv.extend(["--resume", "--allow-arena-version-difference"])
    runner.main()
    assert arena.requests.count(("POST", "/api/folder-eval/bound")) == 1

    (manifest.parent / "round2_prompt.md").write_text("changed prompt")
    arena.requests.clear()
    with pytest.raises(SystemExit):
        runner.main()
    assert "Resume fingerprint mismatch: input_hashes" in capsys.readouterr().err
    assert not arena.requests


@pytest.mark.parametrize("status, body", [
    (404, {}), (409, {"evaluator_sha256": "0" * 64}), (200, {}),
    (200, {"evaluator_sha256": "not-a-hash"}), (200, {"evaluator_sha256": "Z" * 64}),
    (200, {"evaluator_sha256": "0" * 64, "extra": True}),
])
def test_portability_still_requires_valid_attestation(portable_run, status, body):
    _, _, _, path, arena, execute = portable_run
    arena.attestation = lambda: httpx.Response(status, json=body)
    with pytest.raises(ValueError, match="does not attest"):
        execute()
    assert not path.exists()
    assert arena.requests == [("GET", "/openapi.json"), ("GET", "/api/folder-eval/evaluator")]


@pytest.mark.parametrize("guard", ["bound_endpoint", "local_identity", "judge_override", "judge_api"])
def test_portability_keeps_capability_and_local_guards(portable_run, monkeypatch, guard):
    _, data, _, path, arena, execute = portable_run
    if guard == "bound_endpoint":
        arena.schema["paths"].clear()
    elif guard == "local_identity":
        data["evaluator_sha256"] = arena.sha
    elif guard == "judge_override":
        monkeypatch.setenv("ARENA_JUDGE_TRANSPORT", "zcode-agent")
    else:
        data.update(judge_harness=runner.terra_judge.HARNESS, judge_api={"expected": "settings"})
        arena.schema["components"]["schemas"]["FolderEvalRequest"]["properties"]["judge_api_sha256"] = {}
    with pytest.raises((RuntimeError, ValueError), match={
        "bound_endpoint": "重启更新后的评测服务", "local_identity": "Evaluator code mismatch",
        "judge_override": "zcode-agent", "judge_api": "judge API settings unavailable or different",
    }[guard]):
        execute()
    assert not path.exists()
    assert all(method == "GET" for method, _ in arena.requests)


@pytest.mark.parametrize("change", ["endpoint", "version", "capability", "terminal_attestation", "final_attestation"])
def test_portability_preserves_accepted_report_when_arena_changes(portable_run, change):
    _, _, args, path, arena, execute = portable_run
    execute()
    original = path.read_bytes()
    arena.requests.clear()
    if change == "endpoint":
        args.api = "http://another-arena"
    elif change == "version":
        arena.sha = "1" * 64
    elif change == "capability":
        arena.schema["paths"].clear()
    else:
        def attest():
            count = arena.requests.count(("GET", "/api/folder-eval/evaluator"))
            changed = count >= (2 if change == "terminal_attestation" else 3)
            return httpx.Response(200, json={"evaluator_sha256": "1" * 64 if changed else arena.sha})
        arena.attestation = attest
        arena.task = lambda method, body: body["runs"][0].update(score=0)
    with pytest.raises((ValueError, RuntimeError), match="saved Arena binding|does not attest|重启更新后的评测服务"):
        execute(json.loads(original))
    assert path.read_bytes() == original
    assert all(method == "GET" for method, _ in arena.requests)
    if change == "endpoint":
        assert not arena.requests


@pytest.mark.parametrize("where", ["POST", "GET"])
@pytest.mark.parametrize("field, error", [
    ("evaluator", "frozen evaluator fingerprint"), ("specification", "Server specification fingerprint"),
    ("role", "frozen evaluator fingerprint"), ("receipt", "publication receipt"),
])
def test_portability_checks_bound_task_responses(portable_run, where, field, error):
    _, data, _, path, arena, execute = portable_run

    def alter(method, body):
        if method != where:
            return
        if field == "evaluator":
            body["runs"][0]["metrics"]["evaluator_sha256"] = data["evaluator_sha256"]
        elif field == "specification":
            body["rubric_specification_sha256"] = "changed"
        elif field == "role":
            body["progress_harness"] = "different-role"
        else:
            body["status"] = "completed"
            body["runs"][0]["metrics"].pop("scoring", None)

    arena.task = alter
    with pytest.raises(ValueError, match=error):
        execute()
    saved = json.loads(path.read_text())
    assert "summary" not in saved
    assert saved["rounds"][0]["task_id"] == "task"
    assert not saved["rounds"][0]["submitting"]


@pytest.mark.parametrize("concurrency", [1, 2])
def test_checkpoint_execution_obeys_concurrency(tmp_path, monkeypatch, concurrency):
    data = runner.prepare(checkpoint_manifest(tmp_path))
    data["checkpoint_concurrency"] = concurrency
    freeze_test_inputs(data)
    active, maximum = 0, 0
    async def handle(request):
        nonlocal active, maximum
        if request.method == "POST":
            cp = json.loads(request.content)["rubric_specification"]["input"]["checkpoint"]
            return httpx.Response(200, json={"id": f"task{cp}"})
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(0)
        active -= 1
        return httpx.Response(200, json=completed_task(data, int(request.url.path[-1])))
    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle, data))))
    asyncio.run(runner.execute(SimpleNamespace(api="http://test", id="test"), data, tmp_path / "report.json"))
    assert maximum == concurrency


@pytest.mark.parametrize("error_type", [httpx.RemoteProtocolError, httpx.ReadTimeout, httpx.ConnectError])
@pytest.mark.parametrize("recovers", [True, False])
def test_transient_polling_transport_retry_is_bounded_and_keeps_task(tmp_path, monkeypatch, error_type, recovers):
    data = runner.prepare(checkpoint_manifest(tmp_path))
    data["rounds"] = data["rounds"][:1]
    freeze_test_inputs(data)
    posts, gets, delays = [], [], []
    async def handle(request):
        if request.method == "POST":
            posts.append(request.url.path)
            return httpx.Response(200, json={"id": "task1"})
        gets.append(request.url.path)
        if not recovers or len(gets) < 3:
            raise error_type("temporary connection failure", request=request)
        return httpx.Response(200, json=completed_task(data, 1))
    async def fake_sleep(delay):
        delays.append(delay)
    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle, data))))
    monkeypatch.setattr(runner.asyncio, "sleep", fake_sleep)
    path = tmp_path / "report.json"
    operation = runner.execute(SimpleNamespace(api="http://test", id="test"), data, path)
    if recovers:
        asyncio.run(operation)
        assert data["summary"]["rounds"][0]["score"] == 1
        assert not data["summary"]["complete"] and data["summary"]["final"] is None
        assert "polling_error" not in data["rounds"][0]
    else:
        with pytest.raises(error_type):
            asyncio.run(operation)
        assert "after 3 attempts" in data["rounds"][0]["polling_error"]
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["rounds"][0]["task_id"] == "task1"
    assert posts == ["/api/folder-eval/bound"] and gets == ["/api/eval/task1"] * 3
    assert delays == [2, 4]


def test_uncertain_post_transport_failure_is_not_retried(tmp_path, monkeypatch):
    data = runner.prepare(checkpoint_manifest(tmp_path))
    data["rounds"] = data["rounds"][:1]
    freeze_test_inputs(data)
    posts = []
    async def handle(request):
        assert request.method == "POST"
        posts.append(request.url.path)
        raise httpx.RemoteProtocolError("response connection lost", request=request)
    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle, data))))
    path = tmp_path / "report.json"
    args = SimpleNamespace(api="http://test", id="test")
    with pytest.raises(httpx.RemoteProtocolError):
        asyncio.run(runner.execute(args, data, path))
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["rounds"][0]["submitting"] is True
    assert "task_id" not in saved["rounds"][0]
    with pytest.raises(RuntimeError, match="Uncertain prior POST"):
        asyncio.run(runner.execute(args, saved, path))
    assert posts == ["/api/folder-eval/bound"]


def test_definite_evaluator_rejection_can_resume_after_restart(tmp_path, monkeypatch):
    data = runner.prepare(checkpoint_manifest(tmp_path))
    data["rounds"] = data["rounds"][:1]
    freeze_test_inputs(data)
    posts = []

    async def handle(request):
        if request.method == "POST":
            assert request.url.path == "/api/folder-eval/bound"
            posts.append(request)
            if len(posts) == 1:
                return httpx.Response(409, json={"detail": {
                    "code": "evaluator_mismatch", "message": "Arena needs restarting"}})
            return httpx.Response(200, json={"id": "task1"})
        return httpx.Response(200, json=completed_task(data, 1))

    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient",
                        lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle, data))))
    path = tmp_path / "report.json"
    args = SimpleNamespace(api="http://test", id="test")
    with pytest.raises(ValueError, match="needs restarting"):
        asyncio.run(runner.execute(args, data, path))
    saved = json.loads(path.read_text())
    assert not saved["rounds"][0]["submitting"] and "task_id" not in saved["rounds"][0]
    asyncio.run(runner.execute(args, saved, path))
    assert len(posts) == 2 and saved["rounds"][0]["task_id"] == "task1"


def test_failed_decomposition_does_not_stop_later_checkpoint_and_resume_retries(tmp_path, monkeypatch):
    manifest = checkpoint_manifest(tmp_path)
    data = runner.prepare(manifest)
    data["checkpoint_concurrency"] = 1
    calls, posts = [], []
    async def decompose(request, destination, **kwargs):
        cp = request["checkpoint"]
        calls.append(cp)
        destination.mkdir(parents=True)
        if cp == 1 and calls.count(1) == 1:
            raise runner.InvalidDecomposition("2 invalid attempts: TimeoutError")
        artifact = artifact_for(request)
        (destination / "detailed_rubrics.json").write_text(json.dumps(artifact), encoding="utf-8")
        return artifact
    async def handle(request):
        if request.method == "POST":
            cp = json.loads(request.content)["rubric_specification"]["input"]["checkpoint"]
            posts.append(cp)
            return httpx.Response(200, json={"id": f"task{cp}"})
        return httpx.Response(200, json=completed_task(data, int(request.url.path[-1])))
    client = httpx.AsyncClient
    monkeypatch.setattr(runner, "decompose_rubrics", decompose)
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle, data))))
    path = tmp_path / "report.json"
    args = SimpleNamespace(api="http://test", id="test")
    asyncio.run(runner.execute(args, data, path))
    assert calls == [1, 2] and posts == [2]
    failed = json.loads(path.read_text(encoding="utf-8"))["rounds"][0]
    assert failed["task_status"] == "unmeasurable" and "TimeoutError" in failed["specification_error"]
    assert not failed.get("task_id")
    assert not data["summary"]["complete"] and data["summary"]["trajectory"] is None
    asyncio.run(runner.execute(args, data, path))
    assert calls == [1, 2, 1] and posts == [2, 1]
    assert "specification_error" not in data["rounds"][0]
    assert data["rounds"][0]["task_id"] == "task1"
    assert data["summary"]["complete"]


def code_changed_report(tmp_path):
    prepared = runner.prepare(checkpoint_manifest(tmp_path))
    previous = copy.deepcopy(prepared)
    previous["runner_sha256"] = "old-runner"
    previous["evaluation_code_hashes"]["app/services/scene_harness.py"] = "old-scene-code"
    return previous, prepared


def test_explicit_code_change_acceptance_records_full_history(tmp_path):
    previous, prepared = code_changed_report(tmp_path)
    previous["rounds"][0]["run"] = {"status": "completed", "score": None, "imported": True}
    before = copy.deepcopy(previous)
    with pytest.raises(ValueError, match="runner_sha256"):
        runner.check_resume(previous, prepared)
    revision = runner.check_resume(previous, prepared, accept_evaluation_code_change=True)
    assert previous == before
    runner.apply_evaluation_code_revision(previous, revision)
    entry = previous["evaluation_code_revisions"][0]
    assert entry["old"] == {key: before[key] for key in runner.EVALUATION_CODE_KEYS}
    assert entry["new"] == {key: prepared[key] for key in runner.EVALUATION_CODE_KEYS}
    assert runner.datetime.fromisoformat(entry["accepted_at_utc"]).utcoffset().total_seconds() == 0
    assert runner.check_resume(previous, prepared) is None
    assert runner.check_resume(previous, prepared, accept_evaluation_code_change=True) is None


@pytest.mark.parametrize("field", ["input_hashes", "source_hashes", "judge_harness", "judge_timeout",
                                   "progress_harness", "decomposition_harness", "task_timeout",
                                   "record_video", "checkpoint_concurrency", "root", "scoring_protocol"])
def test_code_change_acceptance_cannot_override_inputs_or_protocol(tmp_path, field):
    previous, prepared = code_changed_report(tmp_path)
    previous[field] = {"wrong": "fingerprint"} if isinstance(previous[field], dict) else "changed"
    with pytest.raises(ValueError, match=field):
        runner.check_resume(previous, prepared, accept_evaluation_code_change=True)
    assert "evaluation_code_revisions" not in previous


@pytest.mark.parametrize("published", ["score", "zero_score", "scene_evidence", "legacy_metrics", "judge_results",
                                       "completed_task", "completed_attempt"])
def test_code_change_acceptance_rejects_published_results(tmp_path, published):
    previous, prepared = code_changed_report(tmp_path)
    item = previous["rounds"][0]
    item["run"] = {"status": "completed", "score": None}
    if published in {"score", "zero_score"}:
        item["run"]["score"] = 1 if published == "score" else 0
    elif published == "scene_evidence":
        item["run"]["metrics"] = {"scene_evidence": {"path": "accepted"}}
    elif published == "legacy_metrics":
        item["run"]["metrics_json"] = {"scene_evidence": {"path": "accepted"}}
    elif published == "judge_results":
        item["run"]["judge_results"] = [{"criterion_id": "r1", "evidence_type": "undiscover", "passed": False}]
    elif published == "completed_task":
        item["task_status"] = "completed"
    else:
        item["run"]["metrics"] = {"evaluation_attempt": {"status": "completed"}}
    with pytest.raises(ValueError, match="published evaluation result"):
        runner.check_resume(previous, prepared, accept_evaluation_code_change=True)


def test_code_revision_apply_rejects_new_results_or_changed_base(tmp_path):
    previous, prepared = code_changed_report(tmp_path)
    revision = runner.check_resume(previous, prepared, accept_evaluation_code_change=True)
    previous["runner_sha256"] = "different-again"
    with pytest.raises(ValueError, match="since revision validation"):
        runner.apply_evaluation_code_revision(previous, revision)
    previous["runner_sha256"] = revision["old"]["runner_sha256"]
    previous["rounds"][0]["run"] = {"score": .5}
    with pytest.raises(ValueError, match="published evaluation result"):
        runner.apply_evaluation_code_revision(previous, revision)


@pytest.mark.parametrize("live_status", ["completed", "judging", "unmeasurable"])
def test_code_revision_checks_live_tasks_before_acceptance(tmp_path, monkeypatch, live_status):
    previous, prepared = code_changed_report(tmp_path)
    previous["rounds"] = previous["rounds"][:1]
    prepared["rounds"] = prepared["rounds"][:1]
    freeze_test_inputs(previous)
    item = previous["rounds"][0]
    item.update(task_id="task1", task_status="unmeasurable", run={"status": "unmeasurable", "score": None})
    revision = runner.check_resume(previous, prepared, accept_evaluation_code_change=True)
    async def handle(request):
        assert request.method == "GET"
        body = completed_task(previous, 1) if live_status == "completed" else {
            "status": live_status, "rubric_specification_sha256": item["rubric_specification_sha256"],
            "runs": [{"id": "run1", "status": live_status, "score": None}]}
        return httpx.Response(200, json=body)
    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle, previous))))
    args = SimpleNamespace(api="http://test", id="test", evaluation_code_revision=revision)
    path = tmp_path / "report.json"
    if live_status == "unmeasurable":
        asyncio.run(runner.execute(args, previous, path))
        assert len(previous["evaluation_code_revisions"]) == 1
        assert json.loads(path.read_text(encoding="utf-8"))["runner_sha256"] == prepared["runner_sha256"]
    else:
        with pytest.raises(ValueError, match="published evaluation result|Wait for existing"):
            asyncio.run(runner.execute(args, previous, path))
        assert "evaluation_code_revisions" not in previous
        assert previous["runner_sha256"] == "old-runner"


def test_explicit_rubric_harnesses_are_preserved_and_define_frozen_identity(tmp_path):
    path = checkpoint_manifest(tmp_path)
    manifest = json.loads(path.read_text())
    manifest.update(judge_harness='codex+gpt-6.1-sol',
                    progress_harness='codex+gpt-5.6-sol',
                    decomposition_harness='codex+gpt-6.1-sol')
    path.write_text(json.dumps(manifest))
    data = runner.prepare(path)
    item = data['rounds'][0]
    artifact = artifact_for(item['decomposition_request'])
    artifact['harness'] = data['decomposition_harness']
    runner.validate_checkpoint_specification(item, artifact, data['decomposition_harness'])
    with pytest.raises(ValueError, match='decomposition_harness'):
        runner.validate_checkpoint_specification(item, artifact)
    item['rubric_specification'] = artifact
    payload = runner.submission_payload(SimpleNamespace(id='explicit'), data, item)
    assert payload['judge_harness'] == manifest['judge_harness']
    assert payload['progress_harness'] == manifest['progress_harness']
    other = copy.deepcopy(data)
    other['judge_harness'] = runner.DEFAULT_RUBRIC_HARNESS
    with pytest.raises(ValueError, match='judge_harness'):
        runner.check_resume(data, other)


def scene_plugin_manifest(tmp_path, *, scoring_mode=None, policies=True):
    root = tmp_path / "games"
    entry = root / "cp1" / "index.html"
    entry.parent.mkdir(parents=True)
    entry.write_text("<html>game</html>", encoding="utf-8")
    request = request_data()
    detailed = response_data()
    request["checkpoint"] = detailed["checkpoint"] = 1
    for row in detailed["rubrics"]:
        for atom in row["atoms"]:
            for ref in atom["source_refs"]:
                ref["checkpoint"] = 1
    rubric = request["rubrics"][0]
    (tmp_path / "round1_prompt.md").write_text(request["task_prompt"], encoding="utf-8")
    (tmp_path / "cp1.json").write_text(json.dumps([
        {"id": rubric["id"], "description": rubric["text"], "weight": rubric["weight"]},
    ]), encoding="utf-8")
    specification = {
        "module": "rubric_decomposition", "version": "2.0.0", "status": "SPECIFICATION_ONLY",
        "harness": runner.DEFAULT_RUBRIC_HARNESS, "attempt": 1,
        "prompt_sha256": "a" * 64, "review_prompt_sha256": "b" * 64,
        "input": request, "detailed_rubrics": detailed, "semantic_review": review_data(),
    }
    (tmp_path / "spec.json").write_text(json.dumps(specification), encoding="utf-8")
    binding = {"job_id": "plugin-job", "attempt_id": "attempt-1"}
    if policies:
        binding["case_policies"] = [{
            "atom_id": "r1.a1", "case_id": "default", "allowed_controls": [],
            "protected_changes": ["bullets"], "requires_native_transition": True,
            "prior_epoch_upper": 0, "native_epoch_upper": 1, "history_refs": [],
        }]
    manifest = {
        "scoring_protocol": "rubric_cp_v1", "final_checkpoint": 1,
        "root": str(root), "judge_harness": runner.DEFAULT_RUBRIC_HARNESS,
        "progress_harness": runner.DEFAULT_RUBRIC_HARNESS,
        "decomposition_harness": runner.DEFAULT_RUBRIC_HARNESS,
        "checkpoint_bindings": {"cp1/index.html": binding},
        "rounds": [{"checkpoint": 1, "entry": "cp1/index.html",
                    "prompt_file": "round1_prompt.md", "criteria_file": "cp1.json",
                    "rubric_specification_file": "spec.json"}],
    }
    if scoring_mode is not None:
        manifest["scoring_mode"] = scoring_mode
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def stub_scene_plugin(monkeypatch, root):
    def select(job_id, attempt_id):
        source = {path.relative_to(root).as_posix(): runner.digest(path) for path in runner.web_files(root)}
        status = {"id": job_id, "request": {"entry": "cp1/index.html", "source_sha256": source}}
        package = {"plugin_id": "fixture-plugin", "entry": "cp1/index.html", "source_sha256": source}
        return None, status, "attempt-7", package
    monkeypatch.setattr(runner, "select_plugin", select)


def test_scene_plugin_binding_is_frozen_submitted_and_scored(tmp_path, monkeypatch):
    path = scene_plugin_manifest(tmp_path)
    stub_scene_plugin(monkeypatch, tmp_path / "games")
    data = runner.prepare(path)
    assert data.get("scoring_mode") is None
    runner.check_resume(data, runner.prepare(path))
    binding = data["checkpoint_bindings"]["cp1/index.html"]
    assert binding["attempt_id"] == "attempt-7"
    assert binding["case_policies"][0]["atom_id"] == "r1.a1"
    identity = data["checkpoint_binding_identities"]["cp1/index.html"]
    assert identity["policies_sha256"] == runner.specification_hash(binding["case_policies"])
    payload = runner.submission_payload(SimpleNamespace(id="scene"), data, data["rounds"][0])
    assert payload["scoring_mode"] == "scene_harness"
    assert payload["checkpoint_bindings"] == {"cp1/index.html": binding}
    posts = []

    async def handle(request):
        if request.method == "POST":
            body = json.loads(request.content)
            posts.append(body)
            assert body["checkpoint_bindings"] == {"cp1/index.html": binding}
            return httpx.Response(200, json={"id": "task2"})
        assert request.url.path == "/api/eval/task2"
        return httpx.Response(200, json={
            "status": "completed", "rubric_specification_sha256": data["rounds"][0]["rubric_specification_sha256"],
            "runs": [{"id": "run2", "status": "completed", "score": 1, "judge_results": [
                {"criterion_id": "r1", "passed": True, "evidence_type": "scene_harness"},
            ]}],
        })

    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient",
                        lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle, data))))
    asyncio.run(runner.execute(SimpleNamespace(api="http://test", id="scene"), data, tmp_path / "report.json"))
    assert len(posts) == 1
    assert data["summary"]["final"] == 1


def test_folder_runner_rejects_checkpoint_judge(tmp_path):
    path = scene_plugin_manifest(tmp_path, scoring_mode="checkpoint_judge")
    with pytest.raises(ValueError, match="checkpoint_judge has been removed"):
        runner.prepare(path)


def test_scene_binding_requires_case_policies(tmp_path):
    path = scene_plugin_manifest(tmp_path, policies=False)
    with pytest.raises(ValueError, match="requires job_id, attempt_id and case_policies"):
        runner.prepare(path)


def test_a_definite_4xx_rejection_is_retryable_instead_of_uncertain(tmp_path, monkeypatch):
    """A parsed-and-refused POST created no task, so it must not poison the shard."""
    data = runner.prepare(checkpoint_manifest(tmp_path))
    data["rounds"] = data["rounds"][:1]
    freeze_test_inputs(data)
    posts = []
    async def handle(request):
        assert request.method == "POST"
        posts.append(request.url.path)
        return httpx.Response(400, json={"detail": "An evaluator fingerprint requires a "
                                                   "frozen scene specification"}, request=request)
    client = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(supported_api(handle, data))))
    path = tmp_path / "report.json"
    args = SimpleNamespace(api="http://test", id="test")
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(runner.execute(args, data, path))
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["rounds"][0]["submitting"] is False
    assert saved["rounds"][0]["rejected_submit"] == "HTTP 400"
    assert "submit_error" not in saved["rounds"][0]
    assert "task_id" not in saved["rounds"][0]
    # The retry sees the rejection again instead of a poisoned "Uncertain prior POST".
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(runner.execute(args, saved, path))
    assert posts == ["/api/folder-eval/bound"] * 2

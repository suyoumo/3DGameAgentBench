"""Release-statistics scope and provenance through the real runner/report adapters."""
import asyncio
import copy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.services.trajectory_eval import compile_rounds, summarize

AsyncClient = httpx.AsyncClient


@pytest.fixture
def runner():
    source = Path(__file__).resolve().parents[1] / "scripts/run_folder_trajectory.py"
    spec = importlib.util.spec_from_file_location("trajectory_integration_runner", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def manifest(tmp_path):
    root = tmp_path / "games"
    rounds = []
    for cp in (1, 2):
        entry = root / f"cp{cp}/index.html"
        entry.parent.mkdir(parents=True)
        entry.write_text("<html>original game</html>")
        criteria = [{"id": f"p{cp}", "description": "Public criterion", "rubric_track": "public"}]
        if cp == 2:
            criteria.append({"id": "h", "description": "Hidden criterion", "rubric_track": "hidden"})
        rounds.append({"checkpoint": cp, "entry": f"cp{cp}/index.html", "prompt": f"Round {cp}",
                       "criteria": criteria})
    value = {"scoring_protocol": "rubric_cp_v1", "root": str(root), "final_checkpoint": 2, "rounds": rounds}
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(value))
    return path


def _frozen_inputs(runner, data):
    for row in data["rounds"]:
        request = copy.deepcopy(row["decomposition_request"])
        spec = {"module": "rubric_decomposition", "version": "2.0.0", "status": "SPECIFICATION_ONLY",
                "harness": runner.DEFAULT_RUBRIC_HARNESS,
                "prompt_sha256": "a" * 64, "review_prompt_sha256": "b" * 64,
                "input": request, "detailed_rubrics": {"checkpoint": request["checkpoint"], "rubrics": [
                    {"criterion_id": p["id"], "original_text": p["text"], "weight": p["weight"],
                     "requirements": [], "atoms": [], "unresolved": [
                         {"source_quote": p["text"], "reason": "Unresolved original requirement"}]}
                    for p in request["rubrics"]]}, "semantic_review": {"rubrics": [
                        {"criterion_id": p["id"], "issues": []} for p in request["rubrics"]]}}
        row.update(rubric_specification=spec, rubric_specification_sha256=runner.specification_hash(spec),
                   task_id=f"task{row['checkpoint']}", task_status="completed")


def _run(row):
    return {"id": f"run{row['checkpoint']}", "status": "completed", "score": 1,
            "judge_results": [{"criterion_id": c["id"], "passed": True, "evidence_type": "scene_harness"}
                              for c in row["criteria"]]}


def _offline_http(runner, monkeypatch, data, *, change_source=False, task_evaluator="current",
                  judge_harness=None, receipt=True, missing_task=False):
    async def dispatch(request):
        assert request.method == "GET"
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json={"components": {"schemas": {
                "FolderEvalRequest": {"properties": {"rubric_specification": {}}},
                "EvalTaskResponse": {"properties": {"rubric_specification_sha256": {}}}}}})
        if request.url.path == "/api/folder-eval/evaluator":
            return httpx.Response(200, json={"evaluator_sha256": data["evaluator_sha256"]})
        if missing_task:
            return httpx.Response(404, json={"detail": "Task not found"})
        cp = int(request.url.path[-1])
        row = data["rounds"][cp - 1]
        if change_source and cp == 1:
            (Path(data["root"]) / row["entry"]).write_text("Changed game")
        fingerprint = data["evaluator_sha256"] if task_evaluator == "current" else task_evaluator
        return httpx.Response(200, json={"id": row["task_id"], "status": "completed",
                                       "judge_harness": judge_harness or data["judge_harness"],
                                       "progress_harness": data["progress_harness"],
                                       "runs": [{**_run(row), "metrics": {"evaluator_sha256": fingerprint,
                                           "scoring": {"evaluator_sha256": fingerprint} if receipt else {}}}],
                                       "rubric_specification_sha256": row["rubric_specification_sha256"]})
    monkeypatch.setattr(runner.httpx, "AsyncClient",
                        lambda **kw: AsyncClient(**kw, transport=httpx.MockTransport(dispatch)))


def _assert_invalid(summary, reason):
    assert summary["trajectory"] is summary["final"] is None
    assert summary["complete"] is False and summary["formal_ranking"] is False
    assert summary["provenance_valid"] is False and summary["integrity_error"] == reason
    for field in ("final_scores", "trajectory_scores"):
        assert summary[field] is not None  # Metadata remains available, scores are withdrawn.
        for stats in summary[field].values():
            assert stats["score"] is stats["score_lower"] is stats["score_upper"] is None
            assert stats["score_exact"] is False and stats["provenance_valid"] is False
            assert stats["score_available"] is False
            if "score_bounds" in stats:
                assert stats["score_bounds"] == {"lower": None, "upper": None}
    for row in summary["rounds"]:
        assert row["score"] == 1
        assert row["score_tracks"]["combined"]["score"] == 1  # No alias mutation from final_scores.
        assert row["provenance_valid"] is False and row["score_use"] == "invalid_provenance_diagnostic"


def test_shared_statistics_code_is_in_frozen_runner_inventory(runner, manifest, monkeypatch):
    prepared = runner.prepare(manifest)
    name = "app/services/score_statistics.py"
    assert prepared["evaluation_code_hashes"][name] == runner.digest(runner.REPOSITORY / name)
    digest = runner.digest
    monkeypatch.setattr(runner, "digest", lambda path: "f" * 64 if path == runner.REPOSITORY / name else digest(path))
    changed = runner.prepare(manifest)
    with pytest.raises(ValueError, match="evaluation_code_hashes"):
        runner.check_resume(prepared, changed)


@pytest.mark.parametrize("where", ["top", "round"])
@pytest.mark.parametrize("accept_code_change", [False, True])
def test_resume_cannot_change_or_remove_final_declaration(runner, manifest, where, accept_code_change):
    prepared = runner.prepare(manifest)
    previous = copy.deepcopy(prepared)
    if where == "top":
        previous.pop("final_checkpoint")
    else:
        previous["rounds"][0]["final_checkpoint"] = 1
    with pytest.raises(ValueError, match="final_checkpoint|checkpoint inputs"):
        runner.check_resume(previous, prepared, accept_evaluation_code_change=accept_code_change)


def test_import_preserves_explicit_track_without_changing_base_criterion_schema(runner, manifest):
    from app.routers.folder_eval_router import FolderEvalRequest
    prepared = runner.prepare(manifest)
    _frozen_inputs(runner, prepared)
    payload = runner.submission_payload(SimpleNamespace(id="tracks"), prepared, prepared["rounds"][1])
    request = FolderEvalRequest.model_validate(payload)
    assert [c.model_dump()["rubric_track"] for c in request.criteria] == ["public", "hidden"]


def test_runner_passes_top_level_final_when_old_rows_lack_it(runner, manifest, tmp_path, monkeypatch):
    data = runner.prepare(manifest)
    _frozen_inputs(runner, data)
    for row in data["rounds"]:
        row.pop("final_checkpoint")
    _offline_http(runner, monkeypatch, data)
    asyncio.run(runner.execute(SimpleNamespace(api="http://fixture", id="tracks"), data, tmp_path / "report.json"))
    assert data["summary"]["complete"] is True
    assert data["summary"]["final_checkpoint"] == 2
    assert data["summary"]["final_scores"]["hidden"]["score"] == 1


def test_runner_withdraws_all_aggregate_views_on_source_change(runner, manifest, tmp_path, monkeypatch):
    data = runner.prepare(manifest)
    _frozen_inputs(runner, data)
    _offline_http(runner, monkeypatch, data, change_source=True)
    path = tmp_path / "report.json"
    with pytest.raises(RuntimeError, match="sources changed"):
        asyncio.run(runner.execute(SimpleNamespace(api="http://fixture", id="tracks"), data, path))
    archived = json.loads(path.read_text())
    _assert_invalid(archived["summary"], "source_changed")


@pytest.mark.parametrize("mismatch", [
    {"task_evaluator": None}, {"task_evaluator": "0" * 64},
    {"judge_harness": "codex+gpt-6.2-sol@xhigh"}, {"receipt": False}, {"missing_task": True},
])
def test_runner_rejects_stale_task_and_withdraws_cached_scores(runner, manifest, tmp_path, monkeypatch, mismatch):
    data = runner.prepare(manifest)
    _frozen_inputs(runner, data)
    path = tmp_path / "report.json"
    args = SimpleNamespace(api="http://fixture", id="tracks")
    _offline_http(runner, monkeypatch, data)
    asyncio.run(runner.execute(args, data, path))
    _offline_http(runner, monkeypatch, data, **mismatch)
    with pytest.raises(ValueError, match="frozen evaluator|cannot find the bound task"):
        asyncio.run(runner.execute(args, data, path))
    _assert_invalid(json.loads(path.read_text())["summary"], "evaluator_mismatch")


@pytest.mark.parametrize("integrity", [None, "source_changed", "specification_mismatch"])
def test_live_report_uses_top_level_scope_and_invalidates_aggregate_views(manifest, tmp_path, monkeypatch, integrity):
    from app.config import settings
    from app.models import ModelRun
    from app.routers import trajectory_router
    rounds = compile_rounds(json.loads(manifest.read_text()))
    for row in rounds:
        row.pop("final_checkpoint")  # Historical prepared report with a top-level declaration.
        row.update(task_status="completed", run=_run(row))
        if integrity == "specification_mismatch":
            row.update(task_id=f"task{row['checkpoint']}", rubric_specification_sha256="expected")
    data = {"scoring_protocol": "rubric_cp_v1", "final_checkpoint": 2, "title": "Track fixture",
            "rounds": rounds, "judge_harness": "fixture", "record_video": False,
            "source_unchanged": integrity != "source_changed"}
    directory = tmp_path / "trajectories"
    directory.mkdir()
    path = directory / "tracks.json"
    path.write_text(json.dumps(data))
    original = path.read_bytes()
    monkeypatch.setattr(settings, "data_dir", tmp_path)

    class Database:
        async def get(self, cls, identifier):
            if cls is ModelRun:
                return SimpleNamespace(metrics_json={})
            return SimpleNamespace(checkpoint=int(identifier[-1]))

    async def response(task, _):
        row = rounds[task.checkpoint - 1]
        raw = _run(row)
        return SimpleNamespace(status="completed", rubric_specification_sha256="changed",
                               runs=[SimpleNamespace(id=raw["id"], model_dump=lambda: raw)])

    monkeypatch.setattr(trajectory_router, "_task_to_response", response)
    result = asyncio.run(trajectory_router.report("tracks", db=Database()))
    assert path.read_bytes() == original
    assert result["final_checkpoint"] == 2
    if integrity:
        _assert_invalid(result, integrity)
    else:
        assert result["complete"] is True and result["final"] == 1
        assert result["final_scores"]["hidden"]["score"] == 1

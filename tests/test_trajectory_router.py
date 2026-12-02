import json

from app.services.trajectory_eval import compile_rounds
from test_folder_eval import built, client, payload  # noqa: F401


def test_report_uses_live_judgments_and_keeps_originals(client, built, tmp_path, monkeypatch):
    from app.config import settings
    from app.services import scene_evaluation
    api, _, _ = client
    seen = []

    async def fake_evaluate_scenes(**kwargs):
        seen.append(kwargs)
        return (
            [{"criterion_id": c["id"], "passed": True, "evidence_type": "scene_harness",
              "scene_status": "PASS", "judgments_completed": True,
              "diagnostics": [{"id": f"{c['id']}.a1", "status": "PASS", "judgment_completed": True}],
              "judge_reasoning": "Mocked scene evidence"}
             for c in kwargs["criteria"]],
            {"directory": "attempt-1", "attempt": 1},
        )

    monkeypatch.setattr(scene_evaluation, "evaluate_scenes", fake_evaluate_scenes)
    body = {**payload(built), "scoring_mode": "scene_harness"}
    body["display_title"] = "Trajectory / cp1"
    resp = api.post("/api/folder-eval", json=body)
    assert resp.status_code == 200, resp.text
    task = resp.json()
    assert task["display_title"] == "Trajectory / cp1"
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    directory = tmp_path / "trajectories"
    directory.mkdir()
    rounds = compile_rounds({"rounds": [{"entry": body["entries"][0], "introduce": body["criteria"]}]})
    rounds[0]["task_id"] = task["id"]
    report = {"title": "Test", "rounds": rounds, "judge_harness": "test", "record_video": True}
    path = directory / "test.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    original = path.read_bytes()
    assert api.get("/api/trajectories").json() == [{"id": "test", "title": "Test"}]
    result = api.get("/api/trajectories/test").json()
    assert result["complete"] and result["rounds"][0]["new"] == 1
    assert result["rounds"][0]["run_id"] == task["runs"][0]["id"]
    assert path.read_bytes() == original
    assert len(seen) == 1  # GET never reruns a judge.
    assert api.get("/api/trajectories/missing").status_code == 404
    assert api.get("/api/trajectories/invalid.id").status_code == 400


def test_frozen_report_with_changed_source_does_not_republish_total(client, built, tmp_path, monkeypatch):
    from app.config import settings
    api, _, _ = client
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    directory = tmp_path / "trajectories"
    directory.mkdir()
    rounds = compile_rounds({"scoring_protocol": "rubric_cp_v1", "rounds": [{
        "checkpoint": 1, "entry": built[1], "prompt": "Move", "criteria": payload(built)["criteria"]}]})
    rounds[0].update(task_status="completed", run={"status": "completed", "judge_results": [
        {"criterion_id": "C1", "passed": True, "evidence_type": "scene_harness"}]})
    data = {"scoring_protocol": "rubric_cp_v1", "title": "Frozen", "rounds": rounds,
            "judge_harness": "codex+gpt-6-astra", "record_video": True, "source_unchanged": False}
    (directory / "frozen.json").write_text(json.dumps(data), encoding="utf-8")
    result = api.get("/api/trajectories/frozen").json()
    assert result["rounds"][0]["score"] == 1
    assert result["trajectory"] is None and not result["complete"]
    assert result["integrity_error"] == "source_changed"

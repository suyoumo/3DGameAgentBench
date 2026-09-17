import json

from app.services.trajectory_eval import compile_rounds
from test_folder_eval import built, client, payload  # noqa: F401


def test_report_uses_live_judgments_and_keeps_originals(client, built, tmp_path, monkeypatch):
    from app.config import settings
    api, _, seen = client
    body = payload(built)
    body["display_title"] = "Trajectory / cp1"
    task = api.post("/api/folder-eval", json=body).json()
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

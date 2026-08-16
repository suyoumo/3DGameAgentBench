"""Long-horizon experiment read-only API (app/routers/experiment_router.py).

The endpoints scan probe_longhorizon/artifacts/change_exp_*/report.json; these
tests point ARTIFACTS_DIR at a tmp tree so they pin the payload shape without
depending on real runs. Multi-file round serving is pinned against a real git
history because that's the mechanism in production (ws.git / ws.bundle).
"""
import json
import os
import shutil
import stat
import subprocess

import pytest
from fastapi.testclient import TestClient

import app.routers.experiment_router as exp_router
from app.config import settings
from app.main import app, preview_app


REPORT = {
    "harness": "h1", "judge_harness": "j1", "suite": "suite_x",
    "task_id": "lh_change_suite_x", "run_id": "ws",
    "changes": [{"id": "c1_build", "type": "build"}, {"id": "c2_add", "type": "add"}],
    "checkpoints": [
        {
            "checkpoint": 1, "turn_id": "c1_build", "turn_type": "build",
            "active_criteria": ["a"], "new_ids": ["a"], "regression_ids": [],
            "attempts": [{"success": True, "generation_time_ms": 1000, "artifact_present": True}],
            "smoke": {"alive": True, "frames": 100, "draw_calls": 5},
            "index_bytes": 123, "git_sha": "abc123", "diff_stat": "1 file changed",
            "full_rewrite": False,
            "judge": [{"criterion_id": "a", "passed": True, "confidence": 0.9,
                       "evidence_type": "agent_judgment", "judge_reasoning": "ok"}],
            "judge_summary": {"judged": 1, "passed": 1, "not_evaluated": 0},
            "absence": [],
            "score": {"score": 1.0, "new": 1.0, "reg": None, "rem": None, "judged": 1},
            "stalled": False,
        },
    ],
}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    artifacts = tmp_path / "artifacts"
    exp_dir = artifacts / "change_exp_suite_x"
    exp_dir.mkdir(parents=True)
    (exp_dir / "report.json").write_text(json.dumps(REPORT))
    (exp_dir / "cp1_index.html").write_text("<html>round 1</html>")
    (exp_dir / "cp1_prompt.md").write_text("# prompt")

    sandbox = tmp_path / "sandbox"
    shots = sandbox / "lh_change_suite_x" / "judge_cp1" / "screenshots"
    shots.mkdir(parents=True)
    (shots / "cp1_initial.png").write_bytes(b"\x89PNG")
    (shots / "cp1_after_2s.png").write_bytes(b"\x89PNG")

    monkeypatch.setattr(exp_router, "ARTIFACTS_DIR", artifacts)
    monkeypatch.setattr(exp_router, "GIT_CACHE_DIR", tmp_path / "git_cache")
    monkeypatch.setattr(settings, "sandbox_dir", sandbox)
    return TestClient(app)


@pytest.fixture()
def artifact_client(client):
    """Artifact files answer on the preview origin only; the control app never serves them."""
    return TestClient(preview_app)


def test_list_experiments(client):
    rows = client.get("/api/experiments").json()
    assert [r["suite_id"] for r in rows] == ["suite_x"]
    e = rows[0]
    # 1 of 2 turns done, no trajectory yet -> still running
    assert e["status"] == "running"
    assert e["n_turns"] == 2 and e["n_checkpoints"] == 1
    assert e["per_checkpoint"] == [1.0]
    assert e["harness"] == "h1"


def test_detail_enriches_rounds(client):
    e = client.get("/api/experiments/suite_x").json()
    assert len(e["checkpoints"]) == 1
    cp = e["checkpoints"][0]
    # no git history in this fixture -> flat single-file snapshot fallback
    assert cp["artifact_url"] == "/lh-artifacts/suite_x/cp1_index.html"
    assert cp["prompt_url"] == "/lh-artifacts/suite_x/cp1_prompt.md"
    assert cp["evidence_base"] == "/judge-evidence/lh_change_suite_x/cp1"
    # screenshots listed in preferred order (initial before after_2s)
    names = [u.rsplit("/", 1)[1] for u in cp["screenshots"]]
    assert names == ["cp1_initial.png", "cp1_after_2s.png"]
    # judge rows carry the new/regression grouping
    assert cp["judge"][0]["group"] == "new"
    assert cp["score"]["score"] == 1.0
    # planned-but-unrun turn still visible for the UI
    assert [t["id"] for t in e["turns"]] == ["c1_build", "c2_add"]
    assert e["final_sandbox_url"] == "/sandbox/lh_change_suite_x/ws/index.html"


def test_detail_status_transitions(client, tmp_path):
    report = dict(REPORT)
    report["trajectory"] = {"trajectory": 1.0, "final": 1.0, "per_checkpoint": [1.0],
                            "stalled": False, "full_rewrites": 0}
    path = tmp_path / "artifacts" / "change_exp_suite_x" / "report.json"
    path.write_text(json.dumps(report))
    assert client.get("/api/experiments/suite_x").json()["status"] == "completed"

    report.pop("trajectory")
    report["checkpoints"] = [{**REPORT["checkpoints"][0],
                              "chain_aborted": True, "abort_reason": "no index.html"}]
    path.write_text(json.dumps(report))
    assert client.get("/api/experiments/suite_x").json()["status"] == "aborted"


def test_unknown_suite_404(client):
    assert client.get("/api/experiments/nope").status_code == 404


def test_lh_artifacts_served_and_locked_down(client, artifact_client):
    ok = artifact_client.get("/lh-artifacts/suite_x/cp1_index.html")
    assert ok.status_code == 200
    assert "round 1" in ok.text
    assert ok.headers["content-type"].startswith("text/html")
    # only cpK_index.html / cpK_prompt.md / report.json are reachable
    assert artifact_client.get("/lh-artifacts/suite_x/other.txt").status_code == 403
    assert artifact_client.get("/lh-artifacts/suite_x/cp9_index.html").status_code == 404
    # generated game files must never answer on the control origin
    assert client.get("/lh-artifacts/suite_x/cp1_index.html").status_code == 404


# ── git-backed multi-file round serving ──────────────────────────────────────

def _git(env, *args):
    subprocess.run(["git", *args], env=env, check=True, capture_output=True)


@pytest.fixture()
def git_client(tmp_path, monkeypatch):
    """Two committed rounds where main.js changes between them — the case the
    flat cpK_index.html snapshot cannot serve."""
    artifacts = tmp_path / "artifacts"
    exp_dir = artifacts / "change_exp_suite_g"
    exp_dir.mkdir(parents=True)
    ws = tmp_path / "ws"
    ws.mkdir()
    env = {**os.environ,
           "GIT_DIR": str(exp_dir / "ws.git"), "GIT_WORK_TREE": str(ws),
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    _git(env, "init", "-q")
    shas = []
    for k, body in ((1, "// round 1"), (2, "// round 2")):
        (ws / "index.html").write_text(f"<html>r{k}<script src='./main.js'></script></html>")
        (ws / "main.js").write_text(body)
        _git(env, "add", "-A")
        _git(env, "commit", "-qm", f"cp{k}")
        shas.append(subprocess.run(["git", "rev-parse", "--short", "HEAD"], env=env,
                                   capture_output=True, text=True, check=True).stdout.strip())

    def _cp(k, sha):
        return {**REPORT["checkpoints"][0], "checkpoint": k, "git_sha": sha}

    report = {**REPORT, "suite": "suite_g", "task_id": "lh_change_suite_g",
              "checkpoints": [_cp(1, shas[0]), _cp(2, shas[1])]}
    (exp_dir / "report.json").write_text(json.dumps(report))

    monkeypatch.setattr(exp_router, "ARTIFACTS_DIR", artifacts)
    monkeypatch.setattr(exp_router, "GIT_CACHE_DIR", tmp_path / "git_cache")
    monkeypatch.setattr(settings, "sandbox_dir", tmp_path / "sandbox")
    return TestClient(app)


@pytest.fixture()
def git_artifact_client(git_client):
    return TestClient(preview_app)


def test_round_files_from_git_history(git_client, git_artifact_client):
    # each round serves ITS OWN version of every workspace file
    assert git_artifact_client.get("/lh-artifacts/suite_g/cp1/main.js").text == "// round 1"
    assert git_artifact_client.get("/lh-artifacts/suite_g/cp2/main.js").text == "// round 2"
    assert "r1" in git_artifact_client.get("/lh-artifacts/suite_g/cp1/index.html").text
    # detail points the play button at the git-backed tree, not the flat snapshot
    e = git_client.get("/api/experiments/suite_g").json()
    assert e["checkpoints"][0]["artifact_url"] == "/lh-artifacts/suite_g/cp1/index.html"
    # unknown file in the commit / unknown round
    assert git_artifact_client.get("/lh-artifacts/suite_g/cp1/nope.js").status_code == 404
    assert git_artifact_client.get("/lh-artifacts/suite_g/cp9/index.html").status_code == 404
    # traversal is rejected before git ever runs
    assert git_artifact_client.get("/lh-artifacts/suite_g/cp1/..%2Fsecret").status_code in (403, 404)


def _force_rmtree(path):
    """Git object files are read-only, which blocks deletion on Windows until the bit is cleared."""
    def clear_readonly(function, failed_path, _exception):
        os.chmod(failed_path, stat.S_IWRITE)
        function(failed_path)

    shutil.rmtree(path, onexc=clear_readonly)


def test_round_files_from_bundle(git_client, git_artifact_client, tmp_path):
    """ws.git converted to ws.bundle (current artifact policy) — serving clones
    the bundle into the cache and reads from there."""
    exp_dir = tmp_path / "artifacts" / "change_exp_suite_g"
    env = {**os.environ, "GIT_DIR": str(exp_dir / "ws.git")}
    _git(env, "bundle", "create", str(exp_dir / "ws.bundle"), "--all")
    _force_rmtree(exp_dir / "ws.git")

    assert git_artifact_client.get("/lh-artifacts/suite_g/cp1/main.js").text == "// round 1"
    assert git_artifact_client.get("/lh-artifacts/suite_g/cp2/main.js").text == "// round 2"
    # cache survives a second request without re-cloning (mtime stamp)
    assert git_artifact_client.get("/lh-artifacts/suite_g/cp1/index.html").status_code == 200

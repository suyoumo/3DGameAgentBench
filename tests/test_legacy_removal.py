"""Regression tests verifying all legacy/deprecated scorers are cleanly removed.

Historical implementations remain preserved on branch `archive/legacy-scorers-backup-20261202`.
Active evaluation accepts `scene_harness` only; historical evidence remains read-only inspectable.
"""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models import ModelRun
from app.services import browser_liveness_js, orchestrator


def test_deprecated_scorer_package_and_checkpoint_start_are_removed():
    for mod in (
        "app.services.deprecated",
        "app.services.deprecated.judge",
        "app.services.deprecated.checkpoint_judge",
        "app.services.deprecated.checkpoint_evaluation",
        "app.services.checkpoint_start",
    ):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(mod)


def test_browser_liveness_js_extracted_for_smoke_without_deprecated_judge():
    assert "__arena_probe" in browser_liveness_js.PROBE_INIT_SCRIPT
    assert "draw_calls" in browser_liveness_js.PROBE_READ_JS
    assert "blocking_overlay" in browser_liveness_js.DOM_DIAG_JS


def test_legacy_and_checkpoint_judge_routes_return_410(tmp_path):
    client = TestClient(app)

    # POST /api/eval (whole-run legacy) -> 410
    r_eval = client.post("/api/eval", json={
        "prompt": "demo",
        "harness_pairs": [{"harness_id": "codex+gpt-6-astra", "display_name": "m"}],
        "scoring_mode": "legacy",
    })
    assert r_eval.status_code == 410

    # POST /api/suites/run (whole-run legacy) -> 410
    r_suite = client.post("/api/suites/run", json={
        "suite_id": "rhythm_runner_3d",
        "harness_pairs": [{"harness_id": "codex+gpt-6-astra", "display_name": "m"}],
        "scoring_mode": "legacy",
    })
    assert r_suite.status_code == 410

    # POST /api/folder-eval with legacy or checkpoint_judge -> 410
    for mode in ("legacy", "checkpoint_judge"):
        r_folder = client.post("/api/folder-eval", json={
            "root": str(tmp_path),
            "entries": ["index.html"],
            "criteria": [{"id": "c1", "description": "d"}],
            "scoring_mode": mode,
        })
        assert r_folder.status_code == 410, f"expected 410 for scoring_mode={mode}, got {r_folder.status_code}"


def test_orchestrator_refuses_legacy_evaluation_and_legacy_rejudge():
    legacy_run = ModelRun(
        id="r1", task_id="t1", model="m1", display_name="M1",
        status="completed", score=0.5, metrics_json={"scoring_mode": "legacy"},
    )
    with pytest.raises(ValueError, match="removed"):
        orchestrator.rejudge_scoring_mode([legacy_run], allow_legacy=False)
    with pytest.raises(ValueError, match="removed"):
        orchestrator.rejudge_scoring_mode([legacy_run], allow_legacy=True)

    scene_run = ModelRun(
        id="r2", task_id="t2", model="m1", display_name="M1",
        status="completed", score=0.5, metrics_json={"scoring_mode": "scene_harness"},
    )
    assert orchestrator.rejudge_scoring_mode([scene_run]) == "scene_harness"

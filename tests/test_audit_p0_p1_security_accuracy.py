"""Regression tests for 2026-12-02 Quality Audit P0/P1 security & accuracy fixes.

Covers:
  - §4.3: /assets/* allowlist rejects suite.json, golden/, reference/, hidden/, symlinks;
    keeps _shared/ and <suite>/assets/ accessible.
  - §4.4: Control API defaults to 127.0.0.1, rejects non-loopback bind without ARENA_API_TOKEN,
    and enforces Bearer / X-Arena-Token on mutating /api/* routes when configured.
  - §4.2: Leaderboard reports completion_rate and adjusted_score alongside conditional avg_score.
  - §7.4: dispatch.run_repeated withholds incomplete repeat (e.g., 1 PASS + 1 UNKNOWN in 2 repeats)
    as UNKNOWN (repeat_incomplete, judgment_completed=False) instead of publishing PASS.
  - §7.2: recover_visual empty-plan retry handles feasible=False as NOT_FEASIBLE.
  - §5.4: det_runner static handler rejects symlink hops and traversal outside root.
  - §5.7: admission_schema.gate_freshness_status fails closed (GATE_STALE) when suite_sha1 is absent.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app import main as app_main
from app.database import Base
from app.models import EvalTask, ModelRun
from app.routers.leaderboard_router import get_leaderboard
from app.services.lean_assertion import dispatch as lean_dispatch, recovery
from probe_longhorizon import admission_schema as asch, det_runner


# ---------------------------------------------------------------------------
# §4.3: /assets/* allowlist blocks suite.json, golden/, reference/, symlinks
# ---------------------------------------------------------------------------

def test_assets_route_blocks_suite_json_golden_and_symlinks(tmp_path):
    client = TestClient(app_main.preview_app)
    for forbidden in (
        "/assets/rhythm_runner_3d/suite.json",
        "/assets/rhythm_runner_3d/golden/round-01/index.html",
        "/assets/rhythm_runner_3d/reference/solution.js",
        "/assets/rhythm_runner_3d/hidden/tests.json",
        "/assets/_shared/%2e%2e/rhythm_runner_3d/suite.json",
    ):
        resp = client.get(forbidden)
        assert resp.status_code == 403, f"expected 403 for {forbidden}, got {resp.status_code}"
    assert client.get("/assets/../app/main.py").status_code in {403, 404}

    assert app_main._is_public_benchmark_asset(Path("_shared/three/three.module.js")) is True
    assert app_main._is_public_benchmark_asset(Path("rhythm_runner_3d/assets/model.glb")) is True
    assert app_main._is_public_benchmark_asset(Path("rhythm_runner_3d/suite.json")) is False
    assert app_main._is_public_benchmark_asset(Path("rhythm_runner_3d/golden/index.html")) is False

    # Symlink rejection inside _safe_path
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    base = tmp_path / "base"
    base.mkdir()
    link = base / "escape.txt"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks not permitted in this environment")
    assert app_main._safe_path(base, "escape.txt", forbid_symlinks=True) is None


# ---------------------------------------------------------------------------
# §4.4: Default loopback host, non-loopback token gate & mutating API auth
# ---------------------------------------------------------------------------

def test_server_defaults_to_loopback_and_blocks_unauthenticated_non_loopback(monkeypatch):
    assert app_main.settings.server_host == "127.0.0.1"
    monkeypatch.setattr(app_main.settings, "server_host", "0.0.0.0")
    monkeypatch.setattr(app_main.settings, "api_token", None)
    with pytest.raises(SystemExit, match="ARENA_API_TOKEN"):
        app_main.cli()


def test_api_token_middleware_protects_mutating_api_routes(monkeypatch):
    monkeypatch.setattr(app_main.settings, "api_token", "super-secret-token")
    client = TestClient(app_main.app)

    # Read-only GET remains accessible
    r_get = client.get("/api/runtime-config")
    assert r_get.status_code == 200

    # Unauthenticated POST to /api/* must return 401
    r_no_auth = client.post("/api/eval", json={})
    assert r_no_auth.status_code == 401

    # Wrong token must return 401
    r_bad = client.post("/api/eval", json={}, headers={"Authorization": "Bearer wrong"})
    assert r_bad.status_code == 401

    # Valid token passes auth middleware (reaches FastAPI validation 422, not 401)
    r_ok = client.post("/api/eval", json={}, headers={"Authorization": "Bearer super-secret-token"})
    assert r_ok.status_code != 401


# ---------------------------------------------------------------------------
# §4.2: Leaderboard reports completion_rate and adjusted_score
# ---------------------------------------------------------------------------

def test_leaderboard_exposes_completion_rate_and_adjusted_score(tmp_path):
    async def _run():
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'lb.db'}")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        db_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        try:
            scene_metrics = {
                "scoring_mode": "scene_harness",
                "scoring": {
                    "score_scope": "original_parent_rubrics",
                    "evaluation_completed": True,
                    "score_exact": True,
                    "score_available": True,
                    "score": 1.0,
                    "score_lower": 1.0,
                    "score_upper": 1.0,
                    "formal_ranking": True,
                    "repeatability_verified": True,
                    "score_tracks": {"combined": {"weight_coverage": 1.0, "unknown_weight_ratio": 0.0}},
                },
                "scene_evidence": {"repeatability_verified": True, "formal_ranking": True, "independent_judgments": 2},
            }
            async with db_factory() as db:
                for idx in range(10):
                    t = EvalTask(
                        id=f"t_{idx}", prompt="p", judge_model="j", judge_harness="h",
                        status="completed", suite_id=f"s_{idx}", prompt_id="p1",
                        criteria_json=[{"id": "c1", "description": "d", "weight": 1.0}],
                    )
                    db.add(t)
                    # Model A: 5 completed (1.0), 5 failed -> completion_rate=0.5, adjusted=0.5
                    db.add(ModelRun(
                        id=f"ra_{idx}", task_id=t.id, model="modelA", display_name="ModelA",
                        status="completed" if idx < 5 else "failed",
                        score=1.0 if idx < 5 else None,
                        metrics_json=scene_metrics,
                    ))
                    # Model B: 10 completed (0.8) -> completion_rate=1.0, adjusted=0.8
                    b_metrics = json.loads(json.dumps(scene_metrics))
                    b_metrics["scoring"].update(score=0.8, score_lower=0.8, score_upper=0.8)
                    db.add(ModelRun(
                        id=f"rb_{idx}", task_id=t.id, model="modelB", display_name="ModelB",
                        status="completed", score=0.8, metrics_json=b_metrics,
                    ))
                await db.commit()

            async with db_factory() as db:
                payload = await get_leaderboard(board="all", scoring_protocol="scene_harness", db=db)
                by_id = {h["harness_id"]: h for h in payload["harnesses"]}
                assert by_id["modelA"]["avg_score"] == 1.0
                assert by_id["modelA"]["completion_rate"] == 0.5
                assert by_id["modelA"]["adjusted_score"] == 0.5
                assert by_id["modelB"]["avg_score"] == 0.8
                assert by_id["modelB"]["completion_rate"] == 1.0
                assert by_id["modelB"]["adjusted_score"] == 0.8
                rank_by_id = {r["harness_id"]: r for r in payload["ranking"]["rows"]}
                assert rank_by_id["modelA"]["completion_rate"] == 0.5
                assert rank_by_id["modelA"]["adjusted_mean"] == 0.5
                assert rank_by_id["modelB"]["adjusted_mean"] == 0.8
        finally:
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# §7.4: dispatch.run_repeated withholds incomplete repeat (1 PASS + 1 UNKNOWN)
# ---------------------------------------------------------------------------

def test_dispatch_run_repeated_withholds_incomplete_two_run_pass_unknown(monkeypatch):
    criteria = [{"id": "p1", "description": "Score", "weight": 1.0}]
    seed_results = [{
        "criterion_id": "p1",
        "passed": False,
        "scene_status": "UNKNOWN",
        "diagnostics": [{
            "id": "a1/c1", "atom_id": "a1", "case_id": "c1", "status": "UNKNOWN",
            "dimension": "gameplay", "category": "core", "role": "requirement",
            "reasoning": "init", "unknown_reason": "insufficient_evidence",
            "judgment_completed": False, "evidence_refs": [],
        }],
    }]

    calls = 0

    async def fake_recover(*, results, **kwargs):
        nonlocal calls
        calls += 1
        d = results[0]["diagnostics"][0]
        if calls == 1:
            d["status"] = "PASS"
            d["judgment_completed"] = True
            d["unknown_reason"] = None
            d["evidence_refs"] = [{"scenario_id": "s1", "kind": "state", "record": "lean-assertion-trace"}]
            d["reasoning"] = "run 1 pass"
        else:
            d["status"] = "UNKNOWN"
            d["judgment_completed"] = False
            d["unknown_reason"] = "timeout"
            d["evidence_refs"] = []
            d["reasoning"] = "run 2 timed out"
        return results, {"decided": 1 if calls == 1 else 0}

    monkeypatch.setattr(recovery, "recover", fake_recover)
    plan = lean_dispatch.Plan(task="T001", buckets={"state": ["a1"]})
    out, _rep = asyncio.run(lean_dispatch.run_plan(
        plan=plan,
        results=seed_results,
        specification={"detailed_rubrics": {"rubrics": []}},
        criteria=criteria,
        source="/tmp",
        entry="index.html",
        task_prompt="demo",
        model_call=None,
        harness_id="deepseek-api+m1",
        repeats=2,
    ))
    diag = out[0]["diagnostics"][0]
    assert diag["status"] == "UNKNOWN"
    assert diag["judgment_completed"] is False
    assert diag["unknown_reason"] == "repeat_incomplete"
    assert diag["evidence_refs"] == []


# ---------------------------------------------------------------------------
# §7.2: recover_visual retry respects feasible=False
# ---------------------------------------------------------------------------

def test_recover_visual_retry_reports_not_feasible_when_retried_plan_is_infeasible(tmp_path):
    from test_atomic_scene import criteria, specification
    from test_lean_recovery import judged_rows

    spec = specification(cases=["only"], visual=True)
    rows = judged_rows(spec, ["UNKNOWN", "PASS"])
    rows[0]["diagnostics"][0]["unknown_reason"] = "needs_visual"
    calls = 0

    async def model_call(messages, harness_id, timeout, images=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"feasible": True, "steps": [{"press": "Enter"}]}
        return {"feasible": False, "infeasible_reason": "no controllable camera angle"}

    async def fake_probe(_entry):
        return {"score": 0}

    with patch("app.services.lean_assertion.recovery.probe_state", fake_probe):
        _merged, summary = asyncio.run(recovery.recover_visual(
            results=rows, specification=spec, criteria=criteria(spec),
            source=tmp_path, entry="index.html", task_prompt="go",
            model_call=model_call, harness_id="mock", shot_root=tmp_path / "shots",
        ))
    assert calls == 2
    assert summary["visual_reports"][0]["status"] == "NOT_FEASIBLE"
    assert "camera" in (summary["visual_reports"][0].get("reason") or "")


# ---------------------------------------------------------------------------
# §5.4 & §5.7: det_runner symlink rejection & admission_schema fail-closed
# ---------------------------------------------------------------------------

def test_det_runner_safe_no_symlink_rejects_escape(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    ok_file = root / "index.html"
    ok_file.write_text("ok", encoding="utf-8")
    outside = tmp_path / "secret.json"
    outside.write_text("{}", encoding="utf-8")
    assert det_runner._safe_no_symlink(root, "/index.html") == ok_file.resolve()
    assert det_runner._safe_no_symlink(root, "/../secret.json") is None
    link = root / "leak.json"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks not permitted")
    assert det_runner._safe_no_symlink(root, "/leak.json") is None


def test_admission_freshness_fails_closed_without_suite_sha1():
    assert asch.gate_freshness_status({"overall": "PASS"}, "sha123") == asch.GATE_STALE
    assert asch.gate_freshness_status({"overall": "PASS", "suite_sha1": ""}, "sha123") == asch.GATE_STALE
    assert asch.gate_freshness_status({"overall": "PASS", "suite_sha1": "sha123"}, "sha123") == asch.GATE_PASS

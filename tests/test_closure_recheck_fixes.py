"""Regression tests closing every remaining gap from 3DGameAgentBench-closure-recheck-20261202.md."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.database import Base
from app.models import EvalTask, ModelRun
from app.routers.leaderboard_router import _run_variant, get_leaderboard
from app.services import deepseek_judge, scene_adaptive, scoring
from app.services.lean_assertion import dispatch as lean_dispatch
from probe_longhorizon.change_scoring import checkpoint_score, trajectory_score
from scripts import launch_eval_from_pack as launcher


def test_pure_fuse_requires_strict_majority_on_incomplete_repeats():
    # 1 PASS + 1 UNKNOWN in 2 runs -> UNKNOWN (repeat_incomplete), never PASS
    r2 = lean_dispatch.fuse(["PASS", "UNKNOWN"])
    assert r2["status"] == "UNKNOWN"
    assert r2["unknown_reason"] == "repeat_incomplete"
    assert r2["incomplete_runs"] == 1

    # 1 FAIL + 1 UNKNOWN in 2 runs -> UNKNOWN (repeat_incomplete), never FAIL
    r2f = lean_dispatch.fuse(["FAIL", "UNKNOWN"])
    assert r2f["status"] == "UNKNOWN"
    assert r2f["unknown_reason"] == "repeat_incomplete"

    # 2 PASS + 1 UNKNOWN in 3 runs -> strict majority (2/3 > 0.5) -> PASS with incomplete_runs=1
    r3 = lean_dispatch.fuse(["PASS", "PASS", "UNKNOWN"])
    assert r3["status"] == "PASS"
    assert r3["incomplete_runs"] == 1


def test_score_run_rejects_scene_withheld_markers_mixed_with_generic():
    criteria = [
        {"id": "a", "description": "A", "weight": 1.0},
        {"id": "b", "description": "B", "weight": 100.0},
    ]
    for marker in ("undiscover", "spec_unavailable", "adapter_withheld"):
        rows = [
            {"criterion_id": "a", "passed": False, "evidence_type": marker},
            {"criterion_id": "b", "passed": True, "evidence_type": "agent_judgment"},
        ]
        with pytest.raises(scoring.JudgeUnmeasurable) as excinfo:
            scoring.score_run(criteria, rows)
        assert excinfo.value.kind == "mixed_evaluators"


def test_change_scoring_unverified_absence_blocks_single_component_full_score():
    rows = [{"criterion_id": "a", "passed": True, "evidence_type": "agent_judgment"}]
    absence = [{"assertion_id": "x", "verdict": "UNVERIFIED", "reason": "runner_error"}]
    sc = checkpoint_score(rows, ["a"], [], absence)
    assert sc["new"] == 1.0
    assert sc["rem"] is None
    assert sc["score"] is None


def test_trajectory_score_does_not_skip_none_rounds():
    t = trajectory_score([{"score": 1.0}, {"score": None}])
    assert t["trajectory"] is None
    assert t["final"] is None
    assert t["per_checkpoint"] == [1.0, None]


def test_run_variant_distinguishes_judge_model_base_prompt_hash_and_transport():
    base = {"evaluator_sha256": "aaa", "evaluation_policy": "v1", "judge_harness": "h1"}
    r1 = ModelRun(id="1", task_id="t", model="m", display_name="M",
                  metrics_json={**base, "judge_model": "gpt-a", "base_judge_prompt_sha256": "tpl1",
                                "judge_prompt_hash": "per-run-1"})
    r1_other_run = ModelRun(id="1b", task_id="t2", model="m", display_name="M",
                            metrics_json={**base, "judge_model": "gpt-a", "base_judge_prompt_sha256": "tpl1",
                                          "judge_prompt_hash": "per-run-2"})
    r2 = ModelRun(id="2", task_id="t", model="m", display_name="M",
                  metrics_json={**base, "judge_model": "gpt-b", "base_judge_prompt_sha256": "tpl1"})
    r3 = ModelRun(id="3", task_id="t", model="m", display_name="M",
                  metrics_json={**base, "judge_model": "gpt-a", "base_judge_prompt_sha256": "tpl2"})
    r4 = ModelRun(id="4", task_id="t", model="m", display_name="M",
                  metrics_json={**base, "judge_model": "gpt-a", "base_judge_prompt_sha256": "tpl1",
                                "judge_transport": {"jpeg": True}})
    assert _run_variant(r1)[0] == _run_variant(r1_other_run)[0]
    ids = {_run_variant(r)[0] for r in (r1, r2, r3, r4)}
    assert len(ids) == 4


def test_leaderboard_scoring_protocol_all_never_publishes_ranking(tmp_path):
    async def _run():
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'all.db'}")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        db_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        try:
            async with db_factory() as db:
                for i in range(6):
                    t = EvalTask(
                        id=f"t{i}", prompt="p", judge_model="j", judge_harness="h",
                        status="completed", suite_id=f"s{i}", prompt_id="p1",
                        criteria_json=[{"id": "c1", "description": "d", "weight": 1.0}],
                    )
                    db.add(t)
                    for m, sc in (("mA", 1.0), ("mB", 0.5)):
                        db.add(ModelRun(
                            id=f"r_{m}_{i}", task_id=t.id, model=m, display_name=m,
                            status="completed", score=sc, metrics_json={"scoring_mode": "legacy"},
                        ))
                await db.commit()
            async with db_factory() as db:
                all_view = await get_leaderboard(board="all", scoring_protocol="all", db=db)
                assert all_view["ranking"] is None
                assert any("mixed-protocol" in w for w in all_view["warnings"])
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_image_transport_knobs_kept_out_of_provider_payload_and_bound_to_identity(monkeypatch):
    from app.services import evaluation_identity

    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.delenv("ARENA_JUDGE_IMAGE_MAX_WIDTH", raising=False)
    monkeypatch.delenv("ARENA_JUDGE_IMAGE_JPEG", raising=False)
    monkeypatch.delenv("ARENA_JUDGE_IMAGE_JPEG_REENCODE", raising=False)
    monkeypatch.delenv("ARENA_JUDGE_IMAGE_JPEG_QUALITY", raising=False)
    monkeypatch.setattr(settings, "judge_image_max_width", 0)
    monkeypatch.setattr(settings, "judge_image_jpeg_reencode", False)
    base_params = deepseek_judge.generation_request_parameters("step-5-preview")
    assert "image_max_width" not in base_params
    assert "image_jpeg_reencode" not in base_params
    assert deepseek_judge.image_transport_parameters() == {}
    id_base = evaluation_identity.build_identity(
        {"judge_model": "step-5-preview"}, b"{}", "p", "c", {"index.html": "h"}
    )["identity_sha256"]

    monkeypatch.setattr(settings, "judge_image_max_width", 960)
    monkeypatch.setattr(settings, "judge_image_jpeg_reencode", True)
    monkeypatch.setattr(settings, "judge_image_jpeg_quality", 88)
    # Outbound HTTP request parameters must NEVER contain internal image_* keys.
    after_params = deepseek_judge.generation_request_parameters("step-5-preview")
    assert "image_max_width" not in after_params
    assert "image_jpeg_reencode" not in after_params
    assert "image_jpeg_quality" not in after_params
    # Client-side image transport metadata is exposed separately and bound into identity.
    img_t = deepseek_judge.image_transport_parameters()
    assert img_t == {"image_max_width": 960, "image_jpeg_reencode": True, "image_jpeg_quality": 88}
    id_with = evaluation_identity.build_identity(
        {"judge_model": "step-5-preview"}, b"{}", "p", "c", {"index.html": "h"}
    )["identity_sha256"]
    assert id_with != id_base


def test_launcher_lock_rejects_symlink_target(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("keep", encoding="utf-8")
    rt = tmp_path / "runtime"
    rt.mkdir()
    link = rt / "runner.lock"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks not permitted")
    with pytest.raises(SystemExit, match="symlink|unsafe"):
        launcher._acquire_output_lock(link)
    assert outside.read_text(encoding="utf-8") == "keep"


def test_adaptive_validation_rejects_corrupted_frozen_effective_timeout(tmp_path):
    from types import SimpleNamespace
    from app.services.scene_harness import InvalidAttempt

    policy = scene_adaptive.AdaptivePolicy(harness_id="deepseek-api+MiniMax-M3.1-Flash", decision_timeout_s=30)
    scenario = SimpleNamespace(id="s1", adaptive_policy=policy)
    row: dict = {}
    scene_adaptive.AdaptiveCapture(
        scenario=scenario, row=row, work=tmp_path, timing=None, model_call=None, persist=lambda: None,
    )
    pol_path = tmp_path / "acquisition" / "s1" / "policy.json"
    doc = json.loads(pol_path.read_text(encoding="utf-8"))
    doc["effective_decision_timeout_s"] = 5  # Invalid: below policy.decision_timeout_s (30)
    pol_path.write_text(json.dumps(doc), encoding="utf-8")
    row["acquisition"]["policy_sha256"] = scene_adaptive._sha(pol_path)
    row["acquisition"]["status"] = "completed"
    row["acquisition"]["stop_reason"] = "agent_stop"
    # Even a minimal malformed decision list reaches validation and fails closed
    with pytest.raises(InvalidAttempt):
        scene_adaptive.captured_adaptive_actions(scenario, row, tmp_path)

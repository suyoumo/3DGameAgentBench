"""Regression tests for PR #218 Batch 2 P1 scoring, identity, and lifecycle fixes.

Covers:
  - R3-015 / R3-051: Leaderboard content-bound item identity (_item_key binds rubric/criteria hash)
    and candidate scoring identity (_run_variant binds evaluator_sha256 / evaluation_policy / judge_harness).
  - R3-032: Unresolved parent specification + FAIL cannot claim processing_completed / score_exact / formal_ranking.
  - R3-035: Mixing scene_harness with non-scene evaluator evidence raises JudgeUnmeasurable('mixed_evaluators'),
    and _majority planned-slot quorum matches documented contract.
  - R3-014 / R3-033: change_v1 absence UNVERIFIED/SKIP is never scored as model 0, and missing/unmeasurable
    rounds mark complete=False + missing_checkpoints + trajectory=None instead of dropping rounds.
  - R3-019: AdaptiveCapture freezes effective_decision_timeout_s into policy.json so validation is
    reproducible across environments with different ARENA_ADAPTIVE_MIN_DECISION_TIMEOUT_S.
  - R3-049: CancelledError during legacy rejudge restores task status from persisted runs (preserving
    last-known-good accepted results) instead of leaving task stuck in 'judging'.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.models import EvalTask, JudgeResult, ModelRun
from app.routers.leaderboard_router import _item_key, _run_variant, get_leaderboard
from app.services import orchestrator, release_artifacts, scene_adaptive, scene_repeat, scoring
from app.services.trajectory_eval import compile_rounds, summarize
from probe_longhorizon.change_scoring import checkpoint_score


async def _make_db(tmp_path: Path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'p1.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def _scene_metrics(score: float, **extra) -> dict:
    m = {
        "scoring_mode": "scene_harness",
        "scoring": {
            "score_scope": "original_parent_rubrics",
            "evaluation_completed": True,
            "score_exact": True,
            "score_available": True,
            "score": score,
            "score_lower": score,
            "score_upper": score,
            "formal_ranking": True,
            "repeatability_verified": True,
            "score_tracks": {
                "combined": {
                    "weight_coverage": 1.0,
                    "unknown_weight_ratio": 0.0,
                    "score_lower": score,
                    "score_upper": score,
                }
            },
        },
        "scene_evidence": {
            "repeatability_verified": True,
            "formal_ranking": True,
            "independent_judgments": 2,
        },
    }
    m.update(extra)
    return m


# ---------------------------------------------------------------------------
# R3-015 / R3-051: Leaderboard item content identity & candidate scoring identity
# ---------------------------------------------------------------------------

def test_leaderboard_does_not_pair_different_rubrics_sharing_suite_and_prompt_id(tmp_path):
    async def _run():
        engine, db_factory = await _make_db(tmp_path)
        try:
            async with db_factory() as db:
                for idx in range(5):
                    # Model A runs old rubric v1
                    ta = EvalTask(
                        id=f"ta_{idx}", prompt="p", judge_model="j", judge_harness="h",
                        status="completed", suite_id=f"suite_{idx}", prompt_id="p1",
                        criteria_json=[{"id": "c1", "description": "OLD rubric v1", "weight": 1.0}],
                    )
                    # Model B runs new incompatible rubric v2 with same suite_id/prompt_id
                    tb = EvalTask(
                        id=f"tb_{idx}", prompt="p", judge_model="j", judge_harness="h",
                        status="completed", suite_id=f"suite_{idx}", prompt_id="p1",
                        criteria_json=[{"id": "c1", "description": "NEW rubric v2", "weight": 1.0}],
                    )
                    db.add_all([ta, tb])
                    db.add(ModelRun(
                        id=f"ra_{idx}", task_id=ta.id, model="modelA", display_name="ModelA",
                        status="completed", score=1.0, metrics_json=_scene_metrics(1.0),
                    ))
                    db.add(ModelRun(
                        id=f"rb_{idx}", task_id=tb.id, model="modelB", display_name="ModelB",
                        status="completed", score=0.0, metrics_json=_scene_metrics(0.0),
                    ))
                await db.commit()

            async with db_factory() as db:
                payload = await get_leaderboard(board="all", scoring_protocol="scene_harness", db=db)
                assert payload["ranking"] is None
                assert all(p["n_shared"] == 0 for p in payload["pairwise"])
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_run_variant_separates_different_evaluator_or_policy():
    r1 = ModelRun(
        id="r1", task_id="t1", model="m1", display_name="M1", status="completed", score=0.8,
        metrics_json={"evaluator_sha256": "aaaa1111", "evaluation_policy": "v1"},
    )
    r2 = ModelRun(
        id="r2", task_id="t2", model="m1", display_name="M1", status="completed", score=0.8,
        metrics_json={"evaluator_sha256": "bbbb2222", "evaluation_policy": "v1"},
    )
    r3 = ModelRun(
        id="r3", task_id="t3", model="m1", display_name="M1", status="completed", score=0.8,
        metrics_json={"evaluator_sha256": "aaaa1111", "evaluation_policy": "v2"},
    )
    id1, _, _ = _run_variant(r1)
    id2, _, _ = _run_variant(r2)
    id3, _, _ = _run_variant(r3)
    assert len({id1, id2, id3}) == 3


# ---------------------------------------------------------------------------
# R3-032: unresolved parent + FAIL cannot be score_exact / processing_completed
# ---------------------------------------------------------------------------

def test_release_parent_scores_blocks_exact_when_parent_has_unresolved_clause():
    spec = {
        "input": {"rubrics": [{"id": "C1", "description": "Score", "weight": 1.0}]},
        "detailed_rubrics": {
            "rubrics": [{
                "criterion_id": "C1",
                "unresolved": [{"reason": "unmapped clause"}],
                "atoms": [
                    {"id": "C1.a1", "check": "a1"},
                    {"id": "C1.a2", "check": "a2"},
                ],
            }]
        },
    }
    candidate = {
        "statuses": {"C1.a1": "FAIL", "C1.a2": "PASS"},
        "cases": [
            {"atom_id": "C1.a1", "case_id": "c1", "judgment_completed": True},
            {"atom_id": "C1.a2", "case_id": "c1", "judgment_completed": True},
        ],
        "ineligible_score_atoms": [],
    }
    out = release_artifacts._parent_scores(spec, candidate, selected={"C1.a1", "C1.a2"})
    parent = out["parents"][0]
    assert parent["verdict"] == "FAIL"
    assert parent["unresolved"] is True
    assert parent["processing_completed"] is False
    assert parent["judgments_completed"] is False
    assert parent["score_eligible"] is False
    assert out["score_exact"] is False
    assert out["score_available"] is False
    assert out["score"] is None
    assert out["score_scope_complete"] is False


# ---------------------------------------------------------------------------
# R3-035: scene_harness mixed with other evaluator fails closed
# ---------------------------------------------------------------------------

def test_score_run_rejects_scene_harness_mixed_with_other_evaluator():
    criteria = [
        {"id": "a", "description": "A", "weight": 1.0},
        {"id": "b", "description": "B", "weight": 100.0},
    ]
    rows = [
        {"criterion_id": "a", "passed": True, "evidence_type": "scene_harness"},
        {"criterion_id": "b", "passed": False, "evidence_type": "agent_judgment"},
    ]
    with pytest.raises(scoring.JudgeUnmeasurable) as excinfo:
        scoring.score_run(criteria, rows)
    assert excinfo.value.kind == "mixed_evaluators"


def test_scene_repeat_majority_uses_planned_slot_quorum():
    # 2 PASS / 1 FAIL / 1 missing out of 4 planned slots is NOT a strict majority of 4 (>2)
    rows = [
        {"status": "PASS", "judgment_completed": True},
        {"status": "PASS", "judgment_completed": True},
        {"status": "FAIL", "judgment_completed": True},
        None,
    ]
    assert scene_repeat._majority(rows) is None
    # 3 PASS out of 4 planned slots IS a strict majority (>2)
    rows_3 = [
        {"status": "PASS", "judgment_completed": True},
        {"status": "PASS", "judgment_completed": True},
        {"status": "PASS", "judgment_completed": True},
        None,
    ]
    assert scene_repeat._majority(rows_3) == "PASS"


# ---------------------------------------------------------------------------
# R3-014 / R3-033: change_v1 absence UNVERIFIED and missing round contract
# ---------------------------------------------------------------------------

def test_change_v1_missing_round_marks_incomplete_and_clears_trajectory():
    rounds = compile_rounds({
        "rounds": [
            {"entry": "cp1/index.html", "introduce": [{"id": "a", "description": "A"}]},
            {"entry": "cp2/index.html", "introduce": [{"id": "b", "description": "B"}]},
        ]
    })
    rounds[0].update(
        task_status="completed",
        run={"id": "r1", "status": "completed", "score": 1.0,
             "judge_results": [{"criterion_id": "a", "passed": True, "evidence_type": "agent_judgment"}]},
    )
    rounds[1].update(task_status="unmeasurable", run={"id": "r2", "status": "unmeasurable", "score": None})
    summary = summarize(rounds)
    assert summary["complete"] is False
    assert summary["missing_checkpoints"] == [2]
    assert summary["trajectory"] is None
    assert summary["final"] is None
    assert summary["per_checkpoint"] == [1.0, None]


def test_change_v1_absence_unverified_never_produces_model_zero():
    sc = checkpoint_score([], [], [], [{"assertion_id": "x", "verdict": "UNVERIFIED", "reason": "runner_error"}])
    assert sc["rem"] is None
    assert sc["score"] is None
    assert sc["judged"] == 0


# ---------------------------------------------------------------------------
# R3-019: Adaptive effective_decision_timeout_s frozen into policy.json
# ---------------------------------------------------------------------------

def test_adaptive_capture_freezes_effective_decision_timeout(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("ARENA_ADAPTIVE_MIN_DECISION_TIMEOUT_S", "90")
    policy = scene_adaptive.AdaptivePolicy(harness_id="deepseek-api+MiniMax-M3.1-Flash", decision_timeout_s=30)
    scenario = SimpleNamespace(id="s1", adaptive_policy=policy)
    row: dict = {}
    cap = scene_adaptive.AdaptiveCapture(
        scenario=scenario, row=row, work=tmp_path, timing=None,
        model_call=None, persist=lambda: None,
    )
    assert cap.effective_timeout_s == 90
    frozen = json.loads((tmp_path / "acquisition" / "s1" / "policy.json").read_text(encoding="utf-8"))
    assert frozen["effective_decision_timeout_s"] == 90
    assert frozen["policy"]["decision_timeout_s"] == 30


# ---------------------------------------------------------------------------
# R3-049: Legacy rejudge cancellation restores task status & keeps last-known-good
# ---------------------------------------------------------------------------

def test_legacy_rejudge_cancelled_restores_completed_status_and_preserves_old_results(tmp_path, monkeypatch):
    async def _run():
        engine, db_factory = await _make_db(tmp_path)
        try:
            monkeypatch.setattr(orchestrator.settings, "sandbox_dir", tmp_path / "sandbox")
            game_dir = tmp_path / "sandbox" / "t_cancel" / "r_cancel"
            game_dir.mkdir(parents=True)
            html = game_dir / "index.html"
            html.write_text("<html></html>", encoding="utf-8")

            async with db_factory() as db:
                db.add(EvalTask(
                    id="t_cancel", prompt="p", judge_model="j", judge_harness="h",
                    status="completed", criteria_json=[{"id": "c1", "description": "d", "weight": 1.0}],
                ))
                db.add(ModelRun(
                    id="r_cancel", task_id="t_cancel", model="m1", display_name="M1",
                    status="completed", score=1.0, generated_html_path=str(html),
                    metrics_json={"scoring_mode": "legacy"},
                ))
                db.add(JudgeResult(
                    id="jr1", run_id="r_cancel", criterion_id="c1", passed=True,
                    evidence_type="agent_judgment",
                ))
                await db.commit()

            async def _cancel_judge(*args, **kwargs):
                raise asyncio.CancelledError()

            monkeypatch.setattr("app.services.deprecated.judge.judge_run", _cancel_judge)

            with pytest.raises(asyncio.CancelledError):
                await orchestrator._run_legacy_judging(
                    "t_cancel", db_factory, [{"id": "c1", "description": "d", "weight": 1.0}]
                )

            async with db_factory() as db:
                task = await db.get(EvalTask, "t_cancel")
                run = await db.get(ModelRun, "r_cancel")
                assert task.status == "completed"
                assert run.status == "completed"
                assert run.score == 1.0
        finally:
            await engine.dispose()

    asyncio.run(_run())
